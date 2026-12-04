"""Load migrated Qt Widgets forms inside the existing desktop event loop."""

import ctypes
import os
import sys
from functools import cache
from pathlib import Path

from PySide6.QtCore import qVersion
from PySide6.QtWidgets import QWidget
from shiboken6 import getCppPointer, wrapInstance


_ROOT = Path(__file__).resolve().parent
_LIBRARY_NAMES = {
    "win32": "rustmech_widgets.dll",
    "darwin": "librustmech_widgets.dylib",
}


@cache
def _native_forms():
    configured_path = os.environ.get("RUSTMECH_QT_WIDGETS_LIBRARY")
    name = _LIBRARY_NAMES.get(sys.platform, "librustmech_widgets.so")
    path = Path(configured_path) if configured_path else _ROOT / "native" / "bin" / name
    if not configured_path and not path.is_file():
        return None

    library = ctypes.PyDLL(str(path.resolve()))
    version = library.rustmech_widgets_qt_version_v1
    version.argtypes = ()
    version.restype = ctypes.c_char_p
    built_version = version().decode("ascii")
    if built_version != qVersion():
        raise RuntimeError(f"RustMech Widgets requires Qt {built_version}; running Qt {qVersion()}.")
    return library


def install_form(window, name):
    """Install the form using the existing dialog, caption and settings store."""
    library = _native_forms()
    if library is None:
        from PySide6.QtUiTools import QUiLoader

        loader = QUiLoader()
        form = loader.load(str(_ROOT / "assets" / "ui" / f"{name}.ui"), window)
    else:
        create = getattr(library, f"rustmech_create_{name}")
        create.argtypes = (ctypes.c_void_p,)
        create.restype = ctypes.c_void_p
        form = wrapInstance(create(getCppPointer(window)[0]), QWidget)

    # Transfer the Designer layout to the existing dialog so the viewport and
    # caption retain the same widget ancestry and layout constraints.
    window.setLayout(form.layout())
    form.deleteLater()
