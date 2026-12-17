#!/usr/bin/env bash
set -euo pipefail

experiment_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
project_dir=$(cd -- "$experiment_dir/../.." && pwd)
upstream_dir=$(cd -- "${RTL_OPT_DIR:-$project_dir/../RTL-OPT}" && pwd)
upstream_reports="$upstream_dir/Results/RTL-OPT_Yosys"
yosys=${YOSYS:-yowasp-yosys}
sta=${STA:-sta}
designs=(comparator_2bit comparator_2bit_ref)

for tool in "$yosys" "$sta" iverilog vvp; do
    if ! command -v "$tool" >/dev/null; then
        printf 'Missing tool: %s\n' "$tool" >&2
        exit 1
    fi
done

output_root="$project_dir/build/rtl-opt-comparator-2bit"
mkdir -p -- "$output_root"
run_dir=$(mktemp -d "$output_root/run.XXXXXXXX")
printf 'Reports: %s\n' "$run_dir"
cd -- "$run_dir"

run_logged() {
    local label=$1
    shift
    if ! "$@" > "$label.log" 2>&1; then
        tail -n 40 -- "$label.log" >&2
        printf 'Failed: %s\n' "$label" >&2
        exit 1
    fi
}

prove() {
    local label=$1 reference=$2 implementation=$3 load_designs=$4
    cat > "$label.ys" <<EOF
$load_designs
proc
miter -equiv -flatten -make_assert $reference $implementation miter
hierarchy -check -top miter
check -assert
sat -verify -set-def-inputs -prove-asserts -show-inputs -show-outputs miter
EOF
    run_logged "$label" "$yosys" -Q -T -s "$label.ys"
    grep -Fq 'SAT proof finished - no model found: SUCCESS!' "$label.log"
    printf 'PASS: %s\n' "$label"
}

cell_statistics() {
    awk '
        /Number of cells:/ { print "Cells:", $NF; in_cells = 1; next }
        /Chip area for module/ { print "Area:", $NF; exit }
        in_cells && NF == 2 && $2 ~ /^[0-9]+$/ { print $1, $2 }
    ' "$1"
}

cp -- "$upstream_reports/nangate45.lib" .
for design in "${designs[@]}"; do
    cp -- "$upstream_dir/benchmark/$design/$design.v" .
    cp -- "$upstream_dir/Results/RTL-OPT_DC/$design/results/$design.mapped.v" "$design.dc.v"
done

{
    upstream_revision=$(git -C "$upstream_dir" rev-parse HEAD)
    printf 'RTL-OPT revision: %s\n' "$upstream_revision"
    "$yosys" -V
    "$sta" -version
    iverilog -V 2>/dev/null | sed -n '1p'
    sha256sum nangate45.lib comparator_2bit.v comparator_2bit_ref.v
} > provenance.txt

iverilog -g2012 -s tb -o rtl.sim "$experiment_dir/testbench.v" comparator_2bit.v comparator_2bit_ref.v
run_logged rtl-simulation vvp rtl.sim
cat rtl-simulation.log
prove rtl-equivalence comparator_2bit_ref comparator_2bit 'read_verilog -sv comparator_2bit.v comparator_2bit_ref.v'

for design in "${designs[@]}"; do
    cat > "$design.synth.ys" <<EOF
read -sv $design.v
hierarchy -check -top $design
proc; fsm; opt; memory; opt
techmap; opt
dfflibmap -liberty nangate45.lib
abc -liberty nangate45.lib
tee -o $design.area.rpt stat -top $design -liberty nangate45.lib
clean
write_verilog -noattr $design.mapped.v
EOF
    run_logged "$design.synth" "$yosys" -Q -T -s "$design.synth.ys"

    cell_statistics "$design.area.rpt" > "$design.cells.txt"
    cell_statistics "$upstream_reports/$design.rpt" > "$design.upstream.cells.txt"
    diff -u "$design.upstream.cells.txt" "$design.cells.txt"
    printf 'PASS: %s area and cell counts match the upstream Yosys report\n' "$design"

    for netlist in mapped dc; do
        prove "$design.$netlist-equivalence" "$design" "${design}_netlist" "read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch nangate45.lib
read_verilog $design.$netlist.v
rename $design ${design}_netlist
read_verilog -sv $design.v"
    done
done

run_logged cell-models "$yosys" -Q -T -p 'read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch nangate45.lib; write_verilog -noattr cells.v'
iverilog -g2012 -s tb -o mapped.sim "$experiment_dir/testbench.v" cells.v comparator_2bit.mapped.v comparator_2bit_ref.mapped.v
run_logged gate-simulation vvp mapped.sim +vcd=mapped.vcd
cat gate-simulation.log

for design in "${designs[@]}"; do
    scope=tb/baseline
    if [[ $design == comparator_2bit_ref ]]; then
        scope=tb/golden
    fi
    RTL_OPT_DESIGN=$design RTL_OPT_VCD_SCOPE=$scope \
        run_logged "$design.sta" "$sta" -no_init -exit "$experiment_dir/analyze.tcl"
    timing_endpoints=$(awk '/^Endpoint:/ {print $2}' "$design.timing.rpt" | sort -u)
    test "$timing_endpoints" = $'eq\ngt\nlt'
    grep -Eq '^[[:space:]]*vcd[[:space:]]+[1-9][0-9]*' "$design.activity.rpt"
    grep -Eq '^unannotated[[:space:]]+0$' "$design.activity.rpt"
    grep -Eq '^[[:space:]]*Total[[:space:]]+[0-9]' "$design.power.rpt"
    printf 'PASS: %s timing and VCD-annotated power reports\n' "$design"
done

printf 'PASS: RTL-OPT comparator_2bit reproduction complete\nReports: %s\n' "$run_dir"
