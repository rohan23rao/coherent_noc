#!/usr/bin/env python3
"""Tables and plots for the README, from results/v*/.

    scripts/report.py            print the Markdown tables
    scripts/report.py --plots    also write docs/img/*.png

A block that an iteration did not touch was not synthesized again; its numbers
carry over from the last iteration that changed it.

v1 to v4 were synthesized with one yosys version and v5 onwards with a newer
one. The same RTL gives different netlists in the two, so v4 was synthesized
again with the newer one. That run is the row "v4*", and it is what v5 onwards
are compared with.

Power is stored per block at the period the activity was replayed at
(syn/power.py). The dynamic part is energy per cycle, so it is scaled here to
the one clock period all versions are quoted at; leakage is not scaled.
"""
import argparse
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCKS = [("l1_cache", "L1 cache"), ("dir_ctrl", "L2 + directory"),
          ("router", "router"), ("tile_nic", "NIC")]
# What power gating adds to a tile, always on. Counted in the tile's power
# and cells from the version that has them.
PWR_BLOCKS = [("pwr_ctrl", "power controller"), ("l1_iso", "isolation clamps"),
              ("sleep_policy", "sleep policy")]
STAGES = [("l1_request", "L1 request"), ("network_request", "network, request"),
          ("directory", "directory"), ("network_response", "network, response"),
          ("l1_fill", "L1 fill")]


# The versions the performance plots show. Later ones do not change a cycle
# count while the design is awake.
PERF = ("v1", "v2", "v3", "v4")
# The row for v4 synthesized with the newer yosys.
RESYNTH = "v4*"

# Clock period power is quoted at, ns: slower than the slowest block of every
# version at that corner, so each number is for a design that meets timing.
POWER_PERIOD = {("asap7", "tt"): 1.25, ("asap7", "ss"): 1.75,
                ("sky130", "tt"): 8.0}
WORKLOADS = [("all_idle", "all four cores idle"),
             ("one_active_other", "another core busy, this one idle"),
             ("one_active", "this core busy, the others idle"),
             ("busy_private", "all busy, 512 lines"),
             ("busy_shared", "all busy, 16 contended lines"),
             ("bursty", "bursts with idle gaps"),
             ("sleeper_owns", "idle owner serves another core's reads")]


def versions():
    v = [os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "results", "v*"))]
    return sorted(v, key=lambda s: int(s[1:]))


def load():
    """{version: {"bench": ..., "synth": {(block, pdk, corner): summary}}}"""
    out, carried, clamps = {}, {}, {}
    for v in versions():
        d = os.path.join(ROOT, "results", v)
        with open(os.path.join(d, "bench.json")) as f:
            bench = json.load(f)
        for p in glob.glob(os.path.join(d, "synth", "*.json")):
            block, pdk, corner = os.path.basename(p)[:-5].split(".")
            with open(p) as f:
                carried[(block, pdk, corner)] = dict(json.load(f), version=v)
        failed = set()
        fp = os.path.join(d, "synth", "FAILED")
        if os.path.exists(fp):
            failed = set(open(fp).read().split())
            for k in [k for k in carried if k[0] in failed]:
                del carried[k]
        # the clamps carry over like a block that was not synthesized again
        for p in glob.glob(os.path.join(d, "clamps.*.json")):
            with open(p) as f:
                clamps[os.path.basename(p).split(".")[1]] = json.load(f)
        extra = {}
        for name in ("sleep", "policy"):
            if os.path.exists(os.path.join(d, name + ".json")):
                with open(os.path.join(d, name + ".json")) as f:
                    extra[name] = json.load(f)
        out[v] = {"bench": bench, "synth": dict(carried), "failed": failed,
                  "clamps": dict(clamps), "sleep": extra.get("sleep"),
                  "policy": extra.get("policy")}
        # the same RTL with the yosys the later versions use: a row of its
        # own, and the starting point for what carries over from here
        again = glob.glob(os.path.join(d, "power", "synth", "*.json"))
        if again:
            carried = {}
            for p in again:
                block, pdk, corner = os.path.basename(p)[:-5].split(".")
                with open(p) as f:
                    carried[(block, pdk, corner)] = dict(json.load(f),
                                                         version=RESYNTH)
            out[RESYNTH] = {"bench": bench, "synth": dict(carried),
                            "failed": set(), "clamps": {}, "sleep": None,
                            "policy": None}
    return out


def load_power():
    """{version: {"blocks": {(block, pdk): record}, "workloads": {...}}}"""
    out = {}
    for v in versions():
        d = os.path.join(ROOT, "results", v, "power")
        files = [p for p in glob.glob(os.path.join(d, "*.json"))
                 if os.path.basename(p) != "workloads.json"]
        if not files:
            continue
        blocks = {}
        for p in files:
            block, pdk = os.path.basename(p)[:-5].split(".")
            with open(p) as f:
                blocks[(block, pdk)] = json.load(f)
        with open(os.path.join(d, "workloads.json")) as f:
            out[v] = {"blocks": blocks, "workloads": json.load(f)}
    return out


def power_parts(rec, corner, workload, period_ns):
    """Watts at period_ns for one block and workload, by part, or None.

    clock_seq is the flops, the clock gates and the clock net; comb is the
    logic between them; both are dynamic. leak is everything's leakage.
    """
    e = rec["corners"].get(corner, {}).get(workload)
    if e is None:
        return None
    k = rec["replay_period_ps"] / (period_ns * 1000.0)
    dyn = lambda g: e[g]["internal"] + e[g]["switching"]
    parts = {"clock_seq": k * (dyn("sequential") + dyn("clock")
                               + e["clock_net"]["power"]),
             "comb": k * (dyn("combinational") + dyn("macro")),
             "leak": e["total"]["leakage"]}
    parts["total"] = sum(parts.values())
    return parts


def tile_power(pv, pdk, corner, workload, period_ns, only=None, off=()):
    """The blocks of a tile added up (or the one named), by part.

    The four blocks, and the power controller and the clamps in a version
    that has them. A block named in off has no supply and counts as zero.
    """
    tot = {"clock_seq": 0.0, "comb": 0.0, "leak": 0.0, "total": 0.0}
    for blk, _ in BLOCKS + PWR_BLOCKS:
        if only and blk != only:
            continue
        rec = pv["blocks"].get((blk, pdk))
        if rec is None and (blk, _) in PWR_BLOCKS:
            continue
        parts = rec and power_parts(rec, corner, workload, period_ns)
        if parts is None:
            return None
        if blk in off:
            continue
        for k in tot:
            tot[k] += parts[k]
    return tot


def period(r, block, pdk="asap7", corner="tt"):
    s = r["synth"].get((block, pdk, "tt"))
    if s is None:
        return None
    return s["corners"].get(corner) if corner != "tt" else s["min_period_ns"]


def clock(r, pdk="asap7", corner="tt"):
    """The slowest block sets the clock. None if a block has no netlist."""
    ps = [period(r, b, pdk, corner) for b, _ in BLOCKS]
    return None if any(p is None for p in ps) else max(ps)


