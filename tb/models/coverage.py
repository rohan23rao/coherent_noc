"""Functional coverage for the stress run. report() lists the bins still empty.

  l1_arc    (L1 state x event); legal bins are the keys of
            `models.tables.L1_TABLE`
  dir_arc   (directory state x event), likewise
  mshr_occ  MSHR occupancy 0..4 per cache
  vc_occ    virtual-channel buffer occupancy 0..VC_DEPTH
  sharers   number of sharers recorded for a line, 0..4
  race      one bin per named race

Arcs are sampled every cycle, occupancy every `occ_every` cycles. Legal cells
that no message sequence can produce are listed in `DEFENSIVE` with the reason
and reported separately.
"""

from collections import Counter

from models.probe import (ArcProbe, DIR_EVENT_NAMES, DIR_STATE_NAMES,
                          L1_EVENT_NAMES, dir_of, l1_of)
from models.coherence_checker import STATE_NAMES
from models.tables import L1_TABLE, dir_table
from tbutil import u

NUM_TILES = 4
NUM_PORTS = 5
VCS_PER_PORT = 6
VC_DEPTH = 4
MSHR_ENTRIES = 4

# coh_pkg::l1_state_e
(L1_I, L1_S, L1_E, L1_M, L1_IS_D, L1_IM_AD, L1_IM_A, L1_SM_AD, L1_SM_A,
 L1_MI_A, L1_EI_A, L1_SI_A, L1_II_A) = range(13)

# coh_pkg::l1_event_e
(EV_LOAD, EV_STORE, EV_EVICT, EV_FWD_GETS, EV_FWD_GETM, EV_INV, EV_PUT_ACK,
 EV_DATA_E_DIR, EV_DATA_DIR_A0, EV_DATA_DIR_AGT0, EV_DATA_OWNER,
 EV_INV_ACK) = range(12)

# coh_pkg::dir_state_e / dir_event_e
DIR_I, DIR_S, DIR_E, DIR_M, DIR_S_D = range(5)
(DEV_GETS, DEV_GETM, DEV_PUTS_NOT_LAST, DEV_PUTS_LAST, DEV_PUTM_OWNER,
 DEV_PUTM_NON_OWNER, DEV_PUTE_OWNER, DEV_PUTE_NON_OWNER, DEV_DATA) = range(9)


# ---- unreachable legal cells, with the reason for each ----
# A blank table cell raises `illegal` and stops the simulation, so a cell is
# filled in unless the case is certainly impossible. The tables follow the
# protocol; these cells are ruled out earlier by the implementation.
_INV_NOT_A_SHARER = (
    "A cache in IM_AD or IM_A is not in the sharer vector: it came from I, or "
    "from SM_AD through the Inv that removed it. Inv only goes to sharers. "
    "The cell is a stall, so a change that left the vector set on GetM would "
    "show up as a retry.")

_NEVER_A_VICTIM = (
    "A line being fetched sits in the way its MSHR reserved, and reserved ways "
    "are left out of victim selection (`set_reserved` in l1_cache), so the "
    "Evict event is never generated for it.")

_EVICT_STATE_HIDDEN = (
    "An evicting line's state is in its MSHR and its way is already invalid, "
    "so a core request for it misses and the table sees I. The MSHR address "
    "check then blocks the request and it is retried.")

_NO_FORWARD_TO_AN_UPGRADER = (
    "Data-owner answers a forward. A cache in SM_AD holds a shared copy, so "
    "the directory is in S or S_D and answers the GetM itself with Data and an "
    "ack count. A forwarded copy can only arrive after an Inv has moved the "
    "cache to IM_AD.")

_EMPTY_VECTOR_IS_ALWAYS_LAST = (
    "PutS is split by `(sharers & ~requester) == 0`. In I, E and M the sharer "
    "vector is empty, so only the `last` variant can occur. `not last` is "
    "reachable in S and S_D and covered there.")

_AN_OWNER_IN_M_SENDS_PUTM = (
    "The directory reaches M by serving a GetM, which makes the requester the "
    "owner, and that owner is in M and evicts with PutM. A PutE that finds the "
    "directory in M comes from an earlier owner and is the non-owner variant, "
    "which is covered.")


# occupancy bins the structure cannot reach
_VC_HOLDS_ONE_PACKET = (
    "A VC is held by one packet until its tail's credit returns, so a VC "
    "buffer never holds flits of two packets. The longest packet is a head "
    "plus LINE_W/FLIT_PAYLOAD_W = 2 body flits, so three is the deepest a "
    "buffer gets. The fourth slot covers the credit round trip.")

DEFENSIVE_BINS = {
    ("vc_occ", VC_DEPTH): _VC_HOLDS_ONE_PACKET,
}


_OWNER_ONLY_IN_E_OR_M = (
    "is_owner is ((dir_state == DIR_E) || (dir_state == DIR_M)) && "
    "(owner == requester), so the owner variant of a Put cannot occur in any "
    "other state. In S_D the owner field is cleared and reads as tile 0; the "
    "state test keeps a stale Put from tile 0 from being taken as the "
    "owner's.")


