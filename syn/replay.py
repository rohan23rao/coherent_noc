#!/usr/bin/env python3
"""Replay a recorded port trace into a mapped netlist.

The trace (tb/models/porttrace.py) holds every input and output of one block,
every cycle, from the system simulation. This drives the inputs into the
block's gate-level netlist, compares every output on every cycle, and dumps
the switching activity as SAIF for the power report.

Zero delay: the cells are functional models written from the Liberty by
yosys, so there are no glitches in the activity. The arrays are the
behavioural sram_1rw, not gates.

Usage:
  replay.py --netlist N.v --trace T --lib L.lib --out DIR [--dump A.saif]
            [--period-ps 1250] [--from CYCLE --to CYCLE]
Exit status is nonzero if any output differs.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
WORK = os.path.join(HERE, ".work")

# Clock-gating cells have no `function` in the Liberty, so yosys cannot write
# a model for them. Latch open while the clock is low, as in the cell.
ICG_MODEL = """
module {name}({ports});
  input {inputs};
  output {out};
  reg en_l;
  always @* if (!{clk}) en_l = {enable};
  assign {out} = {clk} & en_l;
endmodule
"""


def clock_gate_cells(lib):
    """{cell: {"clk", "en", "test" (or None), "out"}} for the Liberty's
    integrated clock gates, from the clock_gate_* pin attributes."""
    cells, cell, pin = {}, None, None
    roles = {"clock_gate_clock_pin": "clk", "clock_gate_enable_pin": "en",
             "clock_gate_test_pin": "test", "clock_gate_out_pin": "out"}
    with open(lib, errors="replace") as f:
        for line in f:
            m = re.match(r'\s*cell\s*\(\s*"?([\w.]+)"?\s*\)', line)
            if m:
                cell, pin = m.group(1), None
                continue
            m = re.match(r'\s*pin\s*\(\s*"?(\w+)"?\s*\)', line)
            if m:
                pin = m.group(1)
                continue
            if "clock_gating_integrated_cell" in line and cell:
                cells[cell] = {"test": None}
                continue
            m = re.match(r'\s*(clock_gate_\w+_pin)\s*:\s*"?true"?', line)
            if m and cell in cells and pin:
                cells[cell][roles[m.group(1)]] = pin
    return {c: p for c, p in cells.items()
            if all(k in p for k in ("clk", "en", "out"))}


def cell_models(lib):
    """Verilog for every cell in the Liberty, cached next to the netlists."""
    os.makedirs(WORK, exist_ok=True)
    dst = os.path.join(WORK, "cells2_" + os.path.basename(lib) + ".v")
    if os.path.exists(dst) and os.path.getmtime(dst) > os.path.getmtime(lib):
        return dst
    yosys = os.environ.get("YOSYS", "yosys")
    r = subprocess.run(
        [yosys, "-q", "-p",
         f"read_liberty -ignore_miss_func {lib}; write_verilog -noattr {dst}"],
        capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit("yosys could not write the cell models")
    text = open(dst).read()
    for name, p in sorted(clock_gate_cells(lib).items()):
        # whatever yosys wrote for the cell has no function in it
        text = re.sub(r"^module\s+\\?%s\s*\(.*?^endmodule\n" % re.escape(name),
                      "", text, flags=re.M | re.S)
        ins = [p["clk"], p["en"]] + ([p["test"]] if p["test"] else [])
        text += ICG_MODEL.format(
            name=name, ports=", ".join(ins + [p["out"]]),
            inputs=", ".join(ins), out=p["out"], clk=p["clk"],
            enable=" | ".join(ins[1:]))
    open(dst, "w").write(text)
    return dst


def plain_names(netlist, dst):
    """Copy of a netlist with only plain net and instance names.

    yosys names a flattened net after the RTL signal, with brackets and dots
    in an escaped identifier (\\pk_msg_q[2] ), and declares a one-bit signal
    as a [0:0] vector. The simulator writes such a net into the SAIF under a
    name OpenSTA does not find, so its pins get no activity: a fifth of the
    pins of a sky130 netlist, where flop outputs keep their RTL names. Both
    tools read this copy instead. Ports keep their names.
    """
    text = open(netlist).read()
    ports = set(re.findall(r"^\s*(?:input|output|inout)\s+(?:\[[^\]]*\]\s*)?"
                           r"(\\\S+|\w+)\s*;", text, re.M))
    taken = set(re.findall(r"(?<![\\\w$])[A-Za-z_]\w*", text))
    names = {}

    def rename(m):
        name = m.group(0).strip()
        if name in ports:
            return m.group(0)
        if name not in names:
            new = re.sub(r"\W", "_", name[1:])
            if not re.match(r"[A-Za-z_]", new):
                new = "n_" + new
            base, k = new, 0
            while new in taken:
                k += 1
                new = f"{base}_{k}"
            taken.add(new)
            names[name] = new
        return names[name]

    # the blank that ends an escaped name goes with it
    text = re.sub(r"\\\S+\s", rename, text)
    # one-bit vectors become scalars
    one = set(re.findall(r"^\s*wire\s+\[0:0\]\s+(\w+)\s*;", text, re.M)) - ports
    text = re.sub(r"^(\s*wire)\s+\[0:0\]\s+(\w+)(\s*;)",
                  lambda m: (f"{m.group(1)} {m.group(2)}{m.group(3)}"
                             if m.group(2) in one else m.group(0)),
                  text, flags=re.M)
    text = re.sub(r"\b(\w+)\s*\[0\]",
                  lambda m: m.group(1) if m.group(1) in one else m.group(0), text)
    with open(dst, "w") as f:
        f.write(text)
    return dst


def trace_ports(path):
    top, ins, outs = None, [], []
    with open(path) as f:
        for line in f:
            if not line.startswith("#"):
                break
            w = line.split()
            if w[1] == "top":
                top = w[2]
            elif w[1] == "in":
                ins.append((w[2], int(w[3])))
            elif w[1] == "out":
                outs.append((w[2], int(w[3])))
    return top, ins, outs


def clock_enable(path):
    """The input of a trace that is not a port but says in which cycles the
    block's clock has an edge, or None if the clock always runs."""
    with open(path) as f:
        for line in f:
            if not line.startswith("#"):
                break
            w = line.split()
            if w[1] == "clock_enable":
                return w[2]
    return None


