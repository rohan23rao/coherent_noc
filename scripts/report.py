#!/usr/bin/env python3
"""Tables and plots for the README, from results/v*/.

    scripts/report.py            print the Markdown tables
    scripts/report.py --plots    also write docs/img/*.png

A block that an iteration did not touch was not synthesized again; its numbers
carry over from the last iteration that changed it.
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
    return out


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
    vs = list(reversed(list(res)))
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
    vs = list(reversed(list(res)))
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
    vs = list(res)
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
