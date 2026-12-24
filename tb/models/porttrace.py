"""Port trace: the value of every port of one block instance, every cycle.

The power flow replays the inputs into the block's mapped netlist and checks
the netlist's outputs against the ones recorded here (syn/replay.py).

File format, one block per file:

  # top <module>
  # in  <name> <width>        in declaration order, clk left out
  # out <name> <width>
  <repeat> <inputs hex> <outputs hex>

Ports are packed first-declared at the most significant end. A line stands
for <repeat> consecutive cycles with the same values.

Sample in the middle of the cycle, on the falling clock edge. By then every
input has the value the block's flops will take at the next rising edge,
whether it comes from another block's register or from the testbench, and
every output has settled on those inputs. Sampling just after the rising
edge is wrong for a block the testbench drives: its inputs are still the
ones the edge has already taken.

Read-only: drives nothing.
"""

import re
from pathlib import Path

_PORT = re.compile(r"^\s*(input|output)\b[^;/]*?\b(\w+)\s*,?\s*(//.*)?$")


def module_ports(rtl_file, module):
    """(direction, name) of each port in an ANSI module header."""
    text = Path(rtl_file).read_text()
    m = re.search(r"^module\s+%s\b" % re.escape(module), text, re.M)
    if not m:
        raise ValueError(f"{module} not found in {rtl_file}")
    body = text[m.end():]
    end = re.search(r"^\s*\)\s*;", body, re.M)
    ports = []
    for line in body[:end.start()].splitlines():
        pm = _PORT.match(line)
        if pm:
            ports.append((pm.group(1), pm.group(2)))
    if not ports:
        raise ValueError(f"no ports parsed for {module}")
    return ports


def _width(handle):
    try:
        return len(handle)
    except TypeError:
        return 1


class PortTrace:
    def __init__(self, inst, rtl_file, module, out_path, skip=("clk",)):
        self.ins, self.outs = [], []
        for direction, name in module_ports(rtl_file, module):
            if name in skip:
                continue
            h = getattr(inst, name)
            (self.ins if direction == "input" else self.outs).append(
                (name, h, _width(h)))
        self.in_hex = (sum(w for _, _, w in self.ins) + 3) // 4
        self.out_hex = (sum(w for _, _, w in self.outs) + 3) // 4
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        self.f = open(out_path, "w")
        self.f.write(f"# top {module}\n")
        for name, _, w in self.ins:
            self.f.write(f"# in {name} {w}\n")
        for name, _, w in self.outs:
            self.f.write(f"# out {name} {w}\n")
        self.last = None
        self.rep = 0
        self.cycles = 0

    @staticmethod
    def _pack(ports):
        v = 0
        for _, h, w in ports:
            v = (v << w) | int(h.value)
        return v

    def sample(self):
        cur = (self._pack(self.ins), self._pack(self.outs))
        self.cycles += 1
        if cur == self.last:
            self.rep += 1
            return
        self._flush()
        self.last, self.rep = cur, 1

    def _flush(self):
        if self.last is not None:
            self.f.write("%d %0*x %0*x\n" % (self.rep, self.in_hex, self.last[0],
                                             self.out_hex, self.last[1]))

    def close(self):
        self._flush()
        self.last = None
        self.f.close()


def first_difference(path_a, path_b):
    """First cycle on which two traces of the same ports differ, or None.

    Returns (cycle, line of a, line of b). The headers have to match.
    """
    def cycles(path):
        with open(path) as f:
            for line in f:
                if line.startswith("#"):
                    yield line.rstrip()
                    continue
                rep, ins, outs = line.split()
                for _ in range(int(rep)):
                    yield (ins, outs)
    n = 0
    a, b = cycles(path_a), cycles(path_b)
    while True:
        x, y = next(a, None), next(b, None)
        if x is None and y is None:
            return None
        if x != y:
            return n, x, y
        if not isinstance(x, str):
            n += 1
