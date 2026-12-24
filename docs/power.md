# Power

What was done to the design to make it use less power, why each piece is
safe, and what it cost. The numbers are in [results.md](results.md); how
they are measured is at the top of that file.

## Clock gating (v5)

In v4 every flop gets a clock edge every cycle. An idle tile used 56.43 mW
and a busy one 57.08 mW (ASAP7, typical corner, 1.25 ns clock). Flops and
clock were 56.40 mW of the first and 55.86 mW of the second. So the first
thing to do was to stop clocking flops that are not going to change.

### One module on the clock

`rtl/lib/clk_gate.sv` is the only module that puts logic on a clock. It is
the usual latch and AND: the enable is sampled while the clock is low and
held while it is high, so the output is a whole pulse or nothing. Synthesis
replaces it with the library's integrated clock gate
(`syn/cells/clk_gate.<pdk>.v`).

`scripts/check_style.sh` fails if any other file assigns a clock, uses one
as an operand, connects a clock port to an expression, has a latch, or
clocks a flop on a falling edge. The one assignment it allows is the bypass
`assign clk_g = clk;` for `CLK_GATE_EN = 0`.

The module is tested alone (`tb/tests/test_unit_clk_gate.py`): the enable
changes at any time, and the output may only move when the input clock
moves.

### Each block stops its own clock

The L1, the directory bank, the network interface and the router each have
one `clk_gate` in front of all their flops. The enable is

    clk_en = !rst_n || <an input valid> || busy

| Block | Turned on by | Kept on by (`busy`) |
|---|---|---|
| L1 | a core request, a forward, a response | a request in the pipeline, a registered message, a write to the data array, an output still valid, an MSHR that is done and has to retire |
| Directory bank | a request, a response, the memory's answer | a controller state that moves by itself, a queued message the controller is free to take |
| Network interface | a message from the L1 or the bank, a flit, a credit | a packet part way out, a message waiting to be taken, a credit owed |
| Router | a flit, a credit | a buffered flit, an output register to clear, a turn to hand back |

Three things are deliberately not in `busy`:

- **An open MSHR.** A miss that is waiting for the network needs no clock.
  The response turns it on.
- **An open directory transaction.** The bank goes back to idle after it has
  sent its forwards; the acknowledgements come in through the response
  queue.
- **The two memory-wait states.** Only the memory's answer moves them.

Without these three the gates would be decoration: a miss takes 23 cycles
and the L1 would have had its clock on for all of them.

The clock runs while reset is asserted. Every flop then sees an edge in
reset and does not rely on the asynchronous reset alone.

The liveness counters of the MSHRs and of the directory transactions are
simulation-only and run on the free clock. A counter on the gated clock
would stop counting exactly when something hangs.

### Waking loses nothing

The enable is combinational from the input valid, and the gate's latch is
open during the low half of the cycle. A valid that arrives in cycle N turns
the clock on for the edge at the end of cycle N, which is the edge that
would have captured it without gating. No cycle is added and no input is
missed.

This is tested, not argued. `tb/tests/test_clock_gating.py` runs each of its
cases twice from the same seed, with `CLK_GATE_EN` 0 and 1, and records
every port of `system_top` and every port of the L1, bank, network interface
and router of all four tiles on every cycle. The two sets of traces have to
be identical. The gated run also has to show that each kind of block was
stopped for part of the run and that every input in the table above turned
a clock on at least once while the block had nothing of its own to do.

The price is on the enable path: the input valid has to get through the OR
and reach the gate before the rising edge. The table in
[results.md](results.md#clock-gating) has the slack of the latest enable in
each block at the block's own minimum period. All are positive, with the
inputs arriving 25% (registered neighbours) or 40% (the core) into the cycle
as in the timing constraints.

### Groups of flops inside a block

A block that is awake does not need a clock on all of its flops. A flop
with an enable is a flop and a mux; yosys's `clockgate` pass takes every
group of flops that share an enable, drops the muxes and puts one clock
gate in front of the group. `syn/oss_synth.py --clockgate N` does this for
groups of N flops or more.

`syn/clockgate_sweep.py` runs N over a range and measures each netlist.
N = 8 is what the results use.

The first run showed that the pass did nothing for the largest structure in
the L1: the 128 tags, 2,688 flops, were behind the block's gate only. The
tag array was written from six ports in a loop, last port wins, and yosys
does not find one enable in that. I rewrote the write as one enable and one
value per entry, computed from the ports. The function is the same (the
port traces of all seven power workloads are byte for byte the same) and
each tag is now 21 flops behind one gate. The L1 went from 3,632 flops
behind its own gate only to 944.

### What the flow does to a gate

There is no clock tree synthesis here. A gate that drives a thousand clock
pins would be given a slew no real gate sees, so `syn/clock_gates.py`
copies every gate until no copy drives more than 32 clock pins. A real flow
would put one gate and a buffer tree there instead. The copies of a block's
own gate are on the free clock and their clock pins toggle every cycle,
gated or not: that is most of what an idle block still uses.

### What it costs

No cycles, by the test above. Cells go down, because the muxes go. The
clock period of the slowest block moves by less than the flow's noise. The
numbers are in the v5 entry of the README and in results.md.
