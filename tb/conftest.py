"""Shared pytest config: puts tb/ on sys.path and defines the repo and RTL paths."""

import sys
from pathlib import Path

TB_DIR = Path(__file__).resolve().parent
REPO_ROOT = TB_DIR.parent
RTL_DIR = REPO_ROOT / "rtl"
SIM_DIR = REPO_ROOT / "sim"

if str(TB_DIR) not in sys.path:
    sys.path.insert(0, str(TB_DIR))
