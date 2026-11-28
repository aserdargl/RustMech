import json
import os

import pytest
from openpyxl import Workbook, load_workbook
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mechanical_result_report import read_mechanical_report
from result_history import ResultHistoryDialog, SavedResult, discover_results
from ui_copy import install_copy_support


def test_discovery_reads_saved_formats_and_sorts_by_modified_date(tmp_path):
    def write(relative, data, modified):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(path, (modified, modified))
        return path

    local = write("HumanResults/Run_1/summary.json", {"status": "completed", "solver": "kratos"}, 100)
    write("results/Run_1/history.csv", [], 999)
    write("HumanResults/unfinished/summary.json", {"status": "solving"}, 999)
    write("results/TRUBA_probe/output/result.json", {"operation": "probe"}, 999)
    write("results/TRUBA_fft/output/result.json", {"operation": "fft_solve", "run_folder": "/old/fft"}, 400)
    fft = write("results/TRUBA_fft/output/fft/status.json", {"state": "complete"}, 300)
    write("results/TRUBA_fft/output/fft/stiffness_mpa.csv", [], 300)
    write("DoEResults/DoE_group/matrix.csv", [], 999)
    doe = write("DoEResults/DoE_group/truba/output/row_00001/experiment.json", {"state": "Completed"}, 200)
    write("DoEResults/DoE_group/truba/output/row_00002/experiment.json", {"state": "Failed"}, 999)

    results = discover_results(tmp_path, tmp_path / "DoEResults")

    assert [(item.path, item.kind) for item in results] == [
        (fft.parent, "DAMASK FFT"),
        (doe.parent, "DoE"),
        (local.parent, "Mechanic"),
    ]
    assert results[2].solver == "kratos"


def test_history_finds_named_local_and_truba_folders(tmp_path):
    project = tmp_path / "project"
    local = tmp_path / "Local compression"
    remote = tmp_path / "TRUBA compression"
    remote_job = remote / "TRUBA"
    remote_output = remote_job / "output" / "HumanResults" / "Run_1"
    local.mkdir()
    remote_output.mkdir(parents=True)
    for folder in (local, remote_output):
        (folder / "summary.json").write_text('{"status": "completed"}', encoding="utf-8")
    (remote_job / "output" / "result.json").write_text('{"operation": "mechanical"}', encoding="utf-8")

    results = discover_results(project, project / "DoEResults", remote_folders=(remote_job,),
                               analysis_folders=(local, remote, tmp_path / "Missing"))

    assert {item.path: item.name for item in results} == {local: local.name, remote_output: remote.name}


def test_mechanical_result_tabs_use_selected_saved_run(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    graphs = tmp_path / "04_Graphs"
    graphs.mkdir()
    (graphs / "force_displacement.csv").write_text(
        "Time,Actuator_travel_mm,Force_N,Gauge_extension_mm\n0,0,0,0\n0.3,0.12,15,0.05\n1,0.4,20,0.2\n",
        encoding="utf-8")
    (graphs / "stress_strain.csv").write_text(
        "Engineering_strain,Nominal_tensile_stress_MPa\n0,0\n0.01,5\n", encoding="utf-8")
    mechanical = SavedResult(tmp_path, "Tension test", "Mechanic", 20)
    other = SavedResult(tmp_path / "flow", "Flow", "Flow (CFD)", 30)
    old_path = tmp_path / "Sonuclar.xlsx"
    workbook = Workbook()
    workbook.active["A1"] = "User notes"
    workbook.save(old_path)
    original_excel = old_path.read_bytes()
    opened = []
    monkeypatch.setattr("mechanical_result_tabs.QDesktopServices.openUrl",
                        lambda url: opened.append(url.toLocalFile()) or True)
    copying_was_installed = hasattr(app, "_rustmech_copy_support")
    install_copy_support(app)
    dialog = ResultHistoryDialog([mechanical, other], lambda result: opened.append(result) or True, None)

    def click_run_name(row):
        position = dialog.table.visualItemRect(dialog.table.item(row, 2)).center()
        QTest.mouseClick(dialog.table.viewport(), Qt.MouseButton.LeftButton, pos=position)

    def click_tab(index):
        bar = dialog.tabs.tabBar()
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())

    try:
        dialog.show()
        app.processEvents()
        assert dialog.table.currentRow() == 1
        assert dialog.tabs.isTabEnabled(1)
        assert dialog.tabs.isTabEnabled(2)
        click_run_name(0)
        assert not dialog.tabs.isTabEnabled(1)
        click_run_name(1)
        assert dialog.tabs.isTabEnabled(1)
        click_tab(1)
        assert dialog.tabs.currentWidget() is dialog.datasheet
        dialog.datasheet.sheet.setCurrentIndex(1)
        model = dialog.datasheet.table.model()
        assert model.rowCount() == 3
        assert model.headerData(2, Qt.Orientation.Horizontal) == "Force (N)"
        assert model.index(1, 2).data() == "15"
        dialog.datasheet.sheet.setCurrentIndex(3)
        assert dialog.datasheet.table.model().rowCount() == 100
        dialog.datasheet.excel.click()
        sampled_workbook = tmp_path / "Sonuclar_100_Nokta.xlsx"
        assert opened == [sampled_workbook.as_posix()]
        assert old_path.read_bytes() == original_excel
        with sampled_workbook.open("rb") as stream:
            exported = load_workbook(stream, read_only=True)
            force_sheet = exported["Kuvvet-Yer Değ. (100 Nokta)"]
            assert force_sheet.max_row == 101
            assert next(force_sheet.values) == ("Gauge extension (mm)", "Force (N)")
            assert force_sheet["B2"].value == 0
            exported.close()

        click_tab(2)
        assert dialog.tabs.currentWidget() is dialog.carbonplot
        assert list(dialog.carbonplot.axis.lines[0].get_xdata()) == [0.0, 0.05, 0.2]
        dialog.carbonplot.point_source.setCurrentIndex(1)
        sampled = dialog.carbonplot.axis.lines[0]
        assert len(sampled.get_xdata()) == 100
        assert sampled.get_xdata()[33] == pytest.approx(0.2 / 3)
        assert sampled.get_ydata()[33] == pytest.approx(15 + 5 / 9)
        dialog.carbonplot.series.setCurrentIndex(1)
        assert len(dialog.carbonplot.axis.lines[0].get_ydata()) == 100
        dialog.carbonplot.point_source.setCurrentIndex(0)
        assert list(dialog.carbonplot.axis.lines[0].get_ydata()) == [0.0, 5.0]
        click_tab(0)
        click_run_name(0)
        assert not dialog.tabs.isTabEnabled(1)
        assert not dialog.tabs.isTabEnabled(2)
        dialog.open_button.click()
        assert opened[-1] == other
    finally:
        dialog.close()
        app.processEvents()
        if not copying_was_installed:
            app.removeEventFilter(app._rustmech_copy_support)
            del app._rustmech_copy_support


@pytest.mark.parametrize("strain", ["0", "-0.1"])
def test_sampled_series_leaves_non_increasing_raw_axis_intact(tmp_path, strain):
    (tmp_path / "stress_strain.csv").write_text(
        f"Engineering_strain,Nominal_tensile_stress_MPa\n0,0\n{strain},5\n0.1,8\n", encoding="utf-8")
    _, curves = read_mechanical_report(tmp_path)
    curve, = curves
    assert len(curve.sheet.rows) == 3
    assert curve.sampled is None