def fmt(x, nd=2, dash="n/a"):
    return dash if x is None else f"{x:.{nd}f}"


def label(v):
    return f"**{v}**"


def mw(x, nd=2):
    return "n/a" if x is None else f"{x * 1e3:.{nd}f}"


def power_summary_table(pw, pdk="asap7", corner="tt"):
    """One row per version: the tile and the L1 alone, idle and busy."""
    T = POWER_PERIOD[(pdk, corner)]
    print("| | tile, idle, mW | tile, busy, mW | L1 alone, idle, mW "
          "| L1 alone, busy, mW | tile energy per operation, busy, pJ |")
    print("|---|---|---|---|---|---|")
    for v in reversed(list(pw)):
        pv = pw[v]
        idle = tile_power(pv, pdk, corner, "all_idle", T)
        busy = tile_power(pv, pdk, corner, "busy_shared", T)
        l1i = tile_power(pv, pdk, corner, "all_idle", T, only="l1_cache")
        l1b = tile_power(pv, pdk, corner, "busy_shared", T, only="l1_cache")
        row = [label(v)] + [mw(x and x["total"]) for x in (idle, busy, l1i, l1b)]
        row.append(fmt(energy_per_op(pv, pdk, corner, "busy_shared", T), 1))
        print("| " + " | ".join(row) + " |")


def energy_per_op(pv, pdk, corner, workload, period_ns):
    """pJ the recorded tile spends per operation its own core completes."""
    p = tile_power(pv, pdk, corner, workload, period_ns)
    w = pv["workloads"][workload]
    ops = w.get("ops_by_tile", [0])[0]
    if p is None or not ops:
        return None
    return p["total"] * w["cycles"] * period_ns * 1e-9 / ops * 1e12


def power_workload_table(pw, v, pdk="asap7", corner="tt"):
    """One version, every workload: the tile by part, and the L1 alone."""
    T = POWER_PERIOD[(pdk, corner)]
    pv = pw[v]
    print("| workload | cycles | tile, mW | clock and flops, mW | logic, mW "
          "| leakage, uW | L1 alone, mW | pJ per operation |")
    print("|---|---|---|---|---|---|---|---|")
    for key, name in WORKLOADS:
        p = tile_power(pv, pdk, corner, key, T)
        if p is None:
            continue
        l1 = tile_power(pv, pdk, corner, key, T, only="l1_cache")
        e = energy_per_op(pv, pdk, corner, key, T)
        print(f"| {name} | {pv['workloads'][key]['cycles']:,} | {mw(p['total'])} "
              f"| {mw(p['clock_seq'])} | {mw(p['comb'], 3)} "
              f"| {p['leak'] * 1e6:.1f} | {mw(l1['total'])} | {fmt(e, 1, '')} |")


def power_block_table(pw, v, pdk="asap7", corner="tt"):
    """One version, by block, idle and busy."""
    T = POWER_PERIOD[(pdk, corner)]
    pv = pw[v]
    print("| block | idle, mW | busy, mW | busy: clock and flops | busy: logic "
          "| leakage, uW | share of busy tile |")
    print("|---|---|---|---|---|---|---|")
    tile = tile_power(pv, pdk, corner, "busy_shared", T)
    for blk, name in BLOCKS:
        i = tile_power(pv, pdk, corner, "all_idle", T, only=blk)
        b = tile_power(pv, pdk, corner, "busy_shared", T, only=blk)
        if i is None or b is None:
            continue
        print(f"| {name} | {mw(i['total'])} | {mw(b['total'])} "
              f"| {mw(b['clock_seq'])} | {mw(b['comb'], 3)} "
              f"| {b['leak'] * 1e6:.1f} | {100 * b['total'] / tile['total']:.0f}% |")
    print(f"| tile | {mw(tile_power(pv, pdk, corner, 'all_idle', T)['total'])} "
          f"| {mw(tile['total'])} | {mw(tile['clock_seq'])} "
          f"| {mw(tile['comb'], 3)} | {tile['leak'] * 1e6:.1f} | 100% |")


def annotation_range(pw, v, pdk="asap7"):
    """(lowest, highest) share of pins with simulated activity, two ways."""
    raw, net = [], []
    for (blk, p), rec in pw[v]["blocks"].items():
        if p != pdk:
            continue
        for c in rec["corners"].values():
            for e in c.values():
                raw.append(e["annotated"])
                net.append(e["pins_annotated"] / (e["pins_annotated"] + max(
                    0, e["pins"] - e["pins_annotated"] - e["pins_tied"])))
    return (min(raw), max(raw)), (min(net), max(net))


# The line-data arrays are black boxes with no power model. The only public
# ASAP7 memory model I found, FakeRAM2.0's fakeram7_64x256 as shipped in
# OpenROAD-flow-scripts (flow/platforms/asap7/lib/NLDM), has 1.345 pJ per clock
# edge and 128.9 uW leakage, and the same two numbers for every other size it
# ships, so they are placeholders. They are the top of the sweep; the other
# columns are 10 and 100 times lower.
ARRAY_ACCESS_PJ = (0.027, 0.27, 2.69)
ARRAY_LEAK_UW = (1.3, 13.0, 129.0)
ARRAYS = {"l1": 2, "l2": 8}             # 64 x 256 bit arrays per tile


def array_table(pw, v, pdk="asap7", corner="tt"):
    """What the arrays would add under three assumptions. Not a measurement."""
    T = POWER_PERIOD[(pdk, corner)]
    pv = pw[v]
    print("| workload | L1 accesses per 1000 cycles | L2 accesses per 1000 cycles "
          "| measured tile, mW | "
          + " | ".join(f"arrays at {e} pJ, {l} uW: mW"
                       for e, l in zip(ARRAY_ACCESS_PJ, ARRAY_LEAK_UW)) + " |")
    print("|---|---|---|---|---|---|---|")
    for key, name in WORKLOADS:
        w = pv["workloads"][key]
        if "array_accesses" not in w:
            continue
        p = tile_power(pv, pdk, corner, key, T)
        if p is None:
            continue
        n = {k: sum(w["array_accesses"][k].values()) for k in ARRAYS}
        cols = []
        for e, l in zip(ARRAY_ACCESS_PJ, ARRAY_LEAK_UW):
            dyn = sum(n.values()) * e * 1e-12 / (w["cycles"] * T * 1e-9)
            leak = sum(ARRAYS.values()) * l * 1e-6
            cols.append(f"{(dyn + leak) * 1e3:.3f}")
        print(f"| {name} | {1000 * n['l1'] / w['cycles']:.0f} "
              f"| {1000 * n['l2'] / w['cycles']:.0f} | {mw(p['total'])} | "
              + " | ".join(cols) + " |")


