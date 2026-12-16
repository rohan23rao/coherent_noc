"""2x2 mesh tests: every packet ejected exactly once at the addressed tile with
its flits in order, under uniform, tornado and hot-spot traffic. Also measures
the load-latency curve and the effect of the credit round trip on throughput.
"""

import json
import random
from pathlib import Path

import cocotb
import pytest
from cocotb.clock import Clock

from models.noc_tb import (
    NUM_TILES,
    PATTERNS,
    MeshHarness,
    dest_uniform_no_self,
    hops,
    tile_xy,
)
from runner import REPO_ROOT, RTL_DIR, lib, run
from tbutil import reset_dut, u

NOC = RTL_DIR / "noc"
PERF_JSON = REPO_ROOT / "sim" / "noc_perf.json"


def _sources():
    return [
        lib("rr_arbiter"), lib("credit_counter"), lib("fifo"),
        NOC / "route_compute.sv", NOC / "input_unit.sv",
        NOC / "vc_allocator.sv", NOC / "switch_allocator.sv",
        NOC / "crossbar.sv", NOC / "router.sv", NOC / "noc_top.sv",
    ]


async def _setup(dut, credit_delay=1):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    h = MeshHarness(dut, credit_delay=credit_delay)
    h.idle()
    await reset_dut(dut, drive={})
    return h


def _check_delivery(h, expect):
    """Every expected flit ejected exactly once, at the right tile, in order."""
    seen = {}
    per_packet = {}
    for tile, flit, cyc in h.ejected:
        assert flit.payload in expect, (
            f"tile {tile} ejected unknown payload {flit.payload:#x}"
        )
        assert flit.payload not in seen, (
            f"payload {flit.payload:#x} ejected twice "
            f"(tiles {seen[flit.payload]} and {tile})"
        )
        seen[flit.payload] = tile
        want_tile = expect[flit.payload]
        assert tile == want_tile, (
            f"payload {flit.payload:#x} ejected at tile {tile}, addressed to {want_tile}"
        )
        per_packet.setdefault((flit.payload >> 12), []).append(flit)

    missing = set(expect) - set(seen)
    assert not missing, f"{len(missing)} flits never ejected, e.g. {sorted(missing)[:4]}"

    for pid, flits in per_packet.items():
        payloads = [f.payload for f in flits]
        assert payloads == sorted(payloads), f"packet {pid} ejected out of order: {payloads}"
        assert flits[0].head == 1 and flits[-1].tail == 1, f"packet {pid} head/tail wrong"
        assert sum(f.head for f in flits) == 1, f"packet {pid} has two heads"
    return per_packet


async def _run_pattern(dut, name, n_packets=60, max_cycles=20000):
    h = await _setup(dut)
    rng = random.Random(0xBEEF ^ hash(name) & 0xFFFF)
    chooser = PATTERNS[name]

    expect = {}
    for _ in range(n_packets):
        src = rng.randrange(NUM_TILES)
        dst = chooser(rng, src)
        n = rng.choice([1, 1, 3])
        base = h.generate(src, dst, n, vnet=rng.randrange(3))
        for i in range(n):
            expect[base + i] = dst

    for _ in range(max_cycles):
        await h.tick()
        if h.backlog() == 0 and len(h.ejected) >= len(expect):
            for _ in range(8):
                await h.tick()
            break
    else:
        raise AssertionError(
            f"{name}: timed out with {len(h.ejected)}/{len(expect)} flits ejected"
        )

    _check_delivery(h, expect)
    avg_lat = sum(h.latencies) / len(h.latencies)
    dut._log.info(
        "%s: %d packets / %d flits delivered, mean packet latency %.1f cycles",
        name, n_packets, len(expect), avg_lat,
    )
    return h


@cocotb.test()
async def test_uniform_traffic(dut):
    """Uniform random destinations, excluding self."""
    await _run_pattern(dut, "uniform")


@cocotb.test()
async def test_tornado_traffic(dut):
    """Every packet to (x + X/2) mod X, the maximum-distance X permutation."""
    await _run_pattern(dut, "tornado")


@cocotb.test()
async def test_hotspot_traffic(dut):
    """All four tiles send to tile 3, oversubscribing one eject port. Tile 3 is
    where the memory controller sits in the full system."""
    await _run_pattern(dut, "hotspot")


