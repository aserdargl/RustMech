"""Keep Qt's process-wide setup from leaking across tests."""

import os
import sys

import pytest
from tests import WINDOWS_TEST_SCRATCH


if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if os.name == "nt":
        pytest_temp = WINDOWS_TEST_SCRATCH / "pytest_temp_x"
        pytest_temp.mkdir(parents=True, exist_ok=True)
        if not os.environ.get("PYTEST_DEBUG_TEMPROOT"):
            os.environ["PYTEST_DEBUG_TEMPROOT"] = str(pytest_temp)
        if config.pluginmanager.hasplugin("cacheprovider"):
            config.inicfg.setdefault("cache_dir", str(WINDOWS_TEST_SCRATCH / "pytest_cache_x"))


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