# One sleep and one wake, cut at the marks the workload records.
SLEEP_PHASES = [("filled", "sleep", "idle, 128 lines held"),
                ("sleep", "clk_off", "flush"),
                ("clk_off", "off", "clock off to supply off"),
                ("off", "wake", "off"),
                ("wake", "run", "wake to running"),
                ("run", "refilled", "the 128 lines read again"),
                ("refilled", "end", "idle, 128 lines held")]
AWAKE_PHASES = [("filled", "sleep", "idle, 128 lines held"),
                ("sleep", "wake", "idle, where the other run sleeps"),
                ("run", "refilled", "the 128 lines read again"),
                ("refilled", "end", "idle, 128 lines held")]
SLEEP_KINDS = [("dirty", "128 lines in M"), ("clean", "128 lines in E")]


def phase(pv, pdk, corner, workload, a, b, T):
    """(cycles, tile parts, L1 parts, array accesses) of one phase, or None.

    From supply off to the wake request the L1 has no supply and is counted
    as zero. The netlist cannot show that: it has no supply pins.
    """
    key = f"{workload}:{a}:{b}"
    off = ("l1_cache",) if (a, b) == ("off", "wake") else ()
    tile = tile_power(pv, pdk, corner, key, T, off=off)
    if tile is None:
        return None
    l1 = tile_power(pv, pdk, corner, key, T, only="l1_cache", off=off)
    w = pv["workloads"][workload]
    at = w["array_accesses_at"]
    n = sum(at[b][k][d] - at[a][k][d] for k in ARRAYS for d in ("read", "write"))
    return w["marks"][b] - w["marks"][a], tile, l1, n


def sleep_phase_table(pw, v, workload, phases, pdk="asap7", corner="tt"):
    """One run of a sleep workload, phase by phase."""
    T = POWER_PERIOD[(pdk, corner)]
    print("| phase | cycles | tile, mW | L1 alone, mW | tile energy, nJ |")
    print("|---|---|---|---|---|")
    for a, b, name in phases:
        ph = phase(pw[v], pdk, corner, workload, a, b, T)
        if ph is None:
            return False
        n, tile, l1, _ = ph
        print(f"| {name} | {n:,} | {mw(tile['total'], 3)} | {mw(l1['total'], 3)} "
              f"| {tile['total'] * n * T:.3f} |")
    return True


def break_even(pv, kind, pdk, corner, access_pj=0.0, leak_uw=0.0,
               idle_is_leakage=False):
    """Idle time after which sleeping uses less energy than staying awake.

    Two runs over the same gap, which starts at the sleep request and ends
    at the next core request, G cycles later. Both end when the slower one,
    the run that slept, has read its 128 lines again.

      slept:  flush, clock and supply off, off for the rest of the gap,
              supply and clock on, the lines read again (128 misses)
      awake:  idle for the gap, the lines read again (128 hits), idle until
              the other run has finished

    Each is a line in G. Returns the G where they cross, and the parts.
    access_pj and leak_uw add the arrays under an assumption: energy per
    access of an L1 or L2 array, and leakage of each of the L1's two arrays
    while the L1 has a supply. idle_is_leakage counts an idle L1 as its
    leakage alone, which is what one clock gate and a clock tree would
    leave of it.
    """
    T = POWER_PERIOD[(pdk, corner)]
    ph = {}
    for run, phases in (("sleep", SLEEP_PHASES), ("awake", AWAKE_PHASES)):
        for a, b, _ in phases:
            r = phase(pv, pdk, corner, f"{run}_{kind}", a, b, T)
            if r is None:
                return None
            ph[(run, a, b)] = r
    energy = lambda k: ph[k][1]["total"] * ph[k][0] * T * 1e-9 \
        + ph[k][3] * access_pj * 1e-12
    cycles = lambda k: ph[k][0]
    f, d = ("sleep", "sleep", "clk_off"), ("sleep", "clk_off", "off")
    u, rs = ("sleep", "wake", "run"), ("sleep", "run", "refilled")
    ra = ("awake", "run", "refilled")
    p_off = ph[("sleep", "off", "wake")][1]["total"]
    p_idle = ph[("awake", "sleep", "wake")][1]["total"]
    if idle_is_leakage:
        l1 = ph[("awake", "sleep", "wake")][2]
        p_idle -= l1["total"] - l1["leak"]
    x = ARRAYS["l1"] * leak_uw * 1e-6           # the L1's arrays, powered
    s = T * 1e-9                                # seconds per cycle
    transitions = energy(f) + energy(d) + energy(u)
    a_s = transitions + energy(rs) - p_off * s * (cycles(f) + cycles(d)) \
        + x * s * (cycles(f) + cycles(d) + cycles(u) + cycles(rs))
    b_s = p_off * s
    extra = cycles(u) + cycles(rs) - cycles(ra)
    a_a = energy(ra) + (p_idle + x) * s * extra
    b_a = (p_idle + x) * s
    g = (a_s - a_a) / (b_a - b_s) if b_a > b_s else None
    return {"cycles": g, "ns": g * T if g is not None else None,
            "flush_nj": energy(f) * 1e9, "down_nj": energy(d) * 1e9,
            "up_nj": energy(u) * 1e9, "refill_nj": energy(rs) * 1e9,
            "reread_nj": energy(ra) * 1e9,
            "cost_nj": (a_s - a_a) * 1e9,
            "saved_uw": (b_a - b_s) / s * 1e6,
            "flush_cycles": cycles(f), "down_cycles": cycles(d),
            "up_cycles": cycles(u), "refill_cycles": cycles(rs),
            "reread_cycles": cycles(ra), "extra_cycles": extra}


def break_even_table(pw, v, pdk="asap7", corner="tt"):
    """Break-even idle time, measured and under the array assumptions."""
    print("| lines | what is counted | energy to sleep and come back, nJ "
          "| saved while off, uW | break-even, cycles | break-even, us |")
    print("|---|---|---|---|---|---|")
    cases = [("standard cells, as measured", {}),
             ("standard cells, idle L1 counted as leakage only",
              {"idle_is_leakage": True})]
    # the array numbers are placeholders for a 7 nm memory and say nothing
    # about any other process
    for e, l in zip(ARRAY_ACCESS_PJ, ARRAY_LEAK_UW) if pdk == "asap7" else ():
        cases.append((f"as measured, plus arrays at {e} pJ per access, "
                      f"{l} uW each", {"access_pj": e, "leak_uw": l}))
    ok = False
    for kind, name in SLEEP_KINDS:
        for what, kw in cases:
            r = break_even(pw[v], kind, pdk, corner, **kw)
            if r is None:
                continue
            ok = True
            g = (f"{r['cycles']:,.0f} | {r['ns'] / 1000:,.0f}"
                 if r["cycles"] is not None else "never | never")
            print(f"| {name} | {what} | {r['cost_nj']:.2f} "
                  f"| {r['saved_uw']:.1f} | {g} |")
    return ok


