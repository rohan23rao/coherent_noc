# Power

What was done to the design to make it use less power, why each piece is
safe, and what it cost. Two things are managed: the clocks of all four
blocks of a tile (v5), and the supply of the private L1 (v6). The second is
where the coherence protocol gets involved.

The numbers are in [results.md](results.md); how they are measured is at
the top of that file. What is a model and what is real is at the end of
this one.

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

## Power gating the L1 (v6)

After v5 an idle L1 uses 0.05 mW. Switching its supply off removes that
too, and its leakage with it. This section is about when that is safe; the
last part of it is about when it is worth it.

### What can be switched off

![power domains](img/power_domains.png)

A tile has two power domains.

| domain | holds | why |
|---|---|---|
| `PD_L1` | the private L1 cache, `u_l1` | only its own core uses it |
| `PD_AON` | L2 slice and directory bank, network interface, message holds, power controller, isolation cells, the L1's clock gate | other tiles need them while this core sleeps |

The router is a sibling of the tile and is always on too.

The home bank cannot sleep with its core. It is the directory and the L2 for
a quarter of all addresses, whoever uses them. The network interface and the
router carry other tiles' traffic. So the switchable part is the L1, which
is a quarter of the tile's cells. Every power number in this project is
given for the L1 and for the tile, because a saving in one is a much
smaller saving in the other.

There is one voltage. Both domains run from the same rail, so there are no
level shifters.

### The problem

A cache in a coherent system cannot just go to sleep. Every line it holds is
written down somewhere else: the home bank's directory entry says "tile 2
owns this" or "tile 2 is a sharer". The next core that wants the line will
be told to wait for tile 2 to hand it over or to acknowledge an
invalidation. If tile 2's L1 is off, that wait never ends.

So before the supply goes, the L1 has to give back every line, and I have to
be sure that nothing is still on its way to it.

### The controller

![controller states](img/pwr_ctrl.png)

`rtl/pwr/pwr_ctrl.sv`, one per tile, in the always-on domain. Every control
it drives is a flop, and it changes one of them per step.

| state | what it does | leaves when |
|---|---|---|
| `RUN` | nothing | `sleep_req_i` is high and no core request is waiting |
| `QUIESCE` | the L1 takes no new core request | every core request in flight has finished |
| `FLUSH` | the L1 evicts every line | every way of every set is invalid |
| `DRAIN` | waits | no eviction is waiting for its acknowledge, both output queues are empty and nothing is arriving |
| `CLK_OFF` | L1 clock enable low | next cycle |
| `ISO_ON` | clamps closed | next cycle |
| `RST_ON` | L1 reset asserted | next cycle |
| `SW_OFF` | switch enable low | the switch's acknowledge is low |
| `OFF` | nothing | a wake |
| `SW_ON` | switch enable high | the acknowledge is high |
| `CLK_ON` | L1 clock enable high, reset still held | next cycle |
| `RST_OFF` | reset released | next cycle |
| `ISO_OFF` | clamps open | next cycle |

A wake is `sleep_req_i` going low or the core offering a request. In
`QUIESCE`, `FLUSH` and `DRAIN` a wake goes straight back to `RUN`: an
eviction that was already sent is an ordinary eviction, and the lines not
yet reached are still there. From `CLK_OFF` on the controller goes all the
way down and comes back up.

#### Why the point of no return is `CLK_OFF`

Before it, the L1 is a working cache and stopping costs nothing. After it I
could still turn back for three more states, since the L1 keeps its supply
until `SW_OFF`. I do not, for two reasons. By `DRAIN` the L1 holds nothing,
so turning back saves only time: a wake that arrives just after `CLK_OFF`
waits 15 cycles with a switch that takes 4 cycles each way, against 5 cycles
for a wake from `OFF` with an instant switch. And one path down and one path
up is one sequence to verify, not one per state.

#### Why this order

![sleep sequence](img/sleep_sequence.png)

Going down:

