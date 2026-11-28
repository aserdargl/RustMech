"""Read solver exports and publish the per-run mechanical workbook."""

import csv
import json
import logging
import math
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import numpy as np


WORKBOOK_NAME = "Sonuclar.xlsx"
SAMPLED_WORKBOOK_NAME = "Sonuclar_100_Nokta.xlsx"
COMPLETED_STATUSES = ("completed", "completed_with_force_balance_warning")
SAMPLED_SHEETS = {
    "Force–displacement": ("Force–displ. (100 pts)", "Kuvvet-Yer Değ. (100 Nokta)"),
    "Stress–strain": ("Stress–strain (100 pts)", "Gerilme-Gerinim (100 Nokta)"),
}
FRACTURE_METRICS = (
    ("outcome", "Fracture outcome"),
    ("fracture_force_N", "Force at fracture (N)"),
    ("fracture_actuator_displacement_mm", "Actuator travel at fracture (mm)"),
    ("fracture_gauge_extension_mm", "Gauge extension at fracture (mm)"),
    ("peak_force_N", "Peak force before fracture (N)"),
    ("maximum_damage", "Maximum damage at fracture"),
    ("residual_force_ratio", "Residual force / peak force"),
    ("step", "Fracture step"),
    ("load_factor", "Load factor at fracture"),
)
RESULT_UNITS = {
    "s": "s", "mm": "mm", "m": "m", "n": "N", "pa": "Pa", "mpa": "MPa", "gpa": "GPa",
    "j": "J", "w": "W", "k": "K", "c": "°C", "percent": "%", "pct": "%",
    "mm2": "mm²", "mm3": "mm³", "m2": "m²", "m_s": "m/s", "m3_s": "m³/s", "kg_s": "kg/s",
    "j_g": "J/g", "j_cm3": "J/cm³", "pa_m": "Pa/m", "1_m": "1/m",
    "pa_s_m2": "Pa·s/m²", "pa_s2_m3": "Pa·s²/m³", "w_m2": "W/m²", "w_m2_k": "W/(m²·K)",
    "k_w": "K/W",
}
RESULT_UNIT_SUFFIX = re.compile(rf"_({'|'.join(RESULT_UNITS)})\Z", re.IGNORECASE)


@dataclass(frozen=True)
class ResultSheet:
    name: str
    excel_name: str
    headers: tuple[str, ...]
    rows: tuple[tuple, ...]


@dataclass(frozen=True)
class ResultCurve:
    name: str
    excel_name: str
    sheet: ResultSheet
    x: int
    y: int
    sampled: ResultSheet | None = None


def _sample_curve(sheet, x, y):
    headers = (sheet.headers[x], sheet.headers[y])
    if any("flexural" in header.lower() or header == "Midspan_deflection_mm" for header in headers):
        return None
    points = tuple((row[x], row[y]) for row in sheet.rows)
    if len(points) < 2 or any(not isinstance(value, (int, float)) for point in points for value in point):
        return None
    source_x, source_y = zip(*points)
    # A reversing or repeated X does not define a single-valued curve to interpolate.
    if any(b <= a for a, b in zip(source_x, source_x[1:])):
        return None
    sampled_x = np.linspace(source_x[0], source_x[-1], 100)
    if np.any(np.diff(sampled_x) <= 0):
        return None
    sampled_y = np.interp(sampled_x, source_x, source_y)
    name, excel_name = SAMPLED_SHEETS[sheet.name]
    return ResultSheet(name, excel_name, headers, tuple(zip(sampled_x.tolist(), sampled_y.tolist())))


def _table(name, excel_name, values):
    return ResultSheet(name, excel_name, ("Parameter", "Value"), tuple(values))


def _csv_value(value):
    if not value.strip():
        return None
    try:
        number = float(value)
    except ValueError:
        return value
    return number if math.isfinite(number) else None


def _read_curve(folder, filenames, name, excel_name):
    for filename in filenames:
        for path in (folder / "04_Graphs" / filename, folder / filename):
            if not path.is_file():
                continue
            with path.open(newline="", encoding="utf-8-sig") as stream:
                reader = csv.reader(stream)
                headers = tuple(next(reader, ()))
                rows = tuple(tuple(_csv_value(value) for value in row)
                             for row in reader if len(row) == len(headers))
            if headers and rows:
                return ResultSheet(name, excel_name, headers, rows)
    return None


