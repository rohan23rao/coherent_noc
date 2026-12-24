"""Power gating of the L1: the sleep and wake sequence, and its ten races.

A tile's L1 is switched off by `sleep_req_i` and comes back on its core's next
request. While it has no supply the power model overwrites everything in it
with random values, so a test that passes did not depend on anything the L1
held, and nothing on the always-on side read its outputs.

Each race test first shows that its two events met (same cycle, or one inside
the other's window, read from the design), then checks the result.

All tests share one simulation so the coverage bins accumulate; the last test
fails on an empty bin.
"""

import json
import os

import cocotb
import cocotb.triggers
import pytest
from cocotb.clock import Clock

from models.coherence_checker import E, I, M, S, SwmrChecker
from models.multicore import NUM_TILES, OP_LD, OP_ST, MultiCoreDriver
from models.net_delay import NetDelay
from models import power as pw
from models.power import PowerModel
from models.probe import (ArcProbe, LivenessGauge, EV_FWD_GETM, EV_FWD_GETS,
                          EV_INV, EV_PUT_ACK, dir_of, l1_of)
from models import raceutil as ru
from models import scenarios as sc
from runner import RTL_DIR, SIM_DIR, lib, run
from tbutil import reset_dut, step, u

L1 = RTL_DIR / "l1"; L2 = RTL_DIR / "l2"; MEM = RTL_DIR / "mem"
NOC = RTL_DIR / "noc"; TILE = RTL_DIR / "tile"; TOP = RTL_DIR / "top"

MEM_LINES = 16384
MEM_LAT = 8
MI_A, EI_A, SI_A, II_A = 9, 10, 11, 12
MSG_RECALL, MSG_RECALL_INV = 12, 13
TBE_TO = 20000
MSHR_TO = 40000
REQUESTS = int(os.environ.get("STRESS_REQUESTS", 100_000))

# accumulated over every test in this module
_TRANSITIONS = {}
_FLUSH_STATES = set()
_SLEEPS = []
_RACES = set()
_REQ_STATES = set()
_STATS = {}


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


async def _setup(dut, seed=0, sw_delay=2, corrupt=True):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    drv = MultiCoreDriver(dut, seed=seed)
    drv.idle()
    dut.dbg_set_i.value = 0
    dut.dbg_dir_set_i.value = 0
    dut.dbg_dir_way_i.value = 0
    dut.sleep_req_i.value = 0
    dut.sw_delay_i.value = sw_delay
    delay = NetDelay(dut)
    await reset_dut(dut, drive={}, rst_name="arst_n")
    probe = ArcProbe(dut)
    pm = PowerModel(dut, seed=seed + 1, corrupt=corrupt)
    pm.attach(drv, probe)
    return drv, delay, probe, pm


def _fold(pm, race=None):
    """Keep what this test covered."""
    for k, n in pm.transitions.items():
        _TRANSITIONS[k] = _TRANSITIONS.get(k, 0) + n
    _FLUSH_STATES.update(pm.flush_states)
    _SLEEPS.extend(pm.sleep_lengths)
    if race:
        _RACES.add(race)


async def until_state(dut, drv, pm, tile, state, probe=None, max_cycles=8000):
    for _ in range(max_cycles):
        if pm.state[tile] == state:
            return
        await ru.tick(dut, drv, probe)
    raise AssertionError(
        f"tile {tile} never reached {pw.STATE_NAMES[state]}, it is in "
        f"{pw.STATE_NAMES[pm.state[tile]]}")


def path(pm, tile, start=0):
    return [s for _, s in pm.log[tile][start:]]


DOWN = [pw.QUIESCE, pw.FLUSH, pw.DRAIN, pw.CLK_OFF, pw.ISO_ON, pw.RST_ON,
        pw.SW_OFF, pw.OFF]
UP = [pw.SW_ON, pw.CLK_ON, pw.RST_OFF, pw.ISO_OFF, pw.RUN]


def names(states):
    return " ".join(pw.STATE_NAMES[s] for s in states)


def tile_of(dut, t):
    return dut.gen_tile[t].u_tile


