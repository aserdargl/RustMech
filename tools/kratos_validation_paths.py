"""Storage for disposable Kratos verification runs."""

from pathlib import Path
import sys


def verification_path(name: str, *, directory: bool = False) -> Path:
    if sys.platform == "win32":
        root = Path("C:/test/test_rustmech/temp_test_x")
        return root / (f"{name}_x" if directory else name)
    return Path(__file__).resolve().parents[1] / "build" / name
