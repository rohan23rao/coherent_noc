"""Power model for the L1 domains, and the checks that go with it.

The RTL has no supply. This stands in for it: while a tile's switch is open,
or closed but not yet acknowledged, every flop and array bit of that tile's
L1 is overwritten with random values, and again every few cycles so the raw
outputs keep moving. If anything on the always-on side read those outputs,
or if the L1 came back without a reset, a test would see it.

Also here:
  - the sleep request per tile,
  - a log of every power state transition, for the tests and for coverage,
  - the check that no directory entry names a tile whose L1 clock is about to
    stop.
"""

import random
import re
from pathlib import Path

from cocotb.handle import HierarchyObject

from models.multicore import NUM_TILES
from models.probe import dir_of, l1_of
from tbutil import u

(RUN, QUIESCE, FLUSH, DRAIN, CLK_OFF, ISO_ON, RST_ON, SW_OFF, OFF, SW_ON,
 CLK_ON, RST_OFF, ISO_OFF) = range(13)
STATE_NAMES = ["RUN", "QUIESCE", "FLUSH", "DRAIN", "CLK_OFF", "ISO_ON",
               "RST_ON", "SW_OFF", "OFF", "SW_ON", "CLK_ON", "RST_OFF",
               "ISO_OFF"]

# dir_meta_t, from the LSB: data_valid, owner[2], sharers[4], dir_state[3]
DIR_I, DIR_S, DIR_E, DIR_M, DIR_S_D = range(5)
L2_SETS, L2_WAYS = 64, 8

# every legal step of the controller
TRANSITIONS = (
    (RUN, QUIESCE), (QUIESCE, FLUSH), (QUIESCE, RUN), (FLUSH, DRAIN),
    (FLUSH, RUN), (DRAIN, CLK_OFF), (DRAIN, RUN), (CLK_OFF, ISO_ON),
    (ISO_ON, RST_ON), (RST_ON, SW_OFF), (SW_OFF, OFF), (OFF, SW_ON),
    (SW_ON, CLK_ON), (CLK_ON, RST_OFF), (RST_OFF, ISO_OFF), (ISO_OFF, RUN),
)
# from the first cycle without supply to the first clock edge after it is
# back, the L1 holds nothing a monitor should read
DARK = (SW_OFF, OFF, SW_ON, CLK_ON)

# coh_pkg::l1_state_e
L1_STATES = ["I", "S", "E", "M", "IS_D", "IM_AD", "IM_A", "SM_AD", "SM_A",
             "MI_A", "EI_A", "SI_A", "II_A"]
MSHR_ENTRIES, LINE_ADDR_W, L1_STATE_W = 4, 27, 4
# time spent in OFF, in cycles
SLEEP_BINS = ((1, 15), (16, 127), (128, 1023), (1024, 1 << 30))


def _leaves(obj, out):
    """Every scalar or vector handle below obj, arrays taken apart."""
    try:
        n = len(obj)
    except TypeError:
        n = None
    if hasattr(obj, "value") and not _is_array(obj):
        out.append(obj)
        return
    if n is not None:
        for i in obj.range if hasattr(obj, "range") else range(n):
            _leaves(obj[i], out)


def _is_array(obj):
    return type(obj).__name__ == "ArrayObject"


RTL = Path(__file__).resolve().parents[2] / "rtl"
# the outputs of u_l1 as the tile sees them, before isolation
RAW_OUTPUTS = ("raw_core_req_ready", "raw_core_resp_valid", "raw_core_resp_tag",
               "raw_core_resp_rdata", "raw_vn0_valid", "raw_vn0_msg",
               "raw_vn1_ready", "raw_vn2_ready", "raw_vn2_valid", "raw_vn2_msg",
               "raw_dbg_state", "raw_dbg_tag", "raw_dbg_mshr_valid",
               "raw_quiet", "raw_flush_done", "raw_idle")


