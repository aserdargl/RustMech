"""MD package generation and its handoff to the existing ESEN runner."""

from collections import Counter
from concurrent.futures import Future
from io import BytesIO
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QLocale, QObject, QPoint, QPointF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QTransform
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QPushButton, QScrollArea, QSplitter, QWidget

from app_settings import PERIODIC_TABLE_DEFAULT_FONT_SIZE, PERIODIC_TABLE_FAMILY_COLORS, PERIODIC_TABLE_FONT_SIZE
import esen_jobs as jobs
import esen_md as md
import esen_md_suite as md_suite
import esen_meam_catalog as meam_catalog
from esen_elements import AlloyElements
from esen_md_project import PROJECT_FILE, load_md_project
from esen_meam_catalog import parse_nist_catalog
from esen_workspace import EsenWorkspace
from studio_style import CompactSpinBox
from ui_language import LANGUAGE_KEY, LanguageManager
from window_state import WindowStateStore


@pytest.fixture(autouse=True)
def offline_meam_catalog(monkeypatch):
    monkeypatch.setattr("esen_workspace.load_nist_catalog", tuple)
    monkeypatch.setattr("esen_workspace.load_openkim_catalog", lambda _: ((), 0))


@pytest.fixture
def potentials(tmp_path):
    library, parameters = tmp_path / "library.meam", tmp_path / "alloy.meam"
    library.write_text(
        "# pair_coeff * * library.meam Nb Hf alloy.meam Hf Nb\n"
        "'Hf' 'hcp' 12 72 178.49 4 2 2 2 2 3.2 7.3 0.8 1 2 1 -6 1 3\n"
        "'Nb' 'bcc' 8 41 92.906 4 5 1 2 1 3.3 7.47 0.72 1 1.7 2.8 -1.6 1 3\n",
        encoding="ascii",
    )
    parameters.write_text("rc = 5\nEc(1,2) = 4.5\n", encoding="ascii")
    return library, parameters


def test_requested_box_preserves_default_and_rounds_each_axis_to_bcc_cells():
    model = md.plan_model("Hf, Nb, Ta, Ti, Zr", (170, 170, 170), 3.4, 300, 42)
    assert model.repeats == (50, 50, 50)
    assert model.counts == (50_000,) * 5
    smaller = md.plan_model("Hf:25, Nb:75", (7.1, 9.7, 13.5), 3.4, 300, 42)
    assert smaller.repeats == (2, 3, 4)
    assert smaller.box == pytest.approx((6.8, 10.2, 13.6))
    assert smaller.counts == (12, 36)
    with pytest.raises(ValueError, match="3D polycrystal"):
        md.plan_model("Nb", (3.4, 10, 14), 3.4, 300, 42, grains=3)
    with pytest.raises(ValueError, match="exceeds"):
        md.plan_model("Nb", (1_000, 1_000, 1_000), 3.4, 300, 42)
    with pytest.raises(ValueError):
        md.plan_model("Hf:20, Nb:75", (6.8, 6.8, 6.8), 3.4, 300, 42)
    with pytest.raises(ValueError):
        md.plan_model("Hf, Hf", (6.8, 6.8, 6.8), 3.4, 300, 42)


@pytest.mark.parametrize(("cutoff", "skin", "aliases"), (
    (5.0, 3.0, {}), (4.0, 3.9, {}), (5.0, 3.0, {"Hf": "HfAlt"}),
))
def test_package_distinguishes_meam_indices_from_atom_types(tmp_path, potentials, cutoff, skin, aliases):
    potentials[1].write_text(f"rc = {cutoff}\nEc(1,2) = 4.5\n", encoding="ascii")
    model = md.plan_model("Hf:25, Nb:75", (6.8, 6.8, 6.8), 3.4, 300, 42)
    order = md.meam_order(md.documented_meam_order(*potentials), model.elements)
    assert order == ("Nb", "Hf")
    hf_symbol = aliases.get("Hf", "Hf")
    if aliases:
        library_contents = potentials[0].read_text(encoding="ascii")
        potentials[0].write_text(library_contents.replace("'Hf'", f"'{hf_symbol}'"), encoding="ascii")
        order = ("Nb", hf_symbol)

    def fake_atomsk(argv, *, cwd, **_):
        assert argv[1:9] == ["--create", "bcc", "3.4", "Hf", "-duplicate", "2", "2", "2"]
        (cwd / argv[-1]).write_text(
            "Atomsk\n\n16 atoms\n1 atom types\n\n0 6.8 xlo xhi\n0 6.8 ylo yhi\n0 6.8 zlo zhi\n"
            "\nMasses\n\n1 178.49\n\nAtoms # atomic\n\n"
            + "".join(f"{i} 1 {i / 10} 0 0\n" for i in range(1, 17)), encoding="ascii",
        )
        return SimpleNamespace(returncode=0, stdout=b"Atomsk finished")

    with patch("esen_md.subprocess.run", side_effect=fake_atomsk):
        first = md.prepare_job(tmp_path, model, *potentials, order, "atomsk", aliases=aliases)
        second = md.prepare_job(tmp_path, model, *potentials, order, "atomsk", aliases=aliases)
    data = (first / "structure.lmp").read_text()
    assert data == (second / "structure.lmp").read_text()
    assert Counter(line.split()[1] for line in data.split("Atoms # atomic")[1].splitlines() if line) == {
        "1": 4, "2": 12,
    }
    analysis = (first / "analiz.inc").read_text()
    assert f"meam_kutuphane.meam Nb {hf_symbol} meam_parametreler.meam {hf_symbol} Nb" in analysis
    assert f"neighbor {skin:.1f} bin" in analysis
    assert "dump_modify atoms sort id element Hf Nb" in analysis
    manifest = md.read_plan(first)
    assert manifest["counts"] == [4, 12]
    assert manifest["meam_order"] == list(order)


def test_bad_meam_indices_stop_before_atomsk(tmp_path, potentials):
    model = md.plan_model("Hf, Nb", (6.8, 6.8, 6.8), 3.4, 300, 42)
    potentials[1].write_text("Ec(1,3) = 4.5\n", encoding="ascii")
    output = tmp_path / "packages"
    with patch("esen_md.subprocess.run") as run_atomsk, pytest.raises(ValueError, match="Ec"):
        md.prepare_job(output, model, *potentials, ("Nb", "Hf"), "atomsk")
    run_atomsk.assert_not_called()
    assert list(output.iterdir()) == []