| first | then | what breaks if they swap |
|---|---|---|
| `QUIESCE` | `FLUSH` | A miss that is still waiting for its data brings a line into a set the walker has already left. The L1 is switched off holding a line the directory thinks it owns. |
| `FLUSH`, `DRAIN` | `CLK_OFF` | An eviction is still in an output queue, or its acknowledge has not come back. Dirty data that never left is lost. A forward for a line whose eviction the directory has not seen yet arrives at a cache that cannot answer, and the requester waits for ever. |
| `CLK_OFF` | `ISO_ON` | With the clock running, a clamp can cut a handshake in half. The L1 drives valid, the clamp forces what the network interface sees to 0, but the L1 still sees the interface's ready, because its inputs are not clamped. The L1 thinks the message was taken and the interface never saw it. With the clock stopped first nothing in the L1 can move, and after `DRAIN` every valid is already 0, so closing the clamps changes no wire. |
| `ISO_ON` | `RST_ON` | An L1 in reset says "ready" on both of its message inputs: `vn2_ready_o` is a constant 1 and `vn1_ready_o` is 1 when its buffer is empty. Unclamped, the network interface may hand a message to a cache in reset. The reset also ripples through the outputs asynchronously. |
| `RST_ON` | `SW_OFF` | Reset has to be in before the supply comes back, so that the flops wake up in reset and not with random contents. Asserting it before the switch opens and holding it through `OFF` means there is no moment with supply and without reset. |

Coming up:

| first | then | what breaks if they swap |
|---|---|---|
| `SW_ON`, acknowledge | `CLK_ON` | Flops are clocked on a rail that is still charging. What they latch is undefined. |
| `CLK_ON` | `RST_OFF` | This is the weakest of the reasons. The flops reset asynchronously and do not need a clock to be in reset. I start the clock first so that reset is released by a flop on a running clock, and the release is timed like any synchronous signal (recovery and removal). Releasing it with the clock stopped would also work. |
| `RST_OFF` | `ISO_OFF` | The clamps open on outputs that are not yet at their reset values. One cycle after the release every valid is 0 and stays 0 until the L1 has something to say. |
| `ISO_OFF` | `RUN` | `RUN` is where the L1 may take core requests again. Before the clamps open, the L1 would see the core's valid and its own ready and take the request, while the core sees ready clamped to 0 and offers the same request again. |

The inputs of the L1 are not isolated. A powered gate may drive an unpowered
one; the problem is only in the other direction.

Every row is checked by an assertion in simulation and by a mutation that
breaks it. The rows about the four controls (clock, clamp, reset, switch)
are also formal properties in `formal/pwr_ctrl_props.sv`.

#### The switch

The switch itself is not RTL. `upf/tile.upf` creates it; the controller
drives its enable and waits for its acknowledge in both directions.
`rtl/pwr/pwr_switch_model.sv` stands in for it in simulation: the
acknowledge follows the enable after `sw_delay_i + 1` cycles. The delay is
an input so that the tests can sweep it (0 to 255 cycles).

A real switch is a chain of header cells that turn on one after another, so
that the current into the empty rail stays small, and the acknowledge is the
end of that chain. I do not model the rush current, the voltage ramp or the
droop on the always-on rail. The turn-on time is a parameter I sweep, not a
number I know.

### Why nothing is retained

When the L1 comes back it is empty: every line invalid, no request in
flight. That is safe without retention flops, for three reasons.

1. The L2 is inclusive. Every line the L1 held is also in the L2 of its home
   bank.
2. Every dirty line was written back. A modified line leaves with a PutM
   that carries the data, and the controller waits for the acknowledge.
3. The directory does not name the tile for any line (next section). So no
   other cache expects anything from it, and its first request after waking
   is handled like any tile's first request.

An empty L1 is slow, not wrong. The cost is the misses after waking, and it
is in the break-even numbers below.

### Why no message can reach an L1 that is off

This is the argument that the sequence is safe. It is an argument and a set
of tests, not a proof checked by a tool.

**Claim.** When the controller leaves `DRAIN`, no directory entry in any
bank lists this tile as the owner or a sharer of a line, and no message
addressed to this L1 exists or will be sent until the L1 itself asks for
something.

**What the L1 can receive.** On VN1: Fwd-GetS, Fwd-GetM, Inv, Recall,
Recall-Inv and Put-Ack, all sent by a home bank. On VN2: Data and Inv-Ack,
which only ever answer a request the L1 made.

