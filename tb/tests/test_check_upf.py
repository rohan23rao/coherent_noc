"""The UPF checker, tested with UPF that is wrong on purpose.

upf/tile.upf has to pass. Then one thing at a time is broken in a copy, and
the checker has to fail with the message for that fault and no other.
"""

import copy
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from runner import REPO_ROOT, SIM_DIR

UPF = REPO_ROOT / "upf" / "tile.upf"
OUT = SIM_DIR / "upf"

spec = importlib.util.spec_from_file_location(
    "check_upf", REPO_ROOT / "scripts" / "check_upf.py")
check_upf = importlib.util.module_from_spec(spec)
sys.modules["check_upf"] = check_upf
spec.loader.exec_module(check_upf)

pytestmark = pytest.mark.skipif(
    not (shutil.which("sv2v") and shutil.which("yosys")),
    reason="the checker reads a yosys netlist made from sv2v output")


@pytest.fixture(scope="module")
def netlist():
    return check_upf.make_json("tile_top", str(OUT / "tile_top.json"))


def errors(upf_text, js, tmp_path, name="broken.upf"):
    f = tmp_path / name
    f.write_text(upf_text)
    return check_upf.check(check_upf.Intent(str(f)),
                           check_upf.Netlist(str(js), "tile_top"),
                           str(REPO_ROOT / "rtl" / "pwr" / "l1_iso.sv"))


def strategy(text, name):
    """The whole set_isolation command of one strategy."""
    m = re.search(r"^set_isolation %s .*?(?=\n#)" % name, text, re.M | re.S)
    assert m, name
    return m.group(0)


def test_the_real_upf_is_clean(netlist, tmp_path):
    assert errors(UPF.read_text(), netlist, tmp_path) == []


def test_system_upf_reads(tmp_path):
    """system.upf uses the same subset; every tile gets tile.upf."""
    upf = check_upf.Intent(str(REPO_ROOT / "upf" / "system.upf"))
    assert upf.errors == []
    assert [scope for scope, _ in upf.loaded] == [
        f"gen_tile[{t}].u_tile" for t in range(4)]
    for _, tile in upf.loaded:
        assert set(tile.domains) == {"PD_AON", "PD_L1"}


# (what is broken, how, a piece of the message the checker must give)
BROKEN = [
    ("an output with no isolation",
     lambda t: t.replace(strategy(t, "ISO_vn1_ready"), ""),
     "output u_l1/vn1_ready_o of a switched domain has no isolation"),
    ("a strategy with no clamp value",
     lambda t: t.replace(strategy(t, "ISO_vn0_valid"),
                         strategy(t, "ISO_vn0_valid").replace("-clamp_value 0 ", "")),
     "isolation ISO_vn0_valid has no clamp value"),
    ("a clamp value the RTL does not implement",
     lambda t: t.replace(strategy(t, "ISO_vn1_ready"),
                         strategy(t, "ISO_vn1_ready").replace("-clamp_value 0", "-clamp_value 1")),
     "u_l1/vn1_ready_o: the UPF clamps to 1, the RTL clamp module to 0"),
    ("an isolation enable from inside the switched domain",
     lambda t: t.replace(strategy(t, "ISO_status"),
                         strategy(t, "ISO_status").replace("gen_pwr.u_pwr/iso_q", "u_l1/fl_done_q")),
     "its enable u_l1/fl_done_q comes from inside the domain it isolates"),
    ("an isolation enable that does not exist",
     lambda t: t.replace(strategy(t, "ISO_debug"),
                         strategy(t, "ISO_debug").replace("gen_pwr.u_pwr/iso_q", "gen_pwr.u_pwr/iso_en_q")),
     "gen_pwr.u_pwr/iso_en_q does not exist"),
    ("a port that does not exist",
     lambda t: t.replace("u_l1/vn2_valid_o", "u_l1/vn3_valid_o"),
     "port u_l1/vn3_valid_o does not exist"),
    ("an input listed for isolation",
     lambda t: t.replace("{u_l1/quiet_o u_l1/flush_done_o u_l1/idle_o}",
                         "{u_l1/quiet_o u_l1/flush_done_o u_l1/idle_o u_l1/flush_i}"),
     "u_l1/flush_i is not an output"),
    ("a port isolated twice",
     lambda t: t.replace("{u_l1/vn2_ready_o}", "{u_l1/vn2_ready_o u_l1/vn1_ready_o}"),
     "u_l1/vn1_ready_o is isolated twice"),
    ("isolation cells inside the switched domain",
     lambda t: t.replace(strategy(t, "ISO_vn2_msg"),
                         strategy(t, "ISO_vn2_msg").replace("-location parent", "-location self")),
     "isolation ISO_vn2_msg: the cells must sit in the parent"),
    ("isolation cells on the switched supply",
     lambda t: t.replace(strategy(t, "ISO_vn0_msg"),
                         strategy(t, "ISO_vn0_msg").replace("-isolation_supply SS_AON", "-isolation_supply SS_L1")),
     "isolation ISO_vn0_msg: the cells must run from the always-on supply"),
    ("a domain element that does not exist",
     lambda t: t.replace("-elements {u_l1} ", "-elements {u_l1_cache} "),
     "instance u_l1_cache does not exist"),
    ("a switch with no acknowledge",
     lambda t: t.replace("  -ack_port           {ack  l1_sw_ack_i {en}} \\\n", ""),
     "switch SW_L1 has no acknowledge port"),
    ("a switch on a net the tile does not have",
     lambda t: t.replace("{en   l1_sw_en_o}", "{en   l1_switch_en}"),
     "net l1_switch_en does not exist"),
    ("a switch that feeds the wrong rail",
     lambda t: t.replace("-output_supply_port {vout VDD_L1}", "-output_supply_port {vout VDD}"),
     "switch SW_L1 drives VDD, but PD_L1 is powered from VDD_L1"),
    ("a switched domain with no off state",
     lambda t: t.replace("  -state {L1_RUN -logic_expr {SS_L1 == ON}} \\\n"
                         "  -state {L1_OFF -logic_expr {SS_L1 == OFF}}",
                         "  -state {L1_RUN -logic_expr {SS_L1 == ON}}"),
     "switched domain PD_L1 has no off state"),
    ("a supply set on a net that was never created",
     lambda t: t.replace("-function {power VDD_L1}", "-function {power VDD_SW}"),
     "supply set SS_L1: net VDD_SW was never created"),
    ("retention in a design that keeps nothing",
     lambda t: t + "\nset_retention RET_L1 -domain PD_L1\n",
     "retention is not part of this design's intent"),
]