# The burst workload under each sleep policy.
POLICY_RUNS = [("bursty", "never sleep"),
               ("bursty_t1k", "timeout, 1,000 cycles"),
               ("bursty_t5k", "timeout, 5,000 cycles"),
               ("bursty_t20k", "timeout, 20,000 cycles"),
               ("bursty_oracle", "oracle: off for the 100,000-cycle gap")]


def policy_energy(pv, pdk, corner, workload, T, access_pj=0.0, leak_uw=0.0):
    """Tile energy of a whole run in joules, with the L1 at zero while off.

    The replay cannot show an L1 without supply: the netlist has no supply
    pins and OpenSTA counts its leakage for the whole run. The L1's leakage
    is taken out for the cycles the controller spent in OFF. Its dynamic
    power needs no correction, the clock is stopped then.
    """
    w = pv["workloads"].get(workload)
    tile = tile_power(pv, pdk, corner, workload, T)
    if w is None or tile is None:
        return None
    l1 = tile_power(pv, pdk, corner, workload, T, only="l1_cache")
    off = w.get("power_states", {}).get("off_cycles", 0)
    sec = T * 1e-9
    e = tile["total"] * w["cycles"] * sec - l1["leak"] * off * sec
    n = sum(sum(w["array_accesses"][k].values()) for k in ARRAYS)
    e += n * access_pj * 1e-12
    e += leak_uw * 1e-6 * sec * (ARRAYS["l2"] * w["cycles"]
                                 + ARRAYS["l1"] * (w["cycles"] - off))
    return e


def burst_cycles(w):
    """Cycles the bursts took: from the start of each to its last response."""
    m = w["marks"]
    return sum(m[f"idle{i}"] - m[f"burst{i}"] for i in range(5))


def idle_l1_dynamic(pv, pdk, corner, T):
    """Watts an idle L1 uses behind its stopped clock, leakage left out.

    In this flow that is the clock pins of the copies of its clock gate. A
    flow with a clock tree would have one gate there. Taken from the same
    2,000 idle cycles the break-even time uses.
    """
    l1 = phase(pv, pdk, corner, "awake_dirty", "sleep", "wake", T)[2]
    return l1["total"] - l1["leak"]


def policy_table(pw, v, pdk="asap7", corner="tt", access_pj=0.0, leak_uw=0.0):
    """The burst workload under each policy: energy, time, and both.

    "Leakage only" adds back, for the cycles the L1 was off, what an idle L1
    uses besides leakage: the run as it would be if switching off saved the
    L1's leakage and nothing else.
    """
    pv, T = pw[v], POWER_PERIOD[(pdk, corner)]
    base = policy_energy(pv, pdk, corner, "bursty", T, access_pj, leak_uw)
    if base is None or "bursty_oracle" not in pv["workloads"]:
        return False
    base_t = burst_cycles(pv["workloads"]["bursty"])
    dyn = idle_l1_dynamic(pv, pdk, corner, T)
    print("| policy | sleeps | L1 off, share of the run | cycles for the bursts "
          "| slower by | tile energy, nJ | against never "
          "| against never, off saves leakage only "
          "| energy x delay, against never |")
    print("|---|---|---|---|---|---|---|---|---|")
    for key, name in POLICY_RUNS:
        e = policy_energy(pv, pdk, corner, key, T, access_pj, leak_uw)
        if e is None:
            continue
        w = pv["workloads"][key]
        ps = w.get("power_states", {})
        off = ps.get("off_cycles", 0)
        t = burst_cycles(w)
        e_leak = e + dyn * off * T * 1e-9
        print(f"| {name} | {ps.get('sleeps', 0)} "
              f"| {100 * off / w['cycles']:.0f}% "
              f"| {t:,} | {100 * (t / base_t - 1):+.1f}% | {e * 1e9:.1f} "
              f"| {100 * (e / base - 1):+.1f}% "
              f"| {100 * (e_leak / base - 1):+.1f}% "
              f"| {100 * (e * t / (base * base_t) - 1):+.1f}% |")
    return True


def policy_detail_table(pw, v):
    """What tile 0's L1 did around the longest gap, under each policy."""
    pv = pw[v]
    print("| policy | lines given back in the 100,000-cycle gap: S, E, M "
          "| last burst: misses | evictions | cycles | first response, cycles |")
    print("|---|---|---|---|---|---|")
    for key, name in POLICY_RUNS:
        w = pv["workloads"].get(key)
        if w is None or "l1_requests_at" not in w:
            continue
        at, m = w["l1_requests_at"], w["marks"]
        d = lambda a, b, k: at[b][k] - at[a][k]
        gap = [d("idle3", "burst4", k) for k in ("PutS", "PutE", "PutM")]
        miss = d("burst4", "idle4", "GetS") + d("burst4", "idle4", "GetM")
        evict = sum(d("burst4", "idle4", k) for k in ("PutS", "PutE", "PutM"))
        first = w["first_response_cycles"][4]
        print(f"| {name} | {gap[0]}, {gap[1]}, {gap[2]} | {miss} | {evict} "
              f"| {m['idle4'] - m['burst4']:,} | {first} |")


def policy_cost(pw, v, pdk="asap7", corner="tt"):
    """One sleep on the burst workload, in the terms of break_even().

    The oracle's run and the run that never sleeps differ by one sleep, over
    the longest gap. With the saving per cycle of gap taken from the
    break-even measurement, the difference of the two runs gives what that
    one sleep cost: energy(oracle) = energy(never) + cost - saved * gap.
    """
    pv, T = pw[v], POWER_PERIOD[(pdk, corner)]
    never = policy_energy(pv, pdk, corner, "bursty", T)
    oracle = policy_energy(pv, pdk, corner, "bursty_oracle", T)
    be = break_even(pv, "dirty", pdk, corner)
    if never is None or oracle is None or be is None:
        return None
    m = pv["workloads"]["bursty_oracle"]["marks"]
    gap = m["burst4"] - m["idle3"]
    s = T * 1e-9
    saved = be["saved_uw"] * 1e-6
    cost = oracle - never + saved * gap * s
    # the same if switching off saved the L1's leakage and nothing else
    off = pv["workloads"]["bursty_oracle"]["power_states"]["off_cycles"]
    dyn = idle_l1_dynamic(pv, pdk, corner, T)
    saved_l = saved - dyn
    cost_l = oracle + dyn * off * s - never + saved_l * gap * s
    return {"cost_nj": cost * 1e9, "saved_uw": be["saved_uw"],
            "cycles": cost / (saved * s), "gap": gap,
            "leak_saved_uw": saved_l * 1e6,
            "leak_cycles": cost_l / (saved_l * s)}


