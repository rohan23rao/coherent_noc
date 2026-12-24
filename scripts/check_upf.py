#!/usr/bin/env python3
"""Check the power intent in upf/ against the RTL.

Reads the subset of IEEE 1801 that upf/tile.upf uses and a yosys JSON netlist
of the scope the file applies to (tile_top, hierarchy kept). Fails if

  * the UPF names a port, instance or net that the design does not have
  * an output of a switched domain has no isolation strategy, or two
  * a strategy has no clamp value, no enable, or does not put its cells in
    the always-on parent on the always-on supply
  * a clamp value differs from what the RTL clamp module does on that port
  * an output of the switched domain reaches anything but the clamp module
  * something that controls the switched domain (switch enable, isolation
    enable, the domain's clock and reset) is driven from inside it
  * the switch has no acknowledge, or does not feed the domain's supply
  * a domain has no power states, or the switched one has no off state

This is a consistency check of my own files. It is not a low-power sign-off
tool and it does not replace one.

Usage:
  check_upf.py                      build the netlist, check upf/tile.upf
  check_upf.py --upf F --json J     check F against an existing netlist
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ISO_MODULE = "l1_iso"

# options that take no value, by command
FLAGS = {"create_power_domain": {"-include_scope"},
         "add_power_state": {"-supply", "-domain", "-update", "-complete"},
         "set_isolation": {"-update"}}


# ---- reading the UPF ---------------------------------------------------------

def words(text):
    """Split a Tcl command into words; {...} is one word, braces removed."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "{":
            depth, j = 1, i + 1
            while j < n and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            if depth:
                raise SystemExit(f"unbalanced braces in: {text[:60]}...")
            out.append(text[i + 1:j - 1].strip())
            i = j
        else:
            j = i
            while j < n and not text[j].isspace():
                j += 1
            out.append(text[i:j])
            i = j
    return out


def commands(path):
    """[(line number, [words])] with comments and continuations removed."""
    cmds, buf, start = [], "", 0
    for no, line in enumerate(open(path), 1):
        line = line.rstrip("\n")
        if not buf and line.lstrip().startswith("#"):
            continue
        if not buf:
            start = no
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        buf += line
        if buf.strip():
            cmds.append((start, words(buf)))
        buf = ""
    return cmds


def options(ws):
    """(positional words, {option: [values]}) of one command."""
    pos, opts, i = [], {}, 1
    while i < len(ws):
        w = ws[i]
        if w.startswith("-") and not re.fullmatch(r"-?\d+(\.\d+)?", w):
            if (w in FLAGS.get(ws[0], ()) or i + 1 >= len(ws)
                    or ws[i + 1].startswith("-")):
                opts.setdefault(w, []).append(True)
                i += 1
            else:
                opts.setdefault(w, []).append(ws[i + 1])
                i += 2
        else:
            pos.append(w)
            i += 1
    return pos, opts


class Intent:
    def __init__(self, path):
        self.path = path
        self.supply_ports, self.supply_nets = {}, {}
        self.supply_sets = {}       # name -> {function: net}
        self.domains = {}           # name -> {"elements": [...], "supply": set, "scope": bool}
        self.switches = {}
        self.isolation = {}         # name -> dict
        self.states = {}            # object -> [state names and expressions]
        self.errors = []
        self.loaded = []            # (scope, Intent) of every load_upf
        for no, ws in commands(path):
            fn = getattr(self, "_" + ws[0], None)
            if fn is None:
                self.err(no, f"command {ws[0]} is not in the subset this checker reads")
                continue
            fn(no, *options(ws))

    def err(self, no, msg):
        self.errors.append(f"{os.path.basename(self.path)}:{no}: {msg}")

    def _upf_version(self, no, pos, opts):
        pass

    def _create_supply_port(self, no, pos, opts):
        self.supply_ports[pos[0]] = no

    def _create_supply_net(self, no, pos, opts):
        self.supply_nets[pos[0]] = no

    def _connect_supply_net(self, no, pos, opts):
        if pos[0] not in self.supply_nets:
            self.err(no, f"supply net {pos[0]} was never created")
        for p in " ".join(opts.get("-ports", [])).split():
            if p not in self.supply_ports:
                self.err(no, f"supply port {p} was never created")

    def _create_supply_set(self, no, pos, opts):
        fns = {}
        for f in opts.get("-function", []):
            kind, net = f.split()
            if net not in self.supply_nets:
                self.err(no, f"supply set {pos[0]}: net {net} was never created")
            fns[kind] = net
        self.supply_sets[pos[0]] = fns

    def _create_power_domain(self, no, pos, opts):
        supply = None
        for s in opts.get("-supply", []):
            if s is not True:
                kind, name = s.split()
                supply = name
                if name not in self.supply_sets:
                    self.err(no, f"domain {pos[0]}: supply set {name} was never created")
        self.domains[pos[0]] = {
            "line": no, "supply": supply,
            "scope": "-include_scope" in opts,
            "elements": " ".join(e for e in opts.get("-elements", [])).split()}

    def _create_power_switch(self, no, pos, opts):
        sw = {"line": no, "domain": opts.get("-domain", [None])[0]}
        for key in ("-input_supply_port", "-output_supply_port", "-control_port",
                    "-ack_port", "-on_state", "-off_state"):
            sw[key] = [words(v) for v in opts.get(key, []) if v is not True]
        self.switches[pos[0]] = sw

    def _set_isolation(self, no, pos, opts):
        def one(key):
            v = opts.get(key, [None])[0]
            return None if v is True else v
        self.isolation[pos[0]] = {
            "line": no, "domain": one("-domain"),
            "elements": (one("-elements") or "").split(),
            "clamp": one("-clamp_value"), "signal": one("-isolation_signal"),
            "sense": one("-isolation_sense"), "location": one("-location"),
            "supply": one("-isolation_supply")}

    def _add_power_state(self, no, pos, opts):
        if not pos:
            self.err(no, "add_power_state without an object")
            return
        for st in opts.get("-state", []):
            if st is not True:
                self.states.setdefault(pos[0], []).append(st)

    def _load_upf(self, no, pos, opts):
        """The supply ports of a loaded file appear under its scope."""
        scope = opts.get("-scope", [""])[0]
        path = pos[0] if os.path.isabs(pos[0]) else os.path.join(ROOT, pos[0])
        if not os.path.exists(path):
            self.err(no, f"{pos[0]} does not exist")
            return
        sub = Intent(path)
        for e in sub.errors:
            self.errors.append(e)
        for port in sub.supply_ports:
            self.supply_ports[f"{scope}/{port}"] = no
        self.loaded.append((scope, sub))

    def _set_retention(self, no, pos, opts):
        self.err(no, "retention is not part of this design's intent")


# ---- the netlist --------------------------------------------------------------

class Netlist:
    """The scope module of a yosys JSON netlist, hierarchy kept."""

    def __init__(self, path, top):
        self.j = json.load(open(path))["modules"]
        self.top = self._module(top)
        self.name = top

    def _module(self, name):
        for k, m in self.j.items():
            if k == name or k.split("\\")[-1] == name:
                return m
        raise SystemExit(f"module {name} is not in the netlist")

    def cell(self, inst):
        """The cell of the scope with this instance name, or None."""
        return self.top["cells"].get(inst)

    def module_of(self, inst):
        return self._module(self.top["cells"][inst]["type"])

    def ports_of(self, inst, direction):
        return {p: d for p, d in self.module_of(inst)["ports"].items()
                if d["direction"] == direction}

    def has_net(self, inst, net):
        """A net or port called `net` inside instance `inst` ('' is the scope)."""
        m = self.top if inst == "" else self.module_of(inst)
        return net in m["netnames"] or net in m["ports"]

    def bits(self, inst, port):
        return [b for b in self.top["cells"][inst]["connections"].get(port, [])
                if isinstance(b, int)]

    def drivers(self, bits):
        """{(cell, port)} that drive any of these bits in the scope."""
        want, out = set(bits), set()
        for name, c in self.top["cells"].items():
            dirs = c.get("port_directions")
            if dirs is None:
                dirs = {p: d["direction"]
                        for p, d in self._module(c["type"])["ports"].items()}
            for p, bs in c["connections"].items():
                if dirs.get(p) == "output" and want & {b for b in bs if isinstance(b, int)}:
                    out.add((name, p))
        for p, d in self.top["ports"].items():
            if d["direction"] == "input" and want & set(d["bits"]):
                out.add(("<port>", p))
        return out

    def readers(self, bits):
        """{(cell, port)} that read any of these bits in the scope."""
        want, out = set(bits), set()
        for name, c in self.top["cells"].items():
            dirs = c.get("port_directions")
            if dirs is None:
                dirs = {p: d["direction"]
                        for p, d in self._module(c["type"])["ports"].items()}
            for p, bs in c["connections"].items():
                if dirs.get(p) == "input" and want & {b for b in bs if isinstance(b, int)}:
                    out.add((name, p))
        for p, d in self.top["ports"].items():
            if d["direction"] == "output" and want & set(d["bits"]):
                out.add(("<port>", p))
        return out

    def net_bits(self, net):
        m = self.top
        if net in m["ports"]:
            return m["ports"][net]["bits"]
        if net in m["netnames"]:
            return m["netnames"][net]["bits"]
        return None


def rtl_clamps(path):
    """{input port of the clamp module: 0 or 1}, read from its assigns."""
    out = {}
    for m in re.finditer(r"assign\s+(\w+)_o\s*=\s*([^;]+);", open(path).read()):
        name, rhs = m.group(1), m.group(2)
        if "pass" not in rhs:
            continue
        if re.search(r"(&&|&)\s*(\{[^}]*\{pass\}\}|pass)", rhs):
            out[name + "_i"] = "0"
        elif re.search(r"(\|\||\|)\s*(\{[^}]*\{!pass\}\}|!pass)", rhs):
            out[name + "_i"] = "1"
        else:
            out[name + "_i"] = "?"
    return out


# ---- the checks ---------------------------------------------------------------

def split_ref(ref):
    """'a.b/x' -> ('a.b', 'x'); 'x' -> ('', 'x')."""
    if "/" in ref:
        inst, name = ref.rsplit("/", 1)
        return inst, name
    return "", ref


def check(upf, nl, iso_rtl):
    errs = list(upf.errors)

    def err(msg):
        errs.append(msg)

    switched = {}       # domain -> elements, for domains fed by a switch
    aon = [d for d, v in upf.domains.items() if v["scope"]]
    if len(aon) != 1:
        err(f"expected one domain with -include_scope (the always-on one), found {aon}")
    aon_supply = upf.domains[aon[0]]["supply"] if aon else None

    for name, d in upf.domains.items():
        for e in d["elements"]:
            if nl.cell(e) is None:
                err(f"domain {name}: instance {e} does not exist in {nl.name}")
        if not upf.states.get(name):
            err(f"domain {name} has no power states")
        if not d["scope"]:
            switched[name] = [e for e in d["elements"] if nl.cell(e) is not None]

    inside = {e for es in switched.values() for e in es}

    # the switch
    for name, sw in upf.switches.items():
        dom = sw["domain"]
        if dom not in switched:
            err(f"switch {name}: {dom} is not a switched domain")
            continue
        if not sw["-ack_port"]:
            err(f"switch {name} has no acknowledge port; the controller "
                f"cannot know when the rail is up")
        if not sw["-control_port"]:
            err(f"switch {name} has no control port")
        if not sw["-on_state"] or not sw["-off_state"]:
            err(f"switch {name} needs an on state and an off state")
        out_net = sw["-output_supply_port"][0][1] if sw["-output_supply_port"] else None
        dom_power = upf.supply_sets.get(upf.domains[dom]["supply"], {}).get("power")
        if out_net != dom_power:
            err(f"switch {name} drives {out_net}, but {dom} is powered from {dom_power}")
        in_net = sw["-input_supply_port"][0][1] if sw["-input_supply_port"] else None
        if in_net != upf.supply_sets.get(aon_supply, {}).get("power"):
            err(f"switch {name} takes its input from {in_net}, not from the "
                f"always-on supply")
        for kind in ("-control_port", "-ack_port"):
            for w in sw[kind]:
                net = w[1]
                bits = nl.net_bits(net)
                if bits is None:
                    err(f"switch {name}: net {net} does not exist in {nl.name}")
                elif kind == "-control_port":
                    for cell, port in nl.drivers(bits):
                        if cell in inside:
                            err(f"switch {name}: its enable {net} is driven by "
                                f"{cell}/{port}, inside the domain it switches")
    for dom in switched:
        if not any(sw["domain"] == dom for sw in upf.switches.values()):
            err(f"domain {dom} has its own supply but no switch")
        sts = " ".join(upf.states.get(dom, []))
        if "OFF" not in sts.upper():
            err(f"switched domain {dom} has no off state")

    # isolation: every output of a switched element, once
    covered = {}
    for name, iso in upf.isolation.items():
        where = f"isolation {name}"
        if iso["domain"] not in switched:
            err(f"{where}: {iso['domain']} is not a switched domain")
            continue
        if iso["clamp"] is None:
            err(f"{where} has no clamp value")
        elif iso["clamp"] not in ("0", "1", "latch"):
            err(f"{where}: clamp value {iso['clamp']} is not 0, 1 or latch")
        if iso["signal"] is None:
            err(f"{where} has no isolation signal")
        else:
            inst, net = split_ref(iso["signal"])
            if inst.split("/")[0] in inside or inst in inside:
                err(f"{where}: its enable {iso['signal']} comes from inside "
                    f"the domain it isolates")
            elif inst and nl.cell(inst) is None:
                err(f"{where}: instance {inst} does not exist in {nl.name}")
            elif not nl.has_net(inst, net):
                err(f"{where}: {iso['signal']} does not exist")
        if iso["sense"] not in ("high", "low"):
            err(f"{where} does not say which level of its enable isolates")
        if iso["location"] != "parent":
            err(f"{where}: the cells must sit in the parent (always-on) "
                f"domain, not '{iso['location']}'")
        if iso["supply"] != aon_supply:
            err(f"{where}: the cells must run from the always-on supply "
                f"{aon_supply}, not {iso['supply']}")
        if not iso["elements"]:
            err(f"{where} names no ports")
        for ref in iso["elements"]:
            inst, port = split_ref(ref)
            if inst not in inside:
                err(f"{where}: {ref} is not a port of a switched instance")
                continue
            if port not in nl.module_of(inst)["ports"]:
                err(f"{where}: port {ref} does not exist")
                continue
            if nl.module_of(inst)["ports"][port]["direction"] != "output":
                err(f"{where}: {ref} is not an output")
                continue
            if (inst, port) in covered:
                err(f"{ref} is isolated twice, by {covered[(inst, port)]} and {name}")
            covered[(inst, port)] = name

    clamps = rtl_clamps(iso_rtl) if iso_rtl else {}
    for inst in sorted(inside):
        for port in sorted(nl.ports_of(inst, "output")):
            strat = covered.get((inst, port))
            if strat is None:
                err(f"output {inst}/{port} of a switched domain has no isolation")
            readers = nl.readers(nl.bits(inst, port))
            cells = {c for c, _ in readers}
            iso_cells = {c for c in cells
                         if c != "<port>" and nl.top["cells"][c]["type"].split("\\")[-1] == ISO_MODULE}
            if cells - iso_cells:
                other = sorted(f"{c}/{p}" for c, p in readers if c not in iso_cells)
                err(f"output {inst}/{port} reaches {', '.join(other[:3])} "
                    f"without going through the clamp module")
            # the UPF and the RTL clamp must agree
            if strat is not None and clamps:
                for c, p in readers:
                    if c in iso_cells:
                        got = clamps.get(p)
                        want = upf.isolation[strat]["clamp"]
                        if got is None:
                            err(f"{inst}/{port}: the RTL clamp module does "
                                f"nothing with its input {p}")
                        elif got != want:
                            err(f"{inst}/{port}: the UPF clamps to {want}, "
                                f"the RTL clamp module to {got}")

    # the domain's clock and reset come from the always-on side
    for inst in sorted(inside):
        for port in nl.ports_of(inst, "input"):
            if port not in ("clk", "rst_n"):
                continue
            for cell, p in nl.drivers(nl.bits(inst, port)):
                if cell in inside:
                    err(f"{inst}/{port} is driven by {cell}/{p}, inside the "
                        f"switched domain")
    return errs


# ---- building the netlist ----------------------------------------------------

def rtl_files():
    mk = open(os.path.join(ROOT, "sim", "Makefile")).read()
    m = re.search(r"^RTL_SRCS\s*[:?]?=\s*((?:.*\\\n)*.*)$", mk, re.M)
    names = m.group(1).replace("\\\n", " ").split()
    out = []
    for n in names:
        n = n.replace("$(RTL_DIR)", os.path.join(ROOT, "rtl"))
        n = n.replace("$(PKG)", os.path.join(ROOT, "rtl", "pkg", "coh_pkg.sv"))
        out.append(n)
    return out


def make_json(top, dst, defines=()):
    """sv2v, then yosys with the hierarchy kept."""
    work = os.path.dirname(dst)
    os.makedirs(work, exist_ok=True)
    v = os.path.join(work, f"{top}.upfcheck.v")
    cmd = ["sv2v", "-DSYNTHESIS"] + [f"-D{d}" for d in defines] + [f"--write={v}"] + rtl_files()
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("sv2v failed:\n" + r.stdout + r.stderr)
    yosys = os.environ.get("YOSYS", "yosys")
    # Only the scope, the controller and the clamp module are read from the
    # inside. Everything else is a black box, so this takes seconds.
    script = (f"read_verilog -defer {v}; hierarchy -top {top}; "
              f"blackbox * A:top %d *pwr_ctrl* %d *{ISO_MODULE}* %d; proc; "
              f"write_json {dst}")
    r = subprocess.run([yosys, "-q", "-p", script], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("yosys failed:\n" + (r.stdout + r.stderr)[-2000:])
    return dst


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--upf", default=os.path.join(ROOT, "upf", "tile.upf"))
    ap.add_argument("--top", default="tile_top")
    ap.add_argument("--json", default=None,
                    help="yosys JSON of --top; built with sv2v and yosys if absent")
    ap.add_argument("--iso-rtl", default=os.path.join(ROOT, "rtl", "pwr", "l1_iso.sv"))
    args = ap.parse_args()

    js = args.json or os.path.join(ROOT, "sim", "upf", f"{args.top}.json")
    if not args.json:
        make_json(args.top, js)
    upf = Intent(args.upf)
    errs = check(upf, Netlist(js, args.top), args.iso_rtl)
    for e in errs:
        print("ERROR:", e)
    n_out = sum(len(i["elements"]) for i in upf.isolation.values())
    if errs:
        print(f"{args.upf}: {len(errs)} error(s)")
        return 1
    print(f"{args.upf}: clean. {len(upf.domains)} domains, {len(upf.switches)} "
          f"switch, {len(upf.isolation)} isolation strategies on {n_out} "
          f"ports, power states for {', '.join(sorted(upf.states))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
