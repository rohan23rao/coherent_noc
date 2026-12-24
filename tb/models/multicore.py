"""Four-core request driver and scoreboard.

By default at most one operation is outstanding per line across all cores, so
per-line order is issue order and every response is checked against the golden
memory. Different lines overlap freely.

Same-line races are left to the directed race tests, which bypass `plan()` and
issue operations with `expected` set to None, see `_collect`.
"""

import random
from collections import deque

from models.golden import GoldenMemory, line_addr
from tbutil import u

NUM_TILES = 4
OP_LD, OP_ST = 0, 1
NUM_TAGS = 16


class MultiCoreDriver:
    def __init__(self, dut, seed=0):
        self.dut = dut
        self.rng = random.Random(seed)
        self.gold = GoldenMemory()
        self.cycle = 0

        self.free_tags = [set(range(NUM_TAGS)) for _ in range(NUM_TILES)]
        self.expected = [dict() for _ in range(NUM_TILES)]
        self.ctx = [dict() for _ in range(NUM_TILES)]
        self.inflight_line = [dict() for _ in range(NUM_TILES)]
        self.busy_lines = set()

        self.pending = [set() for _ in range(NUM_TILES)]
        self.completed = 0
        self.mismatches = []
        self.offer = [None] * NUM_TILES

        # Racing mode: same-line concurrency is allowed, so the golden memory
        # has no defined answer for a single response. The remaining check is
        # that a load returns a value some core stored to that word, or the
        # initial zero. That catches dropped or misrouted data but not a wrong
        # ordering, which is left to the SWMR checker and the assertions.
        self.racing = False
        self.plausible = {}      # word address -> set of values ever stored
        self.load_meta = [dict() for _ in range(NUM_TILES)]

    def idle(self):
        d = self.dut
        d.core_req_valid_i.value = 0
        d.core_op_i.value = 0
        d.core_addr_i.value = 0
        d.core_wdata_i.value = 0
        d.core_be_i.value = 0
        d.core_tag_i.value = 0

    def _collect(self):
        d = self.dut
        valid = u(d.core_resp_valid_o)
        tags = u(d.core_resp_tag_o)
        data = u(d.core_resp_rdata_o)
        for t in range(NUM_TILES):
            if valid & (1 << t):
                tag = (tags >> (t * 4)) & 0xF
                got = (data >> (t * 32)) & 0xFFFFFFFF
                assert tag in self.pending[t], (
                    f"tile {t} responded with tag {tag} that was never issued"
                )
                self.pending[t].discard(tag)
                want = self.expected[t].pop(tag)
                where = self.ctx[t].pop(tag)
                ln = self.inflight_line[t].pop(tag)
                self.busy_lines.discard(ln)
                self.free_tags[t].add(tag)
                self.completed += 1
                addr = self.load_meta[t].pop(tag, None)
                if addr is not None:
                    ok = self.plausible.get(addr, {0})
                    if got not in ok:
                        self.mismatches.append(
                            f"tile {t} tag {tag}: LD {addr:#x} returned {got:#x}, "
                            f"which no core ever stored there "
                            f"({len(ok)} value(s) are possible) [{where}]")
                # `want is None`: no prediction for this response. The directed
                # race tests issue two same-line operations at once and check
                # the outcome afterwards from a quiesced machine.
                if want is not None and got != want:
                    self.mismatches.append(
                        f"tile {t} tag {tag}: got {got:#x}, golden says {want:#x} [{where}]"
                    )

    def plan(self, addrs, store_prob=0.45, tiles=None):
        """Choose one new operation per idle core.

        Default mode keeps per-line exclusivity, so the golden model's answer
        is defined. Racing mode lets several cores have operations in flight
        on one line, which is the only way to reach the transient-state
        forward arcs. `tiles` limits the cores that get a new operation.
        """
        for t in range(NUM_TILES):
            if tiles is not None and t not in tiles:
                continue
            if self.offer[t] is not None or not self.free_tags[t]:
                continue
            if self.racing:
                candidates = addrs
            else:
                candidates = [a for a in addrs
                              if line_addr(a) not in self.busy_lines]
            if not candidates:
                continue
            addr = self.rng.choice(candidates)
            ln = line_addr(addr)
            tag = min(self.free_tags[t])
            if self.rng.random() < store_prob:
                wdata = self.rng.randrange(1 << 32)
                # Full-word stores only in racing mode: a byte-enabled store's
                # result depends on what the line held before, which is
                # undefined when two cores race.
                be = 0xF if self.racing else self.rng.choice(
                    [0xF, 0xF, 0x3, 0x1, 0xC])
                ctx = f"ST {addr:#x} be={be:#x}"
                op = OP_ST
                if self.racing:
                    self.plausible.setdefault(addr, {0}).add(wdata)
                    want = None
                else:
                    want = self.gold.store(addr, wdata, be)
            else:
                wdata, be = 0, 0xF
                ctx = f"LD {addr:#x}"
                op = OP_LD
                if self.racing:
                    want = None
                    self.load_meta[t][tag] = addr
                else:
                    want = self.gold.load(addr)
            self.free_tags[t].discard(tag)
            self.busy_lines.add(ln)
            self.expected[t][tag] = want
            self.ctx[t][tag] = ctx
            self.inflight_line[t][tag] = ln
            self.offer[t] = (tag, op, addr, wdata, be)

    def drive(self):
        d = self.dut
        valid = 0
        op_w = addr_w = wdata_w = be_w = tag_w = 0
        ready = u(d.core_req_ready_o)
        for t in range(NUM_TILES):
            if self.offer[t] is None:
                continue
            tag, op, addr, wdata, be = self.offer[t]
            valid |= 1 << t
            op_w |= op << (t * 2)
            addr_w |= addr << (t * 32)
            wdata_w |= wdata << (t * 32)
            be_w |= be << (t * 4)
            tag_w |= tag << (t * 4)
            if ready & (1 << t):
                self.pending[t].add(tag)
                self.offer[t] = None
        d.core_req_valid_i.value = valid
        d.core_op_i.value = op_w
        d.core_addr_i.value = addr_w
        d.core_wdata_i.value = wdata_w
        d.core_be_i.value = be_w
        d.core_tag_i.value = tag_w

    def outstanding(self) -> int:
        return sum(len(p) for p in self.pending) + sum(
            1 for o in self.offer if o is not None
        )

    def assert_clean(self):
        assert not self.mismatches, (
            f"{len(self.mismatches)} value mismatch(es); first three:\n  "
            + "\n  ".join(self.mismatches[:3])
        )
