"""Resolve Windows scratch paths for local RustMech verification tools."""

from pathlib import Path
import sys


WINDOWS_TEST_ROOT = Path("C:/test/test_rustmech")
LEGACY_OUTPUT_ROOT = Path(__file__).resolve().parents[1] / "build"


def verification_root() -> Path:
    return WINDOWS_TEST_ROOT / "temp_test_x" if sys.platform == "win32" else LEGACY_OUTPUT_ROOT


def scratch_directory_name(name: str) -> str:
    return f"{name}_x" if sys.platform == "win32" and not name.endswith("_x") else name
