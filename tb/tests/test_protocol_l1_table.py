"""Exhaustive check of the L1 coherence table.

Every (state, event) cell of l1_coh_fsm.sv is compared against the Python table
in models/tables.py. Filled cells must match; blank cells must raise `illegal`.
"""

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import Timer

from runner import RTL_DIR, run
from tbutil import u

L1 = RTL_DIR / "l1"

from models.tables import (A, ACTION_FIELDS, EVENT_NAMES, STALL,
                           STATE_NAMES, L1_TABLE as TABLE,
                           I, S, E, M, IS_D, IM_AD, IM_A, SM_AD,
                           SM_A, MI_A, EI_A, SI_A, II_A,
                           LOAD, STORE, EVICT, FWD_GETS,
                           FWD_GETM, INV, PUT_ACK, DATA_E,
                           DATA_A0, DATA_AGT0, DATA_OWNER,
                           INV_ACK)



def _decode_actions(word: int) -> set:
    """Unpack l1_action_t. First-declared field is the MSB."""
    n = len(ACTION_FIELDS)
    out = set()
    for i, name in enumerate(ACTION_FIELDS):
        bit = n - 1 - i
        if (word >> bit) & 1:
            out.add(name)
    return out


@cocotb.test()
async def test_every_cell_matches_the_table(dut):
    """All 13 x 12 cells, filled and blank alike."""
    checked = 0
    filled = 0
    blank = 0

    for st in range(13):
        for ev in range(12):
            dut.state_i.value = st
            dut.event_i.value = ev
            await Timer(1, "ns")

            acts = _decode_actions(u(dut.action_o))
            nxt = u(dut.next_state_o)
            key = (st, ev)
            where = f"{STATE_NAMES[st]} x {EVENT_NAMES[ev]}"

            if key in TABLE:
                want_next, want_acts = TABLE[key]
                assert "illegal" not in acts, (
                    f"{where}: RTL marks this cell illegal, "
                    f"expected {sorted(want_acts)}"
                )
                assert nxt == want_next, (
                    f"{where}: RTL goes to {STATE_NAMES[nxt]}, "
                    f"expected {STATE_NAMES[want_next]}"
                )
                assert acts == want_acts, (
                    f"{where}: RTL actions {sorted(acts)}, "
                    f"expected {sorted(want_acts)}"
                )
                filled += 1
            else:
                assert "illegal" in acts, (
                    f"{where}: blank cell, but the RTL handles it as "
                    f"{sorted(acts)} -> {STATE_NAMES[nxt]}"
                )
                blank += 1
            checked += 1

    dut._log.info(
        "L1 table: %d cells checked, %d defined, %d correctly blank",
        checked, filled, blank,
    )
    assert checked == 13 * 12


@cocotb.test()
async def test_the_four_load_bearing_arcs(dut):
    """Four arcs checked by name, in addition to the exhaustive test, so a
    failure says which protocol property broke."""
    async def cell(st, ev):
        dut.state_i.value = st
        dut.event_i.value = ev
        await Timer(1, "ns")
        return u(dut.next_state_o), _decode_actions(u(dut.action_o))

    nxt, acts = await cell(E, FWD_GETS)
    assert "send_data_dir" in acts and "send_data_req" in acts and nxt == S, (
        "E + Fwd-GetS must send data to both the requester and the directory: "
        "the directory cannot tell whether this core silently upgraded E->M"
    )

    nxt, acts = await cell(SM_AD, INV)
    assert acts == {"send_inv_ack"} and nxt == IM_AD, (
        "SM_AD + Inv must ack and fall back to IM_AD: the GetM sender waits "
        "for the ack, and this core now needs full data"
    )

    nxt, acts = await cell(IM_AD, INV_ACK)
    assert acts == {"ack_dec"} and nxt == IM_AD, (
        "IM_AD + Inv-Ack must decrement and stay: acks can arrive before the "
        "data, so the signed count goes negative"
    )

    nxt, acts = await cell(MI_A, FWD_GETM)
    assert nxt == II_A and "send_data_req" in acts, (
        "MI_A + Fwd-GetM must go to II_A: the PutM is still in flight and its "
        "Put-Ack is still owed"
    )

    dut._log.info("race arcs R1, R2, R3 and R6 are in the table")


@cocotb.test()
async def test_r8_forward_into_a_dead_mshr_is_impossible(dut):
    """R8: II_A + Fwd-* must be illegal. The directory removes a requester from
    the sharer list before sending its Put-Ack, so it cannot forward to a core
    already in II_A."""
    for ev, name in ((FWD_GETS, "Fwd-GetS"), (FWD_GETM, "Fwd-GetM")):
        dut.state_i.value = II_A
        dut.event_i.value = ev
        await Timer(1, "ns")
        acts = _decode_actions(u(dut.action_o))
        assert "illegal" in acts, (
            f"II_A + {name} is handled by the RTL; it must be illegal (the "
            f"directory would have sent a forward after a Put-Ack)"
        )
    dut._log.info("R8: forwards into II_A are marked impossible, as required")


@pytest.mark.protocol
def test_l1_table():
    run(
        toplevel="l1_coh_fsm",
        test_module="test_protocol_l1_table",
        sources=[L1 / "l1_coh_fsm.sv"],
    )
