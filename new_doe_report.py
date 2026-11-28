"""Exports of experiment matrices and their published results."""
import csv
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path
import re
from uuid import uuid4

from learning_data import GEOMETRY_KEYS, TRAINING_SHEET


REPORT_NAME = "toplu_sonuclar.xlsx"
REPORT_OPTIONS_NAME = "report_options.json"
LEARNING_CSV_NAME = "deep_learning_dataset.csv"
LEARNING_RUN_PREFIX = "DeepLearning_"
FINAL_STATES = {"Completed", "Failed", "Stopped", "Skipped"}


@dataclass(frozen=True)
class ResultOutput:
    filename: str
    label: str
    sheet: str

    @property
    def is_summary(self):
        return self.filename.endswith(".json")


FORCE = ResultOutput("force_displacement.csv", "Force–displacement", "Kuvvet-Yer Değiştirme")
FLOW = (
    ResultOutput("flow_summary.json", "Flow summary", "Akış Özeti"),
    ResultOutput("flow_metrics.csv", "Flow metrics", "Akış Metrikleri"),
    ResultOutput("axial_profile.csv", "Axial profile", "Eksenel Akış Profili"),
    ResultOutput("darcy_forchheimer.csv", "Darcy–Forchheimer fit", "Darcy-Forchheimer"),
)
RESULT_OUTPUTS = {
    "mechanical": (
        ResultOutput("summary.json", "Mechanical summary", "Mekanik Özet"),
        FORCE,
        ResultOutput("stress_strain.csv", "Stress–strain", "Gerilme-Gerinim"),
        ResultOutput("standardized_stress_strain.csv", "Standardized stress–strain", "Standart Gerilme-Gerinim"),
        ResultOutput("compression_metrics.csv", "Compression metrics", "Basma Metrikleri"),
        ResultOutput("quality_report.csv", "Mesh quality", "Ağ Kalitesi"),
    ),
    "fft_solve": (
        ResultOutput("status.json", "FFT summary", "FFT Özeti"),
        ResultOutput("stiffness_mpa.csv", "Stiffness matrix", "Rijitlik Matrisi"),
        ResultOutput("elastic_constants.csv", "Elastic constants", "Elastik Sabitler"),
    ),
    "mpm_solve": (
        ResultOutput("mpm_summary.json", "MPM summary", "MPM Özeti"),
        ResultOutput("mpm_force_displacement.csv", FORCE.label, "MPM Kuvvet-Yer Değiştirme"),
    ),
    "peridynamic_solve": (
        ResultOutput("status.json", "Peridynamics summary", "Peridinamik Özet"),
        FORCE,
        ResultOutput("layer_damage.csv", "Layer damage", "Katman Hasarı"),
    ),
    "flow_solve": FLOW,
    "thermal_solve": (
        ResultOutput("thermal_summary.json", "Thermal summary", "Isıl Özet"),
        ResultOutput("temperature_history.csv", "Temperature history", "Sıcaklık Geçmişi"),
        *FLOW,
    ),
}
ANALYSIS_NAMES = {"mechanical": "FEM", "fft_solve": "FFT", "mpm_solve": "MPM",
                  "peridynamic_solve": "Peridynamics", "flow_solve": "CFD", "thermal_solve": "CHT"}
TEST_PROFILES = {"iso13314_cube": "ISO 13314", "astm_e8_subsize": "ASTM E8/E8M",
                 "iso178_preferred": "ISO 178"}