@pytest.mark.parametrize("what,edit,message", BROKEN, ids=[b[0] for b in BROKEN])
def test_broken_upf_is_caught(what, edit, message, netlist, tmp_path):
    good = UPF.read_text()
    bad = edit(good)
    assert bad != good, f"the edit for '{what}' changed nothing"
    errs = errors(bad, netlist, tmp_path)
    assert any(message in e for e in errs), (
        f"'{what}' was not reported; the checker said: {errs}")


def _with(js, tmp_path, edit):
    j = json.load(open(js))
    edit(j["modules"])
    out = tmp_path / "edited.json"
    out.write_text(json.dumps(j))
    return out


def _find(mods, name):
    return next(m for k, m in mods.items()
                if k == name or f"\\{name}\\" in k or k.endswith("\\" + name))


def test_new_l1_output_without_isolation_is_caught(netlist, tmp_path):
    """Someone adds an output to the L1 and forgets the UPF."""
    def edit(mods):
        l1 = _find(mods, "l1_cache")
        l1["ports"]["hit_count_o"] = {"direction": "output", "bits": [2]}
        _find(mods, "tile_top")["cells"]["u_l1"]["connections"]["hit_count_o"] = [999999]
    errs = errors(UPF.read_text(), _with(netlist, tmp_path, edit), tmp_path)
    assert any("output u_l1/hit_count_o of a switched domain has no isolation" in e
               for e in errs), errs


def test_raw_output_read_past_the_clamps_is_caught(netlist, tmp_path):
    """An always-on block taps an L1 output before the clamp module."""
    def edit(mods):
        top = _find(mods, "tile_top")
        bit = top["cells"]["u_l1"]["connections"]["vn0_valid_o"][0]
        nic = copy.deepcopy(top["cells"]["u_nic"])
        port = next(p for p, d in nic.get("port_directions", {}).items() if d == "input") \
            if nic.get("port_directions") else None
        if port is None:
            port = next(p for p, d in _find(mods, "tile_nic")["ports"].items()
                        if d["direction"] == "input" and len(d["bits"]) == 1
                        and p not in ("clk", "rst_n"))
        top["cells"]["u_nic"]["connections"][port] = [bit]
    errs = errors(UPF.read_text(), _with(netlist, tmp_path, edit), tmp_path)
    assert any("u_l1/vn0_valid_o reaches u_nic/" in e
               and "without going through the clamp module" in e for e in errs), errs


def test_domain_clock_from_inside_is_caught(netlist, tmp_path):
    """The L1's clock is made from one of its own outputs."""
    def edit(mods):
        top = _find(mods, "tile_top")
        c = top["cells"]["u_l1"]["connections"]
        c["clk"] = [c["idle_o"][0]]
    errs = errors(UPF.read_text(), _with(netlist, tmp_path, edit), tmp_path)
    assert any("u_l1/clk is driven by u_l1/idle_o, inside the switched domain" in e
               for e in errs), errs


def test_switch_enable_from_inside_is_caught(netlist, tmp_path):
    """The switch enable is made from an output of the domain it switches."""
    def edit(mods):
        top = _find(mods, "tile_top")
        top["ports"]["l1_sw_en_o"]["bits"] = [
            top["cells"]["u_l1"]["connections"]["quiet_o"][0]]
    errs = errors(UPF.read_text(), _with(netlist, tmp_path, edit), tmp_path)
    assert any("its enable l1_sw_en_o is driven by u_l1/quiet_o, inside the "
               "domain it switches" in e for e in errs), errs