def test_potential_cutoff_shorter_than_cna_stops_before_atomsk(tmp_path, potentials):
    model = md.plan_model("Hf, Nb", (6.8, 6.8, 6.8), 3.4, 300, 42)
    potentials[1].write_text("rc = 3.8 # shorter than E20 CNA\n", encoding="ascii")
    with patch("esen_md.subprocess.run") as run_atomsk, pytest.raises(ValueError, match=r"rc = 3\.8.*3\.9"):
        md.prepare_job(tmp_path, model, *potentials, ("Nb", "Hf"), "atomsk")
    run_atomsk.assert_not_called()
    assert list(tmp_path.glob("md-bcc-*")) == []


def test_polycrystal_package_uses_actual_atom_count_and_seeded_nodes(tmp_path, potentials):
    model = md.plan_model("Hf:25, Nb:75", (6.8, 10.2, 13.6), 3.4, 300, 42, grains=3)
    order = md.meam_order("Nb Hf", model.elements)
    node_files = []

    def fake_atomsk(argv, *, cwd, **_):
        if argv[1] == "--create":
            assert argv[2:] == ["bcc", "3.4", "Hf", "seed.xsf"]
            (cwd / "seed.xsf").touch()
        else:
            assert argv[1:3] == ["--polycrystal", "seed.xsf"]
            assert argv[5:7] == ["-wrap", "-remove-doubles"]
            node_files.append((cwd / argv[3]).read_text())
            (cwd / argv[4]).write_text(
                "Atomsk\n\n16 atoms\n1 atom types\n\nMasses\n\n1 178.49\n\nAtoms # atomic\n\n"
                + "".join(f"{i} 1 {i / 10} 0 0\n" for i in range(1, 17)), encoding="ascii",
            )
        return SimpleNamespace(returncode=0, stdout=b"")

    with patch("esen_md.subprocess.run", side_effect=fake_atomsk):
        first = md.prepare_job(tmp_path, model, *potentials, order, "atomsk")
        second = md.prepare_job(tmp_path, model, *potentials, order, "atomsk")

    assert node_files[0] == node_files[1] == (first / "grain-nodes.txt").read_text()
    box, *nodes = node_files[0].splitlines()
    assert list(map(float, box.split()[1:])) == pytest.approx(model.box)
    assert len(nodes) == 3 and all(line.startswith("node ") for line in nodes)
    metadata = json.loads((second / "model.json").read_text())
    assert metadata["estimated_atoms"] == 48
    assert metadata["requested_box_angstrom"] == metadata["box_angstrom"] == [6.8, 10.2, 13.6]
    assert (metadata["grains"], metadata["atoms"], metadata["counts"]) == (3, 16, [4, 12])
    assert Counter(line.split()[1] for line in (first / "structure.lmp").read_text().split(
        "Atoms # atomic")[1].splitlines() if line) == {"1": 4, "2": 12}


def write_test_package(folder):
    folder.mkdir(parents=True)
    for name in md.REQUIRED_PACKAGE_FILES:
        (folder / name).touch()
    (folder / md.ENTRY).write_text(md.INITIAL, encoding="utf-8")
    (folder / "analiz.inc").write_text("pair_coeff * * meam_kutuphane.meam Nb meam_parametreler.meam Nb\n"
                                     "neighbor 3.0 bin\n", encoding="ascii")
    (folder / md.PLAN_METADATA).write_text(json.dumps({
        "elements": ["Nb"], "counts": [128], "atoms": 128, "grains": 1,
        "temperature": 300, "seed": 42, "target_atoms": 128, "meam_order": ["Nb"],
    }), encoding="utf-8")
    return folder


