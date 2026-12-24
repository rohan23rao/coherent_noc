"""The sleep policy: a tile switches its L1 off by itself after an idle timeout.

`sleep_timeout_i` is the number of cycles a core has to be idle before its
tile asks for the L1 to be powered off; 0 never asks. Everything after the
request is the power controller, which test_power_gating.py covers. These
tests are about when the request is made and taken back, and about a system
in which the tiles go to sleep and wake up without being told to.

While an L1 has no supply the power model overwrites everything in it with
random values, as in the power gating tests.

All tests share one simulation; the last one writes what was counted.
"""

import json
import os

import cocotb
import cocotb.triggers
import pytest
from cocotb.clock import Clock

from models.coherence_checker import SwmrChecker
from models.multicore import NUM_TILES, OP_LD, OP_ST, MultiCoreDriver
from models.net_delay import NetDelay
from models import power as pw
from models.power import PowerModel
from models.probe import ArcProbe, LivenessGauge
from models import raceutil as ru
from models import scenarios as sc
from runner import RTL_DIR, SIM_DIR, lib, run
from tbutil import reset_dut, step

L1 = RTL_DIR / "l1"; L2 = RTL_DIR / "l2"; MEM = RTL_DIR / "mem"
NOC = RTL_DIR / "noc"; TILE = RTL_DIR / "tile"; TOP = RTL_DIR / "top"

MEM_LINES = 16384
MEM_LAT = 8
TBE_TO = 20000          # the build's assertion bounds, wide because some
MSHR_TO = 40000         # tests hold messages back on purpose
RTL_MSHR_BOUND = 1000   # the bounds the design ships with
RTL_TBE_BOUND = 500
TO_W = 20               # coh_pkg::SLEEP_TO_W
REQUESTS = int(os.environ.get("POLICY_REQUESTS", 20_000))

_STATS = {}
_COV = {"slept": set(), "abort": 0, "auto_sleeps": 0, "woken_by_core": 0}


def _sources():
    return [
        lib("sram_1rw"), lib("fifo"), lib("rr_arbiter"), lib("credit_counter"),
        lib("reset_sync"), lib("msg_hold"), MEM / "mem_model.sv",
        L1 / "l1_coh_fsm.sv", L1 / "mshr_file.sv", L1 / "l1_cache.sv",
        L2 / "dir_coh_fsm.sv", L2 / "l2_bank.sv", L2 / "tbe_file.sv",
        L2 / "dir_ctrl.sv",
        NOC / "route_compute.sv", NOC / "input_unit.sv",
        NOC / "switch_allocator.sv", NOC / "crossbar.sv", NOC / "router.sv",
        NOC / "noc_top.sv",
        TILE / "tile_nic.sv", TILE / "tile_top.sv", TOP / "system_top.sv",
    ]


def set_timeouts(dut, timeouts):
    assert all(0 <= t < (1 << TO_W) for t in timeouts)
    dut.sleep_timeout_i.value = sum(t << (TO_W * i) for i, t in enumerate(timeouts))


async def _setup(dut, seed=0, sw_delay=2, timeouts=(0, 0, 0, 0)):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    drv = MultiCoreDriver(dut, seed=seed)
    drv.idle()
    dut.dbg_set_i.value = 0
    dut.dbg_dir_set_i.value = 0
    dut.dbg_dir_way_i.value = 0
    dut.sleep_req_i.value = 0
    dut.sw_delay_i.value = sw_delay
    set_timeouts(dut, timeouts)
    delay = NetDelay(dut)
    await reset_dut(dut, drive={}, rst_name="arst_n")
    probe = ArcProbe(dut)
    pm = PowerModel(dut, seed=seed + 1, corrupt=True)
    pm.attach(drv, probe)
    return drv, delay, probe, pm


