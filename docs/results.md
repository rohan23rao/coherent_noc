# Results

Everything here is read from `results/` by `scripts/report.py`, which prints
the tables and draws the plots. One directory per iteration: `bench.json`
from simulation, `synth/*.json` from synthesis, `power/` from the power flow,
from v5 the clock gating sweep and what the gating test counted, from v6
the delay of the isolation clamps and the cycles the power gating test
measured, and from v7 what the sleep policy test counted.

## How the numbers are produced

**Cycles.** `make bench` runs `tb/tests/bench_system.py` on the full system
(four tiles, mesh, memory model with 8 cycles of latency). Latency is counted
from the cycle a core first offers a request to the cycle it sees the
response. The miss breakdown comes from probes on the message interfaces.
Throughput is four cores each issuing 20,000 random loads and stores as fast
as the L1 accepts them: over 512 lines with 30% stores, and over 16 lines
with 50% stores, which is mostly ownership moving between cores.

**Clock period.** Each block is synthesized on its own with yosys and abc
and timed with OpenSTA. The period reported is the smallest one that meets
timing, found by bisection in OpenSTA on the mapped netlist, not the abc
estimate. The system clock is the slowest of the four blocks.

- abc is run with two delay targets and the better netlist is kept.
- Nets with a high fanout are buffered before timing
  (`syn/fanout_buffer.py`); abc does not do it for nets driven by flops.
- Clock uncertainty is 5% of the period plus 5 ps.
- Inputs and outputs get a share of the period. Ports that are registered on
  the other side in the real design (router links, the L1 and directory
  message ports) get 25% on inputs and 15% on outputs. The core-facing ports
  get 40% each way.
- The slow corner (0.63 V, 100 C) is timed on the netlist that was best at
  the typical corner.

**SRAMs.** The L1 and L2 data arrays are black boxes. There is no memory
compiler for either library, so their timing is an assumption: 200 ps
clock-to-data and 50 ps setup on ASAP7, 1200 ps and 300 ps on sky130. Cell
and flop counts do not include the arrays.

**Power.** One tile's four blocks, from v6 its power controller and
isolation clamps and from v7 its sleep policy, from simulated activity on
the mapped netlists.

1. `make power-trace` runs seven workloads on the full system
   (`tb/tests/bench_power.py`, seed 7) and records every input and output of
   tile 0's L1, directory bank, network interface and router on every cycle,
   sampled in the middle of the cycle. From v6 there are five more
   workloads, for one sleep and one wake of the L1 and the same requests
   without the sleep. From v7 there are four more, the burst workload
   under four sleep policies.
2. `syn/power.py` replays each block's inputs into its mapped netlist. The
   cells are zero-delay models written from the Liberty functions; the SRAM
   black boxes are the behavioural array. Every output of the netlist is
   compared with the recorded RTL output on every cycle, and one difference
   stops the flow. So this is a gate-level simulation, with limits: zero
   delay, one block at a time, driven by recorded traces. When the power
   controller stops the L1's clock, the replay stops the netlist's clock in
   the same cycles.
3. The simulator writes the switching activity (SAIF). OpenSTA reads it and
   reports power. The flow refuses a result where fewer than 95% of the pins
   that are on a net have simulated activity.

Conditions, the same for every version:

- Clock period 1.25 ns at the ASAP7 typical corner (0.70 V, 25 C) and 1.75 ns
  at the slow corner (0.63 V, 100 C). Both are longer than the slowest block
  of any version at that corner, so every number is for a design that meets
  timing. The replay runs at 1 ns; with zero-delay cells the energy per cycle
  does not depend on the period, so dynamic power is scaled by 1/period and
  leakage is not.
- "Clock and flops" is the internal and switching power of the flops and the
  clock gates, plus the clock net. "Logic" is the same for everything else.
- "Busy" is four cores issuing random loads and stores over 16 contended
  lines; "idle" is no requests at all.
- Energy per operation is tile 0's energy over the run divided by the
  operations core 0 completed.

## What the numbers are not

- The power has no clock tree in it. The clock is one ideal net; I add its
  pin capacitance times V squared times f by hand, the same way for every
  version. A real clock tree adds buffers and wire, so real clock power is
  higher than this.
- From v5 on there are clock gates and still no clock tree. A gate that
  would drive more than 32 clock pins is copied until none does
  (`syn/clock_gates.py`), where a real flow would build a buffer tree. The
  copies of a block's own gate sit on the free clock, and their clock pins
  are most of what an idle block uses.
- Zero-delay simulation has no glitches and synthesis has no wires, so the
  power of the logic is too low.
- The SRAM arrays are not in the Liberty and not in the power. There is a
  separate table below for what they would add under three assumptions, and
  it is not a measurement.
- A tile here is the four blocks, from v6 the power controller and the
  clamps, and from v7 the sleep policy. The four message hold registers
  and the memory model are not synthesized and not counted. Neither is
  the power switch, which has no cell in either library, nor the clock
  gate in front of the L1's clock, which is one cell in `tile_top`.
- Nothing was simulated without supply at gate level. The netlists have no
  supply pins. For the time an L1 is off its cells are counted as zero, and
  its clamped outputs are replayed as 0.
- The units were checked by hand on one inverter (`INVx1_ASAP7_75t_R`, one
  output toggle per nanosecond into 1.44 fF at 0.70 V). OpenSTA reports
  0.353 uW of switching power, which is C V^2 / 2 per toggle. It reports
  0.096 uW internal, against 0.104 uW from the Liberty table by hand, and
  51 pW of leakage, which is the Liberty value.

- No place and route. There is no wire delay and the clock is ideal, so the
  periods are optimistic. They are good for comparing one iteration with the
  next and for finding which path limits a block. They are not what the
  design would run at.
- Two runs of the same RTL can differ by about 5%, because abc is not
  deterministic across small changes in the netlist. A difference smaller
  than that between two versions means nothing.
- ASAP7 is a predictive library, not a foundry process.
- A block that an iteration did not touch was not synthesized again. The
  tables mark those as "as vN".
- v1 to v4 were synthesized with yosys 0.33. Clock gating needs a newer
  yosys, and the same RTL gives a different netlist in 0.70: the network
  interface is 0.94 ns in one and 0.74 ns in the other. So v4 was
  synthesized again with 0.70. That run is the column "v4*", it is where the
  power numbers come from, and v5 onwards are compared with it and never
  with the 0.33 results.
- The v1 to v4 netlists from yosys 0.33 reset to the wrong value on ASAP7.
  Its flop mapping ignores that the ASAP7 flop with set and reset stores the
  inverted value, and connects the reset to the set pin. Timing and size are
  the same either way, which is why nothing showed it until I simulated the
  netlist for power. yosys 0.70 maps it correctly.
- v1 has no clock period. yosys ran out of memory on a 15 GB machine while
  mapping the L1, in the MSHR file. See the v2 section of the README.

## Summary

| | clock, ns | hit, cycles | miss, cycles | miss, ns | ops / 1000 cycles | M ops / s | cells | flops |
|---|---|---|---|---|---|---|---|---|
| **v7** | 1.11 | 2 | 23 | 25.6 | 289 | 260 | 143,318 | 46,171 |
| **v6** | 1.11 | 2 | 23 | 25.6 | 289 | 260 | 143,180 | 46,150 |
| **v5** | 1.15 | 2 | 23 | 26.5 | 289 | 251 | 143,907 | 46,138 |
| **v4*** | 1.10 | 2 | 23 | 25.3 | 289 | 262 | 226,680 | 46,127 |
| **v4** | 1.08 | 2 | 23 | 24.8 | 289 | 268 | 236,494 | 46,192 |
| **v3** | 1.27 | 2 | 23 | 29.1 | 289 | 228 | 241,395 | 46,062 |
| **v2** | 3.32 | 2 | 26 | 86.3 | 269 | 81 | 247,712 | 45,540 |
| **v1** | no L1 netlist | 2 | 26 |  | 269 |  |  |  |

Clock is the slowest block at the ASAP7 typical corner. Hit and miss are the
best case for a load; the miss is served by the L2 of a tile one hop away.
Throughput is the 512-line run. Cells and flops are one tile.

v4* is the v4 RTL synthesized again with yosys 0.70. It is the baseline for
the power numbers and for v5 onwards. v1 to v4 are yosys 0.33 and are only
compared with each other.

v5 has 36% fewer cells than v4* because a flop with an enable is no longer a
flop and a mux. The 1,684 clock gates are counted as cells.

v6 adds the power controller (77 cells, 10 flops) and the isolation clamps
(1,382 cells) to the tile, and 2 flops to the L1. Its tile is still 727
cells smaller than v5's, and its clock 0.04 ns shorter, because the L1 came
out of synthesis 2,186 cells smaller. That is abc, not the design: the
L1's RTL gained logic. It is the size of what this flow moves between two
runs of nearly the same block, and I read the v5 and v6 clocks as equal.

v7 adds the sleep policy (138 cells, 21 flops) to the tile. No other block
was synthesized again.

![time for a miss](img/miss_time.png)

![cycles for a miss](img/miss_cycles.png)

## Clock period by block

ASAP7, typical corner (0.70 V, 25 C)