@cocotb.test()
async def test_no_packet_leaves_the_mesh(dut):
    """Sustained all-to-all traffic past the noc_top assertions: no flit on an
    edge port, and every ejected flit addressed to the tile ejecting it."""
    h = await _setup(dut)
    rng = random.Random(0x3D6E)
    expect = {}
    for _ in range(150):
        src = rng.randrange(NUM_TILES)
        dst = rng.randrange(NUM_TILES)
        n = rng.choice([1, 2, 3])
        base = h.generate(src, dst, n, vnet=rng.randrange(3))
        for i in range(n):
            expect[base + i] = dst

    for _ in range(30000):
        await h.tick()
        if h.backlog() == 0 and len(h.ejected) >= len(expect):
            for _ in range(8):
                await h.tick()
            break
    else:
        raise AssertionError(f"timed out: {len(h.ejected)}/{len(expect)}")

    _check_delivery(h, expect)
    dut._log.info("edge assertions survived %d flits over %d cycles", len(expect), h.cycle)


@cocotb.test()
async def test_load_latency_curve(dut):
    """Sweep offered load and record mean latency to sim/noc_perf.json.
    Single-flit packets, so offered load in flits/cycle/node is the injection
    probability."""
    results = []
    for rate in [0.02, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.70]:
        h = await _setup(dut)
        rng = random.Random(0xA11 + int(rate * 1000))

        warmup, measure, drain = 200, 2000, 3000
        total_hops = 0
        n_gen = 0
        for cyc in range(warmup + measure):
            for src in range(NUM_TILES):
                if rng.random() < rate:
                    dst = dest_uniform_no_self(rng, src)
                    h.generate(src, dst, 1, vnet=rng.randrange(3))
                    total_hops += hops(src, dst)
                    n_gen += 1
            await h.tick()

        for _ in range(drain):
            await h.tick()
            if h.backlog() == 0 and len(h.latencies) >= n_gen:
                break

        completed = len(h.latencies)
        mean_lat = sum(h.latencies) / completed if completed else float("nan")
        # flits per cycle per node
        accepted = completed / (h.cycle * NUM_TILES)
        results.append(
            {
                "offered": rate,
                "accepted": accepted,
                "mean_latency": mean_lat,
                "completed": completed,
                "generated": n_gen,
                "mean_hops": total_hops / n_gen if n_gen else 0.0,
            }
        )
        dut._log.info(
            "load %.2f: accepted %.3f flits/cyc/node, mean latency %.1f cycles (%d/%d done)",
            rate, accepted, mean_lat, completed, n_gen,
        )

    PERF_JSON.parent.mkdir(parents=True, exist_ok=True)
    PERF_JSON.write_text(json.dumps(results, indent=2))
    dut._log.info("load-latency data written to %s", PERF_JSON)

    # zero-load latency should be about pipeline depth plus hops
    assert results[0]["mean_latency"] < 40, (
        f"unloaded latency {results[0]['mean_latency']:.1f} is implausibly high"
    )
    # latency has to grow with load
    assert results[-1]["mean_latency"] > results[0]["mean_latency"], (
        "latency did not grow with offered load"
    )


@cocotb.test()
async def test_credit_round_trip_limits_throughput_not_correctness(dut):
    """Stretch the credit round trip past VC_DEPTH: throughput must fall and
    every flit must still be delivered. Buffer depth against credit round trip
    is a throughput condition; the router's credit assertions stay active."""
    measured = []
    for delay in [1, 4, 8, 16]:
        h = await _setup(dut, credit_delay=delay)
        rng = random.Random(0xC5D7 + delay)
        n_gen = 0
        for _ in range(1500):
            for src in range(NUM_TILES):
                if rng.random() < 0.30:
                    h.generate(src, dest_uniform_no_self(rng, src), 1, vnet=rng.randrange(3))
                    n_gen += 1
            await h.tick()
        for _ in range(8000):
            await h.tick()
            if h.backlog() == 0 and len(h.latencies) >= n_gen:
                break

        completed = len(h.latencies)
        assert completed == n_gen, (
            f"credit_delay={delay}: {n_gen - completed} packets lost"
        )
        thr = completed / (h.cycle * NUM_TILES)
        lat = sum(h.latencies) / completed
        measured.append({"credit_delay": delay, "accepted": thr, "mean_latency": lat})
        dut._log.info(
            "credit_delay=%2d: all %d packets delivered, accepted %.3f flits/cyc/node, mean latency %.1f",
            delay, completed, thr, lat,
        )

    path = PERF_JSON.parent / "noc_credit_sweep.json"
    path.write_text(json.dumps(measured, indent=2))

    # delivery was checked at every delay above; throughput must degrade
    assert measured[-1]["accepted"] < measured[0]["accepted"], (
        "stretching the credit round trip did not reduce throughput"
    )


@pytest.mark.noc
def test_mesh():
    run(
        toplevel="noc_top",
        test_module="test_noc_mesh",
        sources=_sources(),
    )