def netlist_ports(netlist, top):
    """{name: (direction, width)} of the top module of a yosys netlist."""
    text = open(netlist).read()
    m = re.search(r"^module\s+\\?%s\s*\(" % re.escape(top), text, re.M)
    if not m:
        raise SystemExit(f"module {top} not in {netlist}")
    body = text[m.end():]
    body = body[:body.index("\nendmodule")]
    ports = {}
    for d, hi, lo, name in re.findall(
            r"^\s*(input|output)\s*(?:\[(\d+):(\d+)\])?\s*\\?(\S+?)\s*;", body, re.M):
        ports[name] = (d, int(hi) - int(lo) + 1 if hi else 1)
    return ports


TB = r"""`timescale 1ps/1ps
// Generated by syn/replay.py for one netlist. The trace is read at run time:
//   +trace=<file>   lines of "<repeat> <inputs hex> <outputs hex>"
//   +dump=<file>    activity file to write
//   +from=<cycle> +to=<cycle>   window of the run to dump (default: all)
module replay_tb;
  logic clk = 1'b0;
  logic [{iw}-1:0] in_v, in_n;
{gate}
  wire  [{ow}-1:0] out_v;
  logic [{ow}-1:0] out_e;

  {top} dut (
    {conns}
  );

  initial forever begin
    #{half} clk = 1'b1;
    #({period} - {half}) clk = 1'b0;
  end

  string       trace, dump, line;
  int          fd, got;
  int unsigned rep, cyc, errs, from, to;
  initial begin
    if (!$value$plusargs("trace=%s", trace)) $fatal(1, "no +trace");
    if (!$value$plusargs("dump=%s", dump)) dump = "";
    if (!$value$plusargs("from=%d", from)) from = 0;
    if (!$value$plusargs("to=%d", to)) to = 32'hffff_ffff;
    fd = $fopen(trace, "r");
    if (fd == 0) $fatal(1, "cannot open %s", trace);
    cyc = 0; errs = 0;
    // The trace starts in reset. The cell models reset on the falling edge of
    // their reset pin, so the inputs go high for a moment first, with the
    // clock still low, to give them that edge.
    in_v = '1;
    #1;
    while ($fgets(line, fd) != 0) begin
      if (line.len() == 0 || line[0] == "#") continue;
      got = $sscanf(line, "%d %h %h", rep, in_n, out_e);
      if (got != 3) $fatal(1, "bad trace line at cycle %0d", cyc);
      for (int unsigned r = 0; r < rep; r++) begin
        in_v = in_n;
        if (cyc == from && dump != "") begin
          $dumpfile(dump);
          $dumpvars(0, replay_tb);
        end
        #({period} / 4);
        if (out_v !== out_e) begin
          errs++;
          if (errs <= 10) begin
            $display("MISMATCH cycle %0d", cyc);
{diag}
          end
        end
        @(posedge clk);
        #1;
        cyc++;
        if (cyc == to) begin
          $display("REPLAY cycles %0d mismatches %0d", cyc, errs);
          $finish;
        end
      end
    end
    $display("REPLAY cycles %0d mismatches %0d", cyc, errs);
    $finish;
  end
endmodule
"""


