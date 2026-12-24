#!/usr/bin/env python3
"""Buffer high-fanout nets in a mapped netlist.

abc's `buffer` pass only sees nets driven by the logic it mapped. A net driven
by a register, an input port or an array output keeps a single driver no
matter how many gates it feeds, and with no placement or repair step after
synthesis nothing else fixes it. This pass does the minimum a repair step
would: every net with more than MAX loads gets a tree of buffers with at most
MAX loads per stage.

There is no placement, so loads are grouped in netlist order.

Usage: fanout_buffer.py <netlist.v> <liberty> <buffer cell> [max fanout]
Rewrites the netlist in place and prints the number of buffers added.
"""
import json
import os
import re
import sys

CELL = re.compile(r"^  (\S+) (\\\S+ |[A-Za-z_]\w*) ?\(\n(.*?)\n  \);\n", re.S | re.M)
PIN = re.compile(r"\.(\w+)\(([^()]*)\)")
SKIP_NETS = {"clk", "rst_n", "arst_n"}


def lib_cells(lib):
    """{cell: {"out": [pins], "area": float}} from a Liberty, cached beside it.

    A clock gate also has "icg": True and "clk": its clock pin; a flop has
    "clk": its clock pin.
    """
    cache = lib + ".pins2.json"
    if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(lib):
        return json.load(open(cache))
    cells, cell, pin = {}, None, None
    for line in open(lib, errors="replace"):
        m = re.match(r"\s*cell\s*\(\s*\"?([\w$]+)\"?\s*\)", line)
        if m:
            cell = cells.setdefault(m.group(1), {"out": [], "area": 0.0})
            pin = None
            continue
        if cell is None:
            continue
        m = re.match(r"\s*pin\s*\(\s*\"?(\w+)\"?\s*\)", line)
        if m:
            pin = m.group(1)
            continue
        m = re.match(r"\s*area\s*:\s*([0-9.eE+-]+)", line)
        if m and pin is None:
            cell["area"] = float(m.group(1))
            continue
        if pin is None and re.match(r"\s*clock_gating_integrated_cell\s*:", line):
            cell["icg"] = True
            continue
        m = re.match(r"\s*clocked_on\s*:\s*\"?\(?!?(\w+)", line)
        if m and not cell.get("icg"):
            cell["clk"] = m.group(1)
            continue
        if pin and re.match(r"\s*clock_gate_clock_pin\s*:\s*\"?true", line):
            cell["clk"] = pin
            continue
        if pin and re.match(r"\s*direction\s*:\s*\"?output", line):
            if pin not in cell["out"]:
                cell["out"].append(pin)
    try:
        json.dump(cells, open(cache, "w"))
    except OSError:
        pass
    return cells


def norm(net):
    """One spelling per net: yosys writes `\\name [3]` and `name[3]`."""
    return re.sub(r"\s+", "", net)


def main(netlist, lib, buf, max_fanout=16):
    """Clock nets are left alone: the port, and every net a clock gate drives
    (clock_gates.py keeps those under their own limit)."""
    cells = lib_cells(lib)
    if buf not in cells or len(cells[buf]["out"]) != 1:
        raise SystemExit(f"{buf}: not a single-output cell in {lib}")
    buf_out = cells[buf]["out"][0]
    buf_in = "A"

    text = open(netlist).read()
    insts = list(CELL.finditer(text))
    skip = set(SKIP_NETS)
    for m in insts:
        info = cells.get(m.group(1))
        if info is not None and info.get("icg"):
            for pin, net in PIN.findall(m.group(3)):
                if pin in info["out"]:
                    skip.add(norm(net))

    # loads[net] = [(instance index, pin name)], standard cells only
    loads = {}
    for i, m in enumerate(insts):
        info = cells.get(m.group(1))
        if info is None:
            continue                     # black box: bus pins stay where they are
        for pin, net in PIN.findall(m.group(3)):
            if pin in info["out"]:
                continue
            n = norm(net)
            if not n or n[0].isdigit() or n in skip or "{" in n:
                continue
            loads.setdefault(n, []).append((i, pin))

    def spelling(k):
        """A net as the netlist writes it, taken from one of its loads."""
        for pin, net in PIN.findall(insts[k[0]].group(3)):
            if pin == k[1]:
                return net
        raise KeyError(k)

    moved = {}          # (instance index, pin) -> new net
    bufs = []           # [instance, input net, output net]
    nets = 0
    for net, ld in loads.items():
        if len(ld) <= max_fanout:
            continue
        nets += 1
        # bottom up: group the loads under buffers, then the buffers, until
        # what is left fits on the original driver
        level = list(ld)
        while len(level) > max_fanout:
            above = []
            for g in range(0, len(level), max_fanout):
                b = [f"_fanout_buf_{len(bufs)}_", None, f"_fanout_{len(bufs)}_"]
                bufs.append(b)
                for item in level[g:g + max_fanout]:
                    if isinstance(item, tuple):
                        moved[item] = b[2]
                    else:
                        item[1] = b[2]
                above.append(b)
            level = above
        for item in level:
            if not isinstance(item, tuple):
                item[1] = spelling(ld[0])

    if not bufs:
        print(f"{netlist}: no net over {max_fanout} loads")
        return 0, 0.0

    out, pos = [], 0
    per_inst = {}
    for (i, pin), net in moved.items():
        per_inst.setdefault(i, {})[pin] = net
    for i, m in enumerate(insts):
        if i not in per_inst:
            continue
        body = m.group(3)
        for pin, net in per_inst[i].items():
            body, n = re.subn(r"\.%s\([^()]*\)" % re.escape(pin),
                              f".{pin}({net})", body)
            assert n == 1, (m.group(2), pin)
        out.append(text[pos:m.start(3)])
        out.append(body)
        pos = m.end(3)
    out.append(text[pos:])
    text = "".join(out)

    decl = "".join(f"  wire {b[2]};\n" for b in bufs)
    body = "".join(f"  {buf} {b[0]} (\n    .{buf_in}({b[1]}),\n"
                   f"    .{buf_out}({b[2]})\n  );\n" for b in bufs)
    end = text.rindex("endmodule")
    text = text[:end] + decl + body + text[end:]
    open(netlist, "w").write(text)
    area = len(bufs) * cells[buf]["area"]
    print(f"{netlist}: {len(bufs)} buffers on {nets} nets, area {area:.3f}")
    return len(bufs), area


if __name__ == "__main__":
    mf = int(sys.argv[4]) if len(sys.argv) > 4 else 16
    main(sys.argv[1], sys.argv[2], sys.argv[3], mf)
