"""Keep Qt's process-wide setup from leaking across tests."""

import os
import sys
from pathlib import Path

import pytest


if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if os.name == "nt":
        scratch = Path("C:/test/test_rustmech/temp_test_x")
        scratch.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(scratch))
        config.inicfg.setdefault("cache_dir", str(scratch / "pytest_cache_x"))


@pytest.fixture(scope="module", autouse=True)
def restore_qt_application_filters():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    names = ("_rustmech_copy_support", "_rustmech_caption_service")
    attribute = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
    previous = {name: getattr(app, name, None) for name in names}
    native_dialogs_disabled = QApplication.testAttribute(attribute)
    yield

    app = QApplication.instance()
    if app is None:
        return
    for name, original in previous.items():
        installed = getattr(app, name, None)
        if installed is original:
            continue
        if installed is not None:
            app.removeEventFilter(installed)
            if frame := getattr(installed, "_native_frame", None):
                app.removeNativeEventFilter(frame)
            delattr(app, name)
            installed.deleteLater()
        if original is not None:
            setattr(app, name, original)
            app.installEventFilter(original)
            if frame := getattr(original, "_native_frame", None):
                app.installNativeEventFilter(frame)
    app.setAttribute(attribute, native_dialogs_disabled)
