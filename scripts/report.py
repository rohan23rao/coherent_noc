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
    out, carried = {}, {}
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
        out[v] = {"bench": bench, "synth": dict(carried), "failed": failed}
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
                            "failed": set()}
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


def tile_power(pv, pdk, corner, workload, period_ns, only=None):
    """The four blocks added up (or the one named), by part."""
    tot = {"clock_seq": 0.0, "comb": 0.0, "leak": 0.0, "total": 0.0}
    for blk, _ in BLOCKS:
        if only and blk != only:
            continue
        rec = pv["blocks"].get((blk, pdk))
        parts = rec and power_parts(rec, corner, workload, period_ns)
        if parts is None:
            return None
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
            cells = sum(r["synth"][(blk, "asap7", "tt")]["cells"] for blk, _ in BLOCKS)
            flops = sum(r["synth"][(blk, "asap7", "tt")]["flops"] for blk, _ in BLOCKS)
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
    if a.plots:
        import matplotlib
        matplotlib.use("Agg")
        img = os.path.join(ROOT, "docs", "img")
        os.makedirs(img, exist_ok=True)
        plot_breakdown(res, os.path.join(img, "miss_cycles.png"))
        plot_breakdown(res, os.path.join(img, "miss_time.png"), in_ns=True)
        plot_period(res, os.path.join(img, "clock_period.png"))


if __name__ == "__main__":
    main()
