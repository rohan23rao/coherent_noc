"""No X crosses the L1 isolation, in a simulator with four states.

scripts/check_x.py converts the RTL with sv2v and runs tb/fourstate/tb_iso_x.sv
in Icarus Verilog, once as designed and once with the clamps taken out. The
second run has to fail.
"""

import shutil
import subprocess
import sys

import pytest

from runner import REPO_ROOT, SIM_DIR

pytestmark = pytest.mark.skipif(
    not (shutil.which("sv2v") and shutil.which("iverilog")),
    reason="needs sv2v and Icarus Verilog")


def test_no_x_crosses_the_isolation():
    r = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_x.py"),
         "--out", str(SIM_DIR / "fourstate")],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "X-CHECK PASS" in r.stdout
    assert "the check fails when the clamps are taken out" in r.stdout
