"""System benchmarks: latency per transaction type, throughput, miss breakdown.

Not a correctness test. Run with `make bench`; results go to sim/bench.json.
All latencies are in clock cycles, from the cycle a request is first offered
to the cycle its response is seen.
"""

import json
import os
import random
import statistics
from collections import defaultdict, deque

import cocotb
import pytest
from cocotb.clock import Clock

from runner import REPO_ROOT, RTL_DIR, lib, run
from tbutil import reset_dut, step, u

L1 = RTL_DIR / "l1"; L2 = RTL_DIR / "l2"; MEM = RTL_DIR / "mem"
NOC = RTL_DIR / "noc"; TILE = RTL_DIR / "tile"; TOP = RTL_DIR / "top"

NUM_TILES = 4
NUM_TAGS = 16
OP_LD, OP_ST = 0, 1

# same build parameters as the stress test, so the two share a verilated model
MEM_LINES = 16384
MEM_LAT = 8
PARAMS = {"MEM_LINES": MEM_LINES, "MEM_LAT": MEM_LAT, "ENABLE_E": 1,
          "TBE_TO": 20000, "MSHR_TO": 40000}

OUT = os.environ.get("BENCH_OUT", str(REPO_ROOT / "sim" / "bench.json"))
_RESULTS = {"params": dict(PARAMS), "latency": {}, "throughput": {}, "breakdown": {}}


def addr_of(bank, set_, tag, word=0):
    assert tag < 64, "outside the modelled memory window"
    # addr[4:0] offset, [6:5] home bank, [12:7] set, [31:13] tag
    return (tag << 13) | (set_ << 7) | (bank << 5) | (word << 2)