TABULAR_FIELDS = {"settings", "options", "stiffness_mpa", "frames"}
NUMERIC = re.compile(r"[+-]?(?:(?:0|[1-9]\d*)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def experiment_name(number):
    return f"EXP-{number:04d}"


def experiment_title(sample, operation, settings, prefix=""):
    profile = TEST_PROFILES.get(settings.get("test_profile")) if operation == "mechanical" else None
    specimen = settings.get("imported_geometry_name")
    if not specimen:
        specimen = "Solid" if profile and settings.get("specimen_architecture") == "solid" else settings.get("structure_name")
    return " · ".join(part for part in (prefix.strip(), ANALYSIS_NAMES.get(operation, operation),
                                        profile, specimen, sample) if part)


def _read_json(path):
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(report, dict):
        raise ValueError(f"Invalid analysis record: {path}")
    return report


def _cell(value):
    if NUMERIC.fullmatch(value):
        number = float(value)
        if isfinite(number):
            return number
    return value


def _metrics(report, prefix=""):
    for name, value in report.items():
        if not prefix and name in TABULAR_FIELDS:
            continue
        label = f"{prefix}.{name}" if prefix else name
        if isinstance(value, dict):
            yield from _metrics(value, label)
        elif isinstance(value, list):
            yield label, json.dumps(value, ensure_ascii=False)
        elif isinstance(value, float) and not isfinite(value):
            yield label, str(value)
        else:
            yield label, value


def _experiment(directory, number, grouped_output):
    name = f"row_{number:05d}"
    case = directory / name
    grouped = grouped_output / name
    if grouped.is_dir():
        return _read_json(grouped / "experiment.json"), grouped
    record = _read_json(case / "experiment.json")
    saved_path = Path(record.get("results") or case)
    if saved_path.is_dir() and saved_path.resolve().is_relative_to(directory.resolve()):
        return record, saved_path
    return record, case


def _result_files(folder, names):
    for name in names:
        for path in sorted(folder.rglob(name)):
            if path.is_file() and "Raw" not in path.relative_to(folder).parts:
                yield path


def _selected_outputs(operation, selected):
    return tuple(output for output in RESULT_OUTPUTS.get(operation, ())
                 if selected is None or output.filename in selected)


def _named_result_files(folder, names, prefix):
    counts = {}
    for path in _result_files(folder, names):
        number = counts.get(path.name, 0) + 1
        counts[path.name] = number
        suffix = f".{number}" if number > 1 else ""
        yield f"{prefix}.{path.stem}{suffix}", path


def _learning_rows(directory, states, details, grouped_output, only_finished, *, include_tables):
    matrix = directory / "matrix.csv"

    with matrix.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        inputs = next(reader, [])
        experiments = list(reader)
    if (len(inputs) < 2 or (states is not None and len(experiments) != len(states))
            or any(len(row) != len(inputs) for row in experiments)):
        raise ValueError("Invalid saved experiment matrix.")

    output = Path(grouped_output) if grouped_output is not None else directory / "truba" / "output"
    details = details or {}
    records = []
    for index, row in enumerate(experiments):
        number = int(row[0].removeprefix("EXP-"))
        record, folder = _experiment(directory, number, output)
        state = record.get("state")
        if state not in FINAL_STATES and states is not None:
            state = states[index]
        if only_finished and state not in FINAL_STATES:
            return
        records.append((record, folder, state))

    selected = _read_json(directory / REPORT_OPTIONS_NAME).get("outputs")
    metric_columns, table_columns = {}, {}
    results = []
    for index, (row, (record, folder, state)) in enumerate(zip(experiments, records, strict=True)):
        operation = row[1]
        outputs = _selected_outputs(operation, selected)
        summaries = (item.filename for item in outputs if item.is_summary)
        table_names = (item.filename for item in outputs if not item.is_summary)
        error = (record.get("error") or details.get(index)) if state in {"Failed", "Stopped", "Skipped"} else ""
        metrics = {
            f"{name}.{key}": value
            for name, path in _named_result_files(folder, summaries, "result")
            for key, value in _metrics(_read_json(path))
        }
        tables = dict(_named_result_files(folder, table_names, "table")) if include_tables else {}
        metric_columns.update(dict.fromkeys(metrics))
        table_columns.update(dict.fromkeys(tables))
        settings = record.get("inputs", {}).get("settings", {})
        geometry = {key: settings[key] for key in GEOMETRY_KEYS if key in settings}
        results.append((state, error, geometry, metrics, tables))

    yield [*inputs, "Status", "Error", "Geometry settings (JSON)", *metric_columns, *table_columns]
    for row, (state, error, geometry, metrics, tables) in zip(experiments, results, strict=True):
        tabular = {}
        for name, path in tables.items():
            with path.open(encoding="utf-8-sig", newline="") as table:
                values = [[_cell(value) for value in line] for line in csv.reader(table)]
            tabular[name] = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
        yield [*row, state, error, json.dumps(geometry, ensure_ascii=False) if geometry else "",
               *(metrics.get(key) for key in metric_columns), *(tabular.get(key) for key in table_columns)]


def write_learning_csv(directory, target=None, *, states=None, details=None, grouped_output=None,
                       only_finished=False):
    """Join frozen inputs and published results, with one CSV record per experiment."""
    directory = Path(directory).resolve()
    target = directory / LEARNING_CSV_NAME if target is None else Path(target)
    if target.resolve() == directory / "matrix.csv":
        raise ValueError("Choose a different file from the saved experiment matrix.")
    rows = _learning_rows(directory, states, details, grouped_output, only_finished, include_tables=True)
    header = next(rows, None)
    if header is None:
        return

    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _output_rows(output, cases):
    sources = []
    columns = {"Sonuç": 0, "Değer": 1} if output.is_summary else {}
    for sample, title, folder in cases:
        files = []
        for path in _result_files(folder, (output.filename,)):
            headers = ()
            if not output.is_summary:
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    headers = tuple(next(csv.reader(stream), ()))
                if not headers:
                    continue
                for name in headers:
                    columns.setdefault(name, len(columns))
            files.append((path, headers))
        sources.append((sample, title, folder, files))

    yield ["Test kimliği", "Test adı", "Kaynak", "Sonuç durumu", *columns]
    for sample, title, folder, files in sources:
        available = False
        for path, headers in files:
            identity = [sample, title, path.relative_to(folder).as_posix(), "Var"]
            if output.is_summary:
                summary = _read_json(path)
                if output.filename == "thermal_summary.json":
                    summary.pop("history", None)  # Published separately as the temperature-history table.
                for name, value in _metrics(summary):
                    available = True
                    yield [*identity, name, value]
            else:
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    rows = csv.reader(stream)
                    next(rows, None)
                    for row in rows:
                        if not row:
                            continue
                        values = [None] * len(columns)
                        for name, value in zip(headers, row):
                            values[columns[name]] = _cell(value) if value else None
                        available = True
                        yield [*identity, *values]
        if not available:
            yield [sample, title, None, "Sonuç yok"]


def _write_table(workbook, name, rows, header_style, body_style, widths, *, freeze=2):
    sheet = workbook.add_worksheet(name)
    sheet.hide_gridlines(2)
    sheet.freeze_panes(1, freeze)
    header = next(rows, None)
    if header is None:
        return
    for column, width in enumerate(widths[:len(header)]):
        sheet.set_column(column, column, width)
    if len(header) > len(widths):
        sheet.set_column(len(widths), len(header) - 1, 22)
    sheet.set_row(0, 32)
    if sheet.write_row(0, 0, header, header_style):
        raise ValueError(f"Excel worksheet is too wide: {name}")
    last_row = 0
    for last_row, values in enumerate(rows, 1):
        cells = [*values, *([None] * (len(header) - len(values)))]
        if sheet.write_row(last_row, 0, cells, body_style) == -1:
            raise ValueError(f"Excel worksheet is too large: {name}")
    sheet.autofilter(0, 0, last_row, len(header) - 1)


def write_doe_report(directory, *, states=None, details=None, grouped_output=None, only_finished=False):
    """Publish the workbook atomically from the saved matrix and row results."""
    from xlsxwriter import Workbook
    from xlsxwriter.exceptions import XlsxWriterException

    directory = Path(directory).resolve()
    output_directory = Path(grouped_output) if grouped_output is not None else directory / "truba" / "output"
    with (directory / "matrix.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        columns = next(reader, [])[2:]
        experiments = list(reader)
    if not experiments:
        return
    options = _read_json(directory / REPORT_OPTIONS_NAME)
    selected = options.get("outputs")
    names = options.get("names", {})
    overview = [["Test kimliği", "Test adı", "Analiz", "Durum", "Slurm iş numarası", "Açıklama", *columns]]
    output_cases = {}
    for index, (sample, operation, *values) in enumerate(experiments):
        record, folder = _experiment(directory, int(sample.removeprefix("EXP-")), output_directory)
        if only_finished and record.get("state") not in FINAL_STATES:
            return
        state = record.get("state")
        if state not in FINAL_STATES and states is not None:
            state = states[index]
        detail = (details or {}).get(index) if state in {"Failed", "Stopped", "Skipped"} else None
        settings = {key.removeprefix("settings."): value
                    for key, value in zip(columns, values, strict=True) if key.startswith("settings.")}
        settings.update(record.get("inputs", {}).get("settings", {}))
        title = names.get(sample) or experiment_title(sample, operation, settings)
        overview.append([sample, title, ANALYSIS_NAMES.get(operation, operation),
                         state or "Sonuç kaydı yok", record.get("slurm_job_id"),
                         record.get("error") or detail, *map(_cell, values)])
        for output in _selected_outputs(operation, selected):
            output_cases.setdefault(output, []).append((sample, title, folder))

    report = directory / REPORT_NAME
    temporary = directory / f".{REPORT_NAME}.{uuid4().hex}.tmp"
    try:
        with Workbook(temporary, {"constant_memory": True, "strings_to_formulas": False,
                                  "strings_to_urls": False}) as workbook:
            border = {"border": 1, "border_color": "#62676D", "valign": "vcenter"}
            header = workbook.add_format({**border, "bold": True, "bg_color": "#18466B",
                                          "font_color": "#FFFFFF", "text_wrap": True})
            body = workbook.add_format({**border, "text_wrap": True})
            _write_table(workbook, "Sonuçlar", iter(overview), header, body, (15, 34, 16, 16, 17, 34))
            for output, cases in output_cases.items():
                _write_table(workbook, output.sheet, _output_rows(output, cases),
                             header, body, (15, 34, 28, 16, 32, 28))
            rows = _learning_rows(directory, states, details, grouped_output, only_finished, include_tables=False)
            _write_table(workbook, TRAINING_SHEET, rows, header, body, (15, 20))
        temporary.replace(report)
    except XlsxWriterException as error:
        raise OSError(str(error)) from error
    finally:
        temporary.unlink(missing_ok=True)
    return report
