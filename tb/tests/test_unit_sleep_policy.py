"""Unit test for rtl/pwr/sleep_policy.sv.

Random inputs, with a model of the block in Python checked on every cycle.
The run is done twice from the same seed, with the counter's clock gate
(CLK_GATE_EN = 1) and without it. Both have to agree with the model, so
they agree with each other on every cycle.

The gated run also counts the cycles in which the counter's clock gate was
open. In the part of the run where the core is busy and nothing is counted
the gate has to stay closed: that is what the gate is there for.
"""

import random

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import Timer

from runner import RTL_DIR, lib, run
from tbutil import reset_dut, step, u

W = 6                     # counter width in this test; 20 in the design
CYCLES = 60_000
BUSY_CYCLES = 2_000


class Model:
    """sleep_policy.sv, one call per clock edge."""

    def __init__(self):
        self.idle = 0
        self.expired = 0
        self.edges = 0        # edges the counter needs: a clear or a count

    def edge(self, timeout, core, quiet, run_):
        reached = timeout != 0 and self.idle >= timeout
        active = core or (run_ and not quiet)
        clear = active and self.idle != 0
        count = (not active) and run_ and (not reached) and timeout != 0
        self.expired = int(reached and not core)
        self.edges += int(clear or count)
        if clear:
            self.idle = 0
        elif count:
            self.idle += 1

    def sleep_req(self, force):
        return int(force or self.expired)


def gate_enable(dut):
    """The enable of the counter's clock gate; None in a build without it."""
    try:
        return u(dut.gen_clk_gate.u_clk_gate.en_i)
    except AttributeError:
        return None


async def drive_and_check(dut, model, timeout, force, core, quiet, run_):
    """One cycle. Returns the gate's enable for the edge of this cycle."""
    dut.timeout_i.value = timeout
    dut.force_i.value = force
    dut.core_req_valid_i.value = core
    dut.l1_quiet_i.value = quiet
    dut.l1_run_i.value = run_
    # the enable is combinational on the inputs: read it once they are in,
    # still in the high phase, before the latch opens
    await Timer(1, "ns")
    enable = gate_enable(dut)
    await step(dut)
    model.edge(timeout, core, quiet, run_)
    got, want = u(dut.sleep_req_o), model.sleep_req(force)
    assert got == want, (
        f"sleep_req_o is {got}, the model says {want} (timeout {timeout}, "
        f"count {model.idle})")
    assert u(dut.idle_q) == model.idle, (
        f"the count is {u(dut.idle_q)}, the model says {model.idle}")
    return enable


INPUTS = {"timeout_i": 0, "force_i": 0, "core_req_valid_i": 0,
          "l1_quiet_i": 1, "l1_run_i": 1}


@cocotb.test()
async def test_random_against_the_model(dut):
    """Random timeouts, requests, quiet and run, in runs of random length."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive=INPUTS)
    rng = random.Random(0x51EE9)
    model = Model()
    asked = 0
    timeout, core, quiet, run_, force = 0, 0, 1, 1, 0
    for cyc in range(CYCLES):
        # each input holds for a while; a timeout changes rarely
        if rng.random() < 0.002:
            timeout = rng.choice((0, 1, 2, 5, 17, 40, (1 << W) - 1))
        if rng.random() < 0.05:
            core = int(rng.random() < 0.3)
        if rng.random() < 0.05:
            quiet = int(rng.random() < 0.8)
        if rng.random() < 0.01:
            run_ = int(rng.random() < 0.8)
        if rng.random() < 0.002:
            force = int(rng.random() < 0.2)
        await drive_and_check(dut, model, timeout, force, core, quiet, run_)
        asked += model.expired
    assert asked > 500, f"the timeout was only reached in {asked} cycles"
    dut._log.info("%d cycles, the policy asked in %d of them", CYCLES, asked)


@cocotb.test()
async def test_busy_core_leaves_the_counter_alone(dut):
    """A busy core clears a count of 0 in every cycle. No clock for that."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive=INPUTS)
    rng = random.Random(0xB0B)
    model = Model()
    opened = 0
    for cyc in range(BUSY_CYCLES):
        # a request or a miss in flight, in every cycle; the timeout is set
        core = int(rng.random() < 0.4)
        g = await drive_and_check(dut, model, 40, 0, core, 0, 1)
        opened += g or 0
    assert model.edges == 0, "the model wanted an edge: the test is wrong"
    if gate_enable(dut) is None:
        dut._log.info("built without the gate; nothing to count")
        return
    assert opened == 0, (
        f"the counter's clock gate was open in {opened} of {BUSY_CYCLES} "
        f"cycles of a busy core")


@cocotb.test()
async def test_gate_opens_only_for_a_clear_or_a_count(dut):
    """Bursts and gaps: the gate is open exactly when the model needs an edge."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset_dut(dut, drive=INPUTS)
    rng = random.Random(0x6A7E)
    model = Model()
    opened = total = 0
    for burst in range(200):
        for _ in range(rng.randrange(1, 30)):
            core = int(rng.random() < 0.5)
            g = await drive_and_check(dut, model, 17, 0, core, 0, 1)
            opened += g or 0
            total += 1
        for _ in range(rng.randrange(1, 60)):
            g = await drive_and_check(dut, model, 17, 0, 0, 1, 1)
            opened += g or 0
            total += 1
    if gate_enable(dut) is None:
        dut._log.info("built without the gate; nothing to count")
        return
    assert opened == model.edges, (
        f"the gate was open in {opened} cycles, the model needed "
        f"{model.edges} edges")
    assert 0 < opened < total
    dut._log.info("gate open in %d of %d cycles", opened, total)


@pytest.mark.unit
@pytest.mark.parametrize("gate", [1, 0])
def test_unit_sleep_policy(gate):
    run(toplevel="sleep_policy", test_module="test_unit_sleep_policy",
        sources=[RTL_DIR / "pwr" / "sleep_policy.sv", lib("clk_gate")],
        parameters={"W": W, "CLK_GATE_EN": gate})
