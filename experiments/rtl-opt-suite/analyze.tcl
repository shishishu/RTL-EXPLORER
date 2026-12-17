if {[catch {
    set name $::env(RTL_OPT_DESIGN)
    set prefix $::env(RTL_OPT_REPORT)
    set dc_like [expr {[info exists ::env(RTL_OPT_PROFILE)] && $::env(RTL_OPT_PROFILE) eq "dc_like"}]
    set timing_limit 0.1
    if {[info exists ::env(RTL_OPT_TIMING_LIMIT_NS)]} {
        set timing_limit $::env(RTL_OPT_TIMING_LIMIT_NS)
    }
    read_liberty nangate45.lib
    read_verilog $::env(RTL_OPT_NETLIST)
    link_design $name
    set clocks [get_ports -quiet clk]
    if {[llength $clocks]} {
        create_clock -name clk -period $timing_limit $clocks
        set data_inputs [lsearch -all -inline -not -exact [all_inputs] [lindex $clocks 0]]
        if {[llength $data_inputs]} {
            set_max_delay $timing_limit -from $data_inputs -to [all_registers]
        }
        set_max_delay $timing_limit -from [all_registers] -to [all_outputs]
    } else {
        create_clock -name vclk -period $timing_limit
        set data_inputs [all_inputs]
    }
    if {[llength $data_inputs]} {
        set_max_delay $timing_limit -from $data_inputs -to [all_outputs]
        if {!$dc_like} {
            set_input_transition 0.05 $data_inputs
        }
    }
    if {$dc_like} {
        set_wire_load_model -name 5K_hvratio_1_1
        set_power_activity -input -activity 0.1 -duty 0.5
    } else {
        set_load 1.0 [all_outputs]
    }
    report_checks -path_delay max -group_path_count 1 -digits 6 > $prefix.timing.rpt
    report_worst_slack -max -digits 6 > $prefix.slack.rpt
    if {$dc_like} {
        report_power -digits 6 > $prefix.power.rpt
    } elseif {[file exists $prefix.vcd] &&
        (![info exists ::env(RTL_OPT_USE_VCD)] || $::env(RTL_OPT_USE_VCD) eq "1")} {
        if {[llength $clocks]} {
            create_clock -name clk -period 2.0 $clocks
        }
        read_vcd -scope tb/dut $prefix.vcd
        report_activity_annotation > $prefix.activity.rpt
        report_power -digits 6 > $prefix.power.rpt
    }
} message]} {
    puts stderr $message
    exit 1
}
