"""Unit tests for rtl/lib/clk_gate.sv.

The gate must never shorten or split a clock pulse. The enable is free to
change at any time; the output may only move when the input clock moves.
"""

import random

import cocotb
import pytest
from cocotb.triggers import Timer, ValueChange

from runner import lib, run
from tbutil import u

PERIOD = 10          # ns; clk_i is high for the first half of each period
HALF = PERIOD // 2


class Bench:
    """Drives clk_i by hand and records every edge of clk_o with its time."""

    def __init__(self, dut):
        self.dut = dut
        self.now = 0                 # ns since the start of this test
        self.edges = []              # (time, new value of clk_o)
        dut.clk_i.value = 0
        dut.en_i.value = 0
        dut.test_en_i.value = 0

    async def start(self):
        await Timer(1, "ns")
        self.now = 0
        cocotb.start_soon(self._watch())

    async def _watch(self):
        while True:
            await ValueChange(self.dut.clk_o)
            self.edges.append((self.now, u(self.dut.clk_o)))

    async def cycle(self, changes=()):
        """One clock period: high for HALF, low for HALF.

        `changes` is a list of (offset in ns, signal name, value); offsets 1
        to HALF-1 fall in the high phase, HALF+1 to PERIOD-1 in the low phase.
        """
        by_time = {}
        for off, name, value in changes:
            assert off % HALF != 0, "a change on a clock edge tests nothing"
            by_time.setdefault(off, []).append((name, value))
        for off in range(PERIOD):
            if off == 0:
                self.dut.clk_i.value = 1
            elif off == HALF:
                self.dut.clk_i.value = 0
            for name, value in by_time.get(off, []):
                getattr(self.dut, name).value = value
            await Timer(1, "ns")
            self.now += 1

    def check_edges(self):
        """Every edge of clk_o sits on an edge of clk_i, and they alternate."""
        last = 0
        for t, v in self.edges:
            assert v != last, f"clk_o reported the same value twice at {t} ns"
            want = 0 if v == 1 else HALF
            assert t % PERIOD == want, (
                f"clk_o went to {v} at {t} ns, {t % PERIOD} ns into the "
                f"period: not on an edge of clk_i")
            last = v

    def pulses(self):
        """Start times of the pulses on clk_o, in periods."""
        return [t // PERIOD for t, v in self.edges if v == 1]


@cocotb.test()
async def test_enable_low_phase(dut):
    """An enable set while the clock is low gates the next pulse on or off."""
    b = Bench(dut)
    await b.start()
    await b.cycle()                                   # 0: disabled
    await b.cycle([(HALF + 2, "en_i", 1)])            # 1: enable set while low
    await b.cycle()                                   # 2: pulse
    await b.cycle([(HALF + 2, "en_i", 0)])            # 3: pulse, then cleared
    await b.cycle()                                   # 4: no pulse
    await b.cycle()
    b.check_edges()
    assert b.pulses() == [2, 3], f"pulses in periods {b.pulses()}, expected [2, 3]"


@cocotb.test()
async def test_enable_rising_while_high_gives_no_partial_pulse(dut):
    """Enable rising in the high phase must not start a pulse part way."""
    b = Bench(dut)
    await b.start()
    await b.cycle()
    await b.cycle([(2, "en_i", 1)])       # 1: rises 2 ns into the high phase
    await b.cycle()                       # 2: first full pulse
    await b.cycle()
    b.check_edges()
    assert b.pulses() == [2, 3], f"pulses in periods {b.pulses()}, expected [2, 3]"


@cocotb.test()
async def test_enable_falling_while_high_does_not_cut_the_pulse(dut):
    """Enable falling in the high phase must not shorten the pulse."""
    b = Bench(dut)
    await b.start()
    await b.cycle([(HALF + 1, "en_i", 1)])
    await b.cycle([(2, "en_i", 0)])       # 1: pulse; enable drops 2 ns in
    await b.cycle()                       # 2: no pulse
    await b.cycle()
    b.check_edges()
    assert b.pulses() == [1], f"pulses in periods {b.pulses()}, expected [1]"
    rise = [t for t, v in b.edges if v == 1][0]
    fall = [t for t, v in b.edges if v == 0][0]
    assert fall - rise == HALF, f"pulse was {fall - rise} ns wide, not {HALF}"


@cocotb.test()
async def test_enable_pulse_inside_high_phase_is_ignored(dut):
    """An enable that rises and falls inside one high phase does nothing."""
    b = Bench(dut)
    await b.start()
    await b.cycle()
    await b.cycle([(1, "en_i", 1), (3, "en_i", 0)])
    await b.cycle()
    await b.cycle()
    b.check_edges()
    assert b.pulses() == [], f"pulses in periods {b.pulses()}, expected none"


@cocotb.test()
async def test_test_enable_turns_the_clock_on(dut):
    """test_en_i opens the gate whatever en_i says."""
    b = Bench(dut)
    await b.start()
    await b.cycle([(HALF + 1, "test_en_i", 1)])
    await b.cycle()
    await b.cycle([(HALF + 1, "test_en_i", 0)])
    await b.cycle()
    b.check_edges()
    assert b.pulses() == [1, 2], f"pulses in periods {b.pulses()}, expected [1, 2]"


@cocotb.test()
async def test_random_enables_never_glitch(dut):
    """Both enables change at random times for 4000 periods. clk_o has exactly
    the pulses a latch that is open in the low phase would let through, each
    one full width."""
    b = Bench(dut)
    await b.start()
    rng = random.Random(11)
    en = te = 0
    want = []
    for n in range(4000):
        changes = []
        # value each enable has at the end of the low phase of this period
        for off in sorted(rng.sample([o for o in range(1, PERIOD) if o != HALF],
                                     rng.randrange(0, 4))):
            if rng.random() < 0.8:
                en ^= 1
                changes.append((off, "en_i", en))
            else:
                te ^= 1
                changes.append((off, "test_en_i", te))
        await b.cycle(changes)
        if en or te:
            want.append(n + 1)
    await b.cycle()
    b.check_edges()
    got = b.pulses()
    assert got == [n for n in want if n <= 4000], (
        f"{len(got)} pulses, expected {len(want)}; first difference at "
        f"{next((x, y) for x, y in zip(got + [None], want + [None]) if x != y)}")
    assert 500 < len(got) < 3900, f"only {len(got)} pulses: the test is one-sided"


def test_clk_gate():
    run(toplevel="clk_gate", test_module="test_unit_clk_gate",
        sources=[lib("clk_gate")])
