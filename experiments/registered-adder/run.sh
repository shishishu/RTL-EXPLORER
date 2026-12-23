#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root=$(cd -- "$here/../.." && pwd)
lib=${RTL_OPT_DIR:-$root/../RTL-OPT}/Results/RTL-OPT_Yosys/nangate45.lib
[[ -f $lib ]] || { echo "Missing Nangate45 library: $lib" >&2; exit 1; }
mkdir -p "$root/build/registered-adder"
out=$(mktemp -d "$root/build/registered-adder/run.XXXXXXXX")
printf 'Reports: %s\n' "$out"
cp "$here"/{adder.v,tb.sv,property.sv,synth.ys,analyze.tcl} "$out/"
cp "$lib" "$out/nangate45.lib"
cd "$out"
{
    iverilog -V 2>/dev/null | sed -n '1p'
    yosys -V
    yowasp-yosys -V
    sta -version
    sha256sum adder.v tb.sv property.sv synth.ys analyze.tcl nangate45.lib
} > provenance.txt

simulate() {
    local label=$1
    shift
    iverilog -g2012 -s tb -o "$label.sim" tb.sv "$@"
    vvp "$label.sim" | tee "$label.log"
    mv wave.vcd "$label.vcd"
}

prove() {
    local label=$1
    shift
    cat > "$label-proof.ys" <<YS
read_verilog $*
read_verilog -formal -sv property.sv
prep -top property_check -flatten
check -assert
sat -seq 2 -prove-skip 1 -set-def-inputs -prove-asserts -verify -show-inputs -show dut.c -show expected
YS
    yosys -Q -T -s "$label-proof.ys" > "$label-proof.log"
    grep -F 'SAT proof finished' "$label-proof.log"
}

echo '1. RTL simulation and SAT'
simulate rtl adder.v
prove rtl adder.v

echo '2. Synthesis and cell area'
yowasp-yosys -Q -T -s synth.ys > synth.log
cat area.rpt

echo '3. Gate-level simulation and SAT'
yosys -Q -T -p 'read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch nangate45.lib; write_verilog -noattr cells.v' > cells.log
simulate gate cells.v mapped.v
prove gate cells.v mapped.v

echo '4. Static timing and power'
sta -no_init -exit analyze.tcl > sta.log 2>&1 || { cat sta.log >&2; exit 1; }
for check in setup hold; do
    grep -m 1 'slack (' "$check.rpt" | sed "s/^/$check /"
done
grep -E '^(vcd|unannotated)' activity.rpt
grep -Eq '^unannotated[[:space:]]+0$' activity.rpt
grep '^Total' power.rpt
printf 'Reports: %s\n' "$out"