def register_names():
    """Names of everything assigned with <= in the L1 and the library.

    Most registers end in _q, but not all: the L1's response to the core is
    a registered output. Taking the names from the RTL keeps this list from
    going stale.
    """
    names = set()
    for f in list((RTL / "l1").glob("*.sv")) + list((RTL / "lib").glob("*.sv")):
        for m in re.finditer(r"^\s*([A-Za-z_]\w*)(?:\[[^\]=]*\])*(?:\.\w+)?\s*<=",
                             f.read_text(), re.M):
            names.add(m.group(1))
    return names


def l1_state_handles(l1):
    """Handles of everything in an L1 that holds state."""
    out = []
    regs = register_names()

    def walk(node):
        for child in node:
            name = child._name.split(".")[-1]
            if isinstance(child, HierarchyObject):
                walk(child)
            elif name.endswith("_q") or name in regs:
                _leaves(child, out)

    walk(l1)
    return out


class PowerModel:
    def __init__(self, dut, seed=1, corrupt=True, every=4):
        self.dut = dut
        self.rng = random.Random(seed)
        self.corrupt = corrupt
        self.every = every
        self.sleep = [False] * NUM_TILES
        self.cycle = 0
        self.state = [RUN] * NUM_TILES
        self.entered = [0] * NUM_TILES          # cycle the state was entered
        self.transitions = {}                   # (from, to) -> count
        self.log = [[] for _ in range(NUM_TILES)]   # (cycle, state)
        self.off_cycles = [0] * NUM_TILES
        self.corruptions = 0
        self.dir_checks = 0
        self._handles = [None] * NUM_TILES
        self._unpowered = [False] * NUM_TILES
        self._l1 = [l1_of(dut, t) for t in range(NUM_TILES)]
        self.flush_states = set()               # L1 line states a flush met
        self.sleep_lengths = []                 # cycles in OFF, per sleep
        self.probe = None
        self.gauge = None
        self.watchers = []                      # called once per cycle
        # raw outputs of an L1 seen at more than one value while it was off
        self._raw = [[getattr(dut.gen_tile[t].u_tile, n) for n in RAW_OUTPUTS]
                     for t in range(NUM_TILES)]
        self._raw_last = [[None] * len(RAW_OUTPUTS) for _ in range(NUM_TILES)]
        self.raw_moved = [set() for _ in range(NUM_TILES)]
        self._apply()

    def attach(self, drv, probe=None, gauge=None):
        """Sample once per cycle, wherever the driver collects responses."""
        inner = drv._collect
        self.probe = probe
        self.gauge = gauge

        def collect():
            inner()
            self.sample()

        drv._collect = collect

    # ---- requests ----
    def _apply(self):
        self.dut.sleep_req_i.value = sum(1 << t for t in range(NUM_TILES)
                                         if self.sleep[t])

    def request_sleep(self, tile):
        self.sleep[tile] = True
        self._apply()

    def request_wake(self, tile):
        self.sleep[tile] = False
        self._apply()

    # ---- observation ----
    def read_state(self, tile):
        return (u(self.dut.pwr_state_o) >> (4 * tile)) & 0xF

    def powered(self, tile):
        node = self.dut.gen_tile[tile]
        return bool(u(node.u_sw.en_i)) and bool(u(node.u_sw.ack_o))

    def count(self, a, b):
        return self.transitions.get((a, b), 0)

    def visits(self, tile, state):
        return sum(1 for _, s in self.log[tile] if s == state)

    def last_entry(self, tile, state):
        hits = [c for c, s in self.log[tile] if s == state]
        return hits[-1] if hits else None

    # ---- every cycle ----
    def sample(self):
        self.cycle += 1
        for t in range(NUM_TILES):
            st = self.read_state(t)
            if st != self.state[t]:
                key = (self.state[t], st)
                self.transitions[key] = self.transitions.get(key, 0) + 1
                self.log[t].append((self.cycle, st))
                if st == CLK_OFF:
                    self.check_directories(t)
                if self.state[t] == OFF:
                    self.sleep_lengths.append(self.cycle - self.entered[t])
                self.state[t] = st
                self.entered[t] = self.cycle
            if st in (FLUSH, DRAIN):
                self._flush_cov(t)
            if st != RUN:
                self.off_cycles[t] += 1
            off = not self.powered(t)
            if off and self.corrupt:
                # all of it when the supply goes, then again now and then
                if not self._unpowered[t] or self.cycle % self.every == 0:
                    self.scramble(t)
            if off and self._unpowered[t]:
                for k, sig in enumerate(self._raw[t]):
                    v = u(sig)
                    if self._raw_last[t][k] not in (None, v):
                        self.raw_moved[t].add(RAW_OUTPUTS[k])
                    self._raw_last[t][k] = v
            elif not off:
                self._raw_last[t] = [None] * len(RAW_OUTPUTS)
            self._unpowered[t] = off
        dark = {t for t in range(NUM_TILES) if self.state[t] in DARK}
        if self.probe is not None:
            self.probe.skip = dark
        if self.gauge is not None:
            self.gauge.skip = dark
        for w in self.watchers:
            w()

    def _flush_cov(self, tile):
        """Which line states were in the cache while it was being flushed."""
        l1 = self._l1[tile]
        if u(l1.s1_flush_q) and u(l1.s1_valid_q):
            row = l1.row_state_q[0]             # ROW_S1
            for w in range(2):
                self.flush_states.add(L1_STATES[u(row[w])])
        raw = u(l1.mshr)
        width = len(l1.mshr) // MSHR_ENTRIES
        for i in range(MSHR_ENTRIES):
            ent = (raw >> (i * width)) & ((1 << width) - 1)
            if (ent >> (width - 1)) & 1:
                st = (ent >> (width - 1 - LINE_ADDR_W - L1_STATE_W)) & 0xF
                self.flush_states.add(L1_STATES[st])

    def scramble(self, tile):
        if self._handles[tile] is None:
            self._handles[tile] = l1_state_handles(l1_of(self.dut, tile))
        for h in self._handles[tile]:
            h.value = self.rng.getrandbits(len(h))
        self.corruptions += 1

    # ---- the flush left nothing behind ----
    def names(self, bank, tile):
        """Lines for which bank's directory still names tile.

        A sharer bit in S or S_D, or the owner field in E or M. The owner
        field means nothing in S and S_D: the table clears it on the way in.
        """
        l2 = dir_of(self.dut, bank).u_l2
        out = []
        for s in range(L2_SETS):
            for w in range(L2_WAYS):
                m = u(l2.meta_q[s][w])
                width = len(l2.meta_q[s][w])
                if not (m >> (width - 1)) & 1:
                    continue
                owner = (m >> 1) & 0x3
                sharers = (m >> 3) & 0xF
                st = (m >> 7) & 0x7
                held = ((st in (DIR_S, DIR_S_D) and (sharers >> tile) & 1)
                        or (st in (DIR_E, DIR_M) and owner == tile))
                if held:
                    out.append((bank, s, w, st))
        return out

    def check_directories(self, tile):
        self.dir_checks += 1
        left = []
        for b in range(NUM_TILES):
            left += self.names(b, tile)
        assert not left, (
            f"cycle {self.cycle}: tile {tile}'s L1 clock stops but "
            f"{len(left)} directory entr{'y' if len(left) == 1 else 'ies'} "
            f"still name it, first (bank, set, way, state): {left[:3]}")

    def summary(self):
        tr = ", ".join(f"{STATE_NAMES[a]}>{STATE_NAMES[b]} x{n}"
                       for (a, b), n in sorted(self.transitions.items()))
        return (f"power: {self.corruptions} scrambles, {self.dir_checks} "
                f"directory checks at clock-off; {tr}")
