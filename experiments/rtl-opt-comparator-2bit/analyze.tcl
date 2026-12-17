proc report_comparator_timing {path} {
    report_checks -path_delay max -from [all_inputs] -to [all_outputs] \
        -group_path_count 3 -fields {capacitance slew fanout input_pin net} \
        -digits 6 > $path
}

if {[catch {
    set design $::env(RTL_OPT_DESIGN)
    set scope $::env(RTL_OPT_VCD_SCOPE)
    set report_prefix $design
    set vcd_path mapped.vcd
    if {[info exists ::env(RTL_OPT_WORKLOAD)]} {
        set report_prefix $design.$::env(RTL_OPT_WORKLOAD)
        set vcd_path $::env(RTL_OPT_WORKLOAD).vcd
    }

    read_liberty nangate45.lib
    read_verilog $design.mapped.v
    link_design $design

    create_clock -name vclk -period 0.1
    set_max_delay 0.1 -from [all_inputs] -to [all_outputs]
    set_input_transition 0.05 [all_inputs]
    set_load 1.0 [all_outputs]

    report_comparator_timing $report_prefix.timing.rpt

    read_vcd -scope $scope $vcd_path
    report_activity_annotation -report_annotated > $report_prefix.activity.rpt
    report_power -digits 6 > $report_prefix.power.rpt
    report_power -instances [get_cells *] -digits 6 > $report_prefix.cell-power.rpt

    if {[info exists ::env(RTL_OPT_WORKLOAD)] && $::env(RTL_OPT_WORKLOAD) eq "ordered"} {
        foreach net [get_nets *] {
            report_net -digits 6 [get_full_name $net] >> $design.nets.rpt
        }

        set_input_transition 0.0 [all_inputs]
        report_comparator_timing $design.zero-slew.timing.rpt
        set_input_transition 0.05 [all_inputs]

        set_load 0.0 [all_outputs]
        report_comparator_timing $design.zero-load.timing.rpt
        set_load 1.0 [all_outputs]

        set_wire_load_mode top
        set_wire_load_model -name 5K_hvratio_1_1
        report_comparator_timing $design.dc-wire-load.timing.rpt

        set_input_transition 0.0 [all_inputs]
        set_load 0.0 [all_outputs]
        report_comparator_timing $design.dc-boundary.timing.rpt
    }
} message]} {
    puts stderr $message
    exit 1
}
