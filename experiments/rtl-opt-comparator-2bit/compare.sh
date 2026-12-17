#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    printf 'Usage: %s <reports directory from run.sh>\n' "$0" >&2
    exit 2
fi

experiment_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
run_dir=$(cd -- "$1" && pwd)
yosys=${YOSYS:-yowasp-yosys}
sta=${STA:-sta}
designs=(comparator_2bit comparator_2bit_ref)
comparison_dir=$(mktemp -d "$(dirname -- "$run_dir")/comparison.XXXXXXXX")
printf 'Comparison reports: %s\n' "$comparison_dir"
cp -- "$run_dir/provenance.txt" "$comparison_dir/"
{
    "$yosys" -V
    sta_version=$("$sta" -version)
    printf 'OpenSTA %s\n' "$sta_version"
} > "$comparison_dir/comparison-tools.txt"

for mapping in yosys dc; do
    mkdir -- "$comparison_dir/$mapping"
    cd -- "$comparison_dir/$mapping"

    cp -- "$run_dir/"{nangate45.lib,cells.v} .
    netlist_suffix=$mapping
    if [[ $mapping == yosys ]]; then
        netlist_suffix=mapped
    fi
    for design in "${designs[@]}"; do
        cp -- "$run_dir/$design.$netlist_suffix.v" "$design.mapped.v"
        "$yosys" -Q -T -p "read_liberty -lib nangate45.lib; read_verilog $design.mapped.v; hierarchy -check -top $design; tee -o $design.area.rpt stat -top $design -liberty nangate45.lib" > "$design.area.log" 2>&1
        grep -Fq 'Chip area for module' "$design.area.rpt"
    done
    sha256sum nangate45.lib comparator_2bit.mapped.v comparator_2bit_ref.mapped.v > inputs.sha256

    iverilog -g2012 -s tb -o mapped.sim "$experiment_dir/testbench.v" \
        cells.v comparator_2bit.mapped.v comparator_2bit_ref.mapped.v
    vvp mapped.sim +vcd=ordered.vcd | tee ordered.simulation.log
    vvp mapped.sim +vcd=transitions.vcd +transition_sweep | tee transitions.simulation.log

    for design in "${designs[@]}"; do
        scope=tb/baseline
        if [[ $design == comparator_2bit_ref ]]; then
            scope=tb/golden
        fi
        for workload in ordered transitions; do
            prefix=$design.$workload
            RTL_OPT_DESIGN=$design RTL_OPT_VCD_SCOPE=$scope RTL_OPT_WORKLOAD=$workload \
                "$sta" -no_init -exit "$experiment_dir/analyze.tcl" > "$prefix.sta.log" 2>&1
            grep -Fq 'data arrival time' "$prefix.timing.rpt"
            grep -Eq '^vcd[[:space:]]+[1-9][0-9]*' "$prefix.activity.rpt"
            grep -Eq '^unannotated[[:space:]]+0$' "$prefix.activity.rpt"
            grep -Eq '^Total[[:space:]]+[0-9]' "$prefix.power.rpt"
        done
    done
done

printf 'PASS: both mappings, both designs and both workloads checked\nComparison reports: %s\n' "$comparison_dir"