def policy_cost_table(pw, v):
    """One sleep on the burst workload against one sleep of a full L1."""
    print("| | full L1, 128 lines in M, read again by the same core "
          "| burst workload, the 100,000-cycle gap |")
    print("|---|---|---|")
    rows = [[], [], [], []]
    for pdk, corner, what in (("asap7", "tt", "typical"), ("asap7", "ss", "slow")):
        be = break_even(pw[v], "dirty", pdk, corner)
        bl = break_even(pw[v], "dirty", pdk, corner, idle_is_leakage=True)
        pc = policy_cost(pw, v, pdk, corner)
        if be is None or pc is None:
            continue
        rows[3].append(f"| break-even if off saves the L1's leakage only, "
                       f"{what} corner | {bl['cycles']:,.0f} cycles "
                       f"| {pc['leak_cycles']:,.0f} cycles |")
        rows[0].append(f"| energy of one sleep over staying awake, {what} corner "
                       f"| {be['cost_nj']:.1f} nJ | {pc['cost_nj']:.1f} nJ |")
        rows[1].append(f"| saved while off, {what} corner "
                       f"| {be['saved_uw']:.1f} uW | {pc['saved_uw']:.1f} uW |")
        rows[2].append(f"| break-even idle time, {what} corner "
                       f"| {be['cycles']:,.0f} cycles | {pc['cycles']:,.0f} cycles |")
    for group in rows:
        for r in group:
            print(r)


def policy_test_table(res, v):
    """What the policy test measured."""
    st = res[v].get("policy")
    if not st:
        return False
    t, lv, sx = st["timeout"], st["liveness"], st["stress"]
    print("| | |")
    print("|---|---|")
    print(f"| timeout {t['timeout_cycles']} cycles: idle cycles before the L1 "
          f"leaves `RUN` | {t['idle_cycles_before_quiesce']} |")
    print(f"| the request that wakes it waits for `RUN`, switch delay "
          f"{t['sw_delay']} | {t['wake_cycles']} cycles |")
    for k in ("tile 0 never sleeps", "tile 0 sleeps"):
        x = lv[k]
        print(f"| {k}, switch delay {lv['sw_delay']}: oldest miss, oldest "
              f"directory transaction | {x['worst_mshr_age']} and "
              f"{x['worst_tbe_age']} cycles, bounds {lv['mshr_bound']} and "
              f"{lv['tbe_bound']} |")
    print(f"| random run: requests, sleeps that reached `OFF`, taken back on "
          f"the way down | {sx['requests']:,}, {sx['sleeps']}, "
          f"{sx['aborted_on_the_way_down']} |")
    print(f"| random run: share of time the L1s were out of `RUN` "
          f"| {100 * sx['share_of_time_out_of_run']:.0f}% |")
    return True


PWR_STATES = ["RUN", "QUIESCE", "FLUSH", "DRAIN", "CLK_OFF", "ISO_ON", "RST_ON",
              "SW_OFF", "OFF", "SW_ON", "CLK_ON", "RST_OFF", "ISO_OFF"]


def sleep_cycle_tables(res, v):
    """What the power gating test counted: flush, wake and request latency."""
    st = res[v].get("sleep")
    if not st:
        return False
    print("| the L1 holds | flush, cycles | drain, cycles "
          "| sleep request to off, cycles | first load after waking, cycles |")
    print("|---|---|---|---|---|")
    for key, name in (("empty", "nothing"), ("full_S", "128 lines in S"),
                      ("full_E", "128 lines in E"), ("full_M", "128 lines in M")):
        x = st.get(key)
        if x is None:
            continue
        print(f"| {name} | {x['flush_cycles']:,} | {x.get('drain_cycles', '')} "
              f"| {x['down_cycles']:,} "
              f"| {x.get('first_load_after_wake_cycles', '')} |")
    print()
    print("| switch delay, cycles | core request to RUN, cycles "
          "| core request to response, cycles | the same miss awake, cycles |")
    print("|---|---|---|---|")
    for d in sorted(st["wake_latency"], key=int):
        x = st["wake_latency"][d]
        print(f"| {d} | {x['wake_to_run_cycles']} "
              f"| {x['wake_to_response_cycles']} "
              f"| {x['same_miss_awake_cycles']} |")
    print()
    lat = st["request_latency_by_state"]
    print("| a load arrives in | " + " | ".join(f"`{s_}`" for s_ in PWR_STATES) + " |")
    print("|---|" + "---|" * len(PWR_STATES))
    print("| cycles to its response | "
          + " | ".join(str(lat.get(s_, "")) for s_ in PWR_STATES) + " |")
    return True


def gated_versions(res):
    """Versions whose own netlists have clock gates."""
    return [v for v in res if any(
        s.get("clock_gates") and s["version"] == v
        for s in res[v]["synth"].values())]


def gating_table(res, pw, v, pdk="asap7"):
    """Clock gates per block, and what they did in the idle and busy runs."""
    r = res[v]
    print("| block | flops | clock gates | flops behind a second gate "
          "| clock edges that reach a flop, idle | busy "
          "| latest enable, slack at the block's period, ns |")
    print("|---|---|---|---|---|---|---|")
    for blk, name in BLOCKS:
        s = r["synth"].get((blk, pdk, "tt"))
        if s is None or not s.get("clock_gates"):
            continue
        # flops in the mapped netlist; a few fewer than the count before
        # mapping, which is what the size tables give
        total = sum(s["flops_by_gate_depth"].values())
        deep = sum(n for d, n in s["flops_by_gate_depth"].items() if int(d) > 1)
        rec = pw.get(v, {}).get("blocks", {}).get((blk, pdk))
        act = []
        for w in ("all_idle", "busy_shared"):
            e = rec and rec["corners"]["tt"].get(w)
            act.append(f"{100 * e['clock_gating']['clock_edges_delivered']:.1f}%"
                       if e and "clock_gating" in e else "n/a")
        en = s["critical_path"].get("clock_gate_enable")
        print(f"| {name} | {total:,} | {s['clock_gates']} "
              f"| {deep:,} ({100 * deep / total:.0f}%) | {act[0]} | {act[1]} "
              f"| {fmt(en and en['slack_ns'], 3)} |")


def always_clocked_table(res, v, pdk="asap7", top=6):
    """The registers that only the block's own gate stops."""
    r = res[v]
    print("| block | flops clocked whenever the block is awake | the largest registers |")
    print("|---|---|---|")
    for blk, name in BLOCKS:
        s = r["synth"].get((blk, pdk, "tt"))
        if s is None or "root_gate_only" not in s:
            continue
        reg = s["root_gate_only"]
        n = sum(reg.values())
        total = sum(s["flops_by_gate_depth"].values())
        names = ", ".join(f"`{k}` {c}" for k, c in sorted(
            reg.items(), key=lambda kv: (-kv[1], kv[0]))[:top])
        print(f"| {name} | {n:,} of {total:,} ({100 * n / total:.0f}%) "
              f"| {names} |")


