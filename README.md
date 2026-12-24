# coherent_noc

Four cores, each with a private L1 data cache, sharing an inclusive L2 over a
2x2 mesh network. The caches are kept consistent by a directory MESI
protocol: the L2 doubles as the directory and knows which cores hold each
line. All of it is synthesizable SystemVerilog except the memory behind the
L2 and the SRAM macros.

I built it to learn how a coherence protocol, the caches under it and the
network between them constrain each other, then reworked the
microarchitecture three times to bring the clock period down, and then went
after its power.

![architecture](docs/img/arch.png)

Simulated with Verilator and cocotb. Synthesized with yosys and abc and timed
with OpenSTA on ASAP7 (7 nm predictive) and sky130. Power from OpenSTA with
activity simulated on the mapped netlists. Synthesis only, no place and
route.

## Results

| | clock, ns | hit, cycles | miss, cycles | miss, ns | ops / 1000 cycles | M ops / s | cells | flops |
|---|---|---|---|---|---|---|---|---|
| **v5** | 1.15 | 2 | 23 | 26.5 | 289 | 251 | 143,907 | 46,138 |
| **v4*** | 1.10 | 2 | 23 | 25.3 | 289 | 262 | 226,680 | 46,127 |
| **v4** | 1.08 | 2 | 23 | 24.8 | 289 | 268 | 236,494 | 46,192 |
| **v3** | 1.27 | 2 | 23 | 29.1 | 289 | 228 | 241,395 | 46,062 |
| **v2** | 3.32 | 2 | 26 | 86.3 | 269 | 81 | 247,712 | 45,540 |
| **v1** | no L1 netlist | 2 | 26 |  | 269 |  |  |  |

- **clock**: smallest period that meets timing, slowest of the four blocks,
  ASAP7 typical corner.
- **miss**: a load that misses the L1 and is served by the L2 of a tile one
  hop away, in cycles and in time.
- **throughput**: four cores issuing random loads and stores over 512 lines.
- **cells, flops**: one tile (L1, L2 + directory, router, network interface),
  without the SRAM arrays.
- **v4***: the v4 RTL synthesized again with a newer yosys, which clock
  gating needs. The same RTL gives a different netlist in the two, so v5
  onwards are compared with v4* and not with v4.

![miss time](docs/img/miss_time.png)

![clock period](docs/img/clock_period.png)

Power of one tile, ASAP7 typical corner (0.70 V, 25 C), 1.25 ns clock:

| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW | L1 alone, busy, mW | tile energy per operation, busy, pJ |
|---|---|---|---|---|---|
| **v5** | 0.19 | 7.02 | 0.05 | 1.87 | 129.0 |
| **v4** | 56.43 | 57.08 | 7.46 | 7.66 | 1048.9 |

- **power**: from simulated activity on the mapped netlists of the four
  blocks. Every version is measured at the same 1.25 ns clock. The clock
  network is ideal, zero-delay simulation has no glitches, and the SRAM
  arrays are not included.
- **idle**: no core issues a request. **busy**: four cores fight over 16
  lines.
- **tile, L1 alone**: the L1 is 20% of the tile's cells in v4 and 26% in
  v5. I give both so that a saving in the L1 is not read as a saving in
  the tile.
- The v4 row is the v4* netlists.

How these are measured and what they leave out is in
[docs/results.md](docs/results.md).

## Iterations

Newest first. Each one started from what the synthesis and timing reports of
the one before it said.

### v5: clock gating

**What the reports said.** The first power report for v4 had an idle tile at
56.43 mW and a busy one at 57.08 mW. 56.40 mW of the idle tile was flops and
their clock: 46,000 flops got a clock edge every cycle whether they changed
or not. The logic between them was 2% of a busy tile.

**What changed.** One module, `clk_gate.sv`, may put logic on a clock, and a
style check keeps it that way. Each of the four blocks has one in front of
all its flops and turns its own clock on when an input valid arrives or it
still has work of its own. A miss waiting for the network, a directory
transaction waiting for acknowledgements and a bank waiting for memory are
not work: the answer turns the clock back on. Inside a block that is awake,
yosys moves the enable of every group of 8 or more flops onto a clock gate.

**Result.** An idle tile went from 56.43 to 0.19 mW and a busy one from
57.08 to 7.02 mW. Energy per operation went from 1,049 to 129 pJ. The L1
alone went from 7.66 to 1.87 mW busy. All at the ASAP7 typical corner with
a 1.25 ns clock; at the slow corner the idle tile is 0.38 mW and three
quarters of that is leakage.

**Cost.** No cycles: every port of every block has the same value on the
same cycle with gating on and off. 1,684 clock gates, and 36% fewer cells
in the tile, because a flop with an enable is no longer a flop and a mux.
The clock went from 1.10 to 1.15 ns. That is the L1's input path from v4,
which nothing in v5 touches, and 4% is inside the noise of this flow, but it
is the wrong direction. Every enable now has to reach its gate before the
edge; the tightest one, in the directory bank, has 0.03 ns to spare.