def hops(a, b):
    # tile t sits at (t % 2, t // 2) on the 2x2 mesh
    return abs(a % 2 - b % 2) + abs(a // 2 - b // 2)


class Driver:
    """Per-core request queues. Each op carries a class name; latency is
    recorded under that name, or dropped if the name is None."""

    def __init__(self, dut, max_out=1):
        self.dut = dut
        self.cycle = 0
        self.max_out = max_out
        self.queue = [deque() for _ in range(NUM_TILES)]
        self.offer = [None] * NUM_TILES
        self.inflight = [dict() for _ in range(NUM_TILES)]
        self.free = [set(range(NUM_TAGS)) for _ in range(NUM_TILES)]
        self.lat = defaultdict(list)
        self.done = 0
        self.on_offer = None      # callback(tile, cycle) for the breakdown probe
        self.on_resp = None

    def push(self, tile, op, addr, cls=None, wdata=0):
        self.queue[tile].append((op, addr, wdata, cls))

    def busy(self):
        return (any(self.queue) or any(o is not None for o in self.offer)
                or any(self.inflight))

    def _plan(self):
        for t in range(NUM_TILES):
            if (self.offer[t] is None and self.queue[t] and self.free[t]
                    and len(self.inflight[t]) < self.max_out):
                op, addr, wdata, cls = self.queue[t].popleft()
                tag = min(self.free[t])
                self.free[t].discard(tag)
                self.offer[t] = (tag, op, addr, wdata, cls, self.cycle)
                if self.on_offer and cls is not None:
                    self.on_offer(t, self.cycle)

    def _drive(self):
        d = self.dut
        ready = u(d.core_req_ready_o)
        valid = op_w = addr_w = wdata_w = be_w = tag_w = 0
        for t in range(NUM_TILES):
            if self.offer[t] is None:
                continue
            tag, op, addr, wdata, cls, t0 = self.offer[t]
            valid |= 1 << t
            op_w |= op << (t * 2)
            addr_w |= addr << (t * 32)
            wdata_w |= wdata << (t * 32)
            be_w |= 0xF << (t * 4)
            tag_w |= tag << (t * 4)
            if ready & (1 << t):
                self.inflight[t][tag] = (cls, t0)
                self.offer[t] = None
        d.core_req_valid_i.value = valid
        d.core_op_i.value = op_w
        d.core_addr_i.value = addr_w
        d.core_wdata_i.value = wdata_w
        d.core_be_i.value = be_w
        d.core_tag_i.value = tag_w

    def _collect(self):
        d = self.dut
        valid = u(d.core_resp_valid_o)
        if not valid:
            return
        tags = u(d.core_resp_tag_o)
        for t in range(NUM_TILES):
            if valid & (1 << t):
                tag = (tags >> (t * 4)) & 0xF
                cls, t0 = self.inflight[t].pop(tag)
                self.free[t].add(tag)
                self.done += 1
                if cls is not None:
                    self.lat[cls].append(self.cycle - t0)
                    if self.on_resp:
                        self.on_resp(t, self.cycle)

    async def tick(self):
        self._plan()
        self._drive()
        await step(self.dut)
        self.cycle += 1
        self._collect()

    async def drain(self, limit=200_000):
        n = 0
        while self.busy():
            await self.tick()
            n += 1
            assert n < limit, "benchmark did not drain"
        # a few idle cycles so trailing Put/Ack traffic settles
        for _ in range(40):
            await self.tick()


def stats(xs):
    xs = sorted(xs)
    return {
        "n": len(xs),
        "mean": round(statistics.fmean(xs), 2),
        "p50": xs[len(xs) // 2],
        "p95": xs[min(len(xs) - 1, int(len(xs) * 0.95))],
        "min": xs[0],
        "max": xs[-1],
    }


def record(drv):
    for cls, xs in drv.lat.items():
        _RESULTS["latency"][cls] = stats(xs)
        cocotb.log.info("%-28s n=%4d mean=%6.2f p95=%3d", cls, len(xs),
                        statistics.fmean(xs), stats(xs)["p95"])


async def setup(dut, max_out=1):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for name in ("hold_vn0_i", "hold_vn1_i", "hold_vn2_i", "hold_vn2_dir_i",
                 "dbg_set_i", "dbg_dir_set_i", "dbg_dir_way_i",
                 "core_req_valid_i"):
        getattr(dut, name).value = 0
    await reset_dut(dut, drive={}, rst_name="arst_n")
    return Driver(dut, max_out=max_out)


# Each benchmark uses its own tag range so tests do not see each other's lines.

@cocotb.test()
async def bench_hit(dut):
    """Load and store hits on a line already held in M."""
    drv = await setup(dut)
    a = addr_of(1, 3, 1)
    drv.push(0, OP_ST, a, None, 1)
    for i in range(200):
        drv.push(0, OP_LD, a + 4 * (i % 8), "load_hit")
    for i in range(200):
        drv.push(0, OP_ST, a + 4 * (i % 8), "store_hit", i)
    await drv.drain()
    record(drv)


@cocotb.test()
async def bench_miss_memory(dut):
    """Cold load: L1 miss, L2 miss, line comes from memory. No eviction."""
    drv = await setup(dut)
    for s in range(64):
        bank = s % 4
        drv.push(0, OP_LD, addr_of(bank, s, 2), f"load_miss_mem_{hops(0, bank)}hop")
    await drv.drain()
    record(drv)


@cocotb.test()
async def bench_miss_l2(dut):
    """L1 miss that hits in L2, with a clean L1 eviction on every access.

    Four lines share one L1 set (two ways), read round-robin by one core.
    """
    drv = await setup(dut)
    for bank in range(4):
        lines = [addr_of(bank, 8 + bank, 3 + k) for k in range(4)]
        for a in lines:
            drv.push(0, OP_LD, a, None)
        for r in range(16):
            for a in lines:
                drv.push(0, OP_LD, a, f"load_miss_l2_{hops(0, bank)}hop")
    await drv.drain()
    record(drv)


@cocotb.test()
async def bench_sharing(dut):
    """Transactions that involve another cache.

    load_from_owner   another core holds the line in M (Fwd-GetS, 3 hops)
    store_upgrade     S -> M with three other sharers to invalidate
    store_from_owner  another core holds the line in M (Fwd-GetM)
    """
    drv = await setup(dut)
    lines = [addr_of(s % 4, 16 + s, 7) for s in range(32)]
    for a in lines:
        drv.push(1, OP_ST, a, None, 7)
    await drv.drain()
    for a in lines:
        drv.push(0, OP_LD, a, "load_from_owner")
    await drv.drain()
    for a in lines:
        drv.push(2, OP_LD, a, None)
        drv.push(3, OP_LD, a, None)
    await drv.drain()
    for a in lines:
        drv.push(0, OP_ST, a, "store_upgrade_3inv", 9)
    await drv.drain()
    # ownership ping-pong between tile 0 and tile 3
    for r in range(4):
        for a in lines:
            drv.push(3, OP_ST, a, "store_from_owner", r)
        await drv.drain()
        for a in lines:
            drv.push(0, OP_ST, a, "store_from_owner", r)
        await drv.drain()
    record(drv)


async def _random_mix(dut, name, n_lines, n_ops, store_prob, seed):
    drv = await setup(dut, max_out=4)
    rng = random.Random(seed)
    lines = []
    for i in range(n_lines):
        lines.append(addr_of(i % 4, (i // 4) % 64, 8 + i // 256))
    for t in range(NUM_TILES):
        for _ in range(n_ops // NUM_TILES):
            a = rng.choice(lines) + 4 * rng.randrange(8)
            op = OP_ST if rng.random() < store_prob else OP_LD
            drv.push(t, op, a, name, rng.randrange(1 << 32))
    start = drv.cycle
    while drv.busy():
        await drv.tick()
        assert drv.cycle - start < 4_000_000, "random mix did not finish"
    cycles = drv.cycle - start
    lat = drv.lat[name]
    _RESULTS["throughput"][name] = {
        "ops": len(lat),
        "cycles": cycles,
        "ops_per_kcycle": round(1000 * len(lat) / cycles, 2),
        "mean_latency": round(statistics.fmean(lat), 2),
        "p95_latency": stats(lat)["p95"],
    }
    cocotb.log.info("%-20s %d ops in %d cycles: %.1f ops/kcycle, mean latency %.1f",
                    name, len(lat), cycles, 1000 * len(lat) / cycles,
                    statistics.fmean(lat))


@cocotb.test()
async def bench_random_private(dut):
    """Random mix over 512 lines: mostly capacity misses, little sharing."""
    await _random_mix(dut, "random_512_lines", 512, 20_000, 0.3, seed=1)


@cocotb.test()
async def bench_random_shared(dut):
    """Random mix over 16 lines: every line is contended by all four cores."""
    await _random_mix(dut, "random_16_lines", 16, 20_000, 0.5, seed=2)


class Breakdown:
    """Time one request at a time through the stages of a miss.

    Events, each the first cycle it is seen after the request is offered:
      l1_out    L1 hands the request to the network interface
      dir_in    request reaches the home directory
      dir_out   directory hands the response to the network interface
      l1_in     response reaches the requesting L1
      resp      core response
    """

    STAGES = ["l1_request", "network_request", "directory", "network_response",
              "l1_fill"]

    def __init__(self, dut, tile, home):
        node = dut.gen_tile[tile].u_tile
        hnode = dut.gen_tile[home].u_tile
        self.l1 = node.u_l1
        self.dir = hnode.u_dir
        self.t0 = None
        self.ev = {}
        self.rows = []

    def start(self, tile, cycle):
        self.t0 = cycle
        self.ev = {}

    def sample(self, cycle):
        if self.t0 is None:
            return
        e = self.ev
        if "l1_out" not in e and u(self.l1.vn0_valid_o) and u(self.l1.vn0_ready_i):
            e["l1_out"] = cycle
        if "l1_out" in e and "dir_in" not in e and u(self.dir.vn0_valid_i):
            e["dir_in"] = cycle
        if "dir_in" in e and "dir_out" not in e and u(self.dir.vn2_valid_o) \
                and u(self.dir.vn2_ready_i):
            e["dir_out"] = cycle
        if "dir_out" in e and "l1_in" not in e and u(self.l1.vn2_valid_i):
            e["l1_in"] = cycle

    def finish(self, tile, cycle):
        e = self.ev
        if len(e) == 4:
            self.rows.append([
                e["l1_out"] - self.t0, e["dir_in"] - e["l1_out"],
                e["dir_out"] - e["dir_in"], e["l1_in"] - e["dir_out"],
                cycle - e["l1_in"]])
        self.t0 = None

    def result(self):
        out = {}
        for i, name in enumerate(self.STAGES):
            out[name] = round(statistics.fmean(r[i] for r in self.rows), 2)
        out["total"] = round(sum(out.values()), 2)
        out["n"] = len(self.rows)
        return out


async def _breakdown(dut, name, home, prepare):
    drv = await setup(dut)
    lines = [addr_of(home, 32 + i, 12) for i in range(24)]
    await prepare(drv, lines)
    bd = Breakdown(dut, 0, home)
    drv.on_offer = bd.start
    drv.on_resp = bd.finish
    for a in lines:
        drv.push(0, OP_LD, a, name)
    while drv.busy():
        await drv.tick()
        bd.sample(drv.cycle)
    _RESULTS["breakdown"][name] = bd.result()
    cocotb.log.info("%s: %s", name, bd.result())


@cocotb.test()
async def bench_breakdown_l2_hit(dut):
    """Where the cycles go on an L1 miss served from L2 (line shared, home one hop away)."""
    async def prepare(drv, lines):
        for a in lines:
            drv.push(2, OP_LD, a, None)
        await drv.drain()
        for a in lines:
            drv.push(3, OP_LD, a, None)
        await drv.drain()
    await _breakdown(dut, "l2_hit_1hop", 1, prepare)


@cocotb.test()
async def bench_breakdown_memory(dut):
    """Same, for a cold miss that goes to memory (home one hop away)."""
    async def prepare(drv, lines):
        return
    await _breakdown(dut, "mem_miss_1hop", 1, prepare)


@cocotb.test()
async def bench_write_results(dut):
    with open(OUT, "w") as f:
        json.dump(_RESULTS, f, indent=1, sort_keys=True)
        f.write("\n")
    cocotb.log.info("wrote %s", OUT)


def _sources():
    return [
        lib("sram_1rw"), lib("fifo"), lib("rr_arbiter"), lib("credit_counter"),
        lib("reset_sync"), lib("msg_hold"), MEM / "mem_model.sv",
        L1 / "l1_coh_fsm.sv", L1 / "mshr_file.sv", L1 / "l1_cache.sv",
        L2 / "dir_coh_fsm.sv", L2 / "l2_bank.sv", L2 / "tbe_file.sv",
        L2 / "dir_ctrl.sv",
        NOC / "route_compute.sv", NOC / "input_unit.sv", NOC / "vc_allocator.sv",
        NOC / "switch_allocator.sv", NOC / "crossbar.sv", NOC / "router.sv",
        NOC / "noc_top.sv",
        TILE / "tile_nic.sv", TILE / "tile_top.sv", TOP / "system_top.sv",
    ]


@pytest.mark.bench
def test_bench_system():
    run(
        toplevel="system_top",
        test_module="bench_system",
        sources=_sources(),
        parameters=PARAMS,
    )