DEFENSIVE = {
    # ---- cache ----
    ("l1", L1_IM_AD, EV_INV): _INV_NOT_A_SHARER,
    ("l1", L1_IM_A, EV_INV): _INV_NOT_A_SHARER,

    ("l1", L1_IS_D, EV_EVICT): _NEVER_A_VICTIM,
    ("l1", L1_IM_AD, EV_EVICT): _NEVER_A_VICTIM,
    ("l1", L1_IM_A, EV_EVICT): _NEVER_A_VICTIM,
    ("l1", L1_SM_AD, EV_EVICT): _NEVER_A_VICTIM,
    ("l1", L1_SM_A, EV_EVICT): _NEVER_A_VICTIM,

    ("l1", L1_MI_A, EV_LOAD): _EVICT_STATE_HIDDEN,
    ("l1", L1_MI_A, EV_STORE): _EVICT_STATE_HIDDEN,
    ("l1", L1_MI_A, EV_EVICT): _EVICT_STATE_HIDDEN,
    ("l1", L1_EI_A, EV_LOAD): _EVICT_STATE_HIDDEN,
    ("l1", L1_EI_A, EV_STORE): _EVICT_STATE_HIDDEN,
    ("l1", L1_EI_A, EV_EVICT): _EVICT_STATE_HIDDEN,
    ("l1", L1_SI_A, EV_LOAD): _EVICT_STATE_HIDDEN,
    ("l1", L1_SI_A, EV_STORE): _EVICT_STATE_HIDDEN,
    ("l1", L1_SI_A, EV_EVICT): _EVICT_STATE_HIDDEN,
    ("l1", L1_II_A, EV_LOAD): _EVICT_STATE_HIDDEN,
    ("l1", L1_II_A, EV_STORE): _EVICT_STATE_HIDDEN,
    ("l1", L1_II_A, EV_EVICT): _EVICT_STATE_HIDDEN,

    ("l1", L1_SM_AD, EV_DATA_OWNER): _NO_FORWARD_TO_AN_UPGRADER,

    # ---- directory ----
    ("dir", DIR_I, DEV_PUTS_NOT_LAST): _EMPTY_VECTOR_IS_ALWAYS_LAST,
    ("dir", DIR_E, DEV_PUTS_NOT_LAST): _EMPTY_VECTOR_IS_ALWAYS_LAST,
    ("dir", DIR_M, DEV_PUTS_NOT_LAST): _EMPTY_VECTOR_IS_ALWAYS_LAST,

    ("dir", DIR_M, DEV_PUTE_OWNER): _AN_OWNER_IN_M_SENDS_PUTM,

    ("dir", DIR_S_D, DEV_PUTM_OWNER): _OWNER_ONLY_IN_E_OR_M,
    ("dir", DIR_S_D, DEV_PUTE_OWNER): _OWNER_ONLY_IN_E_OR_M,
}


def _legal_l1() -> set:
    return set(L1_TABLE.keys())


def _legal_dir() -> set:
    return set(dir_table(True).keys())