**Step 1: no request is outstanding.** In `QUIESCE` the L1 takes no new core
request, and `quiet_o` is high only when the pipeline is empty and no MSHR
holds a miss. From then on the L1 sends no GetS and no GetM. Nothing on VN2
can be on its way, and no new line can appear.

**Step 2: a line never leaves silently.** These are all the ways a valid
line stops being valid, and what the directory knows afterwards:

| the line leaves by | L1 state on the way | the directory |
|---|---|---|
| eviction of a shared line | S to SI_A, waits for Put-Ack | removes the sharer when it handles the PutS, then sends Put-Ack |
| eviction of an exclusive line | E to EI_A, waits for Put-Ack | clears the owner when it handles the PutE, then sends Put-Ack |
| eviction of a modified line | M to MI_A with the data in the write-back buffer, waits for Put-Ack | takes the data and clears the owner when it handles the PutM, then sends Put-Ack |
| Inv, the line is shared | S to I, sends Inv-Ack | removed the sharer when it sent the Inv |
| Fwd-GetM, the line is owned | M or E to I, sends the data to the requester | made the requester the owner when it sent the forward |
| Recall or Recall-Inv, the L2 evicts the line | to I, sends WB-Data or Recall-Ack to the bank | is taking the line back; frees the way when the answer arrives and sends the tile nothing more for it |
| a forward or Inv finds the line already being evicted | SI_A, EI_A or MI_A to II_A, answered from the write-back buffer; still waits for Put-Ack | already took the tile off the entry when it sent the forward; answers the late Put with a Put-Ack and changes nothing |

Fwd-GetS is not in the table because the line stays: the owner becomes a
sharer and the directory lists it as one.

The flush walker is the first three rows applied to every line. It uses the
eviction path that a replacement uses, with the same messages, and leaves a
set only when both ways are invalid.

**Step 3: every eviction is acknowledged.** A line being evicted holds an
MSHR until its Put-Ack arrives, in SI_A, EI_A, MI_A or II_A. `idle_o` is
high only when no MSHR is valid.

**Step 4: the Put-Ack is behind everything else.** Messages from one bank to
one L1 arrive in the order they were sent: there is one virtual channel per
source and the route is fixed (see "Ordering" in
[protocol.md](protocol.md)). Take any bank B and suppose it sent this L1 a
forward, an Inv or a Recall that has not arrived at the end of `DRAIN`. B
sends those only to a tile its entry names, and it names a tile only for a
line the tile asked for. So when B sent the message the L1 held that line,
and it holds it until the message arrives or until the line is evicted.

- If the line was still in the array when the walker came to its set, the
  walker evicted it. That eviction's Put-Ack comes from B, B sent it after
  it handled the Put, and after handling the Put it no longer names the
  tile, so the stray message was sent before the Put-Ack. It arrived before
  it. But the Put-Ack has arrived, since no MSHR is valid.
- If the line was already being evicted, the same holds for that eviction.
- If the line was already invalid, it left by one of the rows of the table,
  and in every row the directory stopped naming the tile no later than the
  message that took the line away.

So there is no such message. Together with step 1, nothing addressed to this
L1 exists.

**Step 5: nothing new is sent.** No entry names the tile, by steps 2 and 3,
and a bank sends forwards, Invs and Recalls only to tiles an entry names.