def sweep_table(v, pdk="asap7"):
    """The clock gating threshold sweep, if this version has one."""
    p = os.path.join(ROOT, "results", v, f"clockgate_sweep.{pdk}.json")
    if not os.path.exists(p):
        return False
    with open(p) as f:
        sw = json.load(f)
    T = POWER_PERIOD[(pdk, "tt")]
    print("| smallest group gated | block | cells | clock gates "
          "| flops behind a second gate | period, ns | idle, mW | busy, mW |")
    print("|---|---|---|---|---|---|---|---|")
    for n in sorted(sw, key=int):
        for blk, name in BLOCKS:
            x = sw[n].get(blk)
            if x is None:
                continue
            deep = sum(c for d, c in x["flops_by_gate_depth"].items() if int(d) > 1)
            k = x["replay_period_ps"] / (T * 1000.0)
            pw_ = [x["leakage_w"][w] + k * (x["power_w"][w] - x["leakage_w"][w])
                   for w in ("all_idle", "busy_shared")]
            what = "no fine gating" if n == "0" else f"{n} flops"
            print(f"| {what} | {name} | {x['cells']:,} | {x['clock_gates']} "
                  f"| {deep:,} | {x['min_period_ns']:.3f} "
                  f"| {mw(pw_[0], 3)} | {mw(pw_[1])} |")
    return True


def tile_size(r, pdk="asap7"):
    """(cells, flops) of one tile: the four blocks, and the power controller,
    the sleep policy and the clamps in a version that has them."""
    blocks = [b for b, _ in BLOCKS]
    for extra in ("pwr_ctrl", "sleep_policy"):
        if (extra, pdk, "tt") in r["synth"]:
            blocks.append(extra)
    cells = sum(r["synth"][(b, pdk, "tt")]["cells"] for b in blocks)
    flops = sum(r["synth"][(b, pdk, "tt")]["flops"] for b in blocks)
    if pdk in r["clamps"]:
        cells += r["clamps"][pdk]["cells"]
    return cells, flops


def summary_table(res):
    print("| | clock, ns | hit, cycles | miss, cycles | miss, ns "
          "| ops / 1000 cycles | M ops / s | cells | flops |")
    print("|---|---|---|---|---|---|---|---|---|")
    for v in reversed(list(res)):
        r = res[v]
        b = r["bench"]
        miss = b["breakdown"]["l2_hit_1hop"]["total"]
        ops = b["throughput"]["random_512_lines"]["ops_per_kcycle"]
        clk = clock(r)
        row = [f"**{v}**"]
        if clk is None:
            row += ["no L1 netlist", f"{b['latency']['load_hit']['min']}",
                    f"{miss:.0f}", "", f"{ops:.0f}", "", "", ""]
        else:
            cells, flops = tile_size(r)
            row += [f"{clk:.2f}", f"{b['latency']['load_hit']['min']}",
                    f"{miss:.0f}", f"{clk * miss:.1f}", f"{ops:.0f}",
                    f"{ops / clk:.0f}", f"{cells:,}", f"{flops:,}"]
        print("| " + " | ".join(row) + " |")


def block_table(res, pdk="asap7", corner="tt", sizes=True):
    vs = list(reversed(list(res)))
    print("| block | " + " | ".join(vs) + " |")
    print("|---|" + "---|" * len(vs))
    for blk, name in BLOCKS:
        cells = []
        for v in vs:
            p = period(res[v], blk, pdk, corner)
            if p is None:
                cells.append("no netlist")
                continue
            s = res[v]["synth"][(blk, pdk, "tt")]
            if s["version"] != v:
                cells.append(f"{p:.2f} ns (as {s['version']})")
            elif sizes:
                cells.append(f"{p:.2f} ns, {s['cells'] / 1000:.1f}k cells, {s['flops']:,} flops")
            else:
                cells.append(f"{p:.2f} ns")
        print(f"| {name} | " + " | ".join(cells) + " |")


def latency_table(res):
    vs = [v for v in reversed(list(res)) if v != RESYNTH]
    rows = [("load_hit", "load, hit"), ("store_hit", "store, hit"),
            ("load_miss_l2_0hop", "load miss, line in L2, home tile"),
            ("load_miss_l2_1hop", "load miss, line in L2, 1 hop"),
            ("load_miss_l2_2hop", "load miss, line in L2, 2 hops"),
            ("load_miss_mem_1hop", "load miss, from memory, 1 hop"),
            ("load_from_owner", "load, line owned by another core"),
            ("store_from_owner", "store, line owned by another core"),
            ("store_upgrade_3inv", "store upgrade, 3 sharers to invalidate")]
    print("| cycles, best case | " + " | ".join(vs) + " |")
    print("|---|" + "---|" * len(vs))
    for key, name in rows:
        print(f"| {name} | " + " | ".join(
            str(res[v]["bench"]["latency"][key]["min"]) for v in vs) + " |")
    for key, name in (("random_512_lines", "4 cores, random over 512 lines"),
                      ("random_16_lines", "4 cores, random over 16 lines")):
        print(f"| {name}, ops/kcycle | " + " | ".join(
            f"{res[v]['bench']['throughput'][key]['ops_per_kcycle']:.0f}" for v in vs) + " |")


# ---- plots ----
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
CAT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
SEQ = ["#bcd9f9", "#84b9f3", "#257de0", "#0f4a96"]   # oldest to newest


def _axes(plt, w, h):
    import matplotlib as mpl
    mpl.rcParams.update({"font.family": ["Inter", "DejaVu Sans"], "font.size": 10,
                         "text.color": INK, "axes.labelcolor": INK2,
                         "xtick.color": INK2, "ytick.color": INK,
                         "axes.edgecolor": GRID, "svg.fonttype": "none"})
    fig, ax = plt.subplots(figsize=(w, h), dpi=200)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.tick_params(length=0)
    ax.set_axisbelow(True)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    return fig, ax


