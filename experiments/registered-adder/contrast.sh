#!/usr/bin/env bash
# Three controlled changes, all in a new subdirectory of a completed run.
set -euo pipefail
cd -- "${1:?Give the Reports directory printed by run.sh}"
out=$(mktemp -d "$PWD/contrast.XXXXXXXX")
cd "$out"
echo "Reports: $out"
ln -s ../nangate45.lib .
ln -s ../mapped.v .

echo '1. Lose the carry in a one-bit intermediate'
mkdir narrow
(
    cd narrow
    sed 's/    always/    wire short_sum = a + b;\n    always/;s/c <= a + b;/c <= short_sum;/' ../../adder.v > narrow.v
    iverilog -g2012 -s tb -o narrow.sim ../../tb.sv narrow.v
    if vvp narrow.sim > simulation.log 2>&1; then
        echo 'Expected the one-bit intermediate to fail' >&2
        exit 1
    fi
    grep -F 'a=1 b=1 expected=10 got=00' simulation.log
    # Remove -verify so Yosys prints the counterexample without stopping the exercise.
    sed 's/adder.v/narrow.v/;s|property.sv|../../property.sv|;s/ -verify / /' ../../rtl-proof.ys > narrow.ys
    yosys -Q -T -s narrow.ys > sat.log
    grep -F 'model found: FAIL!' sat.log
)

echo '2. Same circuit, later input arrival (0.90 ns)'
ln -s ../gate.vcd .
sed 's/-max 0.50 /-max 0.90 /' ../analyze.tcl > late.tcl
sta -no_init -exit late.tcl > late.log 2>&1
grep -m 1 'slack (VIOLATED)' setup.rpt

echo '3. Same circuit and clock, data held at zero'
mkdir idle
(
    cd idle
    ln -s ../../nangate45.lib .
    ln -s ../../mapped.v .
    sed "s/^        check(.*/        check(0, 0, 2'b00);/" ../../tb.sv > idle.sv
    iverilog -g2012 -s tb -o idle.sim idle.sv ../../cells.v mapped.v
    vvp idle.sim > simulation.log
    mv wave.vcd gate.vcd
    sta -no_init -exit ../../analyze.tcl > idle.log 2>&1
    grep -Eq '^unannotated[[:space:]]+0$' activity.rpt
    grep '^Total' ../../power.rpt power.rpt
)
