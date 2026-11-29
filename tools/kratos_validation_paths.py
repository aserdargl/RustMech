"""Storage for disposable Kratos verification runs."""

from pathlib import Path
import sys

from tools.project_test_storage import LEGACY_OUTPUT_ROOT, WINDOWS_TEST_ROOT, scratch_directory_name


def verification_path(name: str, *, directory: bool = False) -> Path:
    if sys.platform == "win32":
        root = WINDOWS_TEST_ROOT / "temp_test_x"
        return root / (scratch_directory_name(name) if directory else name)
    return LEGACY_OUTPUT_ROOT / name


def recovery_marker(name: str, run_directory: Path) -> Path:
    if sys.platform == "win32" and run_directory.resolve().is_relative_to(WINDOWS_TEST_ROOT / "temp_test_x"):
        return WINDOWS_TEST_ROOT / "test_assets" / name
    return LEGACY_OUTPUT_ROOT / name