class Coverage:
    """Accumulates bins across one or more runs in a single simulation."""

    def __init__(self, dut, occ_every: int = 4):
        self.dut = dut
        self.occ_every = occ_every
        self.probe = ArcProbe(dut)
        self.l1_hits = Counter()
        self.dir_hits = Counter()
        self.mshr_occ = Counter()
        self.vc_occ = Counter()
        self.sharers = Counter()
        self.race = Counter()
        self.cycles = 0
        self._n = 0

        self.mshr_valid = dut.dbg_mshr_valid_o
        self.dirs = [dir_of(dut, t) for t in range(NUM_TILES)]
        self.l1s = [l1_of(dut, t) for t in range(NUM_TILES)]
        # Local input port of each router (PORT_LOCAL = 4): where a tile's own
        # traffic enters the network, and where a blocked VN0 would sit next
        # to its VN1 and VN2 (race R12).
        self.vc_counts = []
        for r in range(NUM_TILES):
            iu = dut.u_noc.gen_router[r].u_router.gen_input_unit[4].u_input_unit
            for v in range(VCS_PER_PORT):
                self.vc_counts.append(iu.gen_vc_buf[v].u_vc_buf.count_q)

    # ---- sampling ----
    def sample(self, cycle: int | None = None):
        self.cycles += 1
        self._n += 1
        self.probe.sample(cycle)

        # Sharer counts and recalls come from the probe, which has already
        # read those signals this cycle; rereading them here would double the
        # simulator round trips.
        if self._n % self.occ_every == 0:
            mv = u(self.mshr_valid)
            for t in range(NUM_TILES):
                self.mshr_occ[bin((mv >> (t * MSHR_ENTRIES)) &
                                  ((1 << MSHR_ENTRIES) - 1)).count("1")] += 1
            for h in self.vc_counts:
                self.vc_occ[u(h)] += 1

    # ---- races ----
    def _fold_arcs(self):
        """Fold per-tile arcs into tile-independent bins: a cell is covered
        when any cache or any bank has seen it."""
        for (_, st, ev), n in self.probe.l1_arcs.items():
            self.l1_hits[(st, ev)] += n
        for (_, st, ev), n in self.probe.dir_arcs.items():
            self.dir_hits[(st, ev)] += n

    def _fold_races(self):
        p = self.probe
        def any_l1(st, ev):
            return sum(p.count_l1(t, st, ev) for t in range(NUM_TILES))
        def any_dir(st, ev):
            return sum(p.count_dir(t, st, ev) for t in range(NUM_TILES))

        self.race["R1"] += any_l1(L1_IM_AD, EV_INV_ACK)
        self.race["R2"] += any_l1(L1_SM_AD, EV_INV)
        self.race["R3"] += any_l1(L1_MI_A, EV_FWD_GETM)
        self.race["R4"] += (any_dir(DIR_M, DEV_PUTS_LAST) +
                            any_dir(DIR_M, DEV_PUTS_NOT_LAST))
        self.race["R5"] += sum(any_dir(st, DEV_PUTE_NON_OWNER) for st in range(5))
        self.race["R6"] += any_l1(L1_IM_AD, EV_FWD_GETM)
        self.race["R7"] += any_dir(DIR_S_D, DEV_GETS)
        self.race["R8"] += any_l1(L1_II_A, EV_PUT_ACK)  # II_A was reached
        # R9 is counted during sampling, from the recall message type.
        self.race["R10"] += any_dir(DIR_M, DEV_GETM)    # the line ping-ponged
        self.race["R11"] += any_dir(DIR_E, DEV_PUTM_OWNER)
        # A VC buffer holding a whole data packet means the channel is backed
        # up, which is the R12 condition. VC_DEPTH itself is unreachable (see
        # DEFENSIVE_BINS).
        self.race["R12"] += self.vc_occ.get(VC_DEPTH - 1, 0)

    # ---- reporting ----
    def report(self) -> tuple[str, list]:
        """Returns (printable report, list of uncovered reachable bins)."""
        self._fold_arcs()
        self.sharers += self.probe.sharers
        self.race["R9"] += self.probe.recalls
        self._fold_races()
        lines = []
        open_items = []

        def group(kind, name, legal, hits, fmt):
            covered = {b for b in legal if hits.get(b)}
            missing = sorted(legal - covered)
            defensive = [b for b in missing if (kind, b[0], b[1]) in DEFENSIVE]
            reachable = [b for b in missing if b not in defensive]
            lines.append(f"{name:<10} {len(covered):>4}/{len(legal):<4} covered"
                         + (f", {len(defensive)} uncovered by construction"
                            if defensive else ""))
            for b in reachable:
                lines.append(f"             UNCOVERED  {fmt(b)}")
                open_items.append((name, fmt(b)))
            for b in defensive:
                lines.append(f"             by construction: {fmt(b)}")
                lines.append(f"               {DEFENSIVE[(kind, b[0], b[1])]}")

        lines.append(f"functional coverage over {self.cycles} sampled cycles "
                     f"(arcs every cycle, occupancy every {self.occ_every})")
        group("l1", "l1_arc", _legal_l1(), self.l1_hits, _fmt_l1)
        group("dir", "dir_arc", _legal_dir(), self.dir_hits, _fmt_dir)

        for name, legal, hits in (
            ("mshr_occ", set(range(MSHR_ENTRIES + 1)), self.mshr_occ),
            ("vc_occ", set(range(VC_DEPTH + 1)), self.vc_occ),
            ("sharers", set(range(NUM_TILES + 1)), self.sharers),
        ):
            covered = {b for b in legal if hits.get(b)}
            missing = sorted(legal - covered)
            defensive = [b for b in missing if (name, b) in DEFENSIVE_BINS]
            lines.append(f"{name:<10} {len(covered):>4}/{len(legal):<4} covered"
                         + (f", {len(defensive)} uncovered by construction"
                            if defensive else "")
                         + f"   {dict(sorted(hits.items()))}")
            for b in missing:
                if b in defensive:
                    lines.append(f"             by construction: bin {b}")
                    lines.append(f"               {DEFENSIVE_BINS[(name, b)]}")
                else:
                    lines.append(f"             UNCOVERED  bin {b}")
                    open_items.append((name, str(b)))

        races = [f"R{i}" for i in range(1, 13)]
        missing = [r for r in races if not self.race.get(r)]
        lines.append(f"{'race':<10} {len(races) - len(missing):>4}/{len(races):<4} "
                     f"covered   " +
                     " ".join(f"{r}:{self.race.get(r, 0)}" for r in races))
        for r in missing:
            lines.append(f"             UNCOVERED  race {r}")
            open_items.append(("race", r))

        return "\n".join(lines), open_items


def _fmt_l1(b) -> str:
    return f"L1 {STATE_NAMES[b[0]]} + {L1_EVENT_NAMES[b[1]]}"


def _fmt_dir(b) -> str:
    return f"dir {DIR_STATE_NAMES[b[0]]} + {DIR_EVENT_NAMES[b[1]]}"