def plot_breakdown(res, path, in_ns=False):
    """One stacked bar per version: where a load miss spends its time.
    in_ns multiplies each stage by that version's clock period."""
    import matplotlib.pyplot as plt
    vs = [v for v in reversed(list(res)) if v in PERF]
    fig, ax = _axes(plt, 7.6, 0.62 * len(vs) + 1.3)
    unit = "ns" if in_ns else "cycles"
    xmax = 0.0
    for i, v in enumerate(vs):
        bd = res[v]["bench"]["breakdown"]["l2_hit_1hop"]
        scale = clock(res[v]) if in_ns else 1.0
        if scale is None:
            ax.text(0.5, i, "no clock: the L1 did not synthesize", va="center",
                    fontsize=9, color=INK2)
            continue
        left = 0.0
        for (key, _), c in zip(STAGES, CAT):
            w = bd[key] * scale
            ax.barh(i, w, left=left, height=0.42, color=c, edgecolor="white", linewidth=1.5)
            left += w
        xmax = max(xmax, left)
        ax.text(left, i, f"  {left:.1f} ns" if in_ns else f"  {left:.0f} cycles",
                va="center", fontsize=10, fontweight="bold")
        if not in_ns:
            left = 0.0
            for (key, _), c in zip(STAGES, CAT):
                ax.text(left + bd[key] / 2, i, f"{bd[key]:.0f}", ha="center", va="center",
                        color="white" if c == CAT[0] else INK, fontsize=9)
                left += bd[key]
    ax.set_yticks(range(len(vs)), vs, fontweight="bold")
    ax.set_ylim(len(vs) - 0.5, -0.5)
    ax.set_xlim(0, xmax * 1.17)
    ax.set_xlabel(f"{unit} from the core's request to its response"
                  + (" (cycles x clock period, ASAP7 typical)" if in_ns else ""))
    ax.set_title("Load miss served by the L2 one hop away", loc="left",
                 fontsize=11, fontweight="bold", pad=26)
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in CAT]
    ax.legend(handles, [n for _, n in STAGES], ncol=5, frameon=False, fontsize=8.5,
              loc="lower left", bbox_to_anchor=(-0.01, 1.0), handlelength=1.0,
              handleheight=1.0, columnspacing=1.2, handletextpad=0.5)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def plot_period(res, path, pdk="asap7"):
    import matplotlib.pyplot as plt
    vs = [v for v in res if v in PERF]
    fig, ax = _axes(plt, 7.6, 1.0 + 0.27 * len(vs) * len(BLOCKS))
    h = 0.74 / len(vs)
    for bi, (blk, name) in enumerate(BLOCKS):
        for vi, v in enumerate(vs):
            y = bi + (vi - (len(vs) - 1) / 2) * (h + 0.02)
            p = period(res[v], blk, pdk)
            if p is None:
                ax.text(0.03, y, f"{v}: no netlist", va="center", fontsize=8.5, color=INK2)
                continue
            ax.barh(y, p, height=h, color=SEQ[len(SEQ) - len(vs) + vi])
            ax.text(p + 0.03, y, f"{p:.2f}", va="center", fontsize=8.5)
    ax.set_yticks(range(len(BLOCKS)), [n for _, n in BLOCKS])
    ax.set_ylim(len(BLOCKS) - 0.45, -0.55)
    ax.set_xlabel("minimum clock period, ns (ASAP7, typical corner)")
    ax.set_title("Clock period by block", loc="left", fontsize=11, fontweight="bold", pad=26)
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in SEQ[len(SEQ) - len(vs):]]
    ax.legend(handles, vs, ncol=len(vs), frameon=False, fontsize=9, loc="lower left",
              bbox_to_anchor=(-0.01, 1.0), handlelength=1.0, handleheight=1.0)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


PDK_NAME = {"asap7": "ASAP7", "sky130": "sky130"}
CORNER_NAME = {"tt": "typical", "ss": "slow"}


def has_power(pv, pdk, corner):
    return any(p == pdk and corner in r["corners"]
               for (_, p), r in pv["blocks"].items())


def burst_gaps(pv):
    """The idle gaps between the bursts of the burst workload, in cycles."""
    m = pv["workloads"]["bursty"]["marks"]
    return [m[f"burst{i + 1}"] - m[f"idle{i}"] for i in range(4)]


