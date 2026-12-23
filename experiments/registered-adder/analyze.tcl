if {[catch {
    read_liberty nangate45.lib
    read_verilog mapped.v
    link_design adder
    # Teaching assumptions in ns and fF. A single ideal clock, no routed wires.
    create_clock -name clk -period 1.0 [get_ports clk]
    set data [get_ports {a b}]
    set_input_delay -clock clk -min 0.05 $data
    set_input_delay -clock clk -max 0.50 $data
    set_input_transition 0.05 $data
    set_output_delay -clock clk -min 0.00 [all_outputs]
    set_output_delay -clock clk -max 0.10 [all_outputs]
    set_load 1.0 [all_outputs]
    check_setup -verbose
    report_checks -path_delay max -group_path_count 4 -digits 6 > setup.rpt
    report_checks -path_delay min -group_path_count 4 -digits 6 > hold.rpt
    read_vcd -scope tb/dut gate.vcd
    report_activity_annotation -report_annotated > activity.rpt
    report_power -digits 6 > power.rpt
} message]} {
    puts stderr $message
    exit 1
}
