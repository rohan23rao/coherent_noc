"""The formal proofs, and a check that they can fail.

scripts/formal.py proves the order of the power controls, the clock gate and
the sleep policy with SymbiYosys. Each proof is then run on a copy of the
RTL with one thing broken; a proof that still passes there proves nothing.
"""

import os
import shutil
import subprocess
import sys

import pytest

from runner import REPO_ROOT, SIM_DIR

NEW_YOSYS = "/opt/yosys-new/bin"
ENV = dict(os.environ)
if os.path.isdir(NEW_YOSYS):
    ENV["PATH"] = NEW_YOSYS + os.pathsep + ENV["PATH"]

pytestmark = pytest.mark.skipif(
    not (shutil.which("sby", path=ENV["PATH"]) and shutil.which("sv2v")
         and shutil.which("z3")),
    reason="needs SymbiYosys, sv2v and z3")


def formal(target, out, rtl=None):
    cmd = [sys.executable, str(REPO_ROOT / "scripts" / "formal.py"),
           "--out", str(out)]
    if rtl:
        cmd += ["--rtl", str(rtl)]
    r = subprocess.run(cmd + [target], capture_output=True, text=True, env=ENV)
    return r.returncode, r.stdout + r.stderr


def test_power_controller_order_is_proven():
    rc, log = formal("pwr_ctrl", SIM_DIR / "formal")
    assert rc == 0, log
    assert "assertions PASS, 6 of 6 covers reached" in log, log


def test_clock_gate_is_proven():
    rc, log = formal("clk_gate", SIM_DIR / "formal")
    assert rc == 0, log
    assert "assertions PASS, 4 of 4 covers reached" in log, log


def test_sleep_policy_is_proven():
    rc, log = formal("sleep_policy", SIM_DIR / "formal")
    assert rc == 0, log
    assert "assertions PASS, 4 of 4 covers reached" in log, log


# (target, file, what is broken, text, replacement)
BROKEN = [
    ("pwr_ctrl", "pwr/pwr_ctrl.sv", "clamp and reset in the same step",
     """          state_q <= PWR_ISO_ON;
          iso_q   <= 1'b1;""",
     """          state_q  <= PWR_ISO_ON;
          iso_q    <= 1'b1;
          l1_rst_q <= 1'b1;"""),
    ("pwr_ctrl", "pwr/pwr_ctrl.sv", "clock back without the acknowledge",
     """          if (l1_sw_ack_i) begin
            state_q  <= PWR_CLK_ON;""",
     """          if (1'b1) begin
            state_q  <= PWR_CLK_ON;"""),
    ("pwr_ctrl", "pwr/pwr_ctrl.sv", "clamps open before reset is released",
     """          state_q  <= PWR_RST_OFF;
          l1_rst_q <= 1'b0;""",
     """          state_q  <= PWR_RST_OFF;
          iso_q    <= 1'b0;"""),
    ("pwr_ctrl", "pwr/pwr_ctrl.sv", "no wake from OFF",
     """        PWR_OFF: begin
          if (wake) begin""",
     """        PWR_OFF: begin
          if (wake && !sleep_req_i) begin"""),
    ("clk_gate", "lib/clk_gate.sv", "an AND gate with no latch",
     "assign clk_o = clk_i && en_q;",
     "assign clk_o = clk_i && (en_i || test_en_i);"),
    ("clk_gate", "lib/clk_gate.sv", "a latch open in the wrong phase",
     "if (!clk_i) begin",
     "if (clk_i) begin"),
    ("sleep_policy", "pwr/sleep_policy.sv", "a timeout of 0 read as 0 cycles",
     "assign reached = (timeout_i != '0) && (idle_q >= timeout_i);",
     "assign reached = (idle_q >= timeout_i);"),
    ("sleep_policy", "pwr/sleep_policy.sv", "the count cleared outside RUN",
     "assign active = core_req_valid_i || (l1_run_i && !l1_quiet_i);",
     "assign active = core_req_valid_i || !l1_quiet_i;"),
    ("sleep_policy", "pwr/sleep_policy.sv", "asks one cycle early",
     "assign reached = (timeout_i != '0) && (idle_q >= timeout_i);",
     "assign reached = (timeout_i != '0) && (idle_q + 1'b1 >= timeout_i);"),
]


@pytest.mark.parametrize("target,path,what,find,replace", BROKEN,
                         ids=[b[2] for b in BROKEN])
def test_broken_rtl_fails_the_proof(target, path, what, find, replace, tmp_path):
    rtl = tmp_path / "rtl"
    shutil.copytree(REPO_ROOT / "rtl", rtl)
    text = (rtl / path).read_text()
    assert text.count(find) == 1, f"'{what}': the text to break is not there once"
    (rtl / path).write_text(text.replace(find, replace))
    rc, log = formal(target, tmp_path / "out", rtl)
    assert rc != 0 and "assertions PASS" not in log, (
        f"the proof still passes with {what}:\n{log[-1500:]}")
