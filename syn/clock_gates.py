#!/usr/bin/env python3
"""Clock gates in a mapped netlist: split the over-loaded ones, count the rest.

There is no clock tree synthesis in this flow, and the clock is ideal. A gate
that drives several thousand clock pins would be timed and powered with an
output slew no real gate ever sees, and the Liberty tables would be read far
outside their range. So every clock gate is copied until no copy drives more
than MAX clock pins. The copies share the clock and enable of the original,
which is what a clock tree tool does when it clones a gate towards its
loads. The enable net gains loads and is buffered afterwards like any other
net (fanout_buffer.py).

The clock port itself stays unbuffered, as it is in a netlist without gates.

The pass also checks the rule the RTL is written to: a clock net reaches only
flop clock pins, clock gate clock pins and array clock pins.

Usage: clock_gates.py <netlist.v> <liberty> [max loads]
Rewrites the netlist in place and prints what it did.
"""
import math
import re
import sys

from fanout_buffer import CELL, PIN, lib_cells, norm

CLOCK_PORT = "clk"


def _parse(netlist, cells):
    text = open(netlist).read()
    insts = []
    for m in CELL.finditer(text):
        pins = {p: n for p, n in PIN.findall(m.group(3))}
        insts.append({"cell": m.group(1), "name": m.group(2).strip(),
                      "pins": pins, "m": m, "info": cells.get(m.group(1))})
    return text, insts


def _clock_pin(inst):
    """The pin of this instance that takes a clock, or None."""
    info = inst["info"]
    if info is None:
        return "clk" if "clk" in inst["pins"] else None     # an array
    return info.get("clk")


def trace(insts):
    """Walk the clock network down from the port.

    Returns (gates, loads): gates is {instance index: depth} for every clock
    gate on the network, loads is {net: [(instance index, pin)]} for every
    clock net.
    """
    by_net = {}
    for i, inst in enumerate(insts):
        for pin, net in inst["pins"].items():
            by_net.setdefault(norm(net), []).append((i, pin))

    gates, loads = {}, {}
    todo = [(CLOCK_PORT, 0)]
    while todo:
        net, depth = todo.pop()
        loads[net] = []
        for i, pin in by_net.get(net, []):
            inst = insts[i]
            info = inst["info"]
            if info is not None and pin in info["out"]:
                continue                                  # the net's driver
            if pin != _clock_pin(inst):
                raise SystemExit(
                    f"clock net {net} reaches pin {pin} of {inst['name']} "
                    f"({inst['cell']}), which is not a clock pin")
            loads[net].append((i, pin))
            if info is not None and info.get("icg"):
                gates[i] = depth + 1
                todo.append((norm(inst["pins"][info["out"][0]]), depth + 1))
    return gates, loads


def stats(netlist, lib):
    """Counts for the summary: gates, and flops by how many gates they sit behind."""
    cells = lib_cells(lib)
    _, insts = _parse(netlist, cells)
    gates, loads = trace(insts)
    depth_of_net = {CLOCK_PORT: 0}
    for i, d in gates.items():
        inst = insts[i]
        depth_of_net[norm(inst["pins"][inst["info"]["out"][0]])] = d
    flops = {}
    for net, ld in loads.items():
        for i, _ in ld:
            if i not in gates and insts[i]["info"] is not None:
                d = depth_of_net[net]
                flops[d] = flops.get(d, 0) + 1
    worst = max((len(ld) for n, ld in loads.items() if n != CLOCK_PORT),
                default=0)
    return {"clock_gates": len(gates),
            "flops_by_gate_depth": {str(k): v for k, v in sorted(flops.items())},
            "max_gate_loads": worst,
            "root_gate_only": _root_only(insts, gates, loads, depth_of_net)}


