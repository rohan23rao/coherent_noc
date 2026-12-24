# Power of one mapped netlist with OpenSTA, from simulated activity.
# Run by syn/power.py.
#
# Environment: PWR_LIB, PWR_NETLIST, PWR_TOP, PWR_PERIOD_NS, PWR_SAIF.
# Optional: PWR_BB_LIB (array black boxes, no power data), PWR_SCOPE.
#
# The clock is ideal: no clock tree, so no clock buffer power. Activity comes
# from a zero-delay simulation, so there are no glitches in it.

proc envdef {name default} {
  global env
  return [expr {[info exists env($name)] ? $env($name) : $default}]
}

read_liberty $env(PWR_LIB)
set_cmd_units -time ns -capacitance pf -resistance kohm -voltage v
if {[info exists env(PWR_BB_LIB)] && [file exists $env(PWR_BB_LIB)]} {
  read_liberty $env(PWR_BB_LIB)
}
read_verilog $env(PWR_NETLIST)
link_design $env(PWR_TOP)
# A block without flops has no clock port. Its activity is still per cycle
# of this period.
set HAS_CLK [expr {[llength [get_ports -quiet clk]] > 0}]
if {$HAS_CLK} {
  create_clock -name clk -period $env(PWR_PERIOD_NS) [get_ports clk]
} else {
  create_clock -name clk -period $env(PWR_PERIOD_NS)
}

read_saif -scope [envdef PWR_SCOPE replay_tb/dut] $env(PWR_SAIF)
puts "==== activity annotation ===="
report_activity_annotation
puts "==== power ===="
report_power -digits 6
# OpenSTA books a net's switching power to the cell that drives it. The clock
# net is driven by the port, so nothing above includes it. power.py adds
# C * V^2 * f for the pin capacitance reported here.
puts "==== clock net ===="
if {$HAS_CLK} { report_net -digits 6 clk } else { puts "no clock port" }
