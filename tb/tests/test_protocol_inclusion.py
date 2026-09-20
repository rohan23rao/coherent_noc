"""Inclusion and back-invalidation.

The L2 is strictly inclusive: freeing a way first removes the line from every
L1 that holds it. If the victim is held in M (R9) the recall has to bring the
dirty data back. The recall reuses the Fwd-GetM arc at the cache, so the L1
needs no extra table entry.

Nine lines go into one L2 set of one bank: the index is addr[12:7] and the bank
is addr[6:5], so the stride is 2^13. Eight ways plus one forces the eviction.
"""

import cocotb
import pytest
from cocotb.clock import Clock

from models.coherence_checker import E, I, M, S, STATE_NAMES
from models.multicore import NUM_TILES, OP_LD, OP_ST, MultiCoreDriver
from models.net_delay import NetDelay
from models import scenarios as sc
from runner import RTL_DIR, lib, run
from tbutil import reset_dut, step, u

L1 = RTL_DIR / "l1"; L2 = RTL_DIR / "l2"; MEM = RTL_DIR / "mem"
NOC = RTL_DIR / "noc"; TILE = RTL_DIR / "tile"; TOP = RTL_DIR / "top"

MEM_LINES = 4096          # must span nine 8 KB strides
MEM_LAT = 8
L2_STRIDE = 1 << 13       # same L2 set, same bank
L2_WAYS = 8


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


async def _setup(dut, seed=0):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    drv = MultiCoreDriver(dut, seed=seed)
    drv.idle()
    dut.dbg_set_i.value = 0
    dut.dbg_dir_set_i.value = 0
    dut.dbg_dir_way_i.value = 0
    NetDelay(dut)
    await reset_dut(dut, drive={}, rst_name="arst_n")
    return drv


@cocotb.test()
async def test_r9_back_invalidation_hits_a_line_in_m(dut):
    """R9 over the network. Body shared with the race tests: models/scenarios.scenario_r9."""
    drv = await _setup(dut)
    dut._log.info("%s", await sc.scenario_r9(dut, drv, mem_lines=MEM_LINES))


@cocotb.test()
async def test_back_invalidation_of_a_shared_line(dut):
    """Back-invalidation of a line held in S: Inv to each sharer, no data."""
    drv = await _setup(dut)
    base = 0x0100
    a = base
    fillers = [base + (k + 1) * L2_STRIDE for k in range(L2_WAYS - 1)]
    trigger = base + L2_WAYS * L2_STRIDE
    dut.dbg_set_i.value = sc.set_of(a)

    # two tiles share A, so the recall has to invalidate both
    await sc.do_op(drv, 0, OP_LD, a)
    await sc.do_op(drv, 3, OP_LD, a)
    assert sc.state_of(dut, 0, a) == S and sc.state_of(dut, 3, a) == S

    for i, addr in enumerate(fillers):
        await sc.do_op(drv, 1 + (i % 2), OP_LD, addr)
    await sc.do_op(drv, 1, OP_LD, trigger)
    for _ in range(200):
        await step(dut)

    for t in (0, 3):
        st = sc.state_of(dut, t, a)
        assert st == I, (
            f"tile {t} still holds the shared line in {STATE_NAMES[st]} after "
            f"the L2 evicted it"
        )
    dut._log.info("shared line back-invalidated from both sharers")


@cocotb.test()
async def test_capacity_pressure_with_dirty_lines(dut):
    """Sustained pressure on one L2 set with stores from every core. Values are
    checked against the golden model, so a recall that drops data shows up."""
    drv = await _setup(dut, seed=0x9A9A)
    base = 0x0180
    addrs = [base + k * L2_STRIDE for k in range(12)]
    assert max(addrs) < MEM_LINES * 32

    for round_ in range(6):
        for i, addr in enumerate(addrs):
            tile = (i + round_) % NUM_TILES
            if (i + round_) % 3 == 0:
                await sc.do_op(drv, tile, OP_ST, addr,
                               wdata=0xC0DE0000 + round_ * 16 + i)
            else:
                await sc.do_op(drv, tile, OP_LD, addr)

    # read everything back from one core and check against golden
    for addr in addrs:
        got = await sc.do_op(drv, 0, OP_LD, addr)
        want = drv.gold.load(addr)
        assert got == want, (
            f"addr {addr:#x} read {got:#x}, golden says {want:#x}: store lost "
            f"across a back-invalidation"
        )
    drv.assert_clean()
    dut._log.info("%d ops over a 12-line footprint in one L2 set, all values intact",
                  drv.completed)


@pytest.mark.protocol
def test_inclusion():
    run(
        toplevel="system_top",
        test_module="test_protocol_inclusion",
        sources=_sources(),
        parameters={"MEM_LINES": MEM_LINES, "MEM_LAT": MEM_LAT, "ENABLE_E": 1},
    )