def _force_displacement_columns(headers):
    # Standards measure gauge extension or midspan deflection separately from actuator travel.
    x = next((headers.index(key) for key in (
        "Gauge_extension_mm", "Midspan_deflection_mm", "Compression_mm", "Actuator_travel_mm",
    ) if key in headers), None)
    y = next((headers.index(key) for key in ("Compression_Force_N", "Force_N") if key in headers), None)
    return x, y


def axis_label(header):
    name, _, unit = header.rpartition("_")
    if unit in {"mm", "N", "MPa", "J"}:
        return f"{name.replace('_', ' ').capitalize()} ({unit})"
    return header.replace("_", " ").capitalize()


def result_column_label(header):
    match = RESULT_UNIT_SUFFIX.search(header)
    if match is None:
        return header
    name = header[:match.start()].replace("_", " ").capitalize()
    return f"{name} ({RESULT_UNITS[match[1].lower()]})"


def read_mechanical_report(folder, summary=None):
    """Return the tables and default X/Y series used by Excel and the results window."""
    folder = Path(folder)
    if summary is None:
        try:
            summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            summary = {}
    if not isinstance(summary, dict):
        raise ValueError("Invalid mechanical result summary.")
    metrics = [("Run", folder.name)]
    for key, label in (("status", "Status"), ("solver", "Solver")):
        if summary.get(key):
            metrics.append((label, summary[key]))
    fracture = summary.get("fracture")
    if isinstance(fracture, dict):
        metrics.extend((label, fracture[key]) for key, label in FRACTURE_METRICS if key in fracture)
    for section in ("graphs", "fields", "reactions", "mesh", "test_profile"):
        values = summary.get(section)
        if isinstance(values, dict):
            metrics.extend((f"{section}.{key}", value) for key, value in values.items()
                           if isinstance(value, (str, int, float, bool)))
    sheets = [_table("Summary", "Özet", metrics)]
    settings = summary.get("settings")
    if isinstance(settings, dict) and settings:
        sheets.append(_table("Analysis settings", "Analiz Ayarları", settings.items()))

    force = _read_curve(folder, ("force_displacement.csv", "history.csv"),
                        "Force–displacement", "Kuvvet-Yer Değiştirme")
    stress = _read_curve(folder, ("stress_strain.csv",), "Stress–strain", "Gerilme-Gerinim")
    curves = []
    if force:
        sheets.append(force)
        x, y = _force_displacement_columns(force.headers)
        if x is not None and y is not None:
            curves.append(ResultCurve(force.name, force.excel_name, force, x, y, _sample_curve(force, x, y)))
    if stress:
        sheets.append(stress)
        if len(stress.headers) == 2:
            curves.append(ResultCurve(stress.name, stress.excel_name, stress, 0, 1, _sample_curve(stress, 0, 1)))
    sheets.extend(curve.sampled for curve in curves if curve.sampled is not None)
    for filenames, name, excel_name in (
        (("standardized_stress_strain.csv",), "Standardized stress–strain", "Standart Gerilme-Gerinim"),
        (("compression_metrics.csv",), "Compression metrics", "Basma Metrikleri"),
        (("02_MeshQuality/quality_report.csv", "quality_report.csv"), "Mesh quality", "Ağ Kalitesi"),
    ):
        sheet = _read_curve(folder, filenames, name, excel_name)
        if sheet:
            sheets.append(sheet)
    return sheets, curves


def _excel_value(value):
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_mechanical_workbook(folder, summary=None, *, filename=WORKBOOK_NAME):
    sheets, curves = read_mechanical_report(folder, summary)
    return write_result_workbook(Path(folder) / filename, sheets, curves)


