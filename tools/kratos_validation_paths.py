"""Storage for disposable Kratos verification runs."""

from pathlib import Path
import sys


WINDOWS_TEST_ROOT = Path("C:/test/test_rustmech")
LEGACY_OUTPUT_ROOT = Path(__file__).resolve().parents[1] / "build"


def verification_path(name: str, *, directory: bool = False) -> Path:
    if sys.platform == "win32":
        root = WINDOWS_TEST_ROOT / "temp_test_x"
        return root / (f"{name}_x" if directory else name)
    return LEGACY_OUTPUT_ROOT / name


def recovery_marker(name: str, run_directory: Path) -> Path:
    if sys.platform == "win32" and run_directory.resolve().is_relative_to(WINDOWS_TEST_ROOT / "temp_test_x"):
        return WINDOWS_TEST_ROOT / "test_assets" / name
    return LEGACY_OUTPUT_ROOT / name