**What went wrong on the way.**

- My first enables kept a block's clock on while it had an open miss or an
  open directory transaction. So a response never arrived at a stopped
  clock, and the part of the enable that wakes a block for a response was
  dead logic. The test demands that every input that can wake a block does
  so at least once, and that is what failed. Now an open miss does not keep
  the clock on.
- With that change the hang checks, simulation counters that fire when a
  miss stays open too long, would have stopped counting exactly when
  something hung. They are on the free clock.
- The first gate report had the L1's 128 tags, 2,688 flops, clocked whenever
  the L1 was awake. The tags were written from six ports in a loop and yosys
  found no enable in it. Written as one enable per entry, each tag sits
  behind its own gate, and the busy L1 went from 4.96 to 1.87 mW. The port
  traces before and after are identical.
- I picked the threshold of 8 flops before the sweep had run at 4. The
  sweep says 4 is better for the L1, 1.39 mW against 1.87, because its
  state array is 128 groups of 4 flops. v5 is reported as measured, at 8.

How it works and why waking loses nothing: [docs/power.md](docs/power.md).

### v4: tag lookup

**What the reports said.** With the interfaces registered, the three lookups
in the L1 (core request, forward, response) had the same shape and almost
the same delay: take a set index from a flop, read two tags and two states
out of 128 flop entries, compare, go through the MESI table, write the new
state back. Reading and comparing was about 0.7 ns of the 1.27.

**What changed.** The read moved a cycle earlier. Each lookup knows its set
before it needs the tags, so the row is read then and held in a register,
and the lookup starts from flops. An SRAM tag array would have forced this
from the start; flops let me read and decide in one cycle, and the clock
paid for it.

A row has to stay right while it waits. The six places that wrote tag or
state became six explicit write ports, applied to the array in one place and
bypassed into any row holding the same set. An assertion compares each row
with the array whenever it is used.

**Result.** The L1 went from 1.27 to 1.08 ns with 10% fewer cells, and
since it was the slowest block the clock went with it. Cycle counts are the
same as v3, so the one-hop miss is 24.8 ns.

**Cost.** 130 flops. No cycles.

### v3: timing

**What the reports said.** The slowest path in v2 was not inside the L1.
It entered the L1 on the forward input, went through the tag compare and the
MESI table and left on the core's `ready`: 28 gates with no flop, and each
side of it still needed its own share of the cycle. The router was next at
1.27 ns. Its stages were short, there was just one more of them than it
needed.

**What changed.**

- The L1 registers forwards and responses on the way in. A forward is looked
  up from the register in the next cycle.
- The core request queue is two entries, so `ready` is a function of flops
  and does not wait for the tag compare.
- A finished miss answers the core ahead of a hit in the same cycle. The
  other order put the hit logic in front of everything behind it, and a run
  of hits could hold a miss off for as long as it lasted.
- The router lost its VC allocation stage. A packet keeps its VC from hop to
  hop (the protocol needs that for ordering), so the output VC was never a
  choice. The head now takes it when it wins the switch: two cycles per hop,
  not three. Routes and grants are kept one-hot from the route register to
  the crossbar.

**Result.** The clock went from 3.32 to 1.27 ns. A miss served one hop
away takes 23 cycles, down from 26: each router on the path is a cycle
shorter in both directions and the L1's input register adds one back. In
time that miss is 29 ns against 86 ns. The router alone went from 1.27 to
0.84 ns with 7% fewer cells.

**Cost.** One more cycle in the L1 for every response, and about 330 flops
for the input registers.

**What went wrong on the way.** Each half passed its tests alone. Together
they hung the random system test: one core's request sat in a router for 450
cycles. With VC allocation gone, two heads waiting for the same output VC
were only separated by the switch's round-robin pointer, and other traffic
on the port kept moving that pointer so the same input lost every time. The
MSHR liveness assertion caught it. The fix is a turn per output VC, worked
out a cycle ahead and registered so it adds nothing to the allocation path.
My first version of the fix was combinational and cost 0.3 ns.

### v2: storage

**What the reports said.** Nothing: the L1 did not get through synthesis.
yosys ran out of memory on a 15 GB machine while mapping the MSHR file. Every write
indexed the packed MSHR array with a variable, and each of those became
shift-and-mask logic across the whole array, 360k gates before abc for four
entries. Each entry was 371 bits because it held a full line.

**What changed.** An MSHR is bookkeeping for a miss. It does not need to hold
the line, it needs somewhere for the line to wait.

- One write enable per MSHR entry, decoded once.
- Line data moved out of the MSHR into buffers sized for the job: a fill
  buffer (one line) for data arriving from the network, a writeback buffer
  (two lines) for victims waiting on the directory's acknowledge. An MSHR
  entry is 85 bits.