| block | v7 | v6 | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|---|---|
| L1 cache | 1.11 ns (as v6) | 1.11 ns, 34.9k cells, 6,098 flops | 1.15 ns, 37.1k cells, 6,096 flops | 1.10 ns, 45.2k cells, 6,096 flops | 1.08 ns, 46.0k cells, 6,096 flops | 1.27 ns, 50.9k cells, 5,966 flops | 3.32 ns, 51.4k cells, 5,639 flops | no netlist |
| L2 + directory | 0.95 ns (as v5) | 0.95 ns (as v5) | 0.95 ns, 57.0k cells, 19,378 flops | 1.02 ns, 95.9k cells, 19,367 flops | 0.98 ns (as v2) | 0.98 ns (as v2) | 0.98 ns, 98.9k cells, 19,378 flops | 1.00 ns, 104.8k cells, 21,124 flops |
| router | 0.78 ns (as v5) | 0.78 ns (as v5) | 0.78 ns, 38.1k cells, 17,911 flops | 0.78 ns, 72.2k cells, 17,911 flops | 0.84 ns (as v3) | 0.84 ns, 78.0k cells, 17,965 flops | 1.27 ns (as v1) | 1.27 ns, 83.8k cells, 17,770 flops |
| NIC | 0.77 ns (as v5) | 0.77 ns (as v5) | 0.77 ns, 11.7k cells, 2,753 flops | 0.74 ns, 13.3k cells, 2,753 flops | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns, 13.6k cells, 2,753 flops |

![clock period by block](img/clock_period.png)

ASAP7, slow corner (0.63 V, 100 C)

| block | v7 | v6 | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|---|---|
| L1 cache | 1.67 ns (as v6) | 1.67 ns | 1.72 ns | 1.65 ns | 1.61 ns | 1.92 ns | 4.96 ns | no netlist |
| L2 + directory | 1.41 ns (as v5) | 1.41 ns (as v5) | 1.41 ns | 1.53 ns | 1.47 ns (as v2) | 1.47 ns (as v2) | 1.47 ns | 1.50 ns |
| router | 1.17 ns (as v5) | 1.17 ns (as v5) | 1.17 ns | 1.17 ns | 1.27 ns (as v3) | 1.27 ns | 1.92 ns (as v1) | 1.92 ns |
| NIC | 1.16 ns (as v5) | 1.16 ns (as v5) | 1.16 ns | 1.10 ns | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns |

sky130, typical corner (1.80 V, 25 C)

| block | v7 | v6 | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|---|---|
| L1 cache | 6.32 ns (as v6) | 6.32 ns | 6.56 ns | 5.95 ns | 6.42 ns | 7.30 ns | 20.81 ns | no netlist |
| L2 + directory | 6.07 ns (as v5) | 6.07 ns (as v5) | 6.07 ns | 6.48 ns | 6.52 ns (as v2) | 6.52 ns (as v2) | 6.52 ns | 6.47 ns |
| router | 5.75 ns (as v5) | 5.75 ns (as v5) | 5.75 ns | 5.04 ns | 5.38 ns (as v3) | 5.38 ns | 9.03 ns (as v1) | 9.03 ns |
| NIC | 4.30 ns (as v5) | 4.30 ns (as v5) | 4.30 ns | 4.38 ns | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns |

v5 is the first version with clock gates. On ASAP7 the directory bank got
faster (1.02 to 0.95 ns, the enable muxes are off its paths) and the L1 got
slower (1.10 to 1.15 ns). The L1's path is the same one as in v4, from the
core's address input through the tag read into the row registers, and
nothing on it changed. 4% is inside what this flow moves between two runs,
but it is in the wrong direction and it is the block that sets the clock.

On sky130 the blocks moved by more: the network interface and the bank are
2% and 6% faster, the L1 and the router 10% and 14% slower, each on the same
path as before with one or two more levels of logic from abc. The slowest
block went from 6.48 to 6.57 ns. I do not have enough runs to say how much
of a single block's change is the netlist and how much is abc.

