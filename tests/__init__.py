"""Test paketi: testler gercek DoEResults klasorune yazmasin."""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

WINDOWS_TEST_SCRATCH = Path("C:/test/test_rustmech/temp_test_x")

if os.name == "nt":
    _scratch = Path(os.environ.get("PYTEST_DEBUG_TEMPROOT") or WINDOWS_TEST_SCRATCH)
    _scratch.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(_scratch)

if "RUSTMECH_DOE_RESULTS" not in os.environ:
    _results = tempfile.mkdtemp(prefix="rustmech-doe-results-")
    os.environ["RUSTMECH_DOE_RESULTS"] = _results
    atexit.register(shutil.rmtree, _results, ignore_errors=True)