One detail of the directory that cost me a wrong test: in state S_D (shared,
waiting for the old owner's data) the entry's owner field has been cleared
and means nothing. Only the sharer bits count there. My first directory
check read the owner field in S_D, saw 0, and reported that tile 0 was still
named.

**How it is tested.** `tb/models/power.py` reads every directory entry of
all four banks on the cycle a controller enters `CLK_OFF` and fails if one
names that tile. `tile_top` asserts that no message is offered to the L1
from `CLK_OFF` until it is back in `RUN`, and that an L1 which has flushed
and has no MSHR is offered none. Races P1, P2, P4 and P7 put a forward, an
Inv or a Recall as close to the flush as I could get them.

### UPF

`upf/tile.upf` is the power intent of one tile and `upf/system.upf` loads it
for each of the four. IEEE 1801-2015 (UPF 3.0).

- **Supplies.** `VDD`, `VSS` and the switched `VDD_L1`. Supply sets `SS_AON`
  and `SS_L1`.
- **Domains.** `PD_AON` is the scope; `PD_L1` is the element `u_l1`.
- **Switch.** `SW_L1` between `VDD` and `VDD_L1`, control `l1_sw_en_o`,
  acknowledge `l1_sw_ack_i`.
- **Isolation.** One strategy per output or group of outputs of `u_l1`,
  eleven strategies for sixteen ports. Location parent, supplied from
  `SS_AON`, enable `gen_pwr.u_pwr/iso_q`, active high.
- **Power states.** `PD_L1` is `L1_RUN` or `L1_OFF`; a tile is `TILE_RUN` or
  `TILE_L1_OFF`. `system.upf` states that all sixteen combinations of four
  tiles are legal: the tiles sleep independently.
- **No retention and no level shifters**, for the reasons above.

Every crossing out of `PD_L1` is a port of `l1_cache`. Every control of the
domain is a flop of the controller in `PD_AON`: switch enable, isolation
enable, reset and clock enable.

#### Clamp values

Every output is clamped to 0. The reasons differ.

| output | clamp | why |
|---|---|---|
| `core_req_ready_o` | 0 | Not ready. A 1 takes a core request into a cache that cannot hold it. |
| `core_resp_valid_o` | 0 | No response. A 1 hands the core data for a request it never made. |
| `core_resp_tag_o`, `core_resp_rdata_o` | 0 | Payload behind a valid of 0; any constant would do. It is still clamped, because a floating input burns crowbar current in the always-on gates it drives. |
| `vn0_valid_o` | 0 | No request. A 1 puts a GetS, GetM or Put with a random address on the network, and a directory acts on it. |
| `vn0_msg_o` | 0 | Payload behind a valid of 0. |
| `vn1_ready_o` | 0 | Not ready. A 1 lets the network interface hand a forward to a dead cache, and the forward is gone. No forward can be on its way, by the argument above. If that argument were ever wrong, 0 turns a lost message into a stuck one, and an assertion sees a stuck one. |
| `vn2_ready_o` | 0 | Not ready, as for `vn1_ready_o`. |
| `vn2_valid_o` | 0 | No response. A 1 sends Data or an Inv-Ack that nobody asked for, and a requester counting acknowledges miscounts. |
| `vn2_msg_o` | 0 | Payload behind a valid of 0. |
| `quiet_o`, `flush_done_o`, `idle_o` | 0 | Not quiet, not flushed, not idle. The controller reads them only before the clock stops, but 0 is the value that can never move it forward. |
| `dbg_state_o`, `dbg_tag_o`, `dbg_mshr_valid_o` | 0 | State I and no MSHR, which is what a flushed cache holds. These are simulation ports; the single-writer check reads line states through them. |

#### Isolation in the RTL or from the UPF

The clamps exist twice on paper: as `set_isolation` in the UPF and as the
module `rtl/pwr/l1_iso.sv`, one AND gate per bit, in the tile. A flow must
not get both, or every output is clamped twice.

I keep the RTL module as the one that is built, because nothing I can run
reads UPF: Verilator does not, and yosys does not insert isolation cells. A
clamp that exists only in a file my tools ignore would not be simulated at
all. A flow that does read UPF compiles the RTL with `UPF_ISOLATION`
defined. `l1_iso` is then plain wires and the cells come from the UPF.

The risk in this choice is that the two descriptions drift apart.
`scripts/check_upf.py` compares the clamp value of every output in the UPF
with what `l1_iso.sv` does.

#### The checker

`scripts/check_upf.py` reads the subset of UPF these files use and a yosys
netlist of `tile_top` with its hierarchy kept. It fails if:

- an output of a switched domain has no isolation strategy, or two
- a strategy has no clamp value, no enable, the wrong sense, a location
  other than the parent, or a supply other than the always-on one
- the UPF and `l1_iso.sv` disagree on a clamp value
- a raw output of `u_l1` reaches anything but the clamp module
- an isolation enable, the switch enable, the domain's reset or its clock is
  driven from inside the switched domain
- a port, instance, net or supply in the UPF does not exist
- the switch has no acknowledge, or feeds a rail the domain does not use
- a switched domain has no off state
- the file asks for retention

`tb/tests/test_check_upf.py` gives it 21 broken inputs, one fault each, and
requires the message for that fault.

#### What has not read this UPF

**Conformal Low Power, VC LP and a power-aware commercial simulator were not
run.** I do not have them. The UPF has been read by my own checker and by
nothing else. I tried to install OpenROAD to see which UPF commands it
accepts on sky130; the machine could not reach a package for it, so that was
not done either. `docs/STATUS.md` has the details.

What the sky130 library I use (`sky130_fd_sc_hd`, typical corner) has for
low power:

| kind | cells |
|---|---|
| clock gates | `dlclkp_1/2/4`, `sdlclkp_1/2/4` (with scan enable) |
| isolation | `lpflow_inputiso0n_1`, `lpflow_inputiso0p_1`, `lpflow_inputiso1n_1`, `lpflow_inputiso1p_1`, `lpflow_inputisolatch_1`, `lpflow_isobufsrc_1/2/4/8/16`, `lpflow_isobufsrckapwr_16` |
| level shifters | `lpflow_lsbuf_lh_isowell_4`, `lpflow_lsbuf_lh_isowell_tap_1/2/4`, `lpflow_lsbuf_lh_hl_isowell_tap_1/2/4` |
| always-on buffers | `lpflow_clkbufkapwr_*`, `lpflow_clkinvkapwr_*` (kept-alive supply) |
| other | `lpflow_bleeder_1`, `lpflow_decapkapwr_*` |
| power switches | none in this library |

ASAP7 has clock gates (`ICGx*`) and no isolation, level shifter or switch
cells in the library I use. So on ASAP7 a clamp is mapped to ordinary
gates, an inverter and a NOR. On sky130 abc picks `lpflow_isobufsrc_1` for
it without being told to. The switch is not in any netlist.

### An L1 without supply, in simulation

The RTL keeps its values when the "supply" is off, which hides exactly the
bugs power gating has. Three things stand in for the missing supply.

1. **Random outputs.** `rtl/pwr/pwr_off_model.sv` sits between the L1 and
   the clamps, in simulation only. While the switch is not both enabled and
   acknowledged, every bit of every L1 output is a different random value
   on every cycle, whatever the L1 computes.
2. **Random state.** While the supply is off the testbench
   (`tb/models/power.py`) writes random values into every flop of the L1,
   its MSHRs and its tag and state arrays, on entry and every fourth cycle.
   The data arrays are scrambled the same way. If the L1 came back without
   a reset, it would come back full of garbage lines.
3. **X.** A second check in a simulator with four states.
   `scripts/check_x.py` converts the RTL with sv2v, with the outputs of an
   unpowered L1 driven to X, and runs `tb/fourstate/tb_iso_x.sv` in Icarus
   Verilog. Two L1s are switched off and on while the other tiles use
   their banks and their old lines. No output of a clamp, no valid into the
   mesh and no core response may be X on any cycle. The same test is then
   run with the clamps compiled out and has to fail.

The first version of the random state only wrote to signals whose names end
in `_q`. Three registered outputs of the L1 are not named that way, and a
mutation that removed the clamp on the core response survived, because the
response stayed at its reset value all the time the L1 was off. The model
now takes the register names from the RTL, the outputs are randomized
directly, and a test fails if any raw output did not move while the L1 was
off.

### Formal

SymbiYosys, on the two small modules where a proof is cheap
(`scripts/formal.py`).

- `pwr_ctrl`: 19 properties on its ports, proven for any behaviour of the
  L1, the sleep request and the wake. The only assumption is the switch:
  its acknowledge moves only towards its enable and gets there within 4
  cycles. The properties are the order of the four controls in both
  directions, one control per step, legal transitions, the controls of each
  state, and that a wake held high is served within 15 cycles. Six cover
  points show the interesting paths exist, among them the slowest wake.
- `clk_gate`: with the clock as a free signal, the gated clock never moves
  when the clock does not, is never high when the clock is low, and is a
  whole pulse or none, also when the enable changes while the clock is
  high.

`tb/tests/test_formal.py` breaks the controller in four ways and the clock
gate in two and requires the proof to fail each time.

Not proven: anything about the L1, the flush or the protocol. The coherence
argument above is tested, not proven.

### What power gating costs

ASAP7, typical corner, unless a row says otherwise. v5 is the L1 without
any of this.

| | v5 | v6 |
|---|---|---|
| L1, minimum period | 1.15 ns | 1.11 ns |
| L1, minimum period, slow corner | 1.72 ns | 1.67 ns |
| L1, minimum period, sky130 | 6.56 ns | 6.32 ns |
| L1, cells | 37,100 | 34,914 |
| L1, flops | 6,096 | 6,098 |
| controller | | 77 cells, 10 flops, 0.35 ns |
| clamps | | 1,382 cells for 691 bits; 691 cells on sky130 |
| clamp delay on every L1 output | | 23 ps; 36 ps at the slow corner; 100 ps on sky130 |
| cycles added while awake | | 0 |
| flush, empty cache | | 130 cycles |
| flush, 128 lines in S | | 698 cycles |
| flush, 128 lines in E | | 1,035 to 1,274 cycles |
| flush, 128 lines in M | | 1,291 to 1,530 cycles |
| clock off to supply off, switch at 8 cycles | | 13 cycles |
| wake to running, switch at 8 cycles | | 14 cycles, 17.5 ns at a 1.25 ns clock |
| a miss that has to wake the L1, instant switch | 35 cycles | 40 cycles |
| reading the 128 lines again | 129 cycles | 910 cycles |

- **L1.** The walker is 2 flops. It uses the head of the core pipeline as
  its set counter and the existing eviction path for everything else. The
  netlist came out 6% smaller and 3% faster than v5's, which is abc and not
  the walker: the difference is the size of what this flow moves between
  two runs.
- **Clamps.** ASAP7 has no isolation cell, so a clamp is an inverter and a
  NOR. On sky130 abc picked the library's isolation cell,
  `lpflow_isobufsrc_1`, one per bit.
- **Clamp delay.** The L1's latest message output, `vn0_msg_o`, is valid
  0.34 ns after the clock edge, in v5 and in v6. The network interface is
  timed with its inputs arriving 25% into the cycle, 0.28 ns at the L1's
  period. So that output was already later than the interface's budget, and
  the clamp adds 0.02 ns. It still fits at the tile's clock: 0.36 ns to the
  interface, at most 0.53 ns from any of its inputs to a flop (its own
  minimum period of 0.77 ns less its input budget and clock uncertainty),
  0.06 ns of uncertainty, against a 1.15 ns cycle. The block budgets are
  what is off, and I have not changed them.
- **`core_req_ready_o`** now depends on `quiesce_i`, an input. It is timed
  with the 40% budget of an unknown neighbour, although the controller
  drives it from a flop, and has 0.11 ns of slack.
- **Cycles while awake.** With `sleep_req_i` low the controller stays in
  `RUN` and every control is constant. The benchmark gives the cycle counts
  of v4, and `tb/tests/test_power_invisible.py` compares every port of
  every block with `PWR_GATE_EN` 0 and 1.
- **Flush.** Two cycles per set for the walk. On top of that an exclusive
  line takes 7 cycles and a modified one 9 when its home bank is on the
  same tile (the power workload), and 9 and 11 when the lines are spread
  over the other tiles' banks (the test). Shared lines take 4.4.
- **Down and up.** 4 steps and the switch going down, 5 steps and the
  switch coming up. A core request that finds the L1 off waits 5 cycles
  plus the switch delay before the L1 takes it, and then misses. The table
  in [results.md](results.md#power-gating) has the wait for a request that
  arrives in each state of the controller, and the sweep of the switch
  delay from 0 to 255 cycles.
- **Reading the lines again** is the real price. Awake, 128 hits take 129
  cycles. After a sleep they are 128 misses to the L2, 910 cycles.

Not in these numbers: the power switch (no cell for it in either library)
and the clock gate in front of the L1's clock, which is one more gate cell
in the always-on domain.

### When it pays

Switching the L1 off is not free. The flush is up to 128 evictions, and
after waking every line is a miss. The question is how long the L1 has to
stay off before the power it does not use has paid for that.

**The measurement.** Core 0 fills its L1 with 128 lines, all modified or
all exclusive. It idles for 500 cycles, the L1 is put to sleep, stays off
for 2,000 cycles, is woken, and the core reads the 128 lines again. A
second run does the same without the sleep. Both go through the power
flow, and the power of each phase is taken from the part of the replay
that covers it. ASAP7, typical corner, 1.25 ns clock, whole tile:

| | cycles | tile, mW | tile energy, nJ |
|---|---|---|---|
| flush, 128 lines in M | 1,291 | 5.90 | 9.52 |
| clock off to supply off | 13 | 0.22 | 0.004 |
| off | per cycle | 0.141 | |
| wake to running | 14 | 0.27 | 0.005 |
| the 128 lines read again, after a sleep | 910 | 6.66 | 7.57 |
| the 128 lines read again, awake | 129 | 2.12 | 0.34 |
| idle and awake | per cycle | 0.187 | |

The flush and the misses afterwards are almost all of it. Most of that
energy is not spent in the L1: during the flush the L1 uses 1.75 mW of the
tile's 5.90 mW, and the rest is the network interface, the router and the
home bank handling 128 evictions. The sequence itself, 27 cycles down and
up, is 0.01 nJ.

**Break-even.** Sleeping costs 16.3 nJ more than staying awake, and an L1
that is off saves 46.8 uW. So the L1 has to be off for 280,000 cycles,
349 us, before a sleep has paid for itself. With exclusive lines, which
leave without data, it is 241,000 cycles.

| | lines in M | lines in E |
|---|---|---|
| typical corner, as measured | 279,575 cycles, 349 us | 240,844 cycles, 301 us |
| typical corner, the idle L1 counted as leakage only | 3,538,259 cycles, 4.4 ms | 3,061,421 cycles, 3.8 ms |
| slow corner, as measured | 98,798 cycles, 173 us | 85,468 cycles, 150 us |
| slow corner, the idle L1 counted as leakage only | 146,397 cycles, 256 us | 127,029 cycles, 222 us |

The second and fourth rows are there because of what the 46.8 uW is. An
idle L1 behind its clock gate uses 47 uW, and 3.7 uW of that is leakage.
The rest is the clock pins of the copies of its gate that my flow makes in
place of a clock tree. A real clock tree would have one gate there, and
then leakage is what switching off saves. I think the real number is much
closer to the leakage-only row.

**The longest idle period in any of my workloads is 100,000 cycles.** At
the typical corner the break-even is longer than that in every row. So on
this design, with these workloads, counting standard cells, switching the
L1 off never pays. At the slow corner the measured break-even is just
under the longest gap and the saving over that gap is about zero.

Clock gating had already taken the idle L1 from 7.46 mW to 0.05 mW. Power
gating can remove what is left of that, at a cost of 16 nJ each time.

**What would change the answer.** The L1's two SRAM arrays lose their
supply with it, and their leakage is not in any library I have. With the
public placeholder numbers used for the array sweep in
[results.md](results.md) (129 uW of leakage per array, 2.69 pJ per access)
the break-even at the typical corner is 69,000 cycles, and with a tenth of
that leakage 191,000. A larger cache, a leakier process or a hotter corner
all move it the same way. The L1 here is 64 sets of 2 ways; its leakage is
small because it is small.

## What is modelled and what is real

Real, in the sense that it is RTL that synthesizes and is tested:

- the clock gates of the four blocks and their enables
- the controller, the clamps, the L1's flush walker and the L1 clock gate
- the order of the controls, proven on the controller
- the coherence behaviour of going to sleep and waking

Written down but read by no tool except my own checker:

- the UPF

Modelled:

- the power switch: an acknowledge after a delay. No rush current, no ramp,
  no droop, no area, no leakage of its own.
- a domain without supply: random values in simulation, X in the
  four-state check. No real loss of state, no partial collapse.
- power of the off state: the L1's cells are counted as zero. The switch
  has no cell in either library, so its leakage and its area are in no
  number. The clock gate in front of the L1's clock is in the tile, which
  is not synthesized as a block, and is not counted either.
- the SRAM arrays: black boxes, as everywhere else in this project. Their
  leakage would be most of what power gating saves, and I do not have a
  number for it. The break-even table gives it as a sweep.
- clock gating: the gates are real library cells, but there is no clock
  tree. A gate with many loads is copied, and the copies' clock pins are
  most of the idle power that is left.

Not done:

- place and route, so no power grid, no switch placement, no always-on
  routing
- Conformal Low Power, VC LP, power-aware simulation
- retention; the design does not need it