In v6 only the L1 was synthesized again; the other three blocks are v5's
netlists. The L1 moved from 1.15 to 1.11 ns on ASAP7 and from 6.56 to
6.32 ns on sky130 with two more flops and a few more gates, on the same
path. The power controller (0.35 ns) and the clamps are not in the table;
they are under [Power gating](#power-gating).

In v7 none of the four blocks was synthesized again. The sleep policy
(0.40 ns) is under [Sleep policy](#sleep-policy).

## Latency and throughput

| cycles, best case | v7 | v6 | v5 | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|---|
| load, hit | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| store, hit | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| load miss, line in L2, home tile | 19 | 19 | 19 | 19 | 19 | 20 | 20 |
| load miss, line in L2, 1 hop | 23 | 23 | 23 | 23 | 23 | 26 | 26 |
| load miss, line in L2, 2 hops | 27 | 27 | 27 | 27 | 27 | 32 | 32 |
| load miss, from memory, 1 hop | 35 | 35 | 35 | 35 | 35 | 38 | 38 |
| load, line owned by another core | 32 | 32 | 32 | 32 | 32 | 34 | 34 |
| store, line owned by another core | 36 | 36 | 36 | 36 | 36 | 40 | 40 |
| store upgrade, 3 sharers to invalidate | 39 | 39 | 39 | 39 | 39 | 46 | 46 |
| 4 cores, random over 512 lines, ops/kcycle | 289 | 289 | 289 | 289 | 289 | 269 | 269 |
| 4 cores, random over 16 lines, ops/kcycle | 272 | 272 | 272 | 272 | 272 | 249 | 253 |

The 512-line run is mostly private data: misses and evictions. The 16-line
run is four cores fighting over the same lines, so most stores have to take
the line from another core first.

v5 and v6 have the cycle counts of v4. Clock gating adds no cycle anywhere,
and the power controller adds none while nobody asks for sleep: two tests
compare every port of every block on every cycle, one with gating on and
off, one with the controller built in and left out. What a sleep and a wake
cost in cycles is under [Power gating](#power-gating).

## Clock gating

v5. How it works is in [power.md](power.md). ASAP7, typical corner. "Idle"
and "busy" are the two workloads of the power summary.

| block | flops | clock gates | flops behind a second gate | clock edges that reach a flop, idle | busy | latest enable, slack at the block's period, ns |
|---|---|---|---|---|---|---|
| L1 cache | 6,096 | 256 | 5,152 (85%) | 0.0% | 15.8% | 0.245 |
| L2 + directory | 19,358 | 669 | 19,185 (99%) | 0.0% | 1.1% | 0.026 |
| router | 17,884 | 664 | 16,440 (92%) | 0.0% | 8.2% | 0.236 |
| NIC | 2,753 | 95 | 2,685 (98%) | 0.0% | 6.5% | 0.080 |

- **clock gates**: the block's own gate and the ones yosys made for groups
  of 8 or more flops with a common enable, after copying each until none
  drives more than 32 clock pins.
- **behind a second gate**: flops that get an edge only when the block is
  awake and their own enable is set.
- **clock edges that reach a flop**: of all flops times all cycles, the
  share where the flop saw an edge. Without gating it is 100%.
- **latest enable**: the slack of the worst path into a clock gate's enable
  pin, at the block's own minimum period, with inputs arriving 25% of the
  cycle late (40% for the core's). The directory bank's is the tightest:
  the write enable of an L2 metadata entry comes out of the same logic as
  the value that is written, and now has to be at the gate before the
  edge.

The registers that only the block's own gate stops get an edge on every
cycle the block is awake:

| block | flops clocked whenever the block is awake | the largest registers |
|---|---|---|
| L1 cache | 944 of 6,096 (15%) | `state_q` 512, `u_mshr.mshr_q` 164, `row_tag_q` 105, `plru_q` 64, `s2_wdata_q` 32, `row_state_q` 24 |
| L2 + directory | 173 of 19,358 (1%) | `u_tbe.tbe_q` 132, `u_l2.meta_set_q` 6, `binv_inv_pend_q` 4, `fsm_q` 4, `inv_pend_q` 4, `u_vn2_q.count_q` 4 |
| router | 1,444 of 17,884 (8%) | `flit_o` 685, `u_sw_alloc.blocked_q` 150, `gen_input_unit[].u_input_unit.vc_route_q` 120, `u_sw_alloc.turn_mask_q` 96, `gen_input_unit[].u_input_unit.gen_vc_buf[].u_vc_buf.count_q` 90, `gen_out_port[].gen_out_vc[].u_credit.credits_q` 72 |
| NIC | 68 of 2,753 (2%) | `gen_out_credit[].u_credit.credits_q` 18, `pend_body_q` 18, `pend_tail_q` 6, `pk_beat_q` 6, `rx_full_q` 6, `credit_vc_o` 3 |

Why these are left:

- **L1 `state_q`, 512 flops**: 128 entries of 4 bits, each with its own
  enable. A group of 4 is under the threshold of 8. The sweep below shows
  what a threshold of 4 does.
- **L1 `mshr_q`, directory `tbe_q`**: the fields of the four MSHRs and the
  transaction entries that several events write (state, ack count). No one
  enable covers a group of 8.
- **L1 `row_tag_q`, `row_state_q`**: the row registers follow the address
  inputs every cycle by design (v4).
- **L1 `plru_q`**: one bit per set, 64 separate enables.
- **router `flit_o`, 685 flops**: the five output registers. They are
  written every cycle with whatever the crossbar gives, so there is no
  enable to move. Giving them one is the obvious next step for the router.
- **router allocator state, VC routes and counters, credit counters**:
  small registers with their own enables, a few flops each.
- **network interface**: 68 flops of the same kind.

All of them still stop when the block does.

The threshold sweep, network interface and L1. Each row is its own
synthesis run with the default abc targets, so the 8-flop rows are close
to the v5 netlists and not always identical to them:

| smallest group gated | block | cells | clock gates | flops behind a second gate | period, ns | idle, mW | busy, mW |
|---|---|---|---|---|---|---|---|
| no fine gating | L1 cache | 43,038 | 191 | 0 | 1.058 | 0.237 | 7.60 |
| no fine gating | NIC | 13,425 | 87 | 0 | 0.786 | 0.107 | 3.41 |
| 4 flops | L1 cache | 36,550 | 372 | 5,664 | 1.145 | 0.035 | 1.39 |
| 4 flops | NIC | 11,679 | 95 | 2,685 | 0.749 | 0.008 | 0.69 |
| 8 flops | L1 cache | 37,100 | 256 | 5,152 | 1.151 | 0.050 | 1.87 |
| 8 flops | NIC | 11,679 | 95 | 2,685 | 0.749 | 0.008 | 0.69 |
| 32 flops | L1 cache | 37,744 | 208 | 2,464 | 1.143 | 0.147 | 4.96 |
| 32 flops | NIC | 11,679 | 95 | 2,685 | 0.749 | 0.008 | 0.69 |

Without fine gating the block's own gate does almost nothing for a busy
L1: it is awake 93% of the time, and 7.60 mW is what v4 used (7.66 mW).
The saving is in the groups.

The network interface does not care about the threshold between 4 and 32.
Its registers are wide.

The L1 does. Its state array is 128 entries of 4 flops, each with its own
enable. At a threshold of 8 they are clocked whenever the L1 is awake; at 4
each entry has a gate, and the busy L1 goes from 1.87 to 1.39 mW at the same
period. At 32 the tags (21 flops each) lose their gates and it is 4.96 mW.

The results of v5 use 8 for all four blocks. I picked it before this sweep
had run at 4, and the sweep says 4 is better for the L1 by 0.48 mW, which
is 7% of the busy tile. The router and the directory bank were not swept.

In v6 the L1 has 6,098 flops and 256 gates, and 948 of the flops are behind
the block's gate only. The other three blocks are v5's netlists.

## Power

One tile: its L1, its L2 and directory bank, its network interface and its
router, from v6 its power controller and its isolation clamps, and from v7
its sleep policy. Every
table gives the tile and the L1 on its own. The L1 is 13% of the tile's
flops, and 20% of its cells in v4, 26% in v5 and 24% in v6 and v7, so a saving in
the L1 is a much smaller saving in the tile; I never quote one as the
other.

![tile power by version](img/tile_power.png)

The seven workloads, all on the full system with four cores, recorded at
tile 0:

- **all four cores idle**: reset, then 5,000 cycles of nothing.
- **another core busy, this one idle**: core 1 alone runs 5,000 random loads
  and stores over 512 lines. Tile 0's bank is home to a quarter of the lines
  and its router carries some of the traffic; its L1 does nothing.
- **this core busy, the others idle**: the same with core 0 alone.
- **all busy, 512 lines**: four cores, 5,000 operations each, 30% stores.
  Misses and evictions.
- **all busy, 16 contended lines**: four cores, 5,000 operations each over
  16 lines, 50% stores, so ownership keeps moving. This is "busy" in the
  summary tables.
- **bursts with idle gaps**: five bursts of 400 operations per core, with
  idle gaps of 100, 1,000, 10,000 and 100,000 cycles between them.
- **idle owner serves another core's reads**: core 0 writes 96 lines and
  goes idle, then core 1 reads all of them, so tile 0's L1 only answers
  forwards.

The seed is fixed (7), so the traces are the same on every run. The v5
traces are byte for byte the v4 traces. In v6 the traces of the bank, the
network interface and the router are byte for byte the same again; the
L1's differ only in its new ports. In v7 the traces of all six blocks of
v6 are byte for byte v6's on every workload v6 has.

### ASAP7, typical corner

| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW | L1 alone, busy, mW | tile energy per operation, busy, pJ |
|---|---|---|---|---|---|
| **v7** | 0.20 | 7.05 | 0.05 | 1.88 | 129.5 |
| **v6** | 0.20 | 7.04 | 0.05 | 1.88 | 129.5 |
| **v5** | 0.19 | 7.02 | 0.05 | 1.87 | 129.0 |
| **v4** | 56.43 | 57.08 | 7.46 | 7.66 | 1048.9 |

v7, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.20 | 0.18 | 0.004 | 21.6 | 0.05 |  |
| another core busy, this one idle | 55,241 | 2.01 | 1.85 | 0.138 | 21.7 | 0.05 |  |
| this core busy, the others idle | 55,268 | 5.58 | 4.93 | 0.627 | 21.7 | 1.96 | 77.1 |
| all busy, 512 lines | 69,253 | 7.22 | 6.13 | 1.077 | 21.8 | 1.86 | 125.1 |
| all busy, 16 contended lines | 73,508 | 7.05 | 6.02 | 1.006 | 21.8 | 1.88 | 129.5 |
| bursts with idle gaps | 134,920 | 1.41 | 1.21 | 0.178 | 21.8 | 0.36 | 119.2 |
| idle owner serves another core's reads | 4,734 | 2.64 | 2.41 | 0.207 | 21.7 | 0.75 | 162.8 |

v7, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.05 | 1.88 | 1.60 | 0.279 | 3.6 | 27% |
| L2 + directory | 0.04 | 1.06 | 0.92 | 0.130 | 8.9 | 15% |
| router | 0.09 | 3.41 | 3.05 | 0.348 | 7.7 | 48% |
| NIC | 0.01 | 0.68 | 0.44 | 0.246 | 1.5 | 10% |
| tile | 0.20 | 7.05 | 6.02 | 1.006 | 21.8 | 100% |

v7 is v6 with the sleep policy built in and its timeout off. The policy
block uses 2.4 uW whether the tile is idle or busy; its counter has its
own clock gate and is not clocked unless the count has to change.

v6, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.20 | 0.18 | 0.004 | 21.6 | 0.05 |  |
| another core busy, this one idle | 55,241 | 2.01 | 1.85 | 0.138 | 21.6 | 0.05 |  |
| this core busy, the others idle | 55,268 | 5.58 | 4.93 | 0.627 | 21.7 | 1.96 | 77.1 |
| all busy, 512 lines | 69,253 | 7.22 | 6.12 | 1.077 | 21.8 | 1.86 | 125.0 |
| all busy, 16 contended lines | 73,508 | 7.04 | 6.02 | 1.006 | 21.8 | 1.88 | 129.5 |
| bursts with idle gaps | 134,920 | 1.41 | 1.21 | 0.178 | 21.8 | 0.36 | 119.0 |
| idle owner serves another core's reads | 4,734 | 2.64 | 2.41 | 0.207 | 21.7 | 0.75 | 162.6 |

v6, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.05 | 1.88 | 1.60 | 0.279 | 3.6 | 27% |
| L2 + directory | 0.04 | 1.06 | 0.92 | 0.130 | 8.9 | 15% |
| router | 0.09 | 3.41 | 3.05 | 0.348 | 7.7 | 48% |
| NIC | 0.01 | 0.68 | 0.44 | 0.246 | 1.5 | 10% |
| tile | 0.20 | 7.04 | 6.02 | 1.006 | 21.8 | 100% |

v6 with nobody asleep is v5 plus the controller and the clamps. An idle
tile is 0.20 mW against 0.19 mW and a busy one 7.04 mW against 7.02 mW.
The controller's 10 flops are on the free clock and use 12 uW; the clamps
use 0.1 uW idle and 3 uW busy. The L1 is a new netlist and its busy power
moved from 1.87 to 1.88 mW. All of it is inside the noise of this flow.

v5, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.19 | 0.16 | 0.003 | 21.7 | 0.05 |  |
| another core busy, this one idle | 55,241 | 2.00 | 1.84 | 0.138 | 21.7 | 0.05 |  |
| this core busy, the others idle | 55,268 | 5.56 | 4.91 | 0.628 | 21.8 | 1.96 | 76.9 |
| all busy, 512 lines | 69,253 | 7.20 | 6.11 | 1.074 | 21.9 | 1.85 | 124.7 |
| all busy, 16 contended lines | 73,508 | 7.02 | 6.00 | 0.997 | 21.9 | 1.87 | 129.0 |
| bursts with idle gaps | 134,920 | 1.40 | 1.20 | 0.177 | 21.9 | 0.36 | 117.8 |
| idle owner serves another core's reads | 4,734 | 2.62 | 2.40 | 0.206 | 21.8 | 0.75 | 161.7 |

v5, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.05 | 1.87 | 1.59 | 0.273 | 3.8 | 27% |
| L2 + directory | 0.04 | 1.06 | 0.92 | 0.130 | 8.9 | 15% |
| router | 0.09 | 3.41 | 3.05 | 0.348 | 7.7 | 49% |
| NIC | 0.01 | 0.68 | 0.44 | 0.246 | 1.5 | 10% |
| tile | 0.19 | 7.02 | 6.00 | 0.997 | 21.9 | 100% |

An idle tile went from 56.43 to 0.19 mW and a busy one from 57.08 to
7.02 mW. Energy per operation on the contended run went from 1,049 to
129 pJ.

What an idle tile still uses is the clock pins of the gates that sit on the
free clock (0.16 mW) and leakage (0.02 mW). A real flow would have one gate
and a buffer tree where this one has copies of a gate, so the 0.16 mW is a
property of the flow more than of the design.

In a busy tile the router is now half the power. Its buffers are gated per
entry, but its output registers and its allocator are clocked on every
cycle it is awake, and it is awake 95% of the time on this run.

The burst workload shows what gating is for: 1.40 mW over a run that is
mostly gaps, against 56.33 mW before.

v4, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 56.43 | 56.40 | 0.005 | 23.7 | 7.46 |  |
| another core busy, this one idle | 55,241 | 56.50 | 56.30 | 0.181 | 23.7 | 7.46 |  |
| this core busy, the others idle | 55,268 | 57.03 | 56.20 | 0.798 | 23.8 | 7.77 | 787.9 |
| all busy, 512 lines | 69,253 | 57.25 | 55.91 | 1.317 | 23.9 | 7.68 | 991.3 |
| all busy, 16 contended lines | 73,508 | 57.08 | 55.86 | 1.196 | 23.9 | 7.66 | 1048.9 |
| bursts with idle gaps | 134,920 | 56.33 | 56.08 | 0.222 | 23.8 | 7.43 | 4749.9 |
| idle owner serves another core's reads | 4,734 | 56.64 | 56.34 | 0.281 | 23.7 | 7.52 | 3491.4 |

v4, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 7.46 | 7.66 | 7.33 | 0.328 | 4.0 | 13% |
| L2 + directory | 23.69 | 23.65 | 23.46 | 0.186 | 9.8 | 41% |
| router | 21.91 | 22.20 | 21.78 | 0.410 | 8.6 | 39% |
| NIC | 3.37 | 3.56 | 3.29 | 0.273 | 1.5 | 6% |
| tile | 56.43 | 57.08 | 55.86 | 1.196 | 23.9 | 100% |

Nearly all of it is clock power: the clock pins of 46,127 flops toggling
every cycle whether or not the flop changes. An idle tile draws 99% of what
a busy one does. The logic is 2% of a busy tile and leakage is 0.04%.

### ASAP7, slow corner

| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW | L1 alone, busy, mW | tile energy per operation, busy, pJ |
|---|---|---|---|---|---|
| **v7** | 0.39 | 4.21 | 0.07 | 1.10 | 108.4 |
| **v6** | 0.39 | 4.21 | 0.07 | 1.10 | 108.3 |
| **v5** | 0.38 | 4.20 | 0.08 | 1.09 | 108.0 |
| **v4** | 31.78 | 32.13 | 4.21 | 4.32 | 826.7 |

v7, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.39 | 0.10 | 0.002 | 289.2 | 0.07 |  |
| another core busy, this one idle | 55,241 | 1.40 | 1.03 | 0.076 | 291.1 | 0.07 |  |
| this core busy, the others idle | 55,268 | 3.39 | 2.75 | 0.347 | 293.1 | 1.14 | 65.6 |
| all busy, 512 lines | 69,253 | 4.31 | 3.42 | 0.595 | 295.7 | 1.08 | 104.5 |
| all busy, 16 contended lines | 73,508 | 4.21 | 3.36 | 0.557 | 295.4 | 1.10 | 108.4 |
| bursts with idle gaps | 134,920 | 1.07 | 0.68 | 0.098 | 295.4 | 0.25 | 126.4 |
| idle owner serves another core's reads | 4,734 | 1.75 | 1.34 | 0.114 | 291.8 | 0.47 | 151.1 |

v7, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.07 | 1.10 | 0.89 | 0.154 | 49.8 | 26% |
| L2 + directory | 0.14 | 0.70 | 0.51 | 0.072 | 120.3 | 17% |
| router | 0.15 | 2.00 | 1.70 | 0.192 | 103.8 | 47% |
| NIC | 0.02 | 0.40 | 0.24 | 0.137 | 20.3 | 10% |
| tile | 0.39 | 4.21 | 3.36 | 0.557 | 295.4 | 100% |

The sleep policy is 1.6 uW here.

v6, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.39 | 0.10 | 0.002 | 289.0 | 0.07 |  |
| another core busy, this one idle | 55,241 | 1.40 | 1.03 | 0.076 | 290.9 | 0.07 |  |
| this core busy, the others idle | 55,268 | 3.39 | 2.75 | 0.347 | 292.9 | 1.14 | 65.5 |
| all busy, 512 lines | 69,253 | 4.31 | 3.42 | 0.595 | 295.5 | 1.08 | 104.4 |
| all busy, 16 contended lines | 73,508 | 4.21 | 3.36 | 0.557 | 295.1 | 1.10 | 108.3 |
| bursts with idle gaps | 134,920 | 1.07 | 0.68 | 0.098 | 295.2 | 0.25 | 126.2 |
| idle owner serves another core's reads | 4,734 | 1.75 | 1.34 | 0.114 | 291.6 | 0.47 | 151.0 |

v6, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.07 | 1.10 | 0.89 | 0.154 | 49.8 | 26% |
| L2 + directory | 0.14 | 0.70 | 0.51 | 0.072 | 120.3 | 17% |
| router | 0.15 | 2.00 | 1.70 | 0.192 | 103.8 | 47% |
| NIC | 0.02 | 0.40 | 0.24 | 0.137 | 20.3 | 10% |
| tile | 0.39 | 4.21 | 3.36 | 0.557 | 295.1 | 100% |

The same at the slow corner: 0.39 mW idle and 4.21 mW busy, against 0.38
and 4.20 mW. Leakage is 0.30 mW, and the L1's part of it, 50 uW, is what
switching the L1 off can save here.

v5, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.38 | 0.09 | 0.002 | 289.8 | 0.08 |  |
| another core busy, this one idle | 55,241 | 1.39 | 1.03 | 0.076 | 291.7 | 0.07 |  |
| this core busy, the others idle | 55,268 | 3.38 | 2.74 | 0.347 | 293.5 | 1.14 | 65.4 |
| all busy, 512 lines | 69,253 | 4.30 | 3.41 | 0.593 | 296.1 | 1.08 | 104.2 |
| all busy, 16 contended lines | 73,508 | 4.20 | 3.35 | 0.552 | 295.8 | 1.09 | 108.0 |
| bursts with idle gaps | 134,920 | 1.06 | 0.67 | 0.098 | 295.9 | 0.25 | 125.4 |
| idle owner serves another core's reads | 4,734 | 1.74 | 1.34 | 0.114 | 292.3 | 0.47 | 150.3 |

v5, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.08 | 1.09 | 0.89 | 0.151 | 51.4 | 26% |
| L2 + directory | 0.14 | 0.70 | 0.51 | 0.072 | 120.3 | 17% |
| router | 0.15 | 2.00 | 1.70 | 0.192 | 103.8 | 48% |
| NIC | 0.02 | 0.40 | 0.24 | 0.137 | 20.3 | 10% |
| tile | 0.38 | 4.20 | 3.35 | 0.552 | 295.8 | 100% |

At this corner leakage is 0.29 mW, which is 76% of the idle tile and 7% of
the busy one. With the clock out of the way, leakage is what an idle tile
costs when it is hot. The L1's share of it is 51 uW, 18%.

v4, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 31.78 | 31.44 | 0.003 | 335.1 | 4.21 |  |
| another core busy, this one idle | 55,241 | 31.81 | 31.38 | 0.100 | 335.2 | 4.21 |  |
| this core busy, the others idle | 55,268 | 32.11 | 31.33 | 0.442 | 337.0 | 4.39 | 621.1 |
| all busy, 512 lines | 69,253 | 32.23 | 31.16 | 0.730 | 338.3 | 4.33 | 781.3 |
| all busy, 16 contended lines | 73,508 | 32.13 | 31.13 | 0.664 | 337.6 | 4.32 | 826.7 |
| bursts with idle gaps | 134,920 | 31.72 | 31.26 | 0.123 | 337.3 | 4.19 | 3745.2 |
| idle owner serves another core's reads | 4,734 | 31.90 | 31.41 | 0.156 | 335.7 | 4.25 | 2752.7 |

v4, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 4.21 | 4.32 | 4.08 | 0.182 | 54.4 | 13% |
| L2 + directory | 13.34 | 13.31 | 13.07 | 0.103 | 138.9 | 41% |
| router | 12.33 | 12.49 | 12.14 | 0.228 | 123.5 | 39% |
| NIC | 1.90 | 2.01 | 1.83 | 0.151 | 20.8 | 6% |
| tile | 31.78 | 32.13 | 31.13 | 0.664 | 337.6 | 100% |

Leakage is 14 times higher than at the typical corner (0.34 mW against
0.024 mW for the tile), and still 1% of the total.

### sky130, typical corner

| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW | L1 alone, busy, mW | tile energy per operation, busy, pJ |
|---|---|---|---|---|---|
| **v7** | 0.81 | 31.24 | 0.21 | 9.03 | 3674.2 |
| **v6** | 0.80 | 31.23 | 0.21 | 9.03 | 3672.9 |
| **v5** | 0.74 | 31.16 | 0.21 | 9.03 | 3664.4 |
| **v4** | 272.79 | 280.21 | 36.05 | 38.08 | 32955.9 |

v7, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.81 | 0.80 | 0.011 | 0.9 | 0.21 |  |
| another core busy, this one idle | 55,241 | 9.14 | 8.49 | 0.643 | 0.9 | 0.20 |  |
| this core busy, the others idle | 55,268 | 26.26 | 22.96 | 3.303 | 0.9 | 9.65 | 2322.4 |
| all busy, 512 lines | 69,253 | 32.52 | 27.03 | 5.491 | 0.8 | 9.09 | 3603.2 |
| all busy, 16 contended lines | 73,508 | 31.24 | 26.11 | 5.128 | 0.8 | 9.03 | 3674.2 |
| bursts with idle gaps | 134,920 | 6.22 | 5.32 | 0.905 | 0.8 | 1.69 | 3358.4 |
| idle owner serves another core's reads | 4,734 | 12.26 | 11.21 | 1.048 | 0.9 | 3.60 | 4836.6 |

v7, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.21 | 9.03 | 7.46 | 1.575 | 0.1 | 29% |
| L2 + directory | 0.15 | 4.31 | 3.74 | 0.570 | 0.4 | 14% |
| router | 0.36 | 14.67 | 13.11 | 1.567 | 0.3 | 47% |
| NIC | 0.03 | 3.14 | 1.74 | 1.400 | 0.1 | 10% |
| tile | 0.81 | 31.24 | 26.11 | 5.128 | 0.8 | 100% |

The sleep policy is 11.2 uW here, the controller 59 uW.

v6, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.80 | 0.79 | 0.011 | 0.9 | 0.21 |  |
| another core busy, this one idle | 55,241 | 9.13 | 8.48 | 0.643 | 0.9 | 0.20 |  |
| this core busy, the others idle | 55,268 | 26.25 | 22.95 | 3.303 | 0.9 | 9.65 | 2321.4 |
| all busy, 512 lines | 69,253 | 32.51 | 27.01 | 5.491 | 0.8 | 9.09 | 3601.9 |
| all busy, 16 contended lines | 73,508 | 31.23 | 26.10 | 5.128 | 0.8 | 9.03 | 3672.9 |
| bursts with idle gaps | 134,920 | 6.21 | 5.31 | 0.905 | 0.8 | 1.69 | 3352.4 |
| idle owner serves another core's reads | 4,734 | 12.25 | 11.20 | 1.048 | 0.9 | 3.60 | 4832.2 |

v6, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.21 | 9.03 | 7.46 | 1.575 | 0.1 | 29% |
| L2 + directory | 0.15 | 4.31 | 3.74 | 0.570 | 0.4 | 14% |
| router | 0.36 | 14.67 | 13.11 | 1.567 | 0.3 | 47% |
| NIC | 0.03 | 3.14 | 1.74 | 1.400 | 0.1 | 10% |
| tile | 0.80 | 31.23 | 26.10 | 5.128 | 0.8 | 100% |

On sky130 the idle tile went from 0.74 to 0.80 mW. The controller and the
clamps are 0.06 mW of always-on logic there, which is small next to a busy
tile and 8% of an idle one. The busy tile is 31.23 mW against 31.16 mW.

v5, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 0.74 | 0.73 | 0.011 | 0.9 | 0.21 |  |
| another core busy, this one idle | 55,241 | 9.07 | 8.42 | 0.643 | 0.9 | 0.20 |  |
| this core busy, the others idle | 55,268 | 26.17 | 22.87 | 3.303 | 0.9 | 9.64 | 2314.2 |
| all busy, 512 lines | 69,253 | 32.43 | 26.93 | 5.491 | 0.8 | 9.08 | 3593.1 |
| all busy, 16 contended lines | 73,508 | 31.16 | 26.02 | 5.136 | 0.8 | 9.03 | 3664.4 |
| bursts with idle gaps | 134,920 | 6.15 | 5.24 | 0.907 | 0.8 | 1.69 | 3320.0 |
| idle owner serves another core's reads | 4,734 | 12.19 | 11.13 | 1.054 | 0.9 | 3.60 | 4807.5 |

v5, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 0.21 | 9.03 | 7.44 | 1.599 | 0.1 | 29% |
| L2 + directory | 0.15 | 4.31 | 3.74 | 0.570 | 0.4 | 14% |
| router | 0.36 | 14.67 | 13.11 | 1.567 | 0.3 | 47% |
| NIC | 0.03 | 3.14 | 1.74 | 1.400 | 0.1 | 10% |
| tile | 0.74 | 31.16 | 26.02 | 5.136 | 0.8 | 100% |

The same picture as on ASAP7: 0.74 mW idle and 31.16 mW busy, against
272.79 and 280.21 mW in v4.

v4, by workload:

| workload | cycles | tile, mW | clock and flops, mW | logic, mW | leakage, uW | L1 alone, mW | pJ per operation |
|---|---|---|---|---|---|---|---|
| all four cores idle | 5,006 | 272.79 | 272.77 | 0.018 | 1.0 | 36.05 |  |
| another core busy, this one idle | 55,241 | 273.85 | 272.84 | 1.017 | 1.0 | 36.05 |  |
| this core busy, the others idle | 55,268 | 277.35 | 273.07 | 4.275 | 1.0 | 38.23 | 24525.5 |
| all busy, 512 lines | 69,253 | 280.78 | 273.40 | 7.379 | 1.0 | 38.25 | 31111.7 |
| all busy, 16 contended lines | 73,508 | 280.21 | 273.42 | 6.781 | 1.0 | 38.08 | 32955.9 |
| bursts with idle gaps | 134,920 | 274.11 | 272.87 | 1.233 | 1.0 | 36.41 | 147930.2 |
| idle owner serves another core's reads | 4,734 | 274.37 | 272.85 | 1.515 | 1.0 | 36.57 | 108238.5 |

v4, by block:

| block | idle, mW | busy, mW | busy: clock and flops | busy: logic | leakage, uW | share of busy tile |
|---|---|---|---|---|---|---|
| L1 cache | 36.05 | 38.08 | 36.21 | 1.874 | 0.2 | 14% |
| L2 + directory | 114.54 | 115.75 | 114.63 | 1.121 | 0.4 | 41% |
| router | 105.92 | 108.43 | 106.21 | 2.217 | 0.4 | 39% |
| NIC | 16.28 | 17.95 | 16.38 | 1.569 | 0.1 | 6% |
| tile | 272.79 | 280.21 | 273.42 | 6.781 | 1.0 | 100% |

The split is the same as on ASAP7. Leakage of this library at 25 C is close
to nothing, 1 uW for the tile.

### Simulated activity

OpenSTA reports how many pins got their activity from the simulation.

- ASAP7, v4: 94.0% to 100.0% of all pins, depending on the block, and
  100.0% of the pins that are on a net. The rest are pins tied to a
  constant, which have no activity to annotate.
- ASAP7, v5: 90.1% to 100.0% of all pins, and 100.0% of the pins on a net.
  The router is the 90.1%. The pins without activity are the unused set
  pin of each of its flops, tied to 1, as in v4; with the enable muxes
  gone the flops are a larger share of its pins.
- ASAP7, v6: the same range. The L1, the controller and the clamps are
  the new netlists; the other three blocks are v5's.
- ASAP7, v7: the same range. The sleep policy is the one new netlist:
  96.2% of all its pins and 100.0% of the pins on a net.
- sky130: 99.7% to 100.0% of all pins in v7, where the sleep policy is the
  99.7%, and 100.0% in the three versions before it.

The first sky130 run had 81.5%. yosys names a flattened net after the RTL
signal, with brackets in an escaped identifier, and on sky130 the flop
outputs keep those names. The simulator wrote them into the SAIF in a form
OpenSTA did not match, so a fifth of the pins had no activity and the flow
refused the result. Both tools now read a copy of the netlist with plain
names (`plain_names` in `syn/replay.py`). The ASAP7 numbers did not change.

### What the arrays would add

This table is an assumption, not a measurement. The ten 64 x 256 bit arrays
of a tile (two in the L1, eight in the L2) are black boxes with no power
model. The only public ASAP7 memory model I found is FakeRAM2.0's
`fakeram7_64x256`, as shipped in OpenROAD-flow-scripts
(`flow/platforms/asap7/lib/NLDM`). It gives 1.345 pJ per clock edge and
128.9 uW of leakage, and the same two numbers for every other size it
ships, so they are placeholders and not characterized values. I use them as
the top of a sweep (2.69 pJ per access, 129 uW per array) and show 10 and
100 times less next to it. The accesses are counted in simulation.

v7:

| workload | L1 accesses per 1000 cycles | L2 accesses per 1000 cycles | measured tile, mW | arrays at 0.027 pJ, 1.3 uW: mW | arrays at 0.27 pJ, 13.0 uW: mW | arrays at 2.69 pJ, 129.0 uW: mW |
|---|---|---|---|---|---|---|
| all four cores idle | 0 | 0 | 0.20 | 0.013 | 0.130 | 1.290 |
| another core busy, this one idle | 0 | 321 | 2.01 | 0.020 | 0.199 | 1.981 |
| this core busy, the others idle | 1474 | 322 | 5.58 | 0.052 | 0.518 | 5.155 |
| all busy, 512 lines | 1210 | 1010 | 7.22 | 0.061 | 0.609 | 6.066 |
| all busy, 16 contended lines | 1310 | 942 | 7.05 | 0.062 | 0.616 | 6.136 |
| bursts with idle gaps | 174 | 166 | 1.41 | 0.020 | 0.204 | 2.022 |
| idle owner serves another core's reads | 414 | 213 | 2.64 | 0.027 | 0.265 | 2.638 |

v6:

| workload | L1 accesses per 1000 cycles | L2 accesses per 1000 cycles | measured tile, mW | arrays at 0.027 pJ, 1.3 uW: mW | arrays at 0.27 pJ, 13.0 uW: mW | arrays at 2.69 pJ, 129.0 uW: mW |
|---|---|---|---|---|---|---|
| all four cores idle | 0 | 0 | 0.20 | 0.013 | 0.130 | 1.290 |
| another core busy, this one idle | 0 | 321 | 2.01 | 0.020 | 0.199 | 1.981 |
| this core busy, the others idle | 1474 | 322 | 5.58 | 0.052 | 0.518 | 5.155 |
| all busy, 512 lines | 1210 | 1010 | 7.22 | 0.061 | 0.609 | 6.066 |
| all busy, 16 contended lines | 1310 | 942 | 7.04 | 0.062 | 0.616 | 6.136 |
| bursts with idle gaps | 174 | 166 | 1.41 | 0.020 | 0.204 | 2.022 |
| idle owner serves another core's reads | 414 | 213 | 2.64 | 0.027 | 0.265 | 2.638 |

v5:

| workload | L1 accesses per 1000 cycles | L2 accesses per 1000 cycles | measured tile, mW | arrays at 0.027 pJ, 1.3 uW: mW | arrays at 0.27 pJ, 13.0 uW: mW | arrays at 2.69 pJ, 129.0 uW: mW |
|---|---|---|---|---|---|---|
| all four cores idle | 0 | 0 | 0.19 | 0.013 | 0.130 | 1.290 |
| another core busy, this one idle | 0 | 321 | 2.00 | 0.020 | 0.199 | 1.981 |
| this core busy, the others idle | 1474 | 322 | 5.56 | 0.052 | 0.518 | 5.155 |
| all busy, 512 lines | 1210 | 1010 | 7.20 | 0.061 | 0.609 | 6.066 |
| all busy, 16 contended lines | 1310 | 942 | 7.02 | 0.062 | 0.616 | 6.136 |
| bursts with idle gaps | 174 | 166 | 1.40 | 0.020 | 0.204 | 2.022 |
| idle owner serves another core's reads | 414 | 213 | 2.62 | 0.027 | 0.265 | 2.638 |

v4:

| workload | L1 accesses per 1000 cycles | L2 accesses per 1000 cycles | measured tile, mW | arrays at 0.027 pJ, 1.3 uW: mW | arrays at 0.27 pJ, 13.0 uW: mW | arrays at 2.69 pJ, 129.0 uW: mW |
|---|---|---|---|---|---|---|
| all four cores idle | 0 | 0 | 56.43 | 0.013 | 0.130 | 1.290 |
| another core busy, this one idle | 0 | 321 | 56.50 | 0.020 | 0.199 | 1.981 |
| this core busy, the others idle | 1474 | 322 | 57.03 | 0.052 | 0.518 | 5.155 |
| all busy, 512 lines | 1210 | 1010 | 57.25 | 0.061 | 0.609 | 6.066 |
| all busy, 16 contended lines | 1310 | 942 | 57.08 | 0.062 | 0.616 | 6.136 |
| bursts with idle gaps | 174 | 166 | 56.33 | 0.020 | 0.204 | 2.022 |
| idle owner serves another core's reads | 414 | 213 | 56.64 | 0.027 | 0.265 | 2.638 |

In v4 the arrays at the top of the sweep would add 10% to a busy tile. In
v5 the same arrays would be the larger part of an idle tile and nearly half
of a busy one: ten arrays leaking 1.29 mW next to an idle tile of 0.19 mW,
and 6.1 mW of accesses and leakage next to a busy tile of 7.02 mW. At the
bottom of the sweep they still would not matter. I do not know where a
real 7 nm array falls, so the measured tables leave them out, but after v5
the answer to that question decides where the power of this design is, and
in v6 it decides whether switching the L1 off is worth anything.

## Power gating

v6. The L1 of a tile can be switched off. How, and why it is safe, is in
[power.md](power.md). This section is what it costs and when it pays.

### What it adds

| | ASAP7, typical | ASAP7, slow | sky130, typical |
|---|---|---|---|
| power controller, cells | 77 | | 65 |
| power controller, flops | 10 | | 10 |
| power controller, minimum period | 0.35 ns | 0.52 ns | 2.45 ns |
| clamps, cells for 691 bits | 1,382 | | 691 |
| clamp delay on every L1 output | 23 ps | 36 ps | 100 ps |
| L1, flops added | 2 | | 2 |
| cycles added while awake | 0 | 0 | 0 |

ASAP7 has no isolation cell, so a clamp there is an inverter and a NOR. On
sky130 abc picked `sky130_fd_sc_hd__lpflow_isobufsrc_1`, one per bit. The
power switch has no cell in either library and is in no number. The clock
gate in front of the L1's clock is one cell in `tile_top`, which is not
synthesized as a block, and is not counted either.

### One sleep and one wake

Core 0 fills its L1 with 128 lines, either all modified (128 stores) or all
exclusive (128 loads), and idles for 500 cycles. The L1 is told to sleep,
stays off for 2,000 cycles and is woken. The core then reads the 128 lines
again and idles for 500 cycles. A second run does the same without the
sleep. The switch delay is 8 cycles. The home bank of every line is on
tile 0, the tile that is measured.

Each phase is the part of the replay between two marks: both activity dumps
start at cycle 0 and the phase is their difference. While the L1 has no
supply its cells are counted as zero; the netlist has no supply pins, so
the replay itself cannot show that. The "wake to running" phase is 14
cycles between its two marks. The wake itself, which the power gating test
measures from the request to `RUN`, is 13 cycles: 5 and the 8-cycle
switch.

ASAP7, typical corner, 1.25 ns clock. With the sleep, 128 lines in M:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |
| flush | 1,291 | 5.897 | 1.753 | 9.516 |
| clock off to supply off | 13 | 0.222 | 0.077 | 0.004 |
| off | 2,000 | 0.141 | 0.000 | 0.352 |
| wake to running | 14 | 0.268 | 0.124 | 0.005 |
| the 128 lines read again | 910 | 6.658 | 1.665 | 7.574 |
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |

Without the sleep, 128 lines in M:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |
| idle, where the other run sleeps | 2,000 | 0.187 | 0.047 | 0.469 |
| the 128 lines read again | 129 | 2.121 | 1.977 | 0.342 |
| idle, 128 lines held | 500 | 0.192 | 0.051 | 0.120 |

With the sleep, 128 lines in E:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |
| flush | 1,035 | 5.711 | 1.775 | 7.388 |
| clock off to supply off | 13 | 0.203 | 0.060 | 0.003 |
| off | 2,000 | 0.141 | 0.000 | 0.352 |
| wake to running | 14 | 0.268 | 0.124 | 0.005 |
| the 128 lines read again | 910 | 6.486 | 1.631 | 7.378 |
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |

Without the sleep, 128 lines in E:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.195 | 0.051 | 0.122 |
| idle, where the other run sleeps | 2,000 | 0.187 | 0.047 | 0.469 |
| the 128 lines read again | 129 | 2.059 | 1.918 | 0.332 |
| idle, 128 lines held | 500 | 0.192 | 0.051 | 0.120 |

The flush and the misses afterwards are nearly all of the cost, and most
of that energy is not spent in the L1. During the flush the L1 uses
1.75 mW of the tile's 5.90 mW; the rest is the network interface, the
router and the home bank handling 128 evictions. Going down and coming up,
27 cycles, is 0.01 nJ. A modified line costs more to flush than an
exclusive one because its data goes with it: 1,291 cycles against 1,035.

An L1 that is off takes 0.046 mW off an idle tile of 0.187 mW. 3.7 uW of
that is leakage. The rest is the clock pins of the copies of the L1's
clock gate, which exist because this flow has no clock tree (see
[What the numbers are not](#what-the-numbers-are-not)).

ASAP7, slow corner, 1.75 ns clock, with the sleep, 128 lines in M:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.389 | 0.077 | 0.340 |
| flush | 1,291 | 3.565 | 1.024 | 8.054 |
| clock off to supply off | 13 | 0.402 | 0.090 | 0.009 |
| off | 2,000 | 0.310 | 0.000 | 1.086 |
| wake to running | 14 | 0.428 | 0.116 | 0.010 |
| the 128 lines read again | 910 | 3.987 | 0.974 | 6.350 |
| idle, 128 lines held | 500 | 0.388 | 0.076 | 0.340 |

At this corner the L1 leaks 50 uW, so an L1 that is off takes 0.074 mW off
an idle tile of 0.385 mW.

sky130, typical corner, 8.0 ns clock, with the sleep, 128 lines in M:

| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |
|---|---|---|---|---|
| idle, 128 lines held | 500 | 0.798 | 0.220 | 3.193 |
| flush | 1,291 | 27.752 | 8.450 | 286.620 |
| clock off to supply off | 13 | 0.870 | 0.286 | 0.090 |
| off | 2,000 | 0.565 | 0.000 | 9.046 |
| wake to running | 14 | 1.130 | 0.549 | 0.127 |
| the 128 lines read again | 910 | 31.262 | 8.106 | 227.588 |
| idle, 128 lines held | 500 | 0.797 | 0.219 | 3.189 |

`scripts/report.py` prints the other tables of the slow corner and of
sky130.

### Break-even idle time

How long the L1 has to stay off before a sleep has paid for itself:

    (energy of the run with the sleep - energy of the run without it,
     over everything except the off time) / power saved while off

Both energies are measured, phase by phase, from the tables above. "As
measured" takes the saving as the difference between the idle tile and the
tile with the L1 off. "Leakage only" takes the L1's leakage as the saving,
which is what a design with a real clock tree would save. The rows with
arrays add the L1's two arrays under the assumptions of
[What the arrays would add](#what-the-arrays-would-add): their accesses
during the flush and the refill to the cost, and their leakage to the
saving. Those rows are not measurements.

ASAP7, typical corner, 1.25 ns clock:

| lines | what is counted | energy to sleep and come back, nJ | saved while off, uW | break-even, cycles | break-even, us |
|---|---|---|---|---|---|
| 128 lines in M | standard cells, as measured | 16.34 | 46.8 | 279,575 | 349 |
| 128 lines in M | standard cells, idle L1 counted as leakage only | 16.38 | 3.7 | 3,538,259 | 4,423 |
| 128 lines in M | as measured, plus arrays at 0.027 pJ per access, 1.3 uW each | 16.44 | 49.4 | 266,488 | 333 |
| 128 lines in M | as measured, plus arrays at 0.27 pJ per access, 13.0 uW each | 17.35 | 72.8 | 190,791 | 238 |
| 128 lines in M | as measured, plus arrays at 2.69 pJ per access, 129.0 uW each | 26.42 | 304.8 | 69,344 | 87 |
| 128 lines in E | standard cells, as measured | 14.07 | 46.7 | 240,844 | 301 |
| 128 lines in E | standard cells, idle L1 counted as leakage only | 14.11 | 3.7 | 3,061,421 | 3,827 |
| 128 lines in E | as measured, plus arrays at 0.027 pJ per access, 1.3 uW each | 14.16 | 49.3 | 229,613 | 287 |
| 128 lines in E | as measured, plus arrays at 0.27 pJ per access, 13.0 uW each | 14.97 | 72.7 | 164,664 | 206 |
| 128 lines in E | as measured, plus arrays at 2.69 pJ per access, 129.0 uW each | 23.04 | 304.7 | 60,492 | 76 |

ASAP7, slow corner, 1.75 ns clock:

| lines | what is counted | energy to sleep and come back, nJ | saved while off, uW | break-even, cycles | break-even, us |
|---|---|---|---|---|---|
| 128 lines in M | standard cells, as measured | 12.85 | 74.3 | 98,798 | 173 |
| 128 lines in M | standard cells, idle L1 counted as leakage only | 12.88 | 50.3 | 146,397 | 256 |
| 128 lines in M | as measured, plus arrays at 0.027 pJ per access, 1.3 uW each | 12.95 | 76.9 | 96,224 | 168 |
| 128 lines in M | as measured, plus arrays at 0.27 pJ per access, 13.0 uW each | 13.88 | 100.3 | 79,061 | 138 |
| 128 lines in M | as measured, plus arrays at 2.69 pJ per access, 129.0 uW each | 23.11 | 332.3 | 39,739 | 70 |
| 128 lines in E | standard cells, as measured | 11.06 | 73.9 | 85,468 | 150 |
| 128 lines in E | standard cells, idle L1 counted as leakage only | 11.09 | 49.9 | 127,029 | 222 |
| 128 lines in E | as measured, plus arrays at 0.027 pJ per access, 1.3 uW each | 11.15 | 76.5 | 83,247 | 146 |
| 128 lines in E | as measured, plus arrays at 0.27 pJ per access, 13.0 uW each | 11.97 | 99.9 | 68,466 | 120 |
| 128 lines in E | as measured, plus arrays at 2.69 pJ per access, 129.0 uW each | 20.18 | 331.9 | 34,740 | 61 |

sky130, typical corner, 8.0 ns clock:

| lines | what is counted | energy to sleep and come back, nJ | saved while off, uW | break-even, cycles | break-even, us |
|---|---|---|---|---|---|
| 128 lines in M | standard cells, as measured | 493.25 | 197.2 | 312,722 | 2,502 |
| 128 lines in M | standard cells, idle L1 counted as leakage only | 494.50 | 0.1 | 467,530,796 | 3,740,246 |
| 128 lines in E | standard cells, as measured | 428.75 | 197.2 | 271,831 | 2,175 |
| 128 lines in E | standard cells, idle L1 counted as leakage only | 430.01 | 0.1 | 400,570,880 | 3,204,567 |

The longest idle period in any workload is 100,000 cycles, the last gap of
the burst workload. At the ASAP7 typical corner the break-even is 279,575
cycles as measured and 3.5 million with leakage only, so on these workloads
switching the L1 off never pays. At the slow corner the measured
break-even, 98,798 cycles, is just under the longest gap, and the saving
over that gap is about nothing. On sky130 the L1's cells leak 0.1 uW and
the leakage-only break-even is 3.7 seconds.

Only the top of the array sweep brings the typical corner under the longest
gap (69,344 cycles), and that row is a placeholder number for arrays I do
not have a model of.

### Cycles to sleep and to wake

From `tb/tests/test_power_gating.py`. Here the 128 lines are spread over
the banks of the other tiles, so the flush is slower than in the power
runs above, where every line's home is on the same tile. The switch delay
is 2 cycles in the first table and 3 in the third.

| the L1 holds | flush, cycles | drain, cycles | sleep request to off, cycles | first load after waking, cycles |
|---|---|---|---|---|
| nothing | 130 |  | 140 |  |
| 128 lines in S | 698 | 21 | 728 | 31 |
| 128 lines in E | 1,274 | 21 | 1,304 | 44 |
| 128 lines in M | 1,530 | 24 | 1,563 | 44 |

| switch delay, cycles | core request to RUN, cycles | core request to response, cycles | the same miss awake, cycles |
|---|---|---|---|
| 0 | 5 | 40 | 35 |
| 2 | 7 | 42 | 35 |
| 8 | 13 | 48 | 35 |
| 32 | 37 | 72 | 35 |
| 128 | 133 | 168 | 35 |
| 255 | 260 | 295 | 35 |

| a load arrives in | `RUN` | `QUIESCE` | `FLUSH` | `DRAIN` | `CLK_OFF` | `ISO_ON` | `RST_ON` | `SW_OFF` | `OFF` | `SW_ON` | `CLK_ON` | `RST_OFF` | `ISO_OFF` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cycles to its response | 2 | 2 | 3 | 53 | 43 | 42 | 41 | 40 | 35 | 34 | 29 | 28 | 27 |

The walk is 2 cycles per set, 130 cycles for an empty cache. A shared line
adds 4.4 cycles, an exclusive one 9 and a modified one 11 with the home
bank on another tile; 7 and 9 with the bank on the same tile.

Waking takes 5 cycles and the switch. A request that finds the L1 off
waits for that and then misses, because the L1 is empty. A request that
arrives during the flush is served: the L1 is still a cache, and the
controller goes back to `RUN`. The worst state to arrive in is `DRAIN`,
just before the point of no return: the request waits for the whole way
down and the whole way up.

## Sleep policy

v7. Each tile has a block that asks for its L1 to be switched off after an
idle timeout. What it is and the argument around it are in
[power.md](power.md). This section is what it costs and whether it pays.

### What it adds

| | ASAP7, typical | ASAP7, slow | sky130, typical |
|---|---|---|---|
| sleep policy, cells | 138 | | 156 |
| sleep policy, flops | 21 | | 21 |
| sleep policy, clock gates | 2 | | 2 |
| sleep policy, minimum period | 0.40 ns | 0.61 ns | 3.18 ns |
| sleep policy, power, tile idle or busy | 2.4 uW | 1.6 uW | 11.2 uW |
| sleep policy, power, average of the run with the 20,000-cycle timeout | 10.2 uW | 5.9 uW | 48.1 uW |
| cycles added while awake | 0 | 0 | 0 |

Of the two clock gates, one is the instance in the RTL in front of the 20
flops of the counter. The other is the gate synthesis puts in front of the
same flops for their enable, behind the first. The second one is
redundant, and I left it rather than add a flow option for one block.

None of the four blocks, the controller or the clamps was synthesized
again; they are v6's netlists. The traces of all six on the twelve
workloads of v6 are byte for byte v6's.

### Five policies on the burst workload

The burst workload under five policies, all four tiles with the same one:
never sleeping, an idle timeout of 1,000, 5,000 and 20,000 cycles, and an
oracle. The oracle asks for the sleep on the first idle cycle of the
100,000-cycle gap, in no other gap, and takes the request back 14 cycles
before the next burst, so the L1s are running again when it starts. The
switch delay is 8 cycles.

- **sleeps**: times the L1 of tile 0 reached `OFF`. With the 1,000 and
  5,000-cycle timeouts it also sleeps in the 10,000-cycle gap. With the
  1,000-cycle timeout it starts to go down at the end of the 1,000-cycle
  gap as well and is taken back by the burst.
- **cycles for the bursts**: from the first request of each burst to its
  last response, summed over the five.
- **tile energy**: the whole tile over the whole run, with the L1's
  leakage taken out for the cycles it had no supply.
- **off saves leakage only**: the same energy with the idle L1's dynamic
  power put back for the cycles it was off. That is the run as it would
  be if a stopped L1 used only its leakage, which is what a clock tree
  with one gate in front of the L1 would leave. See "Break-even idle
  time" above.
- **energy x delay**: tile energy times the cycles for the bursts.

ASAP7, typical corner, 1.25 ns clock:

| policy | sleeps | L1 off, share of the run | cycles for the bursts | slower by | tile energy, nJ | against never | against never, off saves leakage only | energy x delay, against never |
|---|---|---|---|---|---|---|---|---|
| never sleep | 0 | 0% | 23,814 | +0.0% | 238.3 | +0.0% | +0.0% | +0.0% |
| timeout, 1,000 cycles | 2 | 79% | 23,741 | -0.3% | 241.1 | +1.2% | +3.6% | +0.9% |
| timeout, 5,000 cycles | 2 | 73% | 23,764 | -0.2% | 241.7 | +1.4% | +3.6% | +1.2% |
| timeout, 20,000 cycles | 1 | 59% | 23,695 | -0.5% | 238.0 | -0.1% | +1.7% | -0.6% |
| oracle: off for the 100,000-cycle gap | 1 | 74% | 23,681 | -0.6% | 235.8 | -1.1% | +1.2% | -1.6% |

At the typical corner nothing pays. The oracle saves 1.1% of the tile's
energy, the two short timeouts lose, the long one comes out even. If
switching off saves only leakage, every policy loses.

ASAP7, slow corner (0.63 V, 100 C), 1.75 ns clock, where the L1 leaks
50 uW and not 3.7 uW:

| policy | sleeps | L1 off, share of the run | cycles for the bursts | slower by | tile energy, nJ | against never | against never, off saves leakage only | energy x delay, against never |
|---|---|---|---|---|---|---|---|---|
| never sleep | 0 | 0% | 23,814 | +0.0% | 252.9 | +0.0% | +0.0% | +0.0% |
| timeout, 1,000 cycles | 2 | 79% | 23,741 | -0.3% | 245.7 | -2.8% | -1.1% | -3.1% |
| timeout, 5,000 cycles | 2 | 73% | 23,764 | -0.2% | 246.8 | -2.4% | -0.7% | -2.6% |
| timeout, 20,000 cycles | 1 | 59% | 23,695 | -0.5% | 245.6 | -2.9% | -1.6% | -3.4% |
| oracle: off for the 100,000-cycle gap | 1 | 74% | 23,681 | -0.6% | 242.1 | -4.3% | -2.6% | -4.8% |

Here every policy saves 2% to 4%, and still saves when only leakage is
counted.

The same five runs with the arrays at the top of the placeholder sweep.
This is an assumption, not a measurement (see "What the arrays would
add"). ASAP7, typical corner:

| policy | sleeps | L1 off, share of the run | cycles for the bursts | slower by | tile energy, nJ | against never | against never, off saves leakage only | energy x delay, against never |
|---|---|---|---|---|---|---|---|---|
| never sleep | 0 | 0% | 23,814 | +0.0% | 579.4 | +0.0% | +0.0% | +0.0% |
| timeout, 1,000 cycles | 2 | 79% | 23,741 | -0.3% | 551.3 | -4.9% | -3.9% | -5.1% |
| timeout, 5,000 cycles | 2 | 73% | 23,764 | -0.2% | 554.2 | -4.3% | -3.4% | -4.5% |
| timeout, 20,000 cycles | 1 | 59% | 23,695 | -0.5% | 554.0 | -4.4% | -3.7% | -4.9% |
| oracle: off for the 100,000-cycle gap | 1 | 74% | 23,681 | -0.6% | 545.3 | -5.9% | -5.0% | -6.4% |

ASAP7, slow corner, the same assumption:

| policy | sleeps | L1 off, share of the run | cycles for the bursts | slower by | tile energy, nJ | against never | against never, off saves leakage only | energy x delay, against never |
|---|---|---|---|---|---|---|---|---|
| never sleep | 0 | 0% | 23,814 | +0.0% | 681.0 | +0.0% | +0.0% | +0.0% |
| timeout, 1,000 cycles | 2 | 79% | 23,741 | -0.3% | 629.0 | -7.6% | -7.0% | -7.9% |
| timeout, 5,000 cycles | 2 | 73% | 23,764 | -0.2% | 633.6 | -7.0% | -6.3% | -7.2% |
| timeout, 20,000 cycles | 1 | 59% | 23,695 | -0.5% | 638.2 | -6.3% | -5.8% | -6.7% |
| oracle: off for the 100,000-cycle gap | 1 | 74% | 23,681 | -0.6% | 625.8 | -8.1% | -7.5% | -8.6% |

### One sleep on this workload

What the L1 of tile 0 sent around the 100,000-cycle gap, counted in
simulation. "Lines given back" are the PutS, PutE and PutM of the flush.
The last burst is the one after the gap: 400 requests on tile 0. "First
response" is the time from the first request of that burst to the first
response on any core.

| policy | lines given back in the 100,000-cycle gap: S, E, M | last burst: misses | evictions | cycles | first response, cycles |
|---|---|---|---|---|---|
| never sleep | 0, 0, 0 | 292 | 157 | 4,586 | 3 |
| timeout, 1,000 cycles | 64, 4, 17 | 313 | 114 | 4,467 | 35 |
| timeout, 5,000 cycles | 64, 4, 17 | 313 | 114 | 4,467 | 35 |
| timeout, 20,000 cycles | 62, 6, 16 | 313 | 114 | 4,467 | 35 |
| oracle: off for the 100,000-cycle gap | 62, 6, 16 | 313 | 114 | 4,453 | 21 |

The L1 held 84 lines when it was told to sleep, most of them shared, and
a shared line leaves without data. After the gap the burst misses 313
times with an empty L1 and 292 times with a full one: four cores write
the same 256 lines, so what the L1 kept through the gap was mostly stale.
Sleeping adds 21 misses and saves 43 evictions, and the burst is 133
cycles shorter. With a timeout the L1 is still off when the burst
arrives, and the first response comes 32 cycles later than awake.

The run of the oracle and the run that never sleeps differ by one sleep
per tile. With the saving per idle cycle from "Break-even idle time"
above, their difference gives what that sleep cost and how long a gap has
to be for it to pay. Next to it, the worst case measured there:

| | full L1, 128 lines in M, read again by the same core | burst workload, the 100,000-cycle gap |
|---|---|---|
| energy of one sleep over staying awake, typical corner | 16.3 nJ | 3.3 nJ |
| energy of one sleep over staying awake, slow corner | 12.8 nJ | 2.2 nJ |
| saved while off, typical corner | 46.8 uW | 46.8 uW |
| saved while off, slow corner | 74.3 uW | 74.3 uW |
| break-even idle time, typical corner | 279,573 cycles | 55,688 cycles |
| break-even idle time, slow corner | 98,798 cycles | 17,026 cycles |
| break-even if off saves the L1's leakage only, typical corner | 3,537,920 cycles | 695,746 cycles |
| break-even if off saves the L1's leakage only, slow corner | 146,396 cycles | 24,870 cycles |

On this workload a sleep costs a fifth of the worst case. Its break-even
at the typical corner is under the longest gap (100,000 cycles) and over
the next one (10,000), which is why the oracle saves a little and the
short timeouts lose. Counting leakage only it is seven times the longest
gap.

![break-even idle time](img/break_even.png)

### From the sleep policy test

`test_sleep_policy.py`, on the RTL with the shipped liveness bounds as
assertions in the last two rows.

| | |
|---|---|
| timeout 300 cycles: idle cycles before the L1 leaves `RUN` | 303 |
| the request that wakes it waits for `RUN`, switch delay 2 | 7 cycles |
| tile 0 never sleeps, switch delay 255: oldest miss, oldest directory transaction | 148 and 98 cycles, bounds 1000 and 500 |
| tile 0 sleeps, switch delay 255: oldest miss, oldest directory transaction | 132 and 98 cycles, bounds 1000 and 500 |
| random run: requests, sleeps that reached `OFF`, taken back on the way down | 20,005, 344, 131 |
| random run: share of time the L1s were out of `RUN` | 42% |

The request that wakes the L1 waits 5 cycles plus the switch delay, as in
v6. The oldest miss and the oldest directory transaction on the other
tiles are no older when tile 0 keeps going to sleep behind the slowest
switch than when it never sleeps.

## Versions

The commit each set of results was measured at.

| | commit |
|---|---|
| v7 | `47b4324` |
| v6 | `3b2c798` |
| v5 | `4b4bd9f` |
| v4*, v4 power | `4252ec0` |
| v4 | `556bd42` |
| v3 | `468a63d` |
| v2 | `4ac8d5f` |
| v1 | `c421453` |
