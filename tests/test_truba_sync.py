from datetime import datetime
import json
import os
from pathlib import Path
from stat import S_IFDIR, S_IFREG
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from studio_style import STUDIO_STYLESHEET
from truba_desktop import DesktopStatus
from truba_jobs import HOST
from truba_shared_session import DesktopSession
from truba_sync import FolderPath, TrubaSession, TrubaSyncWindow
from ui_language import LanguageManager


@pytest.fixture
def sync_window(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    language = LanguageManager(app, settings)
    session = TrubaSession(None, settings)
    session.state_dir = tmp_path
    window = TrubaSyncWindow(session, language)
    window.show()
    try:
        yield window
    finally:
        window.shutdown()
        session.shutdown()
        window.close()
        language.shutdown()


def wait_until(predicate):
    for _ in range(150):
        if predicate():
            return True
        QTest.qWait(10)
    return False


def click_folder(path, name):
    crumb = next(widget for widget in path.crumbs.findChildren(QToolButton)
                 if widget.isVisible() and widget.text() == name)
    assert crumb.cursor().shape() == Qt.CursorShape.PointingHandCursor
    path.scroll.ensureWidgetVisible(crumb, 0, 0)
    assert path.childAt(crumb.mapTo(path, crumb.rect().center())) is crumb
    QTest.mouseClick(crumb, Qt.MouseButton.LeftButton)


def test_folder_path_renders_neutral_text_and_scrolls_without_a_visible_bar(sync_window):
    path = FolderPath("Local inputs")
    path.setStyleSheet(STUDIO_STYLESHEET)
    path.show_folder(r"E:\Results\MeshTest1\truba")
    path.resize(130, path.height())
    path.show()
    try:
        QApplication.processEvents()
        viewport = path.scroll.viewport()
        scrollbar = path.scroll.horizontalScrollBar()
        assert scrollbar.value() == scrollbar.maximum() > 0
        assert not scrollbar.isVisible()

        image = viewport.grab().toImage()
        colors = {image.pixelColor(x, y).getRgb()[:3]
                  for x in range(image.width()) for y in range(image.height())}
        assert len(colors) > 1
        assert all(red == green == blue for red, green, blue in colors)

        position = viewport.rect().center()
        wheel = QWheelEvent(
            QPointF(position), QPointF(viewport.mapToGlobal(position)), QPoint(), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        QApplication.sendEvent(viewport, wheel)
        assert scrollbar.value() < scrollbar.maximum()
    finally:
        path.close()


def test_activating_the_selected_analysis_reopens_its_three_folders(sync_window, tmp_path):
    window = sync_window
    run = tmp_path / "analysis"
    output = run / "output"
    output.mkdir(parents=True)
    remote = "/arf/scratch/tester/RustMech/" + "a" * 32
    registry = tmp_path / "jobs" / "analysis.json"
    registry.parent.mkdir()
    record = dict(host=HOST, username="tester", operation="mechanical", state="downloaded",
                  local_directory=str(run), remote_directory=remote)
    registry.write_text(json.dumps(record), encoding="utf-8")
    modified = datetime(2025, 1, 2, 3, 4, 5).timestamp()
    os.utime(registry, (modified, modified))
    with patch.object(window.remote, "show_folder") as show_remote:
        window.session._status_changed(DesktopStatus(DesktopSession("tester", 10000, "a" * 64)))
        window.refresh()
        assert window.job_table.currentRow() == 0
        assert window.job_table.horizontalHeaderItem(4).text() == "Date / Time"
        assert window.job_table.item(0, 4).text() == "2025-01-02 03:04:05"
        os.utime(registry, (modified, modified + 1))
        window.refresh()
        assert window.job_table.item(0, 4).text() == "2025-01-02 03:04:06"
        window._apply_local_path("input_folder", window.input_path, str(tmp_path))
        window._apply_local_path("output_folder", window.output_path, str(tmp_path))
        window._set_remote_folder(remote + "/output")
        assert window.input_path.folder == window.output_path.folder == str(tmp_path)
        assert window.remote_path.folder == remote + "/output"

        table = window.job_table
        position = table.visualItemRect(table.item(0, 0)).center()
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=position)

        assert Path(window.inputs.file_model.filePath(window.inputs.rootIndex())) == run
        assert Path(window.outputs.file_model.filePath(window.outputs.rootIndex())) == output
        assert window.input_path.folder == str(run)
        assert window.output_path.folder == str(output)
        assert window.remote_path.folder == remote
        show_remote.assert_called_with(window.session.analysis_auth(), remote, browse=False, reload=False)


def test_sync_toggle_pauses_and_resumes_automatic_result_downloads(sync_window, tmp_path):
    window = sync_window
    session = window.session
    auth = DesktopSession("tester", 10000, "a" * 64)
    run = tmp_path / "analysis"
    run.mkdir()
    registry = tmp_path / "jobs" / "analysis.json"
    registry.parent.mkdir()
    record = dict(host=HOST, username=auth.username, operation="mechanical", background=True,
                  submission_attempted=True, state="PENDING|Priority", local_directory=str(run))
    registry.write_text(json.dumps(record), encoding="utf-8")

    def download(saved, _auth):
        (run / "output").mkdir()
        (run / "output" / "result.json").write_text("{}", encoding="utf-8")
        registry.write_text(json.dumps({**saved, "state": "downloaded"}), encoding="utf-8")
        return {}, run

    assert window.sync_toggle.text() == "SYNC ON"
    window.sync_toggle.click()
    assert window.sync_toggle.text() == "SYNC OFF"
    restored = TrubaSession(None, session.preferences)
    assert not restored.sync_enabled
    restored.shutdown()
    with patch("truba_sync.RemoteFolderView.show_folder"), \
            patch("truba_job_list.sync_background_analysis", side_effect=download) as retrieve:
        session._status_changed(DesktopStatus(auth))
        window.refresh_button.click()
        retrieve.assert_not_called()
        assert not (run / "output").exists()

        window.sync_toggle.click()
        assert wait_until(lambda: session.sync_worker is None)
        retrieve.assert_called_once_with(record, auth)
        assert window.sync_toggle.text() == "SYNC ON"
        window.refresh()
        assert Path(window.output_path.folder) == run / "output"
        assert (run / "output" / "result.json").is_file()


def test_sync_local_pickers_show_nested_folders_without_a_saved_job(sync_window, tmp_path, monkeypatch):
    window = sync_window
    inputs, outputs = tmp_path / "source", tmp_path / "destination"
    nested = inputs / "geometry"
    nested.mkdir(parents=True)
    outputs.mkdir()
    (nested / "custom.step").touch()
    (outputs / "report.txt").touch()
    assert window.outputs.isVisible()
    assert not window.remote_button.isEnabled()
    for button, path, view in ((window.input_button, window.input_path, window.inputs),
                              (window.remote_button, window.remote_path, window.remote),
                              (window.output_button, window.output_path, window.outputs)):
        assert not button.icon().isNull()
        assert button.geometry().bottom() < view.geometry().top()
        assert button.geometry().left() > path.geometry().right()
        assert button.width() == button.height() == path.height() == 25
        assert view.parentWidget().layout().itemAt(0).widget().height() == 25
        address = view.parentWidget().layout().itemAt(1).layout()
        assert address.count() == 2
        assert address.itemAt(1).widget() is button

    with patch("truba_sync.QFileDialog.getExistingDirectory", side_effect=[str(inputs), str(outputs), ""]) as pick:
        window.input_button.click()
        window.output_button.click()
        window.input_button.customContextMenuRequested.emit(QPoint())
        menu = window.input_button.findChild(QMenu)
        assert menu.isVisible()
        menu.hide()
        menu.actions()[0].trigger()
        assert pick.call_count == 3
    window.refresh_button.click()

    source = window.inputs.file_model
    destination = window.outputs.file_model
    assert Path(window.input_path.folder) == inputs
    assert Path(window.output_path.folder) == outputs
    assert wait_until(lambda: source.index(str(nested)).isValid())
    child = source.index(str(nested))
    window.inputs.expand(child)
    assert wait_until(lambda: source.index(str(nested / "custom.step")).isValid())
    assert source.index(str(nested / "custom.step")).parent() == child
    assert wait_until(lambda: destination.index(str(outputs / "report.txt")).isValid())
    opened = []
    monkeypatch.setattr("truba_sync.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    path = window.input_path
    click_folder(path, inputs.name)
    QTest.keyClicks(path.editor, "..")
    window.refresh_button.click()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    path.editor.setFocus()
    window.inputs.setFocus()
    assert wait_until(lambda: path.currentWidget() is path.scroll)
    assert path.editor.text() == ".."
    click_folder(path, tmp_path.name)
    assert window.isVisible()
    assert Path(source.filePath(window.inputs.rootIndex())) == tmp_path
    window.input_button.click()
    assert [Path(folder) for folder in opened] == [tmp_path]


def test_sync_remote_picker_navigates_and_selects_a_folder_without_a_saved_job(sync_window):
    window = sync_window
    session = DesktopSession("tester", 10000, "a" * 64)
    root = "/arf/scratch/tester"
    child = root + "/project"
    with patch("truba_sync.DesktopSSHClient") as desktop:
        sftp = desktop.return_value.open_sftp.return_value.__enter__.return_value
        listings = {
            root: [SimpleNamespace(filename="project", st_mode=S_IFDIR)],
            child: [SimpleNamespace(filename="results.txt", st_mode=S_IFREG)],
        }
        sftp.listdir_attr.side_effect = listings.__getitem__
        window.session._status_changed(DesktopStatus(session))
        assert window.remote_button.isEnabled()
        assert wait_until(lambda: window.remote.worker is None)
        assert window.remote.topLevelItem(0).text(0) == "project"

        picker = window.folder_dialog
        observed = []

        def select_folder():
            if wait_until(picker.select_button.isEnabled):
                picker.view.itemActivated.emit(picker.view.topLevelItem(0), 0)
                if wait_until(picker.select_button.isEnabled):
                    picker.path.setText(child)
                    QTest.keyClick(picker.path, Qt.Key.Key_Return)
                    if picker.isVisible() and wait_until(picker.select_button.isEnabled):
                        observed.append(picker.view.topLevelItem(0).text(0))
                        picker.select_button.click()
                        return
            picker.reject()

        QTimer.singleShot(0, select_folder)
        window.remote_button.click()
        assert observed == ["results.txt"]
        assert window.remote_path.folder == child
        assert wait_until(lambda: window.remote.worker is None)
        assert window.remote.topLevelItem(0).text(0) == "results.txt"
        window.refresh_button.click()
        assert wait_until(lambda: window.remote.worker is None)
        path = window.remote_path
        assert path.folder == child
        assert "".join(path.parts.itemAt(i).widget().text() for i in range(path.parts.count())) == r"\arf\scratch\tester\project"
        click_folder(path, "tester")
        assert window.isVisible()
        assert path.folder == root
        assert wait_until(lambda: window.remote.worker is None)
        assert window.remote.topLevelItem(0).text(0) == "project"
        click_folder(path, "tester")
        QTest.keyClicks(path.editor, "project")
        QTest.keyClick(path.editor, Qt.Key.Key_Return)
        assert path.folder == child
        assert wait_until(lambda: window.remote.worker is None)
