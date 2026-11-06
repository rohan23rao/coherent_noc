# Results

Everything here is read from `results/v1` to `v4` by
`scripts/report.py`, which prints the tables and draws the plots. One
directory per iteration: `bench.json` from simulation, `synth/*.json` from
synthesis.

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

## What the numbers are not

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
- v1 has no clock period. yosys ran out of memory on a 15 GB machine while
  mapping the L1, in the MSHR file. See the v2 section of the README.

## Summary

| | clock, ns | hit, cycles | miss, cycles | miss, ns | ops / 1000 cycles | M ops / s | cells | flops |
|---|---|---|---|---|---|---|---|---|
| **v4** | 1.08 | 2 | 23 | 24.8 | 289 | 268 | 236,494 | 46,192 |
| **v3** | 1.27 | 2 | 23 | 29.1 | 289 | 228 | 241,395 | 46,062 |
| **v2** | 3.32 | 2 | 26 | 86.3 | 269 | 81 | 247,712 | 45,540 |
| **v1** | no L1 netlist | 2 | 26 |  | 269 |  |  |  |

Clock is the slowest block at the ASAP7 typical corner. Hit and miss are the
best case for a load; the miss is served by the L2 of a tile one hop away.
Throughput is the 512-line run. Cells and flops are one tile.

![time for a miss](img/miss_time.png)

![cycles for a miss](img/miss_cycles.png)

## Clock period by block

ASAP7, typical corner (0.70 V, 25 C)

| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| L1 cache | 1.08 ns, 46.0k cells, 6,096 flops | 1.27 ns, 50.9k cells, 5,966 flops | 3.32 ns, 51.4k cells, 5,639 flops | no netlist |
| L2 + directory | 0.98 ns (as v2) | 0.98 ns (as v2) | 0.98 ns, 98.9k cells, 19,378 flops | 1.00 ns, 104.8k cells, 21,124 flops |
| router | 0.84 ns (as v3) | 0.84 ns, 78.0k cells, 17,965 flops | 1.27 ns (as v1) | 1.27 ns, 83.8k cells, 17,770 flops |
| NIC | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns (as v1) | 0.94 ns, 13.6k cells, 2,753 flops |

![clock period by block](img/clock_period.png)

ASAP7, slow corner (0.63 V, 100 C)

| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| L1 cache | 1.61 ns | 1.92 ns | 4.96 ns | no netlist |
| L2 + directory | 1.47 ns (as v2) | 1.47 ns (as v2) | 1.47 ns | 1.50 ns |
| router | 1.27 ns (as v3) | 1.27 ns | 1.92 ns (as v1) | 1.92 ns |
| NIC | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns (as v1) | 1.41 ns |

sky130, typical corner (1.80 V, 25 C)

| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| L1 cache | 6.42 ns | 7.30 ns | 20.81 ns | no netlist |
| L2 + directory | 6.52 ns (as v2) | 6.52 ns (as v2) | 6.52 ns | 6.47 ns |
| router | 5.38 ns (as v3) | 5.38 ns | 9.03 ns (as v1) | 9.03 ns |
| NIC | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns (as v1) | 4.71 ns |

## Latency and throughput

| cycles, best case | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| load, hit | 2 | 2 | 2 | 2 |
| store, hit | 2 | 2 | 2 | 2 |
| load miss, line in L2, home tile | 19 | 19 | 20 | 20 |
| load miss, line in L2, 1 hop | 23 | 23 | 26 | 26 |
| load miss, line in L2, 2 hops | 27 | 27 | 32 | 32 |
| load miss, from memory, 1 hop | 35 | 35 | 38 | 38 |
| load, line owned by another core | 32 | 32 | 34 | 34 |
| store, line owned by another core | 36 | 36 | 40 | 40 |
| store upgrade, 3 sharers to invalidate | 39 | 39 | 46 | 46 |
| 4 cores, random over 512 lines, ops/kcycle | 289 | 289 | 269 | 269 |
| 4 cores, random over 16 lines, ops/kcycle | 272 | 272 | 249 | 253 |

The 512-line run is mostly private data: misses and evictions. The 16-line
run is four cores fighting over the same lines, so most stores have to take
the line from another core first.

## Versions

The commit each set of results was measured at.

| | commit |
|---|---|
| v4 | `556bd42` |
| v3 | `468a63d` |
| v2 | `4ac8d5f` |
| v1 | `c421453` |