# The block's clock when the trace says in which cycles it runs: the same
# latch and AND as a clock gate, so a pulse is whole or absent.
GATE = """  logic clk_run_l;
  wire  clk_dut;
  always @* if (!clk) clk_run_l = in_v[{bit}];
  assign clk_dut = clk & clk_run_l;"""


def build_tb(top, ins, outs, period, has_clk=True, clk_en=None):
    iw = sum(w for _, w in ins)
    ow = sum(w for _, w in outs)
    conns, diag = [], []
    gate = "  wire  clk_dut = clk;"
    pos = iw
    for name, w in ins:
        pos -= w
        if name == clk_en:
            gate = GATE.format(bit=pos)
            continue
        conns.append(f",\n    .{name} (in_v[{pos + w - 1}:{pos}])")
    pos = ow
    for name, w in outs:
        pos -= w
        sl = f"[{pos + w - 1}:{pos}]"
        conns.append(f",\n    .{name} (out_v{sl})")
        diag.append(f'            if (out_v{sl} !== out_e{sl}) '
                    f'$display("  {name}: netlist %h, rtl %h", out_v{sl}, out_e{sl});')
    # a block without flops has no clock port; the test bench clock still
    # paces the trace
    if has_clk:
        conns.insert(0, ",\n    .clk (clk_dut)")
    conns[0] = conns[0][6:]
    return TB.format(iw=iw, ow=ow, top=top, conns="".join(conns), gate=gate,
                     half=period // 2, period=period, diag="\n".join(diag))


def check_ports(trace, netlist):
    top, ins, outs = trace_ports(trace)
    nports = netlist_ports(netlist, top)
    clk_en = clock_enable(trace)
    for name, w in ins + outs:
        if name == clk_en:
            continue
        d = "input" if (name, w) in ins else "output"
        if nports.get(name) != (d, w):
            raise SystemExit(f"port {name}: trace has {d} [{w}], "
                             f"netlist has {nports.get(name)}")
    extra = set(nports) - {n for n, _ in ins + outs} - {"clk"}
    if extra:
        raise SystemExit(f"netlist ports missing from the trace: {sorted(extra)}")
    return top, ins, outs, "clk" in nports, clk_en


def build(netlist, trace, lib, bdir, period_ps, extra=(), vcd=False):
    """Compile the replay binary for a netlist. Reused across traces."""
    top, ins, outs, has_clk, clk_en = check_ports(trace, netlist)
    exe = os.path.join(bdir, "obj", "replay")
    tb = build_tb(top, ins, outs, period_ps, has_clk, clk_en)
    tb_path = os.path.join(bdir, "replay_tb.sv")
    srcs = [os.path.abspath(netlist), cell_models(lib)] + \
           [os.path.abspath(e) for e in extra]
    fresh = (os.path.exists(exe) and os.path.exists(tb_path)
             and open(tb_path).read() == tb
             and all(os.path.getmtime(exe) > os.path.getmtime(f) for f in srcs))
    if fresh:
        return exe
    os.makedirs(bdir, exist_ok=True)
    open(tb_path, "w").write(tb)
    verilator = "/opt/verilator/bin/verilator"
    if not os.path.exists(verilator):
        verilator = shutil.which("verilator")
    # yosys names most nets _123_, which verilator leaves out of a trace
    # unless asked. Depth 2 is the netlist's own nets, not the cells' insides.
    cmd = [verilator, "--binary", "--timing", "-Wno-fatal", "-Wno-lint",
           "-Wno-style", "--trace" if vcd else "--trace-saif",
           "--trace-underscore", "--trace-depth", "2",
           "--top-module", "replay_tb", "--x-assign", "0",
           "-MAKEFLAGS", "OPT_FAST=-O1 OPT_SLOW=-O0",
           "-j", "4", "--Mdir", os.path.join(bdir, "obj"), "-o", "replay",
           "replay_tb.sv"] + srcs
    r = subprocess.run(cmd, cwd=bdir, capture_output=True, text=True)
    open(os.path.join(bdir, "build.log"), "w").write(r.stdout + r.stderr)
    if r.returncode != 0:
        sys.stderr.write((r.stdout + r.stderr)[-3000:])
        raise SystemExit("verilator build failed")
    return exe


def replay(exe, trace, dump=None, dump_from=None, dump_to=None, log=None):
    """Run one trace. Returns (cycles, mismatches)."""
    cmd = [exe, "+trace=" + os.path.abspath(trace)]
    if dump:
        cmd.append("+dump=" + os.path.abspath(dump))
    if dump_from is not None:
        cmd.append(f"+from={dump_from}")
    if dump_to is not None:
        cmd.append(f"+to={dump_to}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if log:
        open(log, "w").write(r.stdout + r.stderr)
    m = re.search(r"REPLAY cycles (\d+) mismatches (\d+)", r.stdout)
    if not m:
        sys.stderr.write((r.stdout + r.stderr)[-3000:])
        raise SystemExit("replay did not finish")
    cycles, errs = int(m.group(1)), int(m.group(2))
    if errs:
        sys.stderr.write("\n".join(r.stdout.splitlines()[:40]) + "\n")
    return cycles, errs


_SAIF_NUM = re.compile(r"\((T0|T1|TZ|TX|TB|TC) (\d+)\)")
_SAIF_DUR = re.compile(r"\(DURATION (\d+)\)")


def saif_difference(later, earlier, out):
    """The activity between the ends of two dumps of one replay.

    Both dumps start at cycle 0 of the same trace; `later` runs longer. A
    dump that starts in the middle of a run is of no use for a window: the
    simulator still counts its duration, and every net's time at 0, from
    time zero. So a window is the difference of two dumps from the start:
    durations, times at 0 and 1, and toggle counts all subtract.
    """
    in_dut = False
    with open(later) as fl, open(earlier) as fe, open(out, "w") as fo:
        for ll, le in zip(fl, fe):
            nl, ne = _SAIF_NUM.findall(ll), _SAIF_NUM.findall(le)
            if "(INSTANCE dut" in ll:
                in_dut = True
            if nl:
                if ll.split("(", 2)[1] != le.split("(", 2)[1] or len(nl) != len(ne):
                    raise SystemExit(f"{later} and {earlier} do not list the "
                                     f"same nets")
                d = [int(b) - int(a) for (_, b), (_, a) in zip(nl, ne)]
                if min(d) < 0:
                    # the test bench's own variables differ between two runs
                    # (where to stop); nothing inside the netlist may
                    if in_dut:
                        raise SystemExit(f"{later}: less activity than "
                                         f"{earlier} on {ll.strip()[:60]}")
                    d = [max(0, x) for x in d]
                it = iter(d)
                ll = _SAIF_NUM.sub(lambda m: f"({m.group(1)} {next(it)})", ll)
            else:
                dl, de = _SAIF_DUR.search(ll), _SAIF_DUR.search(le)
                if dl:
                    ll = f"(DURATION {int(dl.group(1)) - int(de.group(1))})\n"
                elif ll != le:
                    raise SystemExit(f"{later} and {earlier} differ in structure")
            fo.write(ll)
        if fl.readline() or fe.readline():
            raise SystemExit(f"{later} and {earlier} differ in length")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--trace", required=True)
    ap.add_argument("--lib", required=True)
    ap.add_argument("--out", required=True, help="build directory")
    ap.add_argument("--dump", help="activity file to write")
    ap.add_argument("--period-ps", type=int, default=1250)
    ap.add_argument("--from", dest="dump_from", type=int)
    ap.add_argument("--to", dest="dump_to", type=int)
    ap.add_argument("--vcd", action="store_true", help="dump VCD and not SAIF")
    ap.add_argument("--extra", nargs="*", default=[],
                    help="more Verilog sources (array models)")
    args = ap.parse_args()
    exe = build(args.netlist, args.trace, args.lib, args.out, args.period_ps,
                args.extra, args.vcd)
    cycles, errs = replay(exe, args.trace, args.dump, args.dump_from,
                          args.dump_to, os.path.join(args.out, "run.log"))
    print(f"{cycles} cycles replayed, {errs} mismatches")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