def write_result_workbook(target, sheets, curves=()):
    """Write the report atomically so a failed export leaves the previous file intact."""
    from xlsxwriter import Workbook

    target = Path(target)
    with TemporaryDirectory(prefix=".rustmech-report-", dir=target.parent) as temporary:
        staged = Path(temporary) / WORKBOOK_NAME
        with Workbook(staged, {"strings_to_formulas": False, "strings_to_urls": False,
                               "tmpdir": temporary}) as workbook:
            workbook.set_properties({"title": f"RustMech · {target.parent.name}"})
            border = {"border": 1, "border_color": "#62676D", "valign": "vcenter"}
            header = workbook.add_format({**border, "bold": True, "font_color": "white",
                                          "bg_color": "#24486C", "text_wrap": True})
            body = workbook.add_format({**border, "text_wrap": True})
            for sheet in sheets:
                if len(sheet.rows) >= 1_048_576 or len(sheet.headers) > 16_384:
                    raise ValueError(f"{sheet.name} exceeds the Excel worksheet limits.")
                worksheet = workbook.add_worksheet(sheet.excel_name)
                worksheet.hide_gridlines(2)
                worksheet.freeze_panes(1, 0)
                worksheet.set_row(0, 32)
                headings = tuple(map(result_column_label, sheet.headers))
                worksheet.write_row(0, 0, headings, header)
                for column, heading in enumerate(headings):
                    width = min(34, max(16, len(str(heading)) + 4))
                    if sheet.headers == ("Parameter", "Value"):
                        width = 34 if column == 0 else 36
                    worksheet.set_column(column, column, width)
                for index, row in enumerate(sheet.rows, 1):
                    worksheet.write_row(index, 0, [_excel_value(value) for value in row], body)
                worksheet.autofilter(0, 0, len(sheet.rows), len(sheet.headers) - 1)
            if curves:
                graphs = workbook.add_worksheet("Grafikler")
                graphs.hide_gridlines(2)
                for index, curve in enumerate(curves):
                    source = curve.sheet.excel_name
                    end = len(curve.sheet.rows)
                    chart = workbook.add_chart({"type": "scatter", "subtype": "straight_with_markers"})
                    chart.add_series({"categories": [source, 1, curve.x, end, curve.x],
                                      "values": [source, 1, curve.y, end, curve.y],
                                      "line": {"color": "#247FA6"},
                                      "marker": {"type": "circle", "size": 3}})
                    chart.set_title({"name": curve.excel_name})
                    chart.set_x_axis({"name": axis_label(curve.sheet.headers[curve.x])})
                    chart.set_y_axis({"name": axis_label(curve.sheet.headers[curve.y])})
                    chart.set_legend({"none": True})
                    graphs.insert_chart(1 + 17 * index, 1, chart)
        staged.replace(target)
    return target


def publish_mechanical_workbook(folder, summary=None, *, filename=WORKBOOK_NAME):
    """Keep solver results available if optional workbook publication fails."""
    try:
        from xlsxwriter.exceptions import XlsxWriterException

        try:
            return write_mechanical_workbook(folder, summary, filename=filename)
        except (OSError, ValueError, csv.Error, XlsxWriterException) as error:
            logging.getLogger(__name__).warning("Excel report for %s could not be written: %s", folder, error)
    except ImportError as error:
        logging.getLogger(__name__).warning("Excel report for %s could not be written: %s", folder, error)
    return None


def workbook_for_result(folder, sheets):
    """Open current reports directly and preserve legacy workbooks when adding sheets."""
    path = folder / WORKBOOK_NAME
    if not path.is_file():
        return publish_mechanical_workbook(folder)
    sampled = {name for _, name in SAMPLED_SHEETS.values()}
    extra = {"Standart Gerilme-Gerinim", "Basma Metrikleri", "Ağ Kalitesi"}
    expected = {sheet.excel_name for sheet in sheets} & (sampled | extra)
    if not expected:
        return path
    alternate = folder / ("Sonuclar_Gruplu.xlsx" if expected & extra else SAMPLED_WORKBOOK_NAME)
    for candidate in (path, alternate):
        try:
            with ZipFile(candidate) as archive:
                manifest = ElementTree.fromstring(archive.read("xl/workbook.xml"))
            if expected <= {sheet.get("name") for sheet in manifest.findall("{*}sheets/{*}sheet")}:
                return candidate
        except (OSError, BadZipFile, KeyError, ElementTree.ParseError):
            continue
    return publish_mechanical_workbook(folder, filename=alternate.name)