def all_lines(bank_of=lambda k: k % NUM_TILES):
    """One address for each of the 128 lines an L1 can hold."""
    return [ru.addr_of(bank=bank_of(k), set_=k // 2, tag=1 + (k % 2))
            for k in range(128)]


# ---------------------------------------------------------------- sequence

@cocotb.test()
async def test_pg_sleep_and_wake_empty(dut):
    """An empty L1 goes off and comes back; every step in order, one at a time."""
    drv, delay, probe, pm = await _setup(dut)
    a = ru.addr_of(bank=2, set_=3, tag=1)
    await ru.tick(dut, drv, probe, n=4)

    t0 = drv.cycle
    pm.request_sleep(0)
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    assert path(pm, 0) == DOWN, f"power-down went {names(path(pm, 0))}"
    down = drv.cycle - t0
    flush = pm.last_entry(0, pw.DRAIN) - pm.last_entry(0, pw.FLUSH)

    # off: the core sees a cache that is not ready and says nothing
    scr = pm.corruptions
    for _ in range(60):
        await ru.tick(dut, drv, probe)
        assert not u(dut.core_req_ready_o) & 1, "an L1 without supply is ready"
        assert not u(dut.core_resp_valid_o) & 1, "an L1 without supply responds"
        assert u(dut.dbg_state_o) & 0xFF == 0, "state leaks through isolation"
    assert pm.corruptions > scr + 10, "the off L1 was not being overwritten"
    assert pm.state[0] == pw.OFF
    # the model is only worth something if it reaches every output
    still = sorted(set(pw.RAW_OUTPUTS) - pm.raw_moved[0])
    assert not still, (
        f"raw L1 outputs that never moved while the L1 was off: {still}; the "
        f"corruption model does not reach them, so their clamps are untested")

    mark = len(pm.log[0])
    t1 = drv.cycle
    tag = ru.issue(drv, 0, OP_LD, a, expect=drv.gold.load(a))
    await ru.wait_done(dut, drv, 0, tag, probe, what="load that wakes tile 0")
    assert path(pm, 0, mark)[:len(UP)] == UP, (
        f"power-up went {names(path(pm, 0, mark))}")
    wake = pm.last_entry(0, pw.RUN) - t1 - 1
    drv.assert_clean()

    # the request is done and sleep is still asked for: down again
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    pm.request_wake(0)
    await until_state(dut, drv, pm, 0, pw.RUN, probe)
    got = await sc.do_op(drv, 0, OP_LD, a, probe=probe)
    assert got == 0
    _STATS["empty"] = {"down_cycles": down, "flush_cycles": flush,
                       "wake_cycles": wake, "sw_delay": 2}
    dut._log.info("empty L1: %d cycles from the request to OFF (%d of them "
                  "the walk over 64 sets), %d cycles from the core's request "
                  "to RUN with a switch delay of 2; %s", down, flush, wake,
                  pm.summary())
    _fold(pm)


@cocotb.test()
async def test_pg_sleep_request_with_a_miss_in_flight(dut):
    """The sleep request comes while a miss waits for its data. The
    controller holds in QUIESCE until the response is out, then flushes the
    line the miss brought in."""
    drv, delay, probe, pm = await _setup(dut, seed=5)
    a = ru.addr_of(bank=3, set_=40, tag=2)
    val = 0x0A0B0C0D
    await sc.do_op(drv, 1, OP_ST, a, wdata=val, probe=probe)
    delay.set_vn2(1, 80)                    # the owner's data comes late
    tag = ru.issue(drv, 0, OP_LD, a, expect=val)
    await ru.wait_for(dut, drv, lambda: u(l1_of(dut, 0).mshr) != 0, probe,
                      what="tile 0's miss")
    pm.request_sleep(0)
    await ru.tick(dut, drv, probe, n=40)
    assert pm.state[0] == pw.QUIESCE and tag in drv.pending[0], (
        f"with a miss outstanding the controller is in "
        f"{pw.STATE_NAMES[pm.state[0]]}")
    delay.clear()
    await ru.wait_done(dut, drv, 0, tag, probe, what="the miss")
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    assert pm.visits(0, pw.FLUSH) == 1
    drv.assert_clean()
    assert await sc.do_op(drv, 2, OP_LD, a, probe=probe) == val
    _fold(pm)


async def _fill(drv, probe, tile, addrs, op, sharer=None):
    for k, a in enumerate(addrs):
        await sc.do_op(drv, tile, op, a + 4, wdata=0xA5000000 + k, probe=probe)
        if sharer is not None:
            await sc.do_op(drv, sharer, OP_LD, a + 4, probe=probe)


async def _flush_full(dut, kind):
    """Fill tile 0's L1 completely, switch it off, read everything elsewhere."""
    drv, delay, probe, pm = await _setup(dut, seed=3)
    addrs = all_lines()
    if kind == "M":
        await _fill(drv, probe, 0, addrs, OP_ST)
    elif kind == "E":
        await _fill(drv, probe, 0, addrs, OP_LD)
    else:
        # tile 1 holds each line too, so tile 0 keeps them in S
        await _fill(drv, probe, 0, addrs, OP_LD, sharer=1)
    want = {"M": M, "E": E, "S": S}[kind]
    held = 0
    for a in addrs:
        dut.dbg_set_i.value = sc.set_of(a)
        await ru.tick(dut, drv, probe)
        held += sc.state_of(dut, 0, a) == want
    assert held == 128, f"setup: tile 0 holds {held} of 128 lines in {kind}"

    t0 = drv.cycle
    pm.request_sleep(0)
    await until_state(dut, drv, pm, 0, pw.OFF, probe, max_cycles=40000)
    down = drv.cycle - t0
    flush = pm.last_entry(0, pw.DRAIN) - pm.last_entry(0, pw.FLUSH)
    drain = pm.last_entry(0, pw.CLK_OFF) - pm.last_entry(0, pw.DRAIN)
    assert pm.dir_checks == 1

    # nothing was lost: another tile reads every line
    for a in addrs:
        await sc.do_op(drv, 2, OP_LD, a + 4, probe=probe)
    assert pm.state[0] == pw.OFF, "reads by other tiles woke the L1"
    # and tile 0 itself, after waking into an empty cache
    t1 = drv.cycle
    await sc.do_op(drv, 0, OP_LD, addrs[5] + 4, probe=probe)
    refill_first = drv.cycle - t1
    for a in addrs[:16]:
        await sc.do_op(drv, 0, OP_LD, a + 4, probe=probe)
    drv.assert_clean()
    _STATS[f"full_{kind}"] = {"down_cycles": down, "flush_cycles": flush,
                              "drain_cycles": drain, "lines": 128,
                              "first_load_after_wake_cycles": refill_first}
    dut._log.info("L1 full of %s lines: %d cycles to OFF, %d flushing, %d "
                  "draining; the first load after waking took %d cycles; %s",
                  kind, down, flush, drain, refill_first, pm.summary())
    _fold(pm)


@cocotb.test()
async def test_pg_flush_full_of_dirty_lines(dut):
    """128 lines in M are written back before the supply goes."""
    await _flush_full(dut, "M")


@cocotb.test()
async def test_pg_flush_full_of_exclusive_lines(dut):
    """128 clean lines in E are given back with PutE."""
    await _flush_full(dut, "E")


@cocotb.test()
async def test_pg_flush_full_of_shared_lines(dut):
    """128 lines in S leave the sharer lists with PutS."""
    await _flush_full(dut, "S")


@cocotb.test()
async def test_pg_wake_latency_against_switch_delay(dut):
    """The switch acknowledge is a parameter of the model; sweep it."""
    out = {}
    for d in (0, 2, 8, 32, 128, 255):
        drv, delay, probe, pm = await _setup(dut, seed=d, sw_delay=d)
        a = ru.addr_of(bank=1, set_=7, tag=3)
        pm.request_sleep(0)
        await until_state(dut, drv, pm, 0, pw.OFF, probe)
        await ru.tick(dut, drv, probe, n=20)
        t1 = drv.cycle
        tag = ru.issue(drv, 0, OP_LD, a, expect=drv.gold.load(a))
        await until_state(dut, drv, pm, 0, pw.RUN, probe)
        to_run = drv.cycle - t1 - 1
        await ru.wait_done(dut, drv, 0, tag, probe, what="waking load")
        to_resp = drv.cycle - t1 - 1
        pm.request_wake(0)

        # the same load with the L1 awake and empty, for the difference
        b = ru.addr_of(bank=1, set_=9, tag=3)
        t2 = drv.cycle
        await sc.do_op(drv, 0, OP_LD, b, probe=probe)
        awake = drv.cycle - t2 - 1
        out[d] = {"wake_to_run_cycles": to_run, "wake_to_response_cycles": to_resp,
                  "same_miss_awake_cycles": awake}
        assert to_run == out[0]["wake_to_run_cycles"] + d, (
            f"switch delay {d}: {to_run} cycles from the request to RUN, "
            f"{out[0]['wake_to_run_cycles']} with no delay")
        _fold(pm)
    _STATS["wake_latency"] = out
    dut._log.info("wake latency by switch delay: %s", out)


# ------------------------------------------------------------------- races

def msg_type(sig):
    """msg_type is the top field of coh_msg_t."""
    return u(sig) >> (len(sig) - 5)


def forward_taken(dut, tile):
    """The message type of a forward handed to this tile's L1 this cycle."""
    tl = tile_of(dut, tile)
    if u(tl.l1_vn1_iv) and u(tl.l1_vn1_ir):
        return msg_type(tl.l1_vn1_im)
    return None


@cocotb.test()
async def test_p1_forward_meets_flush_eviction(dut):
    """P1. A Fwd-GetS reaches a line whose PutM the flush has just sent.

    The PutM is held in the network, so the bank still names tile 0 as the
    owner when tile 1's GetS arrives. Tile 0 answers from MI_A, as in R3, with
    its power controller in the middle of a shutdown.
    """
    drv, delay, probe, pm = await _setup(dut, seed=11)
    a = ru.addr_of(bank=3, set_=2, tag=1)
    val = 0x51EE9001
    dut.dbg_set_i.value = sc.set_of(a)
    await sc.do_op(drv, 0, OP_ST, a, wdata=val, probe=probe)
    assert sc.state_of(dut, 0, a) == M

    delay.set_vn0(0, 150)
    at = []
    pm.watchers.append(lambda: at.append((pm.state[0], drv.cycle))
                       if pm.state[0] not in pw.DARK and not at
                       and probe.saw_l1(0, MI_A, EV_FWD_GETS) else None)
    pm.request_sleep(0)
    await ru.wait_for(dut, drv,
                      lambda: ru.l1_state_in_mshr(dut, 0, a) == MI_A, probe,
                      what="the flush evicting tile 0's line")
    assert pm.state[0] == pw.FLUSH
    tag = ru.issue(drv, 1, OP_LD, a, expect=val)
    await ru.wait_done(dut, drv, 1, tag, probe, what="tile 1 load")
    delay.clear()
    await until_state(dut, drv, pm, 0, pw.OFF, probe)

    probe.require_l1(
        0, MI_A, EV_FWD_GETS,
        "the Fwd-GetS did not find the line in MI_A, so the forward never met "
        "the flush's eviction -- raise the hold on tile 0's VN0.")
    assert at and at[0][0] in (pw.FLUSH, pw.DRAIN), (
        f"the forward was served in power state {at}, not during the shutdown")
    drv.assert_clean()
    assert await sc.do_op(drv, 2, OP_LD, a, probe=probe) == val
    assert pm.state[0] == pw.OFF
    assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == val
    dut._log.info("P1: tile 0 answered a Fwd-GetS from MI_A in %s, cycle %d, "
                  "then switched off", pw.STATE_NAMES[at[0][0]], at[0][1])
    _fold(pm, "P1")


@cocotb.test()
async def test_p2_forward_in_the_last_cycle_before_the_clock_stops(dut):
    """P2. A forward is the last thing the L1 takes before its clock stops.

    Two clocks can stop. (a) The controller's: in DRAIN, with the flush done
    and one eviction waiting for its Put-Ack, a Fwd-GetM arrives. The L1 must
    serve it and the controller must wait. (b) The L1's own gate, in RUN: the
    forward is accepted in the cycle in which the L1 finishes its other work,
    the last cycle its clock would have run.
    """
    # ---- (a) the controller's clock stop ----
    drv, delay, probe, pm = await _setup(dut, seed=12)
    a = ru.addr_of(bank=3, set_=5, tag=1)
    v0, v1 = 0x0FF0A001, 0x0FF0B002
    await sc.do_op(drv, 0, OP_ST, a, wdata=v0, probe=probe)
    delay.set_vn0(0, 250)
    taken = []

    def watch():
        if forward_taken(dut, 0) == 9:          # MSG_FWD_GETM
            taken.append((pm.state[0], drv.cycle,
                          bin(u(tile_of(dut, 0).raw_dbg_mshr_valid)).count("1")))
    pm.watchers.append(watch)
    pm.request_sleep(0)
    await until_state(dut, drv, pm, 0, pw.DRAIN, probe)
    tag = ru.issue(drv, 1, OP_ST, a, wdata=v1, expect=drv.gold.store(a, v1))
    await ru.wait_done(dut, drv, 1, tag, probe, what="tile 1 store")
    delay.clear()
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    assert taken and taken[0][0] == pw.DRAIN and taken[0][2] == 1, (
        f"the Fwd-GetM was not taken in DRAIN with one eviction left: {taken}")
    probe.require_l1(0, MI_A, EV_FWD_GETM, "the forward did not find MI_A")
    stop = pm.last_entry(0, pw.CLK_OFF)
    assert stop > taken[0][1] + 2, (
        f"the clock stopped at cycle {stop}, the forward was taken at "
        f"{taken[0][1]}: the controller did not wait for it")
    drv.assert_clean()
    assert await sc.do_op(drv, 2, OP_LD, a, probe=probe) == v1
    dut._log.info("P2a: Fwd-GetM taken in DRAIN at cycle %d, clock stopped "
                  "at %d", taken[0][1], stop)
    _fold(pm)

    # ---- (b) the L1's own gate ----
    drv, delay, probe, pm = await _setup(dut, seed=13)
    l1 = l1_of(dut, 0)
    tl = tile_of(dut, 0)
    hit = []
    prev = {}

    def other_work():
        return (u(l1.head_valid_q) or u(l1.nx_valid_q) or u(l1.vn2_valid_q)
                or u(l1.fb_valid_q) or u(l1.s2_wr_q)
                or u(tl.raw_core_resp_valid) or u(tl.raw_vn0_valid)
                or u(tl.raw_vn2_valid) or u(tl.raw_dbg_mshr_valid))

    def watch2():
        now = {"hs": forward_taken(dut, 0) is not None, "busy": u(l1.busy),
               "work": bool(other_work()), "cycle": drv.cycle}
        # the forward went in at the last edge; nothing else is left now
        if prev.get("hs") and prev.get("work") and not now["work"]:
            hit.append(now["cycle"])
        prev.clear()
        prev.update(now)
    pm.watchers.append(watch2)

    found = None
    for k in range(0, 40):
        a = ru.addr_of(bank=2, set_=10, tag=1 + k)
        b = ru.addr_of(bank=1, set_=11, tag=1 + k)
        va, vb = 0xC10C0000 + k, 0xB00B0000 + k
        await sc.do_op(drv, 0, OP_ST, a, wdata=va, probe=probe)
        await sc.do_op(drv, 0, OP_ST, b, wdata=vb, probe=probe)
        await ru.tick(dut, drv, probe, n=8)
        hit.clear()
        t1 = ru.issue(drv, 1, OP_LD, a, expect=va)      # brings the forward
        await ru.tick(dut, drv, probe, n=k)
        t0 = ru.issue(drv, 0, OP_LD, b, expect=vb)      # a hit: two busy cycles
        await ru.wait_done(dut, drv, 0, t0, probe, what="tile 0 hit")
        await ru.wait_done(dut, drv, 1, t1, probe, what="tile 1 load")
        await ru.wait_quiet(dut, drv, probe)
        if hit:
            found = (k, hit[0])
            break
    assert found, (
        "no offset put the forward's handshake in the cycle in which the L1 "
        "finished its other work; the race was not created")
    drv.assert_clean()
    dut._log.info("P2b: with the core's hit %d cycles after the other tile's "
                  "load, the forward was accepted in the L1's last busy cycle "
                  "(cycle %d) and served", found[0], found[1])
    _fold(pm, "P2")


@cocotb.test()
async def test_p3_core_request_in_every_power_state(dut):
    """P3. A core request arrives in each of the 13 controller states.

    Up to DRAIN it aborts the shutdown and the lines not yet evicted are still
    there. From CLK_OFF on the sequence runs to OFF and straight back up.
    """
    lat = {}
    for target in range(13):
        drv, delay, probe, pm = await _setup(dut, seed=30 + target, sw_delay=3)
        lines = [ru.addr_of(bank=1 + (k % 3), set_=20 + k, tag=2)
                 for k in range(6)]
        for k, a in enumerate(lines):
            await sc.do_op(drv, 0, OP_ST, a, wdata=0x3000 + k, probe=probe)
        # slow Puts keep FLUSH and DRAIN open for more than a cycle
        delay.set_vn0(0, 60)
        up = target in (pw.SW_ON, pw.CLK_ON, pw.RST_OFF, pw.ISO_OFF)
        if target != pw.RUN:
            pm.request_sleep(0)
            await until_state(dut, drv, pm, 0, pw.OFF if up else target, probe)
            if up:
                pm.request_wake(0)
                await until_state(dut, drv, pm, 0, target, probe)
        assert pm.state[0] == target
        mark = len(pm.log[0])
        t0 = drv.cycle
        req = lines[2]
        tag = ru.issue(drv, 0, OP_LD, req, expect=0x3002)

        # the request is on the pins in this cycle, before the next edge
        seen = {}

        async def tick_and_look():
            drv.drive()
            await cocotb.triggers.Timer(2, "ns")
            seen["valid"] = u(dut.core_req_valid_i) & 1
            seen["state"] = pm.read_state(0)
            await step(dut)
            drv.cycle += 1
            drv._collect()
            probe.sample(drv.cycle)
        await tick_and_look()
        assert seen == {"valid": 1, "state": target}, (
            f"the request was not presented in {pw.STATE_NAMES[target]}: {seen}")
        _REQ_STATES.add(target)

        delay.clear()
        await ru.wait_done(dut, drv, 0, tag, probe, what="the waking request")
        lat[pw.STATE_NAMES[target]] = drv.cycle - t0 - 1
        after = path(pm, 0, mark)
        if target in (pw.QUIESCE, pw.FLUSH, pw.DRAIN):
            assert after[0] == pw.RUN, (
                f"a request in {pw.STATE_NAMES[target]} should abort to RUN, "
                f"went {names(after)}")
        elif target in (pw.CLK_OFF, pw.ISO_ON, pw.RST_ON, pw.SW_OFF, pw.OFF):
            rest = DOWN[DOWN.index(target) + 1:] + UP
            assert after[:len(rest)] == rest, (
                f"a request in {pw.STATE_NAMES[target]} should finish the "
                f"shutdown and come back, went {names(after)}")
        elif up:
            rest = UP[UP.index(target) + 1:]
            assert after[:len(rest)] == rest, f"went {names(after)}"
        pm.request_wake(0)
        await until_state(dut, drv, pm, 0, pw.RUN, probe)
        for k, a in enumerate(lines):
            assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == 0x3000 + k
        drv.assert_clean()
        _fold(pm)
    _STATS["request_latency_by_state"] = lat
    dut._log.info("P3: cycles from a core load to its response, by the power "
                  "state it arrived in: %s", lat)
    _RACES.add("P3")


@cocotb.test()
async def test_p4_output_queue_not_empty_in_drain(dut):
    """P4. The flush is done and every eviction retired, but responses the L1
    owes are still in its output queue. DRAIN must wait for them."""
    drv, delay, probe, pm = await _setup(dut, seed=14)
    a = ru.addr_of(bank=3, set_=1, tag=1)
    b = ru.addr_of(bank=2, set_=1, tag=2)
    vb, va = 0xB4B4B4B4, 0xA4A4A4A4
    await sc.do_op(drv, 0, OP_LD, a, probe=probe)
    await sc.do_op(drv, 1, OP_LD, a, probe=probe)        # A shared by 0 and 1
    await sc.do_op(drv, 0, OP_ST, b, wdata=vb, probe=probe)   # B dirty in 0
    tl = tile_of(dut, 0)

    # tile 0's responses leave one every 250 cycles
    delay.set_vn2(0, 250)
    ta = ru.issue(drv, 2, OP_ST, a, wdata=va, expect=drv.gold.store(a, va))
    await ru.wait_for(dut, drv, lambda: probe.saw_l1(0, S, EV_INV), probe,
                      what="the Inv at tile 0")
    tb = ru.issue(drv, 3, OP_LD, b, expect=vb)
    await ru.wait_for(dut, drv, lambda: probe.saw_l1(0, M, EV_FWD_GETS), probe,
                      what="the Fwd-GetS at tile 0")
    await ru.wait_for(dut, drv, lambda: u(tl.raw_vn2_valid) == 1, probe,
                      what="a response waiting in tile 0's output queue")

    stuck = []
    pm.watchers.append(
        lambda: stuck.append(drv.cycle)
        if (pm.state[0] == pw.DRAIN and u(tl.raw_vn2_valid)
            and u(tl.raw_dbg_mshr_valid) == 0 and u(tl.raw_flush_done))
        else None)
    pm.request_sleep(0)
    await ru.wait_for(dut, drv, lambda: len(stuck) > 20, probe,
                      what="DRAIN with only the output queue left")
    assert pm.state[0] == pw.DRAIN, (
        f"the controller left DRAIN with a response still queued, it is in "
        f"{pw.STATE_NAMES[pm.state[0]]}")
    delay.clear()
    await ru.wait_done(dut, drv, 2, ta, probe, what="tile 2 store")
    await ru.wait_done(dut, drv, 3, tb, probe, what="tile 3 load")
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    drv.assert_clean()
    assert await sc.do_op(drv, 1, OP_LD, a, probe=probe) == va
    assert await sc.do_op(drv, 1, OP_LD, b, probe=probe) == vb
    dut._log.info("P4: DRAIN held for %d cycles by responses in the L1's "
                  "output queue", len(stuck))
    _fold(pm, "P4")


@cocotb.test()
async def test_p5_two_tiles_flush_into_each_other(dut):
    """P5. Tiles 0 and 1 flush at once; each one's lines live in the other's
    bank, so each bank takes Puts from a cache that is shutting down while
    its own cache shuts down."""
    drv, delay, probe, pm = await _setup(dut, seed=15)
    mine = {0: [ru.addr_of(bank=1, set_=s, tag=1) for s in range(8)],
            1: [ru.addr_of(bank=0, set_=s, tag=2) for s in range(8)]}
    for t in (0, 1):
        for k, a in enumerate(mine[t]):
            await sc.do_op(drv, t, OP_ST, a, wdata=0x5500 + 16 * t + k,
                           probe=probe)
    both = []
    puts = {0: [], 1: []}
    last = {0: 0, 1: 0}

    def watch():
        if pm.state[0] == pw.FLUSH and pm.state[1] == pw.FLUSH:
            both.append(drv.cycle)
        for bank, other in ((1, 0), (0, 1)):
            n = sum(c for (t, _, ev), c in probe.dir_arcs.items()
                    if t == bank and ev in (4, 6))      # PutM, PutE from owner
            if n != last[bank]:
                last[bank] = n
                puts[bank].append((pm.state[bank], pm.state[other]))
    pm.watchers.append(watch)
    pm.request_sleep(0)
    pm.request_sleep(1)
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    await until_state(dut, drv, pm, 1, pw.OFF, probe)
    assert len(both) > 50, "tiles 0 and 1 were not flushing at the same time"
    for bank in (0, 1):
        during = [p for p in puts[bank]
                  if p[0] in (pw.FLUSH, pw.DRAIN) and p[1] in (pw.FLUSH, pw.DRAIN)]
        assert len(during) >= 4, (
            f"bank {bank} took {len(during)} Puts from the other tile while "
            f"both were shutting down: {puts[bank]}")
    assert pm.dir_checks == 2
    for t in (0, 1):
        for k, a in enumerate(mine[t]):
            got = await sc.do_op(drv, 2, OP_LD, a, probe=probe)
            assert got == 0x5500 + 16 * t + k
    drv.assert_clean()
    dut._log.info("P5: both tiles in FLUSH for %d cycles; bank 0 took %d and "
                  "bank 1 %d owner Puts meanwhile", len(both), len(puts[0]),
                  len(puts[1]))
    _fold(pm, "P5")


def through_flits(dut, router):
    """Flits arriving at a router from a neighbour and addressed elsewhere."""
    r = dut.u_noc.gen_router[router].u_router
    valid = u(r.flit_valid_i)
    width = len(r.flit_i) // 5
    word = u(r.flit_i)
    n = 0
    for p in range(4):                          # N E S W, not the local port
        if not (valid >> p) & 1:
            continue
        f = (word >> (p * width)) & ((1 << width) - 1)
        dst_x = (f >> (width - 6)) & 1
        dst_y = (f >> (width - 7)) & 1
        if (dst_x, dst_y) != (router % 2, router // 2):
            n += 1
    return n


@cocotb.test()
async def test_p6_sleeping_tile_keeps_its_bank_and_router(dut):
    """P6. Tile 0's L1 is off while bank 0 recalls a line from tile 1 and
    while messages between tiles 1 and 2 cross router 0."""
    drv, delay, probe, pm = await _setup(dut, seed=16)
    base = ru.addr_of(bank=0, set_=6, tag=1)
    fillers = [base + (k + 1) * ru.STRIDE_TAG for k in range(7)]
    trigger = base + 8 * ru.STRIDE_TAG
    val = 0x66AA0001
    for k in range(10):
        await sc.do_op(drv, 0, OP_ST, ru.addr_of(bank=1, set_=30 + k, tag=1),
                       wdata=0x6000 + k, probe=probe)
    await sc.do_op(drv, 1, OP_ST, base, wdata=val, probe=probe)
    for i, a in enumerate(fillers):
        await sc.do_op(drv, 2 + (i % 2), OP_LD, a, probe=probe)
    dut.dbg_set_i.value = sc.set_of(base)
    await ru.tick(dut, drv, probe)
    assert sc.state_of(dut, 1, base) == M

    recalled = []
    crossing = [0]
    r0 = probe.recalls

    def watch():
        if probe.recalls > r0 and not recalled:
            recalled.append(pm.state[0])
        if pm.state[0] == pw.OFF:
            crossing[0] += through_flits(dut, 0)
    pm.watchers.append(watch)
    pm.request_sleep(0)
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    # bank 0 has to evict tile 1's line to make room: a recall, from the bank
    # of the tile whose cache is off
    await sc.do_op(drv, 3, OP_LD, trigger, probe=probe)
    await ru.wait_for(dut, drv, lambda: bool(recalled), probe,
                      what="bank 0's recall reaching tile 1")
    # tile 1 to bank 2 goes through router 0: X first, then Y
    for k in range(6):
        await sc.do_op(drv, 1, OP_ST, ru.addr_of(bank=2, set_=40 + k, tag=3),
                       wdata=0x6100 + k, probe=probe)
    assert recalled == [pw.OFF], (
        f"the recall reached tile 1 with tile 0 in {recalled}, not OFF")
    assert crossing[0] >= 6, (
        f"only {crossing[0]} flits crossed router 0 while its tile's L1 was "
        f"off; each of the six requests is at least one")
    assert pm.state[0] == pw.OFF
    assert await sc.do_op(drv, 2, OP_LD, base, probe=probe) == val
    for k in range(10):
        a = ru.addr_of(bank=1, set_=30 + k, tag=1)
        assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == 0x6000 + k
    drv.assert_clean()
    dut._log.info("P6: bank 0 recalled a dirty line from tile 1 and %d flits "
                  "crossed router 0, all with tile 0's L1 off", crossing[0])
    _fold(pm, "P6")


@cocotb.test()
async def test_p7_recall_during_flush(dut):
    """P7. The L2 evicts a line the flushing L1 still holds dirty. The walker
    is stalled: both writeback buffer entries are taken by evictions whose
    PutM is held. The recall finds the line in M and takes it; the walker
    later finds that way empty."""
    drv, delay, probe, pm = await _setup(dut, seed=17)
    base = ru.addr_of(bank=3, set_=60, tag=1)
    fillers = [base + (k + 1) * ru.STRIDE_TAG for k in range(7)]
    trigger = base + 8 * ru.STRIDE_TAG
    val = 0x77EC0001
    await sc.do_op(drv, 0, OP_ST, base, wdata=val, probe=probe)
    for i, a in enumerate(fillers):
        await sc.do_op(drv, 1 + (i % 3), OP_LD, a, probe=probe)
    low = [ru.addr_of(bank=1, set_=k, tag=1) for k in range(6)]
    for k, a in enumerate(low):
        await sc.do_op(drv, 0, OP_ST, a, wdata=0x7000 + k, probe=probe)
    dut.dbg_set_i.value = sc.set_of(base)
    await ru.tick(dut, drv, probe)
    assert sc.state_of(dut, 0, base) == M

    delay.set_vn0(0, 200)
    seen = []

    def watch():
        if forward_taken(dut, 0) in (MSG_RECALL, MSG_RECALL_INV):
            seen.append((pm.state[0], sc.state_of(dut, 0, base)))
    pm.watchers.append(watch)
    pm.request_sleep(0)
    await ru.wait_for(
        dut, drv, lambda: pm.state[0] == pw.FLUSH
        and u(l1_of(dut, 0).wb_valid_q) == 3, probe,
        what="the walker stalled with both writeback entries in use")
    tag = ru.issue(drv, 1, OP_LD, trigger, expect=drv.gold.load(trigger))
    await ru.wait_for(dut, drv, lambda: bool(seen), probe,
                      what="the recall at tile 0")
    assert seen[0] == (pw.FLUSH, M), (
        f"the recall arrived in (power state, line state) {seen[0]}, wanted "
        f"FLUSH with the line still in M")
    delay.clear()
    await ru.wait_done(dut, drv, 1, tag, probe, what="the load that evicts")
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    drv.assert_clean()
    assert await sc.do_op(drv, 2, OP_LD, base, probe=probe) == val, (
        "the recalled dirty line lost its data")
    for k, a in enumerate(low):
        assert await sc.do_op(drv, 2, OP_LD, a, probe=probe) == 0x7000 + k
    dut._log.info("P7: recall taken in FLUSH with the line in M; the flush "
                  "finished and the data survived")
    _fold(pm, "P7")


@cocotb.test()
async def test_p8_wake_on_the_way_down_sleep_on_the_way_up(dut):
    """P8. The sleep request is withdrawn after the point of no return, and
    comes back while the L1 is powering up. Both sequences run to their end."""
    drv, delay, probe, pm = await _setup(dut, seed=18, sw_delay=4)
    a = ru.addr_of(bank=2, set_=12, tag=1)
    await sc.do_op(drv, 0, OP_ST, a, wdata=0x88000001, probe=probe)
    pm.request_sleep(0)
    await until_state(dut, drv, pm, 0, pw.ISO_ON, probe)
    pm.request_wake(0)                          # too late to abort
    await until_state(dut, drv, pm, 0, pw.CLK_ON, probe)
    pm.request_sleep(0)                         # the idle timer fires again
    await until_state(dut, drv, pm, 0, pw.OFF, probe)
    await ru.tick(dut, drv, probe, n=10)
    got = path(pm, 0)
    want = DOWN + UP + DOWN
    assert got == want, f"went {names(got)}"
    assert await sc.do_op(drv, 0, OP_LD, a, probe=probe) == 0x88000001
    drv.assert_clean()
    dut._log.info("P8: wake in ISO_ON ran on to OFF and back; sleep in CLK_ON "
                  "ran on to RUN and down again")
    _fold(pm, "P8")


@cocotb.test()
async def test_p9_all_four_sleep_and_wake_together(dut):
    """P9. Every L1 is off; four core requests arrive in one cycle."""
    drv, delay, probe, pm = await _setup(dut, seed=19)
    lines = {t: [ru.addr_of(bank=(t + 1 + k) % 4, set_=44 + k, tag=1 + t)
                 for k in range(4)] for t in range(NUM_TILES)}
    for t in range(NUM_TILES):
        for k, a in enumerate(lines[t]):
            await sc.do_op(drv, t, OP_ST, a, wdata=0x9000 + 16 * t + k,
                           probe=probe)
    for t in range(NUM_TILES):
        pm.request_sleep(t)
    for t in range(NUM_TILES):
        await until_state(dut, drv, pm, t, pw.OFF, probe)
    assert pm.dir_checks == 4
    await ru.tick(dut, drv, probe, n=30)
    assert all(pm.state[t] == pw.OFF for t in range(NUM_TILES))

    # two tiles ask for the same line, two store to lines the others owned
    y = lines[2][0]
    tags = [ru.issue(drv, 0, OP_LD, y, expect=0x9020),
            ru.issue(drv, 1, OP_LD, y, expect=0x9020),
            ru.issue(drv, 2, OP_ST, lines[0][1], wdata=0x99AA0002,
                     expect=drv.gold.store(lines[0][1], 0x99AA0002)),
            ru.issue(drv, 3, OP_ST, lines[1][1], wdata=0x99AA0003,
                     expect=drv.gold.store(lines[1][1], 0x99AA0003))]
    for t in range(NUM_TILES):
        await ru.wait_done(dut, drv, t, tags[t], probe, what=f"tile {t} wake")
    left = {pm.last_entry(t, pw.SW_ON) for t in range(NUM_TILES)}
    assert len(left) == 1, f"the tiles left OFF in different cycles: {left}"
    for t in range(NUM_TILES):
        pm.request_wake(t)
    await ru.wait_quiet(dut, drv, probe)
    for t in range(NUM_TILES):
        for k, a in enumerate(lines[t]):
            await sc.do_op(drv, (t + 2) % 4, OP_LD, a, probe=probe)
    drv.assert_clean()
    dut._log.info("P9: four L1s off, four requests in cycle %d, all served",
                  left.pop())
    _fold(pm, "P9")


@cocotb.test()
async def test_p10_forward_and_core_wake_a_stopped_clock(dut):
    """P10. The L1 clock is stopped. A Fwd-GetS and a store from the L1's own
    core, both for the same line, arrive in the same cycle."""
    drv, delay, probe, pm = await _setup(dut, seed=20)
    l1 = l1_of(dut, 0)
    tl = tile_of(dut, 0)
    a = ru.addr_of(bank=3, set_=17, tag=1)
    old, new = 0x10AA0001, 0x10AA0002
    await sc.do_op(drv, 0, OP_ST, a, wdata=old, probe=probe)
    await ru.tick(dut, drv, probe, n=12)
    drv.racing = True
    drv.plausible[a] = {old, new}

    t1 = ru.issue(drv, 1, OP_LD, a)
    drv.load_meta[1][t1] = a
    stopped = 0
    t0 = None
    proof = {}
    for _ in range(400):
        await ru.tick(dut, drv, probe)
        if u(tl.l1_vn1_iv):
            # the forward is on the wires now; the store goes out in the
            # same cycle
            assert stopped >= 3, (
                f"the L1 clock had been stopped for {stopped} cycles when "
                f"the forward arrived; it should have been idle")
            t0 = ru.issue(drv, 0, OP_ST, a, wdata=new)
            drv.drive()
            await cocotb.triggers.Timer(2, "ns")
            proof = {"fwd": u(tl.l1_vn1_iv), "core": u(dut.core_req_valid_i) & 1,
                     "clk_en": u(l1.clk_en)}
            await step(dut)
            drv.cycle += 1
            drv._collect()
            probe.sample(drv.cycle)
            break
        stopped = stopped + 1 if not u(l1.clk_en) else 0
    assert proof == {"fwd": 1, "core": 1, "clk_en": 1}, (
        f"forward and store did not meet at a stopped clock: {proof}")
    await ru.wait_done(dut, drv, 0, t0, probe, what="tile 0 store")
    await ru.wait_done(dut, drv, 1, t1, probe, what="tile 1 load")
    await ru.wait_quiet(dut, drv, probe)
    drv.assert_clean()
    drv.racing = False
    drv.gold.store(a, new)
    assert await sc.do_op(drv, 2, OP_LD, a, probe=probe) == new
    dut._log.info("P10: Fwd-GetS and the core's store reached a stopped L1 "
                  "in the same cycle; both were served")
    _fold(pm, "P10")


# ------------------------------------------------------------------ stress

def footprint(lines):
    addrs = []
    while len(addrs) < lines * 2:
        n = len(addrs) // 2
        base = ru.addr_of(bank=n % NUM_TILES, set_=(n // NUM_TILES) % 64,
                          tag=n // (NUM_TILES * 64))
        addrs.extend([base, base + 8])
    return addrs


async def _stress(dut, seed, addrs, target, max_cycles=6_000_000):
    """Random requests on all tiles with random sleep and wake.

    One operation per line at a time, so every response is checked against
    the golden memory. A tile that is asked to sleep usually gets no requests
    for a while; one time in four a request comes early and catches the
    controller wherever it is.
    """
    drv, delay, probe, pm = await _setup(dut, seed=seed)
    rng = drv.rng
    gauge = LivenessGauge(dut, every=8, mshr_bound=MSHR_TO, tbe_bound=TBE_TO)
    pm.gauge = gauge
    sets = sorted({sc.set_of(a) for a in addrs})
    checker = SwmrChecker(dut, sets)
    dut.dbg_set_i.value = checker.current_set()

    until = [rng.randrange(200, 2000) for _ in range(NUM_TILES)]   # next toggle
    quiet = [0] * NUM_TILES             # no requests for this tile before then
    cyc = 0
    while drv.completed < target and cyc < max_cycles:
        for t in range(NUM_TILES):
            if cyc < until[t]:
                continue
            if pm.sleep[t]:
                pm.request_wake(t)
                until[t] = cyc + rng.randrange(100, 3000)
            else:
                pm.request_sleep(t)
                span = rng.choice((rng.randrange(4, 40), rng.randrange(150, 900),
                                   rng.randrange(1500, 5000)))
                until[t] = cyc + span
                quiet[t] = cyc + (rng.randrange(0, 200) if rng.random() < 0.25
                                  else span)
        if drv.outstanding() < 24:
            drv.plan(addrs, store_prob=0.5,
                     tiles=[t for t in range(NUM_TILES) if cyc >= quiet[t]])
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
        if cyc % 700 == 0:
            for src in range(NUM_TILES):
                delay.set_vn0(src, rng.choice((0, 0, 2, 20, 90)))
                for vnet in (1, 2, 3):
                    delay.set(vnet, src, rng.choice((0, 0, 0, 3, 40)))

    delay.clear()
    for t in range(NUM_TILES):
        pm.request_wake(t)
    for _ in range(20_000):
        if drv.outstanding() == 0:
            break
        drv.drive()
        await step(dut)
        drv.cycle += 1
        cyc += 1
        drv._collect()
        checker.check(cyc)
    drv.assert_clean()
    checker.assert_clean()
    assert drv.completed >= target, (
        f"only {drv.completed} of {target} requests completed in {cyc} cycles")
    off = sum(pm.off_cycles) / (NUM_TILES * cyc)
    _fold(pm)
    return (f"{drv.completed} requests in {cyc} cycles, {len(pm.sleep_lengths)} "
            f"sleeps that reached OFF, L1s out of RUN {100 * off:.0f}% of the "
            f"time; {checker.summary()}; {gauge.summary()}; {pm.summary()}")


@cocotb.test()
async def test_pg_stress_16_lines(dut):
    """Few lines, so the tiles fight over them while they sleep and wake."""
    dut._log.info("16 lines with sleep and wake: %s",
                  await _stress(dut, 0x51EE0016, footprint(16), REQUESTS // 2))


@cocotb.test()
async def test_pg_stress_256_lines(dut):
    """Many lines, so an L1 has a lot to flush."""
    dut._log.info("256 lines with sleep and wake: %s",
                  await _stress(dut, 0x51EE0256, footprint(256), REQUESTS // 2))


# ---------------------------------------------------------------- coverage

# Line states a flush can never meet, with the reason.
UNREACHABLE_IN_FLUSH = {
    s: "a line waiting for data belongs to a core request, and the walker "
       "starts only after the last core request has retired"
    for s in ("IS_D", "IM_AD", "IM_A", "SM_AD", "SM_A")
}


@cocotb.test()
async def test_pg_coverage(dut):
    """Every bin filled by the tests above, or listed as unreachable."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive={}, rst_name="arst_n")
    empty = []
    for a, b in pw.TRANSITIONS:
        if not _TRANSITIONS.get((a, b)):
            empty.append(f"transition {pw.STATE_NAMES[a]} > {pw.STATE_NAMES[b]}")
    extra = set(_TRANSITIONS) - set(pw.TRANSITIONS)
    assert not extra, f"transitions that are not in the legal list: {extra}"
    for s in range(13):
        if s not in _REQ_STATES:
            empty.append(f"core request in {pw.STATE_NAMES[s]}")
    for s in pw.L1_STATES:
        if s in UNREACHABLE_IN_FLUSH:
            assert s not in _FLUSH_STATES, (
                f"a flush met a line in {s}, which is listed as unreachable")
        elif s not in _FLUSH_STATES:
            empty.append(f"line in {s} during a flush")
    for n in range(1, 11):
        if f"P{n}" not in _RACES:
            empty.append(f"race P{n}")
    for lo, hi in pw.SLEEP_BINS:
        if not any(lo <= n <= hi for n in _SLEEPS):
            empty.append(f"a sleep of {lo} to {hi} cycles in OFF")
    dut._log.info(
        "power coverage: %d of %d transitions, %d of 13 request states, "
        "flush met %s, races %s, %d sleeps (longest %d cycles); unreachable: %s",
        len(set(_TRANSITIONS) & set(pw.TRANSITIONS)), len(pw.TRANSITIONS),
        len(_REQ_STATES), sorted(_FLUSH_STATES), sorted(_RACES), len(_SLEEPS),
        max(_SLEEPS, default=0),
        "; ".join(f"{k}: {v}" for k, v in UNREACHABLE_IN_FLUSH.items()))
    assert not empty, f"{len(empty)} empty coverage bin(s): " + "; ".join(empty)


# ------------------------------------------------------------------ report

@cocotb.test()
async def test_pg_write_stats(dut):
    """Leave the measured cycle counts where the report picks them up."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive={}, rst_name="arst_n")
    out = SIM_DIR / "power_gating"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "stats.json", "w") as f:
        json.dump(_STATS, f, indent=1, sort_keys=True)
    dut._log.info("wrote %s", out / "stats.json")


@pytest.mark.protocol
def test_power_gating():
    run(
        toplevel="system_top",
        test_module="test_power_gating",
        sources=_sources(),
        # the feature under test is built in whatever the environment says;
        # P2 and P10 need the L1's own clock gate as well
        parameters={"MEM_LINES": MEM_LINES, "MEM_LAT": MEM_LAT, "ENABLE_E": 1,
                    "MSHR_TO": MSHR_TO, "TBE_TO": TBE_TO,
                    "CLK_GATE_EN": 1, "PWR_GATE_EN": 1},
    )
