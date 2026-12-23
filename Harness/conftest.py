"""Let the harness tests run from the repository root as well as from here.

The modules import each other by bare name, and the tools tests build their
fixtures relative to the active workspace. Both are pinned to this folder so
the suite behaves the same wherever pytest is started from.
"""
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import pytest  # noqa: E402

import runtime  # noqa: E402


@pytest.fixture(autouse=True)
def _harness_workspace():
    """Bind every harness test to the harness folder as its workspace."""
    token = runtime.set_workspace(HARNESS_DIR)
    try:
        yield HARNESS_DIR
    finally:
        runtime.reset_workspace(token)