def test_md_run_dispatches_choices_to_local_and_truba(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    auth = SimpleNamespace(username="account")
    truba = SimpleNamespace(analysis_auth=lambda: auth)
    monkeypatch.setattr("esen_workspace.QSettings", lambda *_: settings)
    history = tmp_path / "jobs"
    package = write_test_package(tmp_path / "md-preparations" / "md-bcc-sample")
    workspace = EsenWorkspace(truba, history=history)
    try:
        workspace.tabs.setCurrentIndex(1)
        workspace.show()
        app.processEvents()
        workspace.md_tests["tension"].setChecked(False)
        assert not workspace.md_run.isEnabled()
        workspace.md_tests["compression"].setChecked(True)
        workspace.md_tests["creep"].setChecked(True)
        workspace.md_target.setCurrentIndex(workspace.md_target.findData("local"))
        assert workspace.md_local_folder.isVisible() and not workspace.md_queue.isVisible()
        workspace.md_local_folder.setText(str(tmp_path))
        executable = tmp_path / "lammps.exe"
        future = Future()
        with patch.object(workspace.executor, "submit", return_value=future) as submit, \
                patch("esen_jobs.lammps_executable", return_value=executable), \
                patch.object(truba, "analysis_auth", side_effect=AssertionError("Local run queried TRUBA")):
            QTest.keyClick(workspace.md_local_folder, Qt.Key.Key_Return)
            submit.assert_not_called()
            workspace.md_run.click()
        worker, job, record, source, work, selection, resolved = submit.call_args.args
        assert (worker, source, resolved) == (jobs.run_md_locally, package, executable)
        assert selection.tests == ("compression", "creep")
        assert work.parent == tmp_path and job.parent == history
        assert not workspace.md_run.isEnabled()
        with patch("esen_jobs.subprocess.run", return_value=SimpleNamespace(returncode=0)) as launch:
            worker(job, record, source, work, selection, resolved)
        assert launch.call_args.kwargs["cwd"] == work
        assert jobs.result_directory(job, jobs.read_job(job)) == work
        script = (work / md_suite.ENTRY).read_text()
        assert script.count("read_restart equilibrated.restart") == 2
        assert "file compression.csv" in script and "file creep.csv" in script
        assert "file tension.csv" not in script
        future.set_result(None)
        workspace._check_md_local()
        assert workspace.md_open_run.isEnabled() and workspace.md_run.isEnabled()

        workspace.md_target.setCurrentIndex(workspace.md_target.findData("remote"))
        assert workspace.md_queue.isVisible() and not workspace.md_local_folder.isVisible()
        with patch.object(workspace.executor, "submit", return_value=Future()) as submit:
            workspace.md_run.click()
        worker, job, record, source, selected, options, credentials = submit.call_args.args
        assert (worker, source, selected, credentials) == (jobs.submit_md_suite, package, selection, auth)
        assert "resume_input" not in options
        with patch("esen_jobs.fetch_catalog", return_value=jobs.BASELINES), \
                patch("esen_jobs.submit_remote") as remote:
            def inspect_submission(directory, data, files, script, credentials):
                root, entry, extra, whole_folder = files
                assert (directory, entry, credentials) == (job, md_suite.ENTRY, auth)
                assert set(extra) == set(md_suite.INPUTS) and not whole_folder
                assert (root / entry).read_text() == (work / entry).read_text()
                assert "#SBATCH --partition=" in script and f"-in {entry}" in script
                assert data["capability"] == "lammps"

            remote.side_effect = inspect_submission
            worker(job, record, package, selection, options, auth)
            remote.assert_called_once()
    finally:
        workspace.dispose()


def test_md_plan_library_reopens_generated_and_added_packages(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    store = WindowStateStore(app, settings)
    generated = write_test_package(tmp_path / "md-preparations" / "md-bcc-300K-sample")
    added = write_test_package(tmp_path / "shared-plan")
    truba = SimpleNamespace(analysis_auth=lambda: None)
    windows = []
    try:
        with patch("esen_workspace.QSettings", return_value=settings):
            first = EsenWorkspace(truba, history=tmp_path / "jobs")
            windows.append(first)
            first.tabs.setCurrentIndex(1)
            first.show()
            app.processEvents()
            assert first.md_plans.count() == 1
            assert first.md_plans.currentItem().data(Qt.ItemDataRole.UserRole) == generated
            assert "Nb  128" in first.md_plan_source.toPlainText()
            with patch("esen_workspace.QFileDialog.getExistingDirectory", return_value=str(tmp_path)):
                first.md_add_plan.click()
            assert "Choose a complete" in first.md_plan_hint.text()
            assert first.md_plans.count() == 1
            with patch("esen_workspace.QFileDialog.getExistingDirectory", return_value=str(added)):
                first.md_add_plan.click()
                first.md_add_plan.click()
            assert first.md_plans.count() == 2
            assert first.md_plans.currentItem().data(Qt.ItemDataRole.UserRole) == added
            first.md_plan_file.setCurrentIndex(first.md_plan_file.findData(md.ENTRY))
            assert first.md_plan_source.toPlainText() == md.INITIAL
            splitters = {split.objectName(): split for split in store.splitters(first)}
            alloy = first.findChild(QScrollArea, "esenMdAlloyElements")
            sections = splitters["esenMdSettingsAndResults"]
            sources = first.findChild(QWidget, "esenMdPotentialSources")
            assert alloy.isAncestorOf(first.md_elements)
            assert sections.count() == 2
            assert sections.widget(0).isAncestorOf(first.md_form)
            assert sections.widget(1).isAncestorOf(first.md_preview)
            assert alloy.isAncestorOf(sources)
            nist_card = sources.layout().itemAtPosition(0, 0).widget()
            lammps_card = sources.layout().itemAtPosition(0, 1).widget()
            assert nist_card.isAncestorOf(first.md_source_groups["nist"][0])
            assert lammps_card.isAncestorOf(first.md_source_groups["lammps"][0])
            assert first.tabs.widget(1).isAncestorOf(first.md_plans)
            first.tabs.setCurrentIndex(0)
            app.processEvents()
            assert nist_card.geometry().right() < lammps_card.x()
            assert first.md_elements.geometry().bottom() < sources.y()
            assert nist_card.y() == lammps_card.y()
            assert nist_card.width() == lammps_card.width()
            assert alloy.geometry().right() < sections.x()
            assert alloy.height() == sections.height()
            assert sections.widget(0).geometry().bottom() < sections.widget(1).y()
            assert first.md_prepare.text() == "Prepare Package"
            assert first.md_prepare.property("primary") is True
            page = first.tabs.widget(0)
            assert first.md_prepare.geometry().bottomRight() == page.rect().bottomRight() - QPoint(8, 8)
            divider = first.md_elements.findChild(QWidget, "mdCompositionDivider")
            table = first.md_elements.findChild(QWidget, "mdPeriodicTable")
            composition_row = next(iter(first.md_elements.rows.values()))[0]
            assert divider.height() == 1
            assert divider.y() - table.geometry().bottom() >= 6
            assert composition_row.y() - divider.geometry().bottom() >= 6
            assert all(cell.width() == cell.height() >= 45 for cell, _ in first.md_elements.cells.values())
            width = alloy.width()
            first.resize(first.width() + 160, first.height() + 80)
            app.processEvents()
            assert alloy.width() == width
            assert nist_card.width() == lammps_card.width()
            assert all(cell.width() == cell.height() >= 45 for cell, _ in first.md_elements.cells.values())
            assert not any(label.text() == "How to choose parameters" for label in first.findChildren(QLabel))
            sections.setSizes([415, 533])
            app.processEvents()
            first.tabs.setCurrentIndex(1)
            splitters["esenMdPlansAndTruba"].setSizes([280, 420])
            app.processEvents()
            expected = {name: split.sizes() for name, split in splitters.items()}
            first.close()

            second = EsenWorkspace(truba, history=tmp_path / "jobs")
            windows.append(second)
            second.tabs.setCurrentIndex(1)
            second.show()
            app.processEvents()
            assert second.md_plans.count() == 2
            second.tabs.setCurrentIndex(0)
            app.processEvents()
            restored = {split.objectName(): split.sizes() for split in store.splitters(second)}
            assert restored.keys() == expected.keys()
            for name, sizes in expected.items():
                assert restored[name] == pytest.approx(sizes, abs=4)
    finally:
        for window in reversed(windows):
            window.dispose()
        app.removeEventFilter(store)


def test_alloy_elements_fill_columns_of_three_and_show_read_only_total():
    app = QApplication.instance() or QApplication([])
    first = ("Hf", "Nb", "Ta", "Ti", "Zr")
    additional = ("Fe", "Mo", "W", "V", "Cr", "Ni", "Al", "Mg")
    elements = AlloyElements((symbol, 20) for symbol in first)
    elements.show()
    try:
        for symbol in additional:
            QTest.mouseClick(elements.cells[symbol][0], Qt.MouseButton.LeftButton)
        app.processEvents()
        assert tuple(elements.rows) == first + additional

        def row_at(row, column):
            return elements.list_layout.itemAtPosition(row, 2 * column).widget()

        for index, symbol in enumerate(first + additional):
            column, row = divmod(index, 3)
            assert row_at(row, column) is elements.rows[symbol][0]
        for column in (1, 3, 5, 7):
            divider = elements.list_layout.itemAtPosition(0, column).widget()
            assert divider.objectName() == "mdCompositionDivider"
            assert divider.width() == 1
            assert elements.list_layout.itemAtPosition(2, column).widget() is divider
        assert row_at(0, 0).y() == row_at(0, 1).y()
        assert row_at(0, 0).geometry().right() < row_at(0, 1).x()

        elements.rows["Fe"][1].setValue(20)
        elements.remove_element("Nb")
        assert row_at(2, 0) is elements.rows["Ti"][0]
        assert row_at(0, 1) is elements.rows["Zr"][0]
        assert row_at(2, 3) is elements.rows["Mg"][0]
        assert elements.list_layout.itemAtPosition(0, 7) is None
        assert elements.composition().startswith("Hf:20.0000, Ta:20.0000, Ti:20.0000, Zr:20.0000, Fe:20.0000")
        label = next(label for label in elements.findChildren(QLabel) if label.buddy() is elements.total_field)
        assert label.text() == "Total"
        assert elements.total_field.isReadOnly()
        elements.total_field.selectAll()
        QTest.keyClicks(elements.total_field, "999")
        assert elements.total_field.text() == "100 %"
    finally:
        elements.close()


def test_prepare_button_stays_at_bottom_right_when_settings_splitter_moves(tmp_path):
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(None, history=tmp_path / "jobs")
    try:
        workspace.resize(1600, 1000)
        workspace.show()
        app.processEvents()
        sections = workspace.findChild(QSplitter, "esenMdSettingsAndResults")
        page = workspace.tabs.widget(0)

        for crystal, status in (("single", ""), ("poly", "First line\nSecond line")):
            workspace.md_crystal.setCurrentIndex(workspace.md_crystal.findData(crystal))
            workspace.md_note.setText(status)
            app.processEvents()
            minimum, maximum = sections.getRange(1)
            assert maximum > minimum
            for position in (maximum, minimum):
                sections.moveSplitter(position, 1)
                app.processEvents()
                assert workspace.md_prepare.geometry().bottomRight() == page.rect().bottomRight() - QPoint(8, 8)
    finally:
        workspace.close()
        workspace.dispose()


def test_meam_order_follows_selection_and_persists_drag_and_keyboard_order(tmp_path):
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    project = tmp_path / "project"
    project.mkdir()
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(None, history=tmp_path / "jobs")
    try:
        assert workspace._open_md_project(project)
        workspace.show()
        for symbol in tuple(workspace.md_elements.rows):
            workspace.md_elements.cells[symbol][0].click()
        for symbol in ("Ni", "Cr", "Fe"):
            workspace.md_elements.cells[symbol][0].click()
        app.processEvents()
        order = workspace.md_order
        assert order.preview.text() == "Ni-Cr-Fe"
        assert all(button.width() == button.height() for button in order.buttons.values())
        assert order.mapTo(workspace.md_form, QPoint()).y() > workspace.md_crystal.mapTo(workspace.md_form, QPoint()).y()
        field = order.field
        field_origin = field.mapTo(workspace, QPoint())
        source = order.buttons["Fe"]

        def drag_to(point):
            target = field.mapToGlobal(point)
            local = source.mapFromGlobal(target)
            QTest.mousePress(source, Qt.MouseButton.LeftButton, pos=source.rect().center())
            move = QMouseEvent(QEvent.Type.MouseMove, QPointF(local), QPointF(target),
                               Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(source, move)
            drag_rect = order._drag_preview.geometry()
            QTest.mouseRelease(source, Qt.MouseButton.LeftButton, pos=local)
            assert order._drag_preview is None
            return drag_rect

        left = drag_to(QPoint(-20, -50))
        assert left.top() == field_origin.y() - 3
        assert left.left() < field_origin.x() - 3
        assert order.preview.text() == "Fe-Ni-Cr"
        right = drag_to(QPoint(field.width() + 20, field.height() + 50))
        assert right.bottom() == field_origin.y() + field.height() + 2
        assert right.right() > field_origin.x() + field.width() + 3
        assert order.preview.text() == "Ni-Cr-Fe"
        drag_to(QPoint(-20, -50))
        QTest.keyClick(order.buttons["Cr"], Qt.Key.Key_Left)
        assert order.preview.text() == "Fe-Cr-Ni"
        workspace.md_elements.cells["Cr"][0].click()
        assert order.preview.text() == "Fe-Ni"
        workspace.md_elements.cells["Cr"][0].click()
        assert order.preview.text() == "Fe-Ni-Cr"
        workspace.close()
        assert load_md_project(project).order == "Fe Ni Cr"
    finally:
        workspace.dispose()

    with patch("esen_workspace.QSettings", return_value=preferences):
        restored = EsenWorkspace(None, history=tmp_path / "jobs")
    try:
        assert tuple(restored.md_elements.rows) == ("Ni", "Fe", "Cr")
        assert restored.md_order.preview.text() == "Fe-Ni-Cr"
        restored.resize(1520, 920)
        restored.show()
        for symbol in tuple(restored.md_elements.cells)[:40]:
            restored.md_elements.add_element(symbol)
        app.processEvents()
        order = restored.md_order
        tiles = [button.geometry() for button in order.buttons.values()]
        assert len({tile.y() for tile in tiles}) > 1
        assert all(order.field.rect().contains(tile) for tile in tiles)
    finally:
        restored.dispose()


def test_periodic_table_click_toggles_element_and_restores_its_last_share(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = str(tmp_path / "qt.ini")
    preferences = QSettings(path, QSettings.Format.IniFormat)
    elements = AlloyElements((), preferences=preferences)
    elements.show()
    try:
        cell = elements.cells["Fe"][0]
        QTest.mouseClick(cell, Qt.MouseButton.LeftButton)
        assert cell.isChecked()
        percent = elements.rows["Fe"][1]
        assert percent.value() == 0
        percent.setLocale(QLocale.c())
        edit = percent.lineEdit()
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit, "12.3456")

        QTest.mouseClick(cell, Qt.MouseButton.LeftButton)
        assert not cell.isChecked()
        assert "Fe" not in elements.rows
        QTest.mouseClick(cell, Qt.MouseButton.LeftButton)
        assert elements.rows["Fe"][1].value() == pytest.approx(12.3456)

        elements.remove_element("Fe", focus=False, remember=False)
        elements.add_element("Fe", 75)
        assert elements.rows["Fe"][1].value() == 75
        elements.remove_element("Fe", focus=False, remember=False)
        preferences.sync()
    finally:
        elements.close()

    reopened = AlloyElements((), preferences=QSettings(path, QSettings.Format.IniFormat))
    reopened.show()
    try:
        QTest.mouseClick(reopened.cells["Fe"][0], Qt.MouseButton.LeftButton)
        assert reopened.rows["Fe"][1].value() == pytest.approx(12.3456)
    finally:
        reopened.close()


def test_periodic_table_appearance_follows_saved_settings(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = str(tmp_path / "qt.ini")
    preferences = QSettings(path, QSettings.Format.IniFormat)
    language = SimpleNamespace(localize_tree=lambda _: None)
    with (patch("esen_workspace.QSettings", return_value=preferences),
          patch("app_settings.install_language", return_value=language)):
        workspace = EsenWorkspace(None, history=tmp_path / "jobs", standalone=True)
        try:
            workspace.show()
            app.processEvents()
            table = workspace.md_elements.table
            cell = workspace.md_elements.cells["Hf"][0]
            color_button = workspace.md_elements.family_colors_button
            assert color_button.size().toTuple() == (25, 25)
            assert not color_button.icon().isNull()
            assert color_button.x() == 0
            assert color_button.geometry().bottom() == table.rect().bottom()
            assert color_button.isChecked()
            assert cell.font().pixelSize() == PERIODIC_TABLE_DEFAULT_FONT_SIZE
            assert "elementFamily" in table.styleSheet()
            QTest.mouseClick(color_button, Qt.MouseButton.LeftButton)
            assert not color_button.isChecked()
            assert "elementFamily" not in table.styleSheet()
            assert not QSettings(path, QSettings.Format.IniFormat).value(
                PERIODIC_TABLE_FAMILY_COLORS, True, type=bool,
            )
            settings_button = next(button for button in workspace.tabs.cornerWidget().findChildren(QPushButton)
                                   if button.text() == "Settings")

            def change_appearance(dialog):
                checkbox = next(box for box in dialog.findChildren(QCheckBox)
                                if box.text() == "Color periodic table borders by element family")
                size = dialog.findChild(CompactSpinBox, "periodicTableFontSize")
                assert size.value() == PERIODIC_TABLE_DEFAULT_FONT_SIZE
                assert not checkbox.isChecked()
                checkbox.click()
                assert color_button.isChecked()
                checkbox.click()
                assert not color_button.isChecked()
                assert "elementFamily" not in table.styleSheet()
                assert cell.font().pixelSize() == PERIODIC_TABLE_DEFAULT_FONT_SIZE
                assert not QSettings(path, QSettings.Format.IniFormat).value(
                    PERIODIC_TABLE_FAMILY_COLORS, True, type=bool,
                )
                checkbox.click()
                size.setValue(24)
                assert "elementFamily" in table.styleSheet()
                assert cell.font().pixelSize() == 24
                assert QSettings(path, QSettings.Format.IniFormat).value(PERIODIC_TABLE_FONT_SIZE, type=int) == 24
                checkbox.click()
                assert cell.font().pixelSize() == 24

            with patch.object(QDialog, "exec", change_appearance):
                settings_button.click()
        finally:
            workspace.close()
            workspace.dispose()

    with patch("esen_workspace.QSettings", return_value=QSettings(path, QSettings.Format.IniFormat)):
        reopened = EsenWorkspace(None, history=tmp_path / "jobs")
        try:
            assert "elementFamily" not in reopened.md_elements.table.styleSheet()
            assert not reopened.md_elements.family_colors_button.isChecked()
            cell = reopened.md_elements.cells["Hf"][0]
            cell.ensurePolished()
            assert cell.font().pixelSize() == 24
        finally:
            reopened.dispose()


def test_meam_sources_follow_selected_elements_and_recover_from_network_error(tmp_path):
    catalog = parse_nist_catalog(
        'id,potid,elements,pair_style,status\n'
        '2024--Cu-Ni--LAMMPS--ipr1,cu-ni,"[\'Cu\', \'Ni\']",meam,active\n'
        '2025--Cu-Ni-Al--LAMMPS--ipr1,cu-ni-al,"[\'Cu\', \'Ni\', \'Al\']",meam,active\n'
        '2026--Cu-Ni--LAMMPS--ipr1,cu-ni-eam,"[\'Cu\', \'Ni\']",eam,active\n'
        '2026--Cu-Ni--LAMMPS--ipr2,cu-ni-old,"[\'Cu\', \'Ni\']",meam,retracted\n'
    )
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(SimpleNamespace(analysis_auth=lambda: None), history=tmp_path / "jobs")

    unavailable, available = Future(), Future()
    unavailable.set_exception(OSError("connection failed"))
    available.set_result(catalog)
    nist, nist_status, open_nist = workspace.md_source_groups["nist"]
    lammps, lammps_status, open_lammps = workspace.md_source_groups["lammps"]
    try:
        with patch.object(workspace, "_load_md_openkim"), \
                patch.object(workspace.executor, "submit", side_effect=(unavailable, available)) as submit:
            workspace.show()
            app.processEvents()
            workspace._check_md_sources()
            assert workspace.md_retry_sources.isVisible()
            assert "unavailable" in nist_status.text()

            elements = workspace.md_elements
            for symbol in tuple(elements.rows):
                elements.remove_element(symbol)
            assert nist.count() == lammps.count() == 0
            elements.add_element("Cu", 100)
            assert nist.count() == 0
            assert lammps.item(0).text() == "Cu\nCu.meam"
            assert "unavailable" not in lammps_status.text()

            workspace.md_retry_sources.click()
            workspace._check_md_sources()
            assert not workspace.md_retry_sources.isVisible()
            assert nist.count() == 2
            assert lammps.count() == 2
            assert nist.item(0).text().startswith("Cu–Ni\n")
            with patch("esen_workspace.QDesktopServices.openUrl") as open_url:
                open_lammps.click()
                assert open_url.call_args.args[0].path().endswith("/Cu.meam")
                open_nist.click()
                assert open_url.call_args.args[0].toString() == catalog[0].url
            elements.add_element("Ni")
            assert nist.count() == 2
            assert lammps.count() == 0
            elements.add_element("Al")
            assert nist.count() == 1
            assert nist.item(0).text().startswith("Al–Cu–Ni\n")
            current = nist.currentItem()
            elements.rows["Al"][1].setValue(10)
            assert nist.currentItem() is current
            elements.remove_element("Ni")
            assert lammps.count() == 1
            elements.add_element("Hf")
            assert nist.count() == lammps.count() == 0
            assert not open_nist.isEnabled()
            assert not open_lammps.isEnabled()
            assert submit.call_count == 2
    finally:
        workspace.dispose()


def test_meam_source_columns_collapse_independently_and_restore(tmp_path):
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    truba = SimpleNamespace(analysis_auth=lambda: None)
    with patch("esen_workspace.QSettings", return_value=preferences):
        first = EsenWorkspace(truba, history=tmp_path / "jobs")
        try:
            first.show()
            app.processEvents()
            assert tuple(first.md_source_cards) == ("nist", "lammps", "postech", "openkim")
            postech = first.md_source_cards["postech"]
            width = postech.width()
            assert postech.toggle.parentWidget() is postech.header
            assert postech.toggle.geometry().right() < postech.heading.x()
            open_source = first.md_source_groups["postech"][2]
            assert open_source.parentWidget() is postech.header
            assert postech.heading.geometry().right() < open_source.x()
            assert isinstance(postech.toggle, QPushButton) and postech.toggle.menu() is None
            assert not postech.toggle.text()
            icon_size = postech.toggle.iconSize()
            expanded_arrow = postech.toggle.icon().pixmap(icon_size).toImage()
            for button in (postech.toggle, open_source):
                button.setEnabled(True)
                QTest.mouseMove(postech.heading)
                normal = button.grab().toImage()
                QTest.mouseMove(button)
                assert button.grab().toImage() == normal
            QTest.mouseClick(postech.toggle, Qt.MouseButton.LeftButton)
            app.processEvents()
            assert postech.width() < width
            assert postech.property("esenCard") == "sourceCollapsed"
            collapsed_arrow = postech.toggle.icon().pixmap(icon_size).toImage()
            assert collapsed_arrow == expanded_arrow.transformed(QTransform().rotate(90))
            assert postech.header.isVisible() and not postech.heading.isVisible()
            assert postech.vertical_title.isVisible() and postech.vertical_title.text() == "POSTECH"
            assert all(not control.isVisible() for control in first.md_source_groups["postech"])
            assert first.md_source_cards["openkim"].header.isVisible()
            for provider, card in first.md_source_cards.items():
                button = first.md_source_groups[provider][2]
                assert not button.text() and not button.icon().isNull() and button.accessibleName()
                if not card.collapsed:
                    card.toggle.click()
            app.processEvents()
            assert len({card.width() for card in first.md_source_cards.values()}) == 1
        finally:
            first.dispose()

        restored = EsenWorkspace(truba, history=tmp_path / "jobs")
        try:
            restored.show()
            app.processEvents()
            assert all(card.collapsed for card in restored.md_source_cards.values())
            postech = restored.md_source_cards["postech"]
            postech.toggle.setFocus()
            QTest.keyClick(postech.toggle, Qt.Key.Key_Space)
            app.processEvents()
            assert postech.heading.isVisible() and not postech.vertical_title.isVisible()
            assert restored.md_source_groups["postech"][2].isVisible()
            assert restored.md_source_cards["openkim"].collapsed
        finally:
            restored.dispose()


def test_openkim_uses_archive_order_and_filters_incompatible_records(tmp_path, potentials, monkeypatch):
    library, parameters = potentials
    elements = frozenset({"Hf", "Nb"})
    complete, spline, unavailable = [f"MEAM_LAMMPS_Example__MO_{i:012d}_001" for i in range(3)]
    rows = [{"kimcode": record, "species": ["Hf", "Nb"]} for record in (complete, spline, unavailable)]

    def read(url):
        if url.startswith(meam_catalog.OPENKIM_QUERY):
            return json.dumps(rows).encode()
        record = Path(url).stem
        if record == unavailable:
            raise OSError("offline")
        manifest = 'DRIVER_NAME "MEAM_LAMMPS__MD_249792265679_002"\nPARAMETER_FILES "elems.meam" '
        manifest += '"lib.meam" "params.meam"\n)' if record == complete else '"params.meam.spline"\n)'
        buffer = BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
            for filename, data in {"CMakeLists.txt": manifest.encode(), "elems.meam": b"# order\nNb Hf\n",
                                   "lib.meam": library.read_bytes(), "params.meam": parameters.read_bytes()}.items():
                member = tarfile.TarInfo(f"{record}/{filename}")
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
        return buffer.getvalue()

    monkeypatch.setattr(meam_catalog, "_read_source", read)
    try:
        sources, unavailable_count = meam_catalog.load_openkim_catalog(elements)
        assert [source.record_id for source in sources] == [complete]
        assert unavailable_count == 1
        project = tmp_path / "project"
        project.mkdir()
        downloaded = meam_catalog.download_meam_source(sources[0], project)
        assert downloaded.order == ("Nb", "Hf")
        assert downloaded.library.read_bytes() == library.read_bytes()
        assert downloaded.parameters.read_bytes() == parameters.read_bytes()
    finally:
        meam_catalog._openkim_pair.cache_clear()


def test_openkim_results_follow_latest_element_selection(tmp_path):
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(SimpleNamespace(analysis_auth=lambda: None), history=tmp_path / "jobs")
    workspace.md_nist_sources = ()
    old, latest = Future(), Future()
    first_elements = frozenset(workspace.md_elements.rows)
    current_elements = frozenset({"Ni", "Ti"})
    stale = meam_catalog.MeamSource("Earlier result", first_elements, meam_catalog.OPENKIM, "old")
    current = meam_catalog.MeamSource("Current result", current_elements, meam_catalog.OPENKIM, "new")
    entries, status, open_source = workspace.md_source_groups["openkim"]
    try:
        with patch.object(workspace.executor, "submit", side_effect=(old, latest)) as submit:
            workspace.show()
            app.processEvents()
            assert submit.call_args.args[1] == first_elements
            for element in tuple(workspace.md_elements.rows):
                workspace.md_elements.remove_element(element)
            workspace.md_elements.add_element("Ni")
            workspace.md_elements.add_element("Ti")
            old.set_result(((stale,), 0))
            workspace._check_md_sources()
            assert submit.call_args.args[1] == current_elements
            assert entries.count() == 0 and not open_source.isEnabled()
            assert "Searching" in status.text()
            latest.set_result(((current,), 0))
            workspace._check_md_sources()
            assert entries.count() == 1 and open_source.isEnabled()
            assert entries.item(0).data(Qt.ItemDataRole.UserRole) == current
    finally:
        workspace.dispose()


def test_postech_download_follows_published_order_instead_of_filename(tmp_path, potentials, monkeypatch):
    source = next(source for source in meam_catalog.POSTECH_MEAM if source.name == "VMo.meam")
    library, parameters = (path.read_bytes().replace(b"Nb", b"Mo").replace(b"Hf", b"V") for path in potentials)
    attachment_path = "/index.php?module=file&act=procFileDownload&file_srl="
    links = [(source.library, attachment_path + "1&sid=aa"), (source.name, attachment_path + "2&sid=bb")]
    page = "".join(f'<a href="{link.replace("&", "&amp;")}">{label}</a>' for label, link in links)
    responses = {source.url: page.encode(), meam_catalog.POSTECH + links[0][1]: library,
                 meam_catalog.POSTECH + links[1][1]: parameters}
    monkeypatch.setattr(meam_catalog, "_read_source", lambda url, **_: responses[url])
    project = tmp_path / "project"
    project.mkdir()
    downloaded = meam_catalog.download_meam_source(source, project)
    assert downloaded.order == ("Mo", "V")
    assert downloaded.library.read_bytes() == library
    assert downloaded.parameters.read_bytes() == parameters


@pytest.mark.parametrize("provider", ("nist", "lammps"))
def test_selecting_meam_source_downloads_both_files_into_saved_project(tmp_path, provider):
    catalog = parse_nist_catalog(
        'id,potid,elements,pair_style,status\n'
        '2024--Cu--LAMMPS--ipr1,cu,"[\'Cu\']",meam,active\n'
    )
    nist_record = {"potential-LAMMPS": {
        "pair_coeff": {"term": [{"file": "cu-library.dat"}, {"option": "CuAlt"}, {"file": "Cu.meam"}]},
        "atom": {"element": "Cu", "symbol": "CuAlt"},
    }}
    library_name, order = ("cu-library.dat", "CuAlt") if provider == "nist" else ("library.meam", "Cu")
    library_bytes, parameter_bytes = b"# library bytes\n", b"rc = 5\n"
    responses = {library_name: library_bytes, "Cu.meam": parameter_bytes,
                 "2024--Cu--LAMMPS--ipr1.json": json.dumps(nist_record).encode()}
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    project = tmp_path / "project files"
    project.mkdir()
    truba = SimpleNamespace(analysis_auth=lambda: None)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(truba, history=tmp_path / "jobs")
    try:
        workspace.md_nist_sources = catalog
        for element in tuple(workspace.md_elements.rows):
            workspace.md_elements.remove_element(element)
        workspace.md_elements.add_element("Cu", 100)
        workspace.show()
        app.processEvents()
        entries, _, _ = workspace.md_source_groups[provider]
        item = entries.item(0)
        position = entries.visualItemRect(item).center()
        with patch("esen_workspace.QFileDialog.getExistingDirectory", return_value=""):
            QTest.mouseClick(entries.viewport(), Qt.MouseButton.LeftButton, pos=position)
            assert workspace.md_download_task is None
        with patch("esen_workspace.QFileDialog.getExistingDirectory", return_value=str(project)), \
                patch("esen_meam_catalog._read_source", side_effect=lambda url: responses[url.rsplit("/", 1)[-1]]):
            QTest.mouseClick(entries.viewport(), Qt.MouseButton.LeftButton, pos=position)
            workspace.md_download_task.result(timeout=5)
            workspace._check_md_download()
        library = Path(workspace.md_library.text())
        parameters = Path(workspace.md_parameters.text())
        assert library.parent == parameters.parent
        assert library.parent.parent == project / "meam-potentials"
        assert (library.name, library.read_bytes()) == (library_name, library_bytes)
        assert parameters.read_bytes() == parameter_bytes
        assert workspace.md_order.text() == order
        assert workspace.md_plans_root == project / "md-preparations"

        del responses["Cu.meam"]
        with patch("esen_meam_catalog._read_source", side_effect=lambda url: responses[url.rsplit("/", 1)[-1]]):
            QTest.keyClick(entries, Qt.Key.Key_Return)
            with pytest.raises(KeyError):
                workspace.md_download_task.result(timeout=5)
            workspace._check_md_download()
        assert "Could not download" in workspace.md_note.text()
        assert workspace.md_library.text() == str(library)
        assert workspace.md_parameters.text() == str(parameters)
        assert list(library.parent.parent.iterdir()) == [library.parent]
    finally:
        workspace.dispose()

    with patch("esen_workspace.QSettings", return_value=preferences):
        restored = EsenWorkspace(truba, history=tmp_path / "jobs")
    try:
        assert restored.md_project_path.text() == str(project)
        assert restored.md_library.text() == str(library)
        assert restored.md_parameters.text() == str(parameters)
        assert restored.md_order.text() == order
        assert restored.md_aliases == ({"Cu": "CuAlt"} if provider == "nist" else {})
    finally:
        restored.dispose()


def test_md_project_restores_independent_drafts_and_relocates_meam_paths(tmp_path):
    app = QApplication.instance() or QApplication([])
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    first, second, corrupt = (tmp_path / name for name in ("First Project", "Second Project", "Corrupt Project"))
    for folder in (first, second, corrupt):
        folder.mkdir()
    (corrupt / PROJECT_FILE).write_text("{invalid", encoding="utf-8")
    pair = first / "meam-potentials" / "source"
    pair.mkdir(parents=True)
    library, parameters = pair / "library.meam", pair / "alloy.meam"
    library.touch()
    parameters.touch()
    truba = SimpleNamespace(analysis_auth=lambda: None)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(truba, history=tmp_path / "jobs")

    def choose(folder):
        with patch("esen_workspace.QFileDialog.getExistingDirectory", return_value=str(folder)):
            workspace.md_pick_project.click()

    try:
        workspace.show()
        app.processEvents()
        choose(first)
        for symbol in tuple(workspace.md_elements.rows):
            workspace.md_elements.remove_element(symbol)
        composition = (("Cu", 66.6667), ("Ni", 33.3333), ("Fe", 0.0))
        for symbol, percent in composition:
            workspace.md_elements.add_element(symbol, percent)
        workspace.md_crystal.setCurrentIndex(workspace.md_crystal.findData("poly"))
        values = (4.12345, 5.2, 6.3, 17, 3.4321, 625, 821)
        for field, value in zip(workspace._md_project_number_fields(), values):
            field.setValue(value)
        workspace._set_md_meam_file("library", library)
        workspace._set_md_meam_file("parameters", parameters)
        workspace._set_md_meam_aliases({"Cu": "CuAlt"})
        workspace.md_order.setText("Ni CuAlt Fe")
        QTest.qWait(400)
        state = load_md_project(first)
        assert state.elements == composition
        assert state.library == "meam-potentials/source/library.meam"
        assert state.parameters == "meam-potentials/source/alloy.meam"

        choose(second)
        assert "Cu" not in workspace.md_elements.rows
        assert workspace.md_library.text() == ""
        workspace.md_temperature.setValue(900)
        for symbol in tuple(workspace.md_elements.rows):
            workspace.md_elements.remove_element(symbol)
        choose(first)
        assert workspace.md_elements.percentages() == composition
        assert workspace.md_crystal.currentData() == "poly"
        assert tuple(field.value() for field in workspace._md_project_number_fields()) == values
        assert workspace.md_library.text() == str(library)
        assert workspace.md_parameters.text() == str(parameters)
        assert workspace.md_order.text() == "Ni CuAlt Fe"
        assert workspace.md_aliases == {"Cu": "CuAlt"}
        assert load_md_project(second).temperature == 900
        assert load_md_project(second).elements == ()

        choose(corrupt)
        assert workspace.md_project_folder == first
        assert "Could not open" in workspace.md_note.text()
        assert (corrupt / PROJECT_FILE).read_text(encoding="utf-8") == "{invalid"
        workspace.md_elements.rows["Fe"][1].lineEdit().setText("0.1250")
        workspace.close()
    finally:
        workspace.dispose()

    moved = tmp_path / "Moved Project"
    first.rename(moved)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(truba, history=tmp_path / "jobs")
    try:
        choose(moved)
        assert workspace.md_elements.percentages() == (*composition[:-1], ("Fe", 0.125))
        assert workspace.md_order.text() == "Ni CuAlt Fe"
        assert Path(workspace.md_library.text()) == moved / library.relative_to(first)
        assert Path(workspace.md_parameters.text()).is_file()
        assert workspace.md_plans_root == moved / "md-preparations"
    finally:
        workspace.dispose()


def test_md_tab_enter_previews_and_submits_package_to_truba(tmp_path, potentials):
    class Truba(QObject):
        connection_changed = Signal(bool)
        auth = None

        def analysis_auth(self):
            return self.auth

    app = QApplication.instance() or QApplication([])
    truba = Truba()
    preferences = QSettings(str(tmp_path / "qt.ini"), QSettings.Format.IniFormat)
    with patch("esen_workspace.QSettings", return_value=preferences):
        workspace = EsenWorkspace(truba, history=tmp_path / "jobs")
    try:
        workspace.show()
        app.processEvents()
        assert workspace.windowTitle() == "Molecular Dynamics"
        assert workspace.tabs.count() == 2
        assert workspace.tabs.tabText(0) == "Molecular Dynamics"
        assert workspace.tabs.tabText(1) == "MD Tests and Run"
        assert not workspace.md_queue.isVisible()
        assert not workspace.md_run.isVisible()
        assert not workspace.md_run.isEnabled()
        assert not workspace.md_grains.isVisible()
        workspace.md_dimensions[1].setValue(1.02)
        workspace.md_dimensions[2].setValue(1.36)
        length = workspace.md_dimensions[0]
        length.lineEdit().setText("0.7")
        QTest.keyClick(length.lineEdit(), Qt.Key.Key_Return)
        assert length.value() == pytest.approx(0.7)
        assert preferences.value("esen/md/box/x", type=float) == pytest.approx(0.7)
        preview = workspace.md_preview.toPlainText()
        assert "2 × 3 × 4" in preview
        assert "0.68 × 1.02 × 1.36 nm" in preview
        assert "Generated Atom Count   48" in preview
        assert "rounded" in preview

        for source_button in workspace.md_file_buttons[1::2]:
            with patch("esen_workspace.QDesktopServices.openUrl") as open_url:
                source_button.menu().actions()[1].trigger()
                open_url.assert_called_once()
                assert open_url.call_args.args[0].host() == "www.ctcms.nist.gov"
        length.setValue(1.36)
        assert workspace.md_task is None
        workspace.md_crystal.setCurrentIndex(workspace.md_crystal.findData("poly"))
        assert workspace.md_grains.isVisible()
        assert "Characteristic Grain Size" in workspace.md_preview.toPlainText()
        workspace.md_lattice.lineEdit().setText("3.3941")
        QTest.keyClick(workspace.md_lattice.lineEdit(), Qt.Key.Key_Return)
        assert workspace.md_lattice.value() == pytest.approx(3.3941)
        assert workspace.md_task is None
        assert not list(workspace.history_root.glob("*/job.json"))

        elements = workspace.md_elements
        assert len(elements.cells) == 118
        assert elements.total_field.text() == "100 %"
        for symbol in ("Ta", "Ti", "Zr"):
            elements.remove_element(symbol)
        assert elements.total_field.text() == "40 %"

        cell, add_action = elements.cells["Fe"]
        menus = []

        def add_from_context_menu():
            menu = app.activePopupWidget()
            if menu is not None:
                menus.extend(action.text() for action in menu.actions())
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(add_action).center())
                menu.close()

        QTimer.singleShot(0, add_from_context_menu)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, cell.rect().center(),
                                  cell.mapToGlobal(cell.rect().center()))
        app.sendEvent(cell, event)
        assert menus == ["Add"]
        assert "Fe" in elements.rows
        assert not add_action.isEnabled()
        elements.remove_element("Fe")
        assert add_action.isEnabled()

        for symbol, total in (("Hf", 70), ("Nb", 100)):
            percent = elements.rows[symbol][1]
            edit = percent.lineEdit()
            edit.setFocus()
            edit.selectAll()
            QTest.keyClicks(edit, "50")
            assert elements.total_field.text() == f"{total} %"
            QTest.keyClick(edit, Qt.Key.Key_Return)
        assert elements.total_field.text() == "100 %"
        assert "Hf       " in workspace.md_preview.toPlainText()
        assert workspace.md_task is None

        preferences.setValue(LANGUAGE_KEY, "tr")
        language = LanguageManager(app, preferences)
        try:
            with patch.object(app, "_rustmech_language", language, create=True):
                elements.add_element("No")
                cell = elements.cells["No"][0]
                label = elements.rows["No"][0].findChild(QLabel)
                language.localize(cell)
                language.localize(label)
                assert cell.text() == cell.accessibleName() == label.text() == "No"
                elements.remove_element("No")
        finally:
            language.shutdown()
        workspace.md_order.setText("Nb Hf")
        workspace.md_library.setText(str(potentials[0]))
        workspace.md_parameters.setText(str(potentials[1]))
        package = write_test_package(workspace.md_plans_root / "md-bcc-test")
        prepared = Future()
        prepared.set_result(package)
        with patch("esen_md.atomsk_executable", return_value="atomsk"), \
                patch.object(workspace.executor, "submit", return_value=prepared) as execute, \
                patch.object(workspace, "_submit_remote") as submit:
            workspace.md_prepare.click()
            execute.assert_called_once()
            assert execute.call_args.args[2].grains == 12
            workspace._check_md()
            submit.assert_not_called()
            assert str(package) in workspace.md_note.text()
            assert workspace.tabs.currentIndex() == 0
            assert workspace.md_plans.currentItem().data(Qt.ItemDataRole.UserRole) == package
            workspace.tabs.setCurrentIndex(1)
            workspace.md_run.click()
            assert "TRUBA" in workspace.md_remote_note.text()
            submit.assert_not_called()
            truba.auth = SimpleNamespace(username="account")
            workspace.md_grains.setValue(13)
            workspace.remote_task = object()
            workspace.md_run.click()
            submit.assert_not_called()
            workspace.remote_task = None
            workspace.md_run.click()
            execute.assert_called_once()
            directory, record, files, settings, auth = submit.call_args.args
        assert workspace.tabs.currentIndex() == 1
        assert str(package) in workspace.md_note.text()
        assert jobs.read_job(directory) == record
        assert record["target"] == "remote"
        root, entry, extra, whole_folder = files
        assert (root, entry, whole_folder) == (package, md.ENTRY, False)
        assert {entry, *extra} == set(md.REQUIRED_PACKAGE_FILES)
        assert settings["resume_input"] == md.RESTART
        assert settings["partition"] == "barbun"
        assert settings["module"] == jobs.DEFAULT_MODULE
        assert auth is truba.auth
    finally:
        workspace.dispose()
