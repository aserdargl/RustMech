"""Build a grouped Excel report from the tables and metadata saved by each solver."""

import csv
import json
import logging
from pathlib import Path
import re

from mechanical_result_report import ResultSheet, WORKBOOK_NAME, write_result_workbook


REPORTS = {
    "DAMASK FFT": ("status.json", ()),
    "Peridynamics": ("status.json", (
        ("force_displacement.csv", "Force–displacement", "Kuvvet-Yer Değiştirme"),
        ("layer_damage.csv", "Layer damage", "Katman Hasarı"),
    )),
    "MPM": ("mpm_summary.json", (
        ("mpm_force_displacement.csv", "Force–displacement", "Kuvvet-Yer Değiştirme"),
    )),
    "Flow (CFD)": ("flow_summary.json", (
        ("flow_metrics.csv", "Flow metrics", "Akış Metrikleri"),
        ("axial_profile.csv", "Axial profile", "Eksenel Profil"),
        ("darcy_forchheimer.csv", "Darcy–Forchheimer", "Darcy-Forchheimer"),
    )),
    "Thermal (CHT)": ("thermal_summary.json", (
        ("temperature_history.csv", "Temperature history", "Sıcaklık Geçmişi"),
        ("flow_metrics.csv", "Flow metrics", "Akış Metrikleri"),
        ("axial_profile.csv", "Axial profile", "Eksenel Profil"),
        ("darcy_forchheimer.csv", "Darcy–Forchheimer", "Darcy-Forchheimer"),
    )),
    "Deep Learning": ("training_report.json", (
        ("predictions.csv", "Predictions", "Tahminler"),
    )),
    "Mesh convergence": ("result.json", ()),
    "ESEN": ("tests.json", ()),
}
SUMMARY_MARKERS = {marker for marker, _ in REPORTS.values()} - {"tests.json", "result.json"}
NUMERIC = re.compile(r"[+-]?(?:(?:0|[1-9]\d*)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
INVALID_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def read_json(path):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            report = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(report, dict):
        raise ValueError(f"Invalid analysis record: {path.name}")
    return report


def report_kind(folder):
    """Identify saved outputs eligible for a report, including partial peridynamics."""
    for kind in ("Thermal (CHT)", "Flow (CFD)", "MPM", "Deep Learning"):
        if (folder / REPORTS[kind][0]).is_file():
            return kind
    report = read_json(folder / "status.json")
    if report.get("state") in (None, "complete") and (
        (folder / "stiffness_mpa.csv").is_file() or report.get("stiffness_mpa")
    ):
        return "DAMASK FFT"
    if report.get("state") in {"complete", "incomplete"} and (folder / "layer_damage.csv").is_file():
        return "Peridynamics"
    return None


def _csv_cell(value):
    if not value.strip():
        return None
    if NUMERIC.fullmatch(value.strip()):
        return float(value)
    return value


def read_csv_sheet(path, name, excel_name):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        headers = tuple(next(reader, ()))
        rows = tuple(tuple(map(_csv_cell, row)) for row in reader if row)
    if not headers:
        return None
    width = max((len(row) for row in rows), default=len(headers))
    headers += tuple(f"Column {index + 1}" for index in range(len(headers), width))
    rows = tuple(row + (None,) * (len(headers) - len(row)) for row in rows)
    return ResultSheet(name, excel_name, headers, rows)


def _metrics(values, prefix=""):
    for key, value in values.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _metrics(value, name)
        else:
            yield name, value


def _metrics_sheet(name, excel_name, values):
    return ResultSheet(name, excel_name, ("Parameter", "Value"), tuple(_metrics(values)))


def _records_sheet(name, excel_name, records):
    records = tuple(records)
    columns = tuple(dict.fromkeys(key for row in records for key in row))
    return ResultSheet(name, excel_name, columns, tuple(tuple(row.get(key) for key in columns) for row in records))


def read_fft_result(folder):
    """Restore older runs from their saved matrix and derive missing elastic constants."""
    import numpy as np
    from damask_fft import COMPONENTS, directional_elastic_constants

    report = read_json(folder / "status.json")
    if report.get("state") not in (None, "complete"):
        raise ValueError("FFT solution is incomplete.")
    matrix_path = folder / "stiffness_mpa.csv"
    matrix = report.get("stiffness_mpa")
    if matrix is None and matrix_path.is_file():
        sheet = read_csv_sheet(matrix_path, "Stiffness matrix", "Rijitlik Matrisi")
        if sheet and sheet.headers[1:] == COMPONENTS and tuple(row[0] for row in sheet.rows) == COMPONENTS:
            matrix = [row[1:] for row in sheet.rows]
    matrix = np.asarray(matrix, dtype=float)
    if matrix.shape != (6, 6) or not np.isfinite(matrix).all():
        raise ValueError("Invalid FFT stiffness matrix.")
    report["stiffness_mpa"] = matrix.tolist()
    if not report.get("elastic_constants"):
        report["elastic_constants"] = directional_elastic_constants(matrix)
    return report


def read_analysis_report(folder, kind):
    folder = Path(folder)
    marker, tables = REPORTS[kind]
    primary = folder / marker
    work = folder / "work" if kind == "ESEN" and (folder / "work").is_dir() else folder
    if kind == "ESEN":
        primary = work / marker
    report = read_fft_result(folder) if kind == "DAMASK FFT" else read_json(primary)
    summary = {"Run": folder.name, "Analysis": kind}
    settings = {}
    sheets = []
    for key, value in report.items():
        if key in {"stiffness_mpa", "elastic_constants"} and kind == "DAMASK FFT":
            continue
        if key == "history" and kind == "Thermal (CHT)" and (folder / "temperature_history.csv").is_file():
            continue
        if key in {"settings", "options", "assumptions"}:
            settings[key] = value
        elif key == "load_cases" and isinstance(value, dict) and value:
            sheets.append(_records_sheet("Load cases", "Yükleme Durumları",
                                         ({"Case": case, **info} for case, info in value.items())))
        elif key in {"frames", "history", "levels"} and isinstance(value, list) and value and all(
            isinstance(row, dict) for row in value
        ):
            display, title = {"frames": ("Frames", "Adımlar"), "history": ("History", "Geçmiş"),
                              "levels": ("Levels", "Seviyeler")}[key]
            sheets.append(_records_sheet(display, title, value))
        else:
            summary[key] = value

    if kind in {"Flow (CFD)", "Thermal (CHT)", "MPM"}:
        for name in ("flow_case.json", "thermal_case.json", "mpm_case.json"):
            case = read_json(folder / name)
            if case:
                settings[Path(name).stem] = case
    if kind == "Thermal (CHT)":
        flow = read_json(folder / "flow_summary.json")
        if flow:
            summary["flow"] = flow
    if kind == "DAMASK FFT":
        from damask_fft import COMPONENTS

        headings = ("Component", *(f"{component} (MPa)" for component in COMPONENTS))
        sheets.insert(0, ResultSheet("Stiffness matrix", "Rijitlik Matrisi", headings,
                                     tuple((label, *row) for label, row in zip(COMPONENTS, report["stiffness_mpa"]))))
        if report["elastic_constants"]:
            sheets.insert(1, _metrics_sheet("Elastic constants", "Elastik Sabitler", report["elastic_constants"]))
    for filename, name, excel_name in tables:
        path = folder / filename
        if path.is_file() and (sheet := read_csv_sheet(path, name, excel_name)):
            sheets.append(sheet)
    if kind == "ESEN":
        for index, path in enumerate(sorted(work.rglob("*.csv")), 1):
            title = INVALID_SHEET_CHARS.sub(" ", f"{index} {path.stem}")[:31].rstrip("'")
            if path.is_file() and (sheet := read_csv_sheet(path, path.stem, title)):
                sheets.append(sheet)
    overview = [_metrics_sheet("Summary", "Özet", summary)]
    if settings:
        overview.append(_metrics_sheet("Analysis settings", "Analiz Ayarları", settings))
    return overview + sheets


def publish_analysis_workbook(folder, kind, *, sheets=None):
    """Preserve completed solver results and surface failures when opening the report."""
    target = Path(folder) / WORKBOOK_NAME
    if target.is_file():
        return target
    try:
        from xlsxwriter.exceptions import XlsxWriterException

        try:
            return write_result_workbook(target, sheets if sheets is not None else read_analysis_report(folder, kind))
        except (OSError, ValueError, TypeError, csv.Error, XlsxWriterException) as error:
            logging.getLogger(__name__).warning("Excel report for %s could not be written: %s", folder, error)
    except ImportError as error:
        logging.getLogger(__name__).warning("Excel report for %s could not be written: %s", folder, error)
    return None
