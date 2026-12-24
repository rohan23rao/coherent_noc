# Results

Everything here is read from `results/` by `scripts/report.py`, which prints
the tables and draws the plots. One directory per iteration: `bench.json`
from simulation, `synth/*.json` from synthesis, `power/` from the power flow,
and from v5 the clock gating sweep and what the gating test counted.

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

**Power.** One tile's four blocks, from simulated activity on the mapped
netlists.

1. `make power-trace` runs seven workloads on the full system
   (`tb/tests/bench_power.py`, seed 7) and records every input and output of
   tile 0's L1, directory bank, network interface and router on every cycle,
   sampled in the middle of the cycle.
2. `syn/power.py` replays each block's inputs into its mapped netlist. The
   cells are zero-delay models written from the Liberty functions; the SRAM
   black boxes are the behavioural array. Every output of the netlist is
   compared with the recorded RTL output on every cycle, and one difference
   stops the flow. So this is a gate-level simulation, with limits: zero
   delay, one block at a time, driven by recorded traces.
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
- A tile here is the four blocks. The four message hold registers and the
  memory model are not synthesized and not counted.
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

![time for a miss](img/miss_time.png)

![cycles for a miss](img/miss_cycles.png)

## Clock period by block

ASAP7, typical corner (0.70 V, 25 C)

| block | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|
| L1 cache | 1.15 ns, 37.1k cells, 6,096 flops | 1.10 ns, 45.2k cells, 6,096 flops | 1.08 ns, 46.0k cells, 6,096 flops | 1.27 ns, 50.9k cells, 5,966 flops | 3.32 ns, 51.4k cells, 5,639 flops | no netlist |
| L2 + directory | 0.95 ns, 57.0k cells, 19,378 flops | 1.02 ns, 95.9k cells, 19,367 flops | 0.98 ns (as v2) | 0.98 ns (as v2) | 0.98 ns, 98.9k cells, 19,378 flops | 1.00 ns, 104.8k cells, 21,124 flops |
| router | 0.78 ns, 38.1k cells, 17,911 flops | 0.78 ns, 72.2k cells, 17,911 flops | 0.84 ns (as v3) | 0.84 ns, 78.0k cells, 17,965 flops | 1.27 ns (as v1) | 1.27 ns, 83.8k cells, 17,770 flops |
| NIC | 0.77 ns, 11.7k cells, 2,753 flops | 0.74 ns, 13.3k cells, 2,753 flops | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns, 13.6k cells, 2,753 flops |

![clock period by block](img/clock_period.png)

ASAP7, slow corner (0.63 V, 100 C)

| block | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|
| L1 cache | 1.72 ns | 1.65 ns | 1.61 ns | 1.92 ns | 4.96 ns | no netlist |
| L2 + directory | 1.41 ns | 1.53 ns | 1.47 ns (as v2) | 1.47 ns (as v2) | 1.47 ns | 1.50 ns |
| router | 1.17 ns | 1.17 ns | 1.27 ns (as v3) | 1.27 ns | 1.92 ns (as v1) | 1.92 ns |
| NIC | 1.16 ns | 1.10 ns | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns |

sky130, typical corner (1.80 V, 25 C)

| block | v5 | v4* | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|---|
| L1 cache | 6.56 ns | 5.95 ns | 6.42 ns | 7.30 ns | 20.81 ns | no netlist |
| L2 + directory | 6.07 ns | 6.48 ns | 6.52 ns (as v2) | 6.52 ns (as v2) | 6.52 ns | 6.47 ns |
| router | 5.75 ns | 5.04 ns | 5.38 ns (as v3) | 5.38 ns | 9.03 ns (as v1) | 9.03 ns |
| NIC | 4.30 ns | 4.38 ns | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns |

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

## Latency and throughput

| cycles, best case | v5 | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|
| load, hit | 2 | 2 | 2 | 2 | 2 |
| store, hit | 2 | 2 | 2 | 2 | 2 |
| load miss, line in L2, home tile | 19 | 19 | 19 | 20 | 20 |
| load miss, line in L2, 1 hop | 23 | 23 | 23 | 26 | 26 |
| load miss, line in L2, 2 hops | 27 | 27 | 27 | 32 | 32 |
| load miss, from memory, 1 hop | 35 | 35 | 35 | 38 | 38 |
| load, line owned by another core | 32 | 32 | 32 | 34 | 34 |
| store, line owned by another core | 36 | 36 | 36 | 40 | 40 |
| store upgrade, 3 sharers to invalidate | 39 | 39 | 39 | 46 | 46 |
| 4 cores, random over 512 lines, ops/kcycle | 289 | 289 | 289 | 269 | 269 |
| 4 cores, random over 16 lines, ops/kcycle | 272 | 272 | 272 | 249 | 253 |

The 512-line run is mostly private data: misses and evictions. The 16-line
run is four cores fighting over the same lines, so most stores have to take
the line from another core first.

v5 has the cycle counts of v4. Clock gating adds no cycle anywhere: the test
compares every port of every block on every cycle with gating on and off.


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

## Power

One tile: its L1, its L2 and directory bank, its network interface and its
router. Every table gives the tile and the L1 on its own. The L1 is 13% of
the tile's flops, and 20% of its cells in v4 and 26% in v5, so a saving in
the L1 is a much smaller saving in the tile; I never quote one as the
other.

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
traces are byte for byte the v4 traces.

### ASAP7, typical corner

| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW | L1 alone, busy, mW | tile energy per operation, busy, pJ |
|---|---|---|---|---|---|
| **v5** | 0.19 | 7.02 | 0.05 | 1.87 | 129.0 |
| **v4** | 56.43 | 57.08 | 7.46 | 7.66 | 1048.9 |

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
| **v5** | 0.38 | 4.20 | 0.08 | 1.09 | 108.0 |
| **v4** | 31.78 | 32.13 | 4.21 | 4.32 | 826.7 |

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
| **v5** | 0.74 | 31.16 | 0.21 | 9.03 | 3664.4 |
| **v4** | 272.79 | 280.21 | 36.05 | 38.08 | 32955.9 |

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
- sky130: 100.0% of all pins in both versions.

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
bottom of the sweep they still would not matter. I do not know where a real 7 nm array falls, so the measured tables
leave them out, but after v5 the answer to that question decides where the
power of this design is.

## Versions

The commit each set of results was measured at.

| | commit |
|---|---|
| v5 | `4b4bd9f` |
| v4*, v4 power | `4252ec0` |
| v4 | `556bd42` |
| v3 | `468a63d` |
| v2 | `4ac8d5f` |
| v1 | `c421453` |
