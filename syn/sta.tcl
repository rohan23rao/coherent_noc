# Static timing on the mapped netlist with OpenSTA. Run by oss_synth.py.
#
# One ideal clock on clk. Reports the smallest period the netlist meets, with
# the I/O budgets below scaled to that period:
#
#   links (flit_*, credit_*)    register-to-register, 25% in / 15% out
#   coherence messages (vn*_)   register-to-register, through msg_hold
#   core_* and everything else  40% each way, neighbour unknown
#   dbg_*                       false path
#
# Environment: STA_LIB, STA_NETLIST, STA_TOP, STA_PERIOD_NS, STA_OUT.
# Optional: STA_BB_LIB, STA_DRIVER, STA_LOAD_PF.

proc envdef {name default} {
  global env
  return [expr {[info exists env($name)] ? $env($name) : $default}]
}

set LIB     $env(STA_LIB)
set NETLIST $env(STA_NETLIST)
set TOP     $env(STA_TOP)
set PERIOD  $env(STA_PERIOD_NS)
set OUT     $env(STA_OUT)
set DRIVER  [envdef STA_DRIVER ""]
set LOAD_PF [envdef STA_LOAD_PF 0.001]

read_liberty $LIB
# Must come after read_liberty: units default to the library's (ps for ASAP7)
# and an earlier set_cmd_units is ignored.
set_cmd_units -time ns -capacitance pf -resistance kohm -voltage v
# SRAM black boxes, written by blackbox_lib.py.
if {[info exists env(STA_BB_LIB)] && [file exists $env(STA_BB_LIB)]} {
  read_liberty $env(STA_BB_LIB)
}
read_verilog $NETLIST
link_design $TOP

# Reset is async-assert, sync-deassert above this block, so the path from the
# port to the async pins is not timed.
foreach rp {arst_n rst_n} {
  if {[llength [get_ports -quiet $rp]] > 0} { set_false_path -from [get_ports $rp] }
}

# Ports are bit-blasted after flattening (`flit_o[10]`), so direction comes
# from the tool, not from the name suffix.
proc data_inputs {} {
  set r {}
  foreach p [all_inputs] {
    set n [get_full_name $p]
    if {[regexp {^(clk|rst_n|arst_n)(\[.*\])?$} $n]} { continue }
    lappend r $p
  }
  return $r
}
proc data_outputs {} { return [all_outputs] }

# Debug and static configuration are not timing paths.
foreach pat {dbg_*_o cycle_count_o rst_n_o} {
  foreach p [get_ports -quiet $pat] { set_false_path -to $p }
}
foreach pat {dbg_*_i hold_vn0_i* hold_vn1_i* hold_vn2_i* hold_vn2_dir_i*} {
  foreach p [get_ports -quiet $pat] { set_false_path -from $p }
}

if {$DRIVER ne ""} {
  set_driving_cell -lib_cell $DRIVER [data_inputs]
}
set_load $LOAD_PF [data_outputs]

set REG_IN_PORTS  {}
set REG_OUT_PORTS {}
foreach pat {flit_valid_i* flit_i* credit_valid_i* credit_vc_i* credit_tail_i*
             vn0_*_i vn1_*_i vn2_*_i l1_vn*_i dir_vn*_i} {
  foreach p [get_ports -quiet $pat] { lappend REG_IN_PORTS $p }
}
foreach pat {flit_valid_o* flit_o* credit_valid_o* credit_vc_o* credit_tail_o*
             vn0_*_o vn1_*_o vn2_*_o l1_vn*_o dir_vn*_o} {
  foreach p [get_ports -quiet $pat] { lappend REG_OUT_PORTS $p }
}

# Every budget is a fraction of the period, so all of them move with it.
#   clock uncertainty   5% + 5 ps, standing in for the clock tree
#   default I/O         40% each way, neighbour unknown
#   registered I/O      25% in / 15% out
# The arrays have their own clock-to-output and setup in the black-box Liberty.
proc constrain {P} {
  global REG_IN_PORTS REG_OUT_PORTS
  create_clock -name clk -period $P [get_ports clk]
  set_clock_uncertainty [expr {$P * 0.05 + 0.005}] [get_clocks clk]
  foreach p [data_inputs]  { set_input_delay  [expr {$P * 0.40}] -clock clk $p }
  foreach p [data_outputs] { set_output_delay [expr {$P * 0.40}] -clock clk $p }
  foreach p $REG_IN_PORTS  { set_input_delay  [expr {$P * 0.25}] -clock clk $p }
  foreach p $REG_OUT_PORTS { set_output_delay [expr {$P * 0.15}] -clock clk $p }
}

# Smallest period at which this netlist meets timing. The gates do not change,
# only the constraints, so slack rises monotonically with the period and a
# bisection finds the crossing. $PERIOD is only the starting guess.
proc slack_at {P} {
  constrain $P
  return [sta::worst_slack -max]
}
set hi $PERIOD
while {[slack_at $hi] < 0} { set hi [expr {$hi * 2.0}] }
set lo 0.0
while {($hi - $lo) > [expr {$hi * 0.0005}]} {
  set mid [expr {($hi + $lo) / 2.0}]
  if {[slack_at $mid] < 0} { set lo $mid } else { set hi $mid }
}
set PERIOD $hi
constrain $PERIOD

# OpenSTA has no `redirect`; everything goes to stdout and oss_synth.py saves
# the transcript as sta.rpt.
puts "==== report_checks -path_delay max ===="
report_checks -path_delay max -group_path_count 5 -digits 4 \
              -fields {slew capacitance fanout}
puts "==== report_checks -path_delay min ===="
report_checks -path_delay min -group_path_count 2 -digits 4
puts "==== unconstrained ===="
report_checks -unconstrained -digits 4
# The enable of a clock gate has to be stable before the clock rises. It is a
# setup check like any other and is in the period above; this shows how close
# the worst one is. An enable that comes from an input port has that port's
# budget in it.
set GATE_EN [get_pins -quiet -hierarchical {*/ENA */GATE}]
if {[llength $GATE_EN] > 0} {
  puts "==== clock gate enables ===="
  report_checks -path_delay max -to $GATE_EN -digits 4
}
puts "==== summary ===="
report_tns -digits 4
report_wns -digits 4
report_worst_slack -max -digits 4
report_units

puts "STA_MIN_PERIOD_NS $PERIOD"
exit 0
