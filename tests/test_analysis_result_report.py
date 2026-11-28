import csv
import json

from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from analysis_result_report import publish_analysis_workbook, read_fft_result
from damask_fft import COMPONENTS
from result_history import ResultHistoryDialog, discover_results
from truba_remote import _publish_downloaded_workbooks


def test_legacy_grouped_fft_opens_numeric_excel_from_results_history(tmp_path, monkeypatch):
    doe = tmp_path / "DoEResults" / "Study"
    (doe / "truba" / "output" / "row_00001" / "fft").mkdir(parents=True)
    row = doe / "truba" / "output" / "row_00001"
    folder = row / "fft"
    (doe / "matrix.csv").touch()
    (row / "experiment.json").write_text(json.dumps({"state": "Completed", "results": "/old/cluster/fft"}))
    status = {"settings": {"structure_name": "Gyroid"},
              "load_cases": {"xx_plus": {"iterations": 8, "converged": True}}}
    (folder / "status.json").write_text(json.dumps(status))
    with (folder / "stiffness_mpa.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["MPa", *COMPONENTS])
        writer.writerows([label, *(1000 if i == j else 0 for j in range(6))]
                         for i, label in enumerate(COMPONENTS))

    assert read_fft_result(folder)["elastic_constants"]["E_x_MPa"] == 1000
    results = discover_results(tmp_path, doe.parent)
    assert [(result.kind, result.path) for result in results] == [("DAMASK FFT", folder)]

    app = QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr("mechanical_result_tabs.QDesktopServices.openUrl",
                        lambda url: opened.append(url.toLocalFile()) or True)
    dialog = ResultHistoryDialog(results, lambda _: False, None)
    try:
        dialog.table.selectRow(0)
        assert dialog.tabs.isTabEnabled(1)
        dialog.tabs.setCurrentIndex(1)
        dialog.datasheet.excel.click()
        path = folder / "Sonuclar.xlsx"
        assert opened == [path.as_posix()]
        book = load_workbook(path)
        try:
            assert book.sheetnames == ["Özet", "Analiz Ayarları", "Rijitlik Matrisi",
                                       "Elastik Sabitler", "Yükleme Durumları"]
            assert next(book["Rijitlik Matrisi"].values) == (
                "Component", *(f"{component} (MPa)" for component in COMPONENTS),
            )
            assert book["Rijitlik Matrisi"]["B2"].value == 1000
            assert book["Rijitlik Matrisi"].freeze_panes == "A2"
            assert book["Rijitlik Matrisi"].auto_filter.ref == "A1:G7"
            assert book["Yükleme Durumları"]["B2"].value == 8
        finally:
            book.close()
    finally:
        dialog.close()
        app.processEvents()


def test_downloaded_thermal_keeps_flow_summary_and_temperature_data(tmp_path):
    (tmp_path / "thermal_summary.json").write_text('{"status":"completed","duration_s":3}')
    (tmp_path / "flow_summary.json").write_text('{"pressure_drop_Pa":34}')
    (tmp_path / "temperature_history.csv").write_text("time_s,outlet_bulk_C,inlet_mass_kg_s\n3,38.25,0.5\n")
    (tmp_path / "flow_metrics.csv").write_text("metric,value\npressure_drop_Pa,34\n")
    failed = tmp_path / "failed"
    failed.mkdir()
    (failed / "status.json").write_text('{"state":"failed","error":"Missing dependency"}')

    _publish_downloaded_workbooks(tmp_path, "doe_solve")
    assert not (failed / "Sonuclar.xlsx").exists()
    book = load_workbook(tmp_path / "Sonuclar.xlsx")
    try:
        assert book.sheetnames == ["Özet", "Sıcaklık Geçmişi", "Akış Metrikleri"]
        assert list(book["Sıcaklık Geçmişi"].values) == [
            ("Time (s)", "Outlet bulk (°C)", "Inlet mass (kg/s)"), (3, 38.25, 0.5),
        ]
        assert book["Akış Metrikleri"]["B2"].value == 34
        assert ("flow.pressure_drop_Pa", 34) in list(book["Özet"].values)
    finally:
        book.close()


def test_training_report_preserves_text_cells_and_prediction_precision(tmp_path):
    (tmp_path / "training_report.json").write_text('{"results":{"ridge":{"mae":0.15}}}')
    (tmp_path / "predictions.csv").write_text(
        "sample,geometry_group,split,actual,ridge\n001,=1+3,test,1.2e-7,.25\n"
    )
    path = publish_analysis_workbook(tmp_path, "Deep Learning")
    book = load_workbook(path)
    try:
        prediction = book["Tahminler"]
        assert list(prediction.values)[1] == ("001", "=1+3", "test", 1.2e-7, 0.25)
        assert prediction["B2"].data_type == "s"
    finally:
        book.close()