def _root_only(insts, gates, loads, depth_of_net):
    """{register: flops} for the flops behind the module's gate and no other.

    These get an edge on every cycle the block is awake. The register name
    is the RTL name yosys kept on the flop, without the bit index.
    """
    out = {}
    for net, ld in loads.items():
        if depth_of_net[net] > 1:
            continue
        for i, _ in ld:
            if i in gates or insts[i]["info"] is None:
                continue
            name = norm(insts[i]["name"]).lstrip("\\")
            name = re.sub(r"_\$_\w*DFF\w*_.*$", "", name)      # yosys cell suffix
            name = re.sub(r"(\[\d+\]|_\d+_?)+$", "", name)      # bit index
            name = re.sub(r"\[\d+\]", "[]", name)              # array index
            out[name] = out.get(name, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def saif_toggles(saif, wanted, scope="dut"):
    """{net: toggle count} for the named nets of one instance in a SAIF file."""
    tc, inside = {}, False
    net = re.compile(r"\s*\((\S+) \(T0 \d+\) \(T1 \d+\).*\(TC (\d+)\)\)")
    with open(saif, errors="replace") as f:
        for line in f:
            if "(INSTANCE " in line:
                inside = line.split()[1].rstrip(")") == scope
                continue
            if not inside:
                continue
            m = net.match(line)
            if m:
                name = m.group(1).replace("\\", "")
                if name in wanted:
                    tc[name] = int(m.group(2))
    return tc


def activity(netlist, lib, saif):
    """What the gates did in one replay.

    Returns the number of flops, the share of their clock edges that still
    arrived (1.0 with no gating), and the share of cycles the first-level
    gates were open. An array's clock pin is not counted as a flop.
    """
    cells = lib_cells(lib)
    _, insts = _parse(netlist, cells)
    gates, loads = trace(insts)
    plain = {net: net.lstrip("\\") for net in loads}
    tc = saif_toggles(saif, set(plain.values()))
    missing = sorted(set(plain.values()) - set(tc))
    if missing:
        raise SystemExit(f"{saif}: no activity for clock nets {missing[:5]}")
    flops = edges = 0
    for net, ld in loads.items():
        n = sum(1 for i, _ in ld
                if i not in gates and insts[i]["info"] is not None)
        flops += n
        edges += n * tc[plain[net]]
    first = [tc[plain[norm(insts[i]["pins"][insts[i]["info"]["out"][0]])]]
             for i, d in gates.items() if d == 1]
    root = tc[CLOCK_PORT]
    if root == 0:
        # the block's clock was stopped from outside for the whole replay
        return {"flops": flops, "clock_edges_delivered": 0.0,
                "first_level_open": 0.0, "clock_toggles": 0}
    return {"flops": flops,
            "clock_edges_delivered": round(edges / (flops * root), 4),
            "first_level_open": (round(max(first) / root, 4)
                                 if first else 1.0),
            "clock_toggles": root}


def clone(netlist, lib, max_loads=32):
    cells = lib_cells(lib)
    text, insts = _parse(netlist, cells)
    gates, loads = trace(insts)
    if not gates:
        print(f"{netlist}: no clock gates")
        return 0, 0.0

    # Deepest first: splitting a gate adds clock pins to the net above it.
    new = []                 # copies: {"cell", "name", "pins"}
    moved = {}               # (instance index, pin) -> net, for existing cells
    area = 0.0
    for i in sorted(gates, key=lambda g: -gates[g]):
        inst = insts[i]
        info = inst["info"]
        out_pin, clk_pin = info["out"][0], info["clk"]
        out_net = inst["pins"][out_pin]
        ld = loads[norm(out_net)]
        if len(ld) <= max_loads:
            continue
        k = math.ceil(len(ld) / max_loads)
        per = math.ceil(len(ld) / k)
        up = norm(moved.get((i, clk_pin), inst["pins"][clk_pin]))
        for j in range(1, k):
            net = f"_cg{len(new)}_"
            c = {"cell": inst["cell"], "name": f"_cg_inst{len(new)}_",
                 "pins": dict(inst["pins"])}
            c["pins"][out_pin] = net
            new.append(c)
            area += info["area"]
            for item in ld[j * per:(j + 1) * per]:
                if isinstance(item[0], int):
                    moved[item] = net
                else:
                    item[0]["pins"][item[1]] = net
            # the copy's clock pin is one more load on the net above
            loads[up].append((c, clk_pin))
        del ld[per:]

    if not new:
        print(f"{netlist}: {len(gates)} clock gates, none over {max_loads} loads")
        return 0, 0.0

    per_inst = {}
    for (i, pin), net in moved.items():
        per_inst.setdefault(i, {})[pin] = net
    out, pos = [], 0
    for i, inst in enumerate(insts):
        if i not in per_inst:
            continue
        m = inst["m"]
        body = m.group(3)
        for pin, net in per_inst[i].items():
            body, n = re.subn(r"\.%s\([^()]*\)" % re.escape(pin),
                              f".{pin}({net})", body)
            assert n == 1, (inst["name"], pin)
        out.append(text[pos:m.start(3)])
        out.append(body)
        pos = m.end(3)
    out.append(text[pos:])
    text = "".join(out)

    decl = "".join(f"  wire {c['pins'][cells[c['cell']]['out'][0]]};\n"
                   for c in new)
    body = "".join(
        f"  {c['cell']} {c['name']} (\n"
        + ",\n".join(f"    .{p}({n})" for p, n in c["pins"].items())
        + "\n  );\n" for c in new)
    end = text.rindex("endmodule")
    open(netlist, "w").write(text[:end] + decl + body + text[end:])
    print(f"{netlist}: {len(gates)} clock gates, {len(new)} copies added so "
          f"none drives more than {max_loads} clock pins, area {area:.3f}")
    return len(new), area


if __name__ == "__main__":
    clone(sys.argv[1], sys.argv[2],
          int(sys.argv[3]) if len(sys.argv) > 3 else 32)