def plot_power(pw, path, pdk="asap7", corner="tt"):
    """Tile power, idle and busy, two dots per version, on a log axis."""
    import matplotlib.pyplot as plt
    T = POWER_PERIOD[(pdk, corner)]
    vs = [v for v in pw if has_power(pw[v], pdk, corner)]
    fig, ax = _axes(plt, 7.6, 0.62 * len(vs) + 1.5)
    ax.set_xscale("log")
    series = (("all_idle", "all four cores idle", CAT[0], -0.16),
              ("busy_shared", "all four cores busy", CAT[1], 0.16))
    for i, v in enumerate(vs):
        for wl, _, c, dy in series:
            x = tile_power(pw[v], pdk, corner, wl, T)["total"] * 1e3
            ax.scatter([x], [i + dy], s=70, color=c, edgecolor="white",
                       linewidth=1.5, zorder=2)
            ax.annotate(f"{x:.2f} mW", (x, i + dy), xytext=(8, 0),
                        textcoords="offset points", va="center", fontsize=9)
    ax.set_yticks(range(len(vs)), vs, fontweight="bold")
    ax.set_ylim(len(vs) - 0.5, -0.5)
    ax.set_xlim(0.1, 250)
    ax.set_xticks([0.1, 1, 10, 100], ["0.1", "1", "10", "100"])
    ax.minorticks_off()
    ax.set_xlabel(f"power of one tile, mW, log scale ({PDK_NAME[pdk]} "
                  f"{CORNER_NAME[corner]}, {T} ns clock, arrays not counted)")
    ax.set_title("Tile power by version", loc="left", fontsize=11,
                 fontweight="bold", pad=26)
    handles = [plt.Line2D([], [], marker="o", linestyle="", color=c, markersize=8)
               for _, _, c, _ in series]
    ax.legend(handles, [n for _, n, _, _ in series], ncol=2, frameon=False,
              fontsize=9, loc="lower left", bbox_to_anchor=(-0.01, 1.0),
              handletextpad=0.3, columnspacing=1.5)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def plot_break_even(pw, v, path, pdk="asap7"):
    """Break-even idle times against the idle gaps of the burst workload."""
    import matplotlib.pyplot as plt
    rows = []
    for name, key in (("full L1 read again", "worst"), ("burst workload", "burst")):
        for corner in ("tt", "ss"):
            be = break_even(pw[v], "dirty", pdk, corner)
            bl = break_even(pw[v], "dirty", pdk, corner, idle_is_leakage=True)
            pc = policy_cost(pw, v, pdk, corner)
            if be is None or pc is None:
                return False
            meas, leak = ((be["cycles"], bl["cycles"]) if key == "worst"
                          else (pc["cycles"], pc["leak_cycles"]))
            rows.append((f"{name}, {CORNER_NAME[corner]}", meas, leak))
    fig, ax = _axes(plt, 7.6, 0.55 * len(rows) + 2.0)
    ax.set_xscale("log")
    ax.xaxis.grid(False)
    gaps = burst_gaps(pw[v])
    for g in gaps:
        last = g == max(gaps)
        ax.axvline(g, color=INK if last else INK2, linewidth=1.4 if last else 0.8,
                   linestyle="-" if last else (0, (3, 3)), zorder=1)
    ax.text(max(gaps) * 1.12, -0.95, "longest idle gap in any workload",
            ha="left", va="center", fontsize=8.5, color=INK)
    ax.text(gaps[0] * 1.12, -0.95, "the shorter gaps of the burst workload",
            ha="left", va="center", fontsize=8.5, color=INK2,
            bbox=dict(facecolor="white", edgecolor="none", pad=1.5))
    for i, (name, meas, leak) in enumerate(rows):
        ax.plot([meas, leak], [i, i], color=GRID, linewidth=2, zorder=2)
        ax.scatter([meas], [i], s=70, color=CAT[0], edgecolor="white",
                   linewidth=1.5, zorder=3)
        ax.scatter([leak], [i], s=70, color=CAT[1], edgecolor="white",
                   linewidth=1.5, zorder=3)
        ax.annotate(f"{meas:,.0f}", (meas, i), xytext=(-8, 0), ha="right",
                    textcoords="offset points", va="center", fontsize=8.5,
                    bbox=dict(facecolor="white", edgecolor="none", pad=1.0))
        ax.annotate(f"{leak:,.0f}", (leak, i), xytext=(8, 0), ha="left",
                    textcoords="offset points", va="center", fontsize=8.5,
                    bbox=dict(facecolor="white", edgecolor="none", pad=1.0))
    ax.set_yticks(range(len(rows)), [r[0] for r in rows])
    ax.set_ylim(len(rows) - 0.5, -1.35)
    ax.set_xlim(60, 4e7)
    ax.set_xticks([1e2, 1e3, 1e4, 1e5, 1e6, 1e7],
                  ["100", "1,000", "10,000", "100,000", "1 M", "10 M"])
    ax.minorticks_off()
    ax.set_xlabel(f"idle cycles until one sleep has paid for itself "
                  f"({PDK_NAME[pdk]}, log scale, arrays not counted)")
    ax.set_title("Break-even idle time of switching the L1 off", loc="left",
                 fontsize=11, fontweight="bold", pad=26)
    handles = [plt.Line2D([], [], marker="o", linestyle="", color=c, markersize=8)
               for c in CAT[:2]]
    ax.legend(handles, ["as measured", "if switching off saves the L1's leakage only"],
              ncol=2, frameon=False, fontsize=9, loc="lower left",
              bbox_to_anchor=(-0.01, 1.0), handletextpad=0.3, columnspacing=1.5)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plots", action="store_true")
    a = ap.parse_args()
    res = load()
    summary_table(res)
    print("\nASAP7, typical corner\n")
    block_table(res)
    print("\nASAP7, slow corner\n")
    block_table(res, corner="ss", sizes=False)
    print("\nsky130, typical corner\n")
    block_table(res, pdk="sky130", sizes=False)
    print()
    latency_table(res)

    pw = load_power()
    for v in reversed(gated_versions(res)):
        print(f"\n{v}: clock gates, ASAP7, typical corner\n")
        gating_table(res, pw, v)
        print(f"\n{v}: registers behind the block's gate only\n")
        always_clocked_table(res, v)
        print(f"\n{v}: threshold sweep, ASAP7, typical corner, "
              f"{POWER_PERIOD[('asap7', 'tt')]} ns clock\n")
        if not sweep_table(v):
            print("no sweep")
    for pdk, corner, what in (("asap7", "tt", "ASAP7, typical corner, 0.70 V, 25 C"),
                              ("asap7", "ss", "ASAP7, slow corner, 0.63 V, 100 C"),
                              ("sky130", "tt", "sky130, typical corner, 1.80 V, 25 C")):
        have = [v for v in pw if any(p == pdk and corner in r["corners"]
                                     for (_, p), r in pw[v]["blocks"].items())]
        if not have:
            continue
        T = POWER_PERIOD[(pdk, corner)]
        print(f"\nPower of one tile, {what}, {T} ns clock\n")
        power_summary_table({v: pw[v] for v in have}, pdk, corner)
        for v in reversed(have):
            print(f"\n{v}, {what}, {T} ns clock, by workload\n")
            power_workload_table(pw, v, pdk, corner)
            print(f"\n{v}, {what}, {T} ns clock, by block\n")
            power_block_table(pw, v, pdk, corner)
            if (pdk, corner) == ("asap7", "tt"):
                print(f"\n{v}: what the arrays would add, not measured\n")
                array_table(pw, v, pdk, corner)
            raw, net = annotation_range(pw, v, pdk)
            print(f"\n{v}, {pdk}: {100 * raw[0]:.1f}% to {100 * raw[1]:.1f}% of "
                  f"pins have simulated activity; {100 * net[0]:.1f}% to "
                  f"{100 * net[1]:.1f}% of the pins that are on a net")
    for v in reversed(list(pw)):
        if "sleep_dirty" not in pw[v]["workloads"]:
            continue
        for pdk, corner, what in (("asap7", "tt", "ASAP7, typical corner"),
                                  ("asap7", "ss", "ASAP7, slow corner"),
                                  ("sky130", "tt", "sky130, typical corner")):
            T = POWER_PERIOD[(pdk, corner)]
            for kind, name in SLEEP_KINDS:
                for run, phases in (("sleep", SLEEP_PHASES),
                                    ("awake", AWAKE_PHASES)):
                    if phase(pw[v], pdk, corner, f"{run}_{kind}",
                             *phases[0][:2], T) is None:
                        continue
                    print(f"\n{v}: {run}_{kind}, {name}, {what}, {T} ns clock\n")
                    sleep_phase_table(pw, v, f"{run}_{kind}", phases, pdk, corner)
            if break_even(pw[v], "dirty", pdk, corner) is not None:
                print(f"\n{v}: break-even idle time, {what}, {T} ns clock\n")
                break_even_table(pw, v, pdk, corner)
        if v in res and res[v].get("sleep"):
            print(f"\n{v}: cycles to sleep and to wake, from the power gating test\n")
            sleep_cycle_tables(res, v)
        for pdk, corner, what in (("asap7", "tt", "ASAP7, typical corner"),
                                  ("asap7", "ss", "ASAP7, slow corner")):
            T = POWER_PERIOD[(pdk, corner)]
            if policy_energy(pw[v], pdk, corner, "bursty_oracle", T) is None:
                continue
            print(f"\n{v}: sleep policies on the burst workload, {what}, "
                  f"{T} ns clock\n")
            policy_table(pw, v, pdk, corner)
            e, l = ARRAY_ACCESS_PJ[-1], ARRAY_LEAK_UW[-1]
            print(f"\n{v}: the same with arrays at {e} pJ per access and "
                  f"{l} uW each, an assumption, {what}\n")
            policy_table(pw, v, pdk, corner, e, l)
        if "l1_requests_at" in pw[v]["workloads"].get("bursty_oracle", {}):
            print(f"\n{v}: what the L1 of tile 0 did around the longest gap\n")
            policy_detail_table(pw, v)
            print(f"\n{v}: one sleep, worst case and burst workload, ASAP7, "
                  f"standard cells as measured\n")
            policy_cost_table(pw, v)
        if v in res and res[v].get("policy"):
            print(f"\n{v}: from the sleep policy test\n")
            policy_test_table(res, v)
    if a.plots:
        import matplotlib
        matplotlib.use("Agg")
        img = os.path.join(ROOT, "docs", "img")
        os.makedirs(img, exist_ok=True)
        plot_breakdown(res, os.path.join(img, "miss_cycles.png"))
        plot_breakdown(res, os.path.join(img, "miss_time.png"), in_ns=True)
        plot_period(res, os.path.join(img, "clock_period.png"))
        plot_power(pw, os.path.join(img, "tile_power.png"))
        for v in reversed(list(pw)):
            if "bursty_oracle" in pw[v]["workloads"]:
                plot_break_even(pw, v, os.path.join(img, "break_even.png"))
                break


if __name__ == "__main__":
    main()