def _fold(pm):
    for t in range(NUM_TILES):
        if pm.visits(t, pw.OFF):
            _COV["slept"].add(t)
    for a in (pw.QUIESCE, pw.FLUSH, pw.DRAIN):
        _COV["abort"] += pm.count(a, pw.RUN)
    _COV["auto_sleeps"] += pm.count(pw.SW_OFF, pw.OFF)
    _COV["woken_by_core"] += pm.count(pw.OFF, pw.SW_ON)


async def until_state(dut, drv, pm, tile, state, probe=None, max_cycles=8000):
    for _ in range(max_cycles):
        if pm.state[tile] == state:
            return
        await ru.tick(dut, drv, probe)
    raise AssertionError(
        f"tile {tile} never reached {pw.STATE_NAMES[state]}, it is in "
        f"{pw.STATE_NAMES[pm.state[tile]]}")


def left_run(pm, tile, mark=0):
    """Cycles at which the tile went from RUN to QUIESCE, from log entry `mark`."""
    return [c for c, s in pm.log[tile][mark:] if s == pw.QUIESCE]


def all_lines():
    """One address for each of the 128 lines an L1 can hold."""
    return [ru.addr_of(bank=k % NUM_TILES, set_=k // 2, tag=1 + (k % 2))
            for k in range(128)]


# ------------------------------------------------------------------ directed

@cocotb.test()
async def test_policy_timeout_zero_never_sleeps(dut):
    """With the timeout at 0 no tile ever leaves RUN, however long it idles."""
    drv, delay, probe, pm = await _setup(dut)
    for t in range(NUM_TILES):
        a = ru.addr_of(bank=(t + 1) % NUM_TILES, set_=5, tag=2 + t)
        await sc.do_op(drv, t, OP_ST, a, wdata=0x100 + t, probe=probe)
    await ru.tick(dut, drv, probe, n=5000)
    for t in range(NUM_TILES):
        assert not pm.log[t], (
            f"tile {t} left RUN with its timeout at 0: "
            f"{[pw.STATE_NAMES[s] for _, s in pm.log[t]]}")
    drv.assert_clean()
    _fold(pm)


@cocotb.test()
async def test_policy_sleeps_after_the_timeout(dut):
    """Idle for the timeout, then down to OFF; the next request wakes it."""
    T = 300
    drv, delay, probe, pm = await _setup(dut, timeouts=(T, 0, 0, 0))
    a = ru.addr_of(bank=1, set_=9, tag=4)
    await sc.do_op(drv, 0, OP_ST, a, wdata=0xC0FFEE, probe=probe)
    t_resp = drv.cycle
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    went = left_run(pm, 0)
    assert len(went) == 1, f"tile 0 left RUN {len(went)} times"
    idle = went[0] - t_resp
    # the count starts when the response has left, and the request is a flop
    # in the controller: a few cycles on top of the timeout, never fewer
    assert T <= idle <= T + 4, (
        f"tile 0 left RUN {idle} cycles after its last response, with a "
        f"timeout of {T}")
    for t in (1, 2, 3):
        assert not pm.log[t], f"tile {t} has no timeout and left RUN"

    # it stays off as long as the core says nothing
    await ru.tick(dut, drv, probe, n=3 * T)
    assert pm.state[0] == pw.OFF

    # the core's next request wakes it and gets the value back from the L2
    mark = len(pm.log[0])
    t1 = drv.cycle
    got = await sc.do_op(drv, 0, OP_LD, a, probe=probe)
    assert got == 0xC0FFEE
    wake = pm.last_entry(0, pw.RUN) - t1 - 1
    assert [s for _, s in pm.log[0][mark:]][-1] == pw.RUN

    # and the count starts again from that request
    t_resp = drv.cycle
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    again = left_run(pm, 0, mark)
    assert len(again) == 1
    assert T <= again[0] - t_resp <= T + 4, (
        f"second sleep came {again[0] - t_resp} cycles after the response")
    _STATS["timeout"] = {"timeout_cycles": T, "idle_cycles_before_quiesce": idle,
                         "wake_cycles": wake, "sw_delay": 2}
    drv.assert_clean()
    _fold(pm)
    dut._log.info("timeout %d: left RUN %d cycles after the last response; "
                  "the waking request waited %d cycles for RUN", T, idle, wake)


@cocotb.test()
async def test_policy_a_request_restarts_the_count(dut):
    """A core that asks for something more often than the timeout never sleeps."""
    T = 200
    drv, delay, probe, pm = await _setup(dut, timeouts=(T, 0, 0, 0))
    a = ru.addr_of(bank=2, set_=11, tag=3)
    await sc.do_op(drv, 0, OP_ST, a, wdata=7, probe=probe)
    for k in range(25):
        await ru.tick(dut, drv, probe, n=T - 40)
        assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == 7
        assert not pm.log[0], (
            f"tile 0 left RUN after request {k}, {T - 40} cycles apart with "
            f"a timeout of {T}")
    drv.assert_clean()
    _fold(pm)


@cocotb.test()
async def test_policy_does_not_count_during_a_miss(dut):
    """A miss that takes longer than the timeout is not an idle core."""
    T = 60
    drv, delay, probe, pm = await _setup(dut, timeouts=(T, 0, 0, 0))
    delay.set_vn0(0, 250)                # the request sits in the tile for 250 cycles
    a = ru.addr_of(bank=3, set_=13, tag=5)
    t0 = drv.cycle
    tag = ru.issue(drv, 0, OP_LD, a, expect=drv.gold.load(a))
    await ru.wait_done(dut, drv, 0, tag, probe, what="the slow miss")
    took = drv.cycle - t0
    assert took > 3 * T, f"the miss took {took} cycles, not long enough to tell"
    assert not pm.log[0], (
        f"tile 0 left RUN {pm.log[0][0][0] - t0} cycles into a miss of {took} "
        f"cycles: the policy counted while a request was in flight")
    delay.clear()
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    drv.assert_clean()
    _fold(pm)


@cocotb.test()
async def test_policy_request_during_the_flush(dut):
    """A full L1 times out, starts to flush, and the core comes back."""
    T = 100
    drv, delay, probe, pm = await _setup(dut, timeouts=(T, 0, 0, 0))
    lines = all_lines()
    for k, a in enumerate(lines):
        # the L1 must not time out between two of these
        await sc.do_op(drv, 0, OP_ST, a, wdata=0x5000 + k, probe=probe)
    assert not pm.log[0]
    await until_state(dut, drv, pm, 0, pw.FLUSH, probe)
    await ru.tick(dut, drv, probe, n=300)
    assert pm.state[0] == pw.FLUSH, "the flush was over before the request"
    mark = len(pm.log[0])
    assert await sc.do_op(drv, 0, OP_LD, lines[100], probe=probe) == 0x5000 + 100
    after = [s for _, s in pm.log[0][mark:]]
    assert after[:1] == [pw.RUN], (
        f"a request in FLUSH should go back to RUN, went "
        f"{[pw.STATE_NAMES[s] for s in after]}")

    # left alone it times out again and this time gets all the way down
    await until_state(dut, drv, pm, 0, pw.OFF, probe, max_cycles=20000)
    for k, a in enumerate(lines):
        if k % 8 == 0:
            assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == 0x5000 + k
    drv.assert_clean()
    _fold(pm)


# --------------------------------------------------------------------- stress

def footprint(lines):
    addrs = []
    while len(addrs) < lines * 2:
        n = len(addrs) // 2
        base = ru.addr_of(bank=n % NUM_TILES, set_=(n // NUM_TILES) % 64,
                          tag=n // (NUM_TILES * 64))
        addrs.extend([base, base + 8])
    return addrs


async def _stress(dut, seed, addrs, target, timeouts, sw_delay=2, hold=True,
                  mshr_bound=MSHR_TO, tbe_bound=TBE_TO, max_cycles=6_000_000):
    """Random requests; the tiles sleep by themselves.

    `timeouts` is a list of choices per tile; each tile's timeout is drawn
    again from its list every few thousand cycles, so it also changes while
    the tile counts and while it sleeps. A tile that can sleep gets its
    requests in bursts with idle gaps of 5 to 5000 cycles between them; a
    tile that cannot is busy all the time.
    """
    drv, delay, probe, pm = await _setup(dut, seed=seed, sw_delay=sw_delay)
    rng = drv.rng
    gauge = LivenessGauge(dut, every=4, mshr_bound=mshr_bound, tbe_bound=tbe_bound)
    pm.gauge = gauge
    checker = SwmrChecker(dut, sorted({sc.set_of(a) for a in addrs}))
    dut.dbg_set_i.value = checker.current_set()
    now = [rng.choice(timeouts[t]) for t in range(NUM_TILES)]
    set_timeouts(dut, now)

    bursty = [any(timeouts[t]) for t in range(NUM_TILES)]
    busy_until = [rng.randrange(50, 400) for _ in range(NUM_TILES)]
    idle_until = [0] * NUM_TILES
    cyc = 0
    while drv.completed < target and cyc < max_cycles:
        active = []
        for t in range(NUM_TILES):
            if not bursty[t]:
                active.append(t)
                continue
            if cyc >= busy_until[t]:
                # the burst is over: a gap, then the next burst
                gap = rng.choice((rng.randrange(5, 60), rng.randrange(100, 900),
                                  rng.randrange(1000, 5000)))
                idle_until[t] = cyc + gap
                busy_until[t] = idle_until[t] + rng.randrange(20, 600)
            if cyc >= idle_until[t]:
                active.append(t)
        if drv.outstanding() < 24 and active:
            drv.plan(addrs, store_prob=0.5, tiles=active)
        drv.drive()
        await step(dut)
        drv.cycle += 1
        cyc += 1
        drv._collect()
        probe.sample(drv.cycle)
        gauge.sample()
        checker.check(cyc)
        if drv.mismatches:
            break
        if cyc % 3000 == 0:
            now = [rng.choice(timeouts[t]) for t in range(NUM_TILES)]
            set_timeouts(dut, now)
        if hold and cyc % 700 == 0:
            for src in range(NUM_TILES):
                delay.set_vn0(src, rng.choice((0, 0, 2, 20, 90)))
                for vnet in (1, 2, 3):
                    delay.set(vnet, src, rng.choice((0, 0, 0, 3, 40)))

    delay.clear()
    set_timeouts(dut, [0] * NUM_TILES)
    for _ in range(20_000):
        if drv.outstanding() == 0:
            break
        drv.drive()
        await step(dut)
        drv.cycle += 1
        cyc += 1
        drv._collect()
        gauge.sample()
        checker.check(cyc)
    drv.assert_clean()
    checker.assert_clean()
    assert drv.completed >= target, (
        f"only {drv.completed} of {target} requests completed in {cyc} cycles")
    assert gauge.worst_mshr < mshr_bound, gauge.summary()
    assert gauge.worst_tbe < tbe_bound, gauge.summary()
    _fold(pm)
    return drv, pm, gauge, cyc, checker


@cocotb.test()
async def test_policy_stress(dut):
    """Bursty random traffic on all four tiles, each sleeping when it likes."""
    choices = [(0, 20, 100, 400, 1500)] * NUM_TILES
    drv, pm, gauge, cyc, checker = await _stress(
        dut, 0x7E57_0007, footprint(64), REQUESTS, choices)
    sleeps = pm.count(pw.SW_OFF, pw.OFF)
    aborts = sum(pm.count(a, pw.RUN) for a in (pw.QUIESCE, pw.FLUSH, pw.DRAIN))
    off = sum(pm.off_cycles) / (NUM_TILES * cyc)
    for t in range(NUM_TILES):
        assert pm.visits(t, pw.OFF) >= 5, f"tile {t} slept {pm.visits(t, pw.OFF)} times"
    assert aborts >= 20, f"only {aborts} sleeps were taken back on the way down"
    _STATS["stress"] = {"requests": drv.completed, "cycles": cyc, "sleeps": sleeps,
                        "aborted_on_the_way_down": aborts,
                        "share_of_time_out_of_run": round(off, 3),
                        "worst_mshr_age": gauge.worst_mshr,
                        "worst_tbe_age": gauge.worst_tbe}
    dut._log.info("%d requests in %d cycles, %d sleeps reached OFF, %d taken "
                  "back on the way down, L1s out of RUN %.0f%% of the time; "
                  "%s; %s; %s", drv.completed, cyc, sleeps, aborts, 100 * off,
                  checker.summary(), gauge.summary(), pm.summary())


@cocotb.test()
async def test_policy_others_do_not_wait_for_a_sleeper(dut):
    """Tile 0 sleeps all the time behind the slowest switch; the others are busy.

    No message is held back in this test, so the ages of the MSHRs and of the
    directory transactions are the design's own. They have to stay under the
    bounds the design ships with (1000 and 500 cycles), and they are compared
    with a run from the same seed in which tile 0 never sleeps.
    """
    out = {}
    for name, t0 in (("tile 0 never sleeps", (0,)), ("tile 0 sleeps", (30,))):
        choices = [t0, (0,), (0,), (0,)]
        drv, pm, gauge, cyc, checker = await _stress(
            dut, 0x7E57_0008, footprint(48), REQUESTS // 2, choices,
            sw_delay=255, hold=False, mshr_bound=RTL_MSHR_BOUND,
            tbe_bound=RTL_TBE_BOUND)
        out[name] = {"cycles": cyc, "requests": drv.completed,
                     "tile0_sleeps": pm.visits(0, pw.OFF),
                     "worst_mshr_age": gauge.worst_mshr,
                     "worst_tbe_age": gauge.worst_tbe}
        dut._log.info("%s: %d requests in %d cycles, tile 0 reached OFF %d "
                      "times; %s", name, drv.completed, cyc,
                      pm.visits(0, pw.OFF), gauge.summary())
    assert out["tile 0 never sleeps"]["tile0_sleeps"] == 0
    assert out["tile 0 sleeps"]["tile0_sleeps"] >= max(3, REQUESTS // 4000), out
    _STATS["liveness"] = dict(out, mshr_bound=RTL_MSHR_BOUND,
                              tbe_bound=RTL_TBE_BOUND, sw_delay=255)


# --------------------------------------------------------------------- report

@cocotb.test()
async def test_policy_coverage(dut):
    """What the tests above have to have seen."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive={}, rst_name="arst_n")
    assert _COV["slept"] == set(range(NUM_TILES)), (
        f"tiles that never slept by themselves: "
        f"{sorted(set(range(NUM_TILES)) - _COV['slept'])}")
    assert _COV["abort"] >= 20, _COV
    assert _COV["auto_sleeps"] >= 50, _COV
    assert _COV["woken_by_core"] >= 50, _COV
    out = SIM_DIR / "sleep_policy"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "stats.json", "w") as f:
        json.dump(_STATS, f, indent=1, sort_keys=True)
    dut._log.info("wrote %s; %s", out / "stats.json", _COV)


@pytest.mark.protocol
def test_sleep_policy():
    run(
        toplevel="system_top",
        test_module="test_sleep_policy",
        sources=_sources(),
        # the feature under test is built in whatever the environment says
        parameters={"MEM_LINES": MEM_LINES, "MEM_LAT": MEM_LAT, "ENABLE_E": 1,
                    "MSHR_TO": MSHR_TO, "TBE_TO": TBE_TO,
                    "CLK_GATE_EN": 1, "PWR_GATE_EN": 1},
    )
