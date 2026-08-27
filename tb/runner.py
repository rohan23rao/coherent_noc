"""cocotb runner wrapper. Each test module calls run() from a plain pytest function.

Build dirs are keyed by toplevel and parameter set, so two parameterisations
of one module do not share a build directory.
"""

import hashlib
import os
from pathlib import Path

from cocotb_tools.runner import get_runner

# cocotb 2.x needs Verilator >= 5.036 and the distro package is 5.020, so the
# local 5.040 build goes first on PATH.
_VERILATOR_BIN = Path("/opt/verilator/bin")
if _VERILATOR_BIN.is_dir():
    os.environ["PATH"] = f"{_VERILATOR_BIN}:{os.environ.get('PATH', '')}"

TB_DIR = Path(__file__).resolve().parent
REPO_ROOT = TB_DIR.parent
RTL_DIR = REPO_ROOT / "rtl"
SIM_DIR = REPO_ROOT / "sim"
WAVE_DIR = SIM_DIR / "waves"

PKG = RTL_DIR / "pkg" / "coh_pkg.sv"
# testbench-only wiring tops
HARNESS_DIR = TB_DIR / "harness"

# same waiver list as `make lint`, so both builds waive the same warnings
WAIVERS = REPO_ROOT / "lint" / "waivers.vlt"
# Testbenches elaborate a subset of the design, so package parameters with no
# consumer in that subset are waived here. The design-level lint does not use
# this file.
WAIVERS_PERFILE = REPO_ROOT / "lint" / "waivers_perfile.vlt"
TEST_DIR = TB_DIR / "tests"

# The simulator imports the test module in its own Python process, without
# pytest's sys.path, so tb/ and tb/tests/ go on PYTHONPATH.
_pypath = [str(TB_DIR), str(TEST_DIR)]
_existing = os.environ.get("PYTHONPATH", "")
if _existing:
    _pypath.append(_existing)
os.environ["PYTHONPATH"] = os.pathsep.join(_pypath)

# -Wall as in `make lint`: a module can lint clean standalone and still warn
# when elaborated with non-default parameters.
BUILD_ARGS = [
    "-Wall",
    "--timing",
    "--assert",
    "-Wno-DECLFILENAME",
]


def lib(name: str) -> Path:
    return RTL_DIR / "lib" / f"{name}.sv"


def _build_dir(toplevel: str, parameters: dict | None) -> Path:
    key = repr(sorted((parameters or {}).items()))
    digest = hashlib.sha1(key.encode()).hexdigest()[:8]
    return SIM_DIR / "sim_build" / f"{toplevel}_{digest}"


def run(
    toplevel: str,
    test_module: str,
    sources: list,
    parameters: dict | None = None,
    seed: int | None = None,
):
    """Build `toplevel` from `sources` and run the cocotb tests in `test_module`."""
    parameters = parameters or {}
    waves = os.environ.get("COCOTB_TRACE", "0") == "1"

    build_args = list(BUILD_ARGS)
    if waves:
        build_args += ["--trace", "--trace-structs"]

    runner = get_runner("verilator")
    # coh_pkg first: every module imports it
    ordered = ([str(WAIVERS), str(WAIVERS_PERFILE), str(PKG)]
               + [str(s) for s in sources if Path(s) != PKG])
    runner.build(
        sources=ordered,
        hdl_toplevel=toplevel,
        parameters=parameters,
        build_args=build_args,
        build_dir=str(_build_dir(toplevel, parameters)),
        always=True,
    )
    # COCOTB_CASE runs one coroutine of a module; `make test TEST=` can only
    # select whole modules.
    testcase = os.environ.get("COCOTB_CASE") or None
    runner.test(
        hdl_toplevel=toplevel,
        test_module=test_module,
        test_dir=str(TEST_DIR),
        build_dir=str(_build_dir(toplevel, parameters)),
        seed=seed,
        waves=waves,
        testcase=testcase,
    )