- Stores write the array through the SRAM's byte mask. v1 read the line,
  merged the bytes and wrote 256 bits back.
- The outgoing request queue holds headers only; a PutM picks its data up
  from the writeback buffer when it leaves.
- Queues with backpressure behind them went from 8 entries to 2. The
  benchmark moved by under 2%.

**Result.** The L1 synthesizes: 51k cells and 5.6k flops, against about
10.5k flop bits in v1 before it failed. The MSHR file is 1,940 cells. Cycle
counts are unchanged. The clock is 3.32 ns, set by the path v3 goes after.

### v1: baseline

The protocol working end to end: 13 L1 states, 5 directory states, three
virtual networks so that a request can never block a response, and the
twelve races listed in [docs/protocol.md](docs/protocol.md) each handled and
each with a test. Written for correctness, with no attention to timing. The
directory, router and network interface synthesized at 1.00, 1.27 and
0.94 ns; the L1 did not.

## Microarchitecture

More detail in [docs/microarchitecture.md](docs/microarchitecture.md).

### L1 data cache

![L1](docs/img/l1.png)

64 sets, 2 ways, 32-byte lines. Data is in SRAM, one macro per way. Tag and
state are in flops because the core pipeline, forwards and responses can all
change a line's state in the same cycle and an SRAM has one port.

A hit takes two cycles. A miss allocates an MSHR and sends a request; the
line comes back through the fill buffer. Up to four misses can be
outstanding, one per line. A dirty victim waits in the writeback buffer, and
if another core asks for that line while it is on its way out, the answer is
sent from there.

### Router

![router](docs/img/router.png)

Input buffered, five ports, three virtual networks with two VCs each, credit
flow control. Two cycles per hop. The source tile fixes the VC, so packets
between any two tiles stay in order and a router has no VC to choose, only a
switch to allocate.

### L2 and directory

![directory](docs/img/directory.png)

64 sets, 8 ways per bank, one bank per tile. Each tag entry also holds the
directory state for the line: who shares it, who owns it, and whether the L2
copy is current. When a set fills up the bank recalls a line from the L1s
that hold it before reusing the way, which is what keeps the L2 inclusive.

## Power management

More detail in [docs/power.md](docs/power.md).

**Clocks.** One module, `rtl/lib/clk_gate.sv`, is allowed to put logic on a
clock. Each of the four blocks of a tile has one in front of all its flops
and runs its clock only when a message is at one of its inputs or it has a
step of its own left to take. A block that is waiting for another block is
stopped; the answer starts it in the same cycle, so the flop that captures
the answer gets its edge and no cycle is lost. Inside a block that is
awake, synthesis puts a gate in front of every group of 8 or more flops
that share an enable. `CLK_GATE_EN = 0` builds the design without any of
it, and the two are compared port by port, cycle by cycle.

## What limits it now

**The clock.** Still the L1, at 1.08 ns in v4, but the path is no longer
inside it. It starts at the core's address input, picks the set and reads
the row through the write bypass. My constraints give the core 40% of the
cycle before that address arrives. Flop to flop the L1 is at about 0.93 ns.

That leaves the L1 at 0.93, the directory at 0.98, the network interface at
0.94 and the router at 0.84 ns: four blocks within 15% of each other, which
is also about three times the run-to-run noise of the flow. There is no
single path left to fix. A shorter clock from here means another pipeline
stage in each block, and before doing that I would want numbers with wires
in them, which means place and route.

**The power.** After v5 the router is half of a busy tile, 3.41 of 7.02 mW.
Its buffers are gated per entry, but its output registers and its allocator
state get a clock edge on every cycle it is awake. The L1 is next at
1.87 mW, and the threshold sweep says 1.39 mW with gates on groups of 4
flops, which I have not rerun the tile with. An idle tile is at 0.19 mW,
and 0.16 mW of that is the copies of each block's clock gate that this flow
makes in place of a clock tree. What is left under that is leakage: 0.02 mW
at the typical corner, 0.29 mW at the slow one. None of this has the SRAM
arrays in it, and with public placeholder numbers for them they would be
more than everything else in an idle tile.

## Verification

18 test files, from single modules to the full system with random traffic
and messages held back at random. A Python model of both protocol tables is
checked cell by cell against the RTL. Functional coverage has a bin for
every table cell and every race, and the stress test fails if one stays
empty. 30 mutations of the RTL are each killed by a named test: 17 on the
protocol, most of them one race arc removed, and 13 on the clock gates.
Every test passes with clock gating on and with it off, and one test
compares every port of every block, cycle by cycle, between the two.
Details in [docs/verification.md](docs/verification.md).

The mapped netlist of each block is simulated for the power numbers:
zero-delay, block level, with replayed traces. The inputs each block saw in
the system simulation are replayed into its netlist and every output is
compared with the RTL's on every cycle. It is not a gate-level simulation of
the whole system and it has no timing in it.

No formal proofs.
