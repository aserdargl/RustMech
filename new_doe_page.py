"""Independent operation-specific experiment planner in the DoE window."""
from collections import deque
import csv
from decimal import Decimal
import json
from math import isfinite
from time import monotonic
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPoint, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QTextLayout, QTextOption
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDialog, QDoubleSpinBox, QFormLayout, QHeaderView,
                               QHBoxLayout, QLabel, QLayout, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QPushButton,
                               QScrollArea, QSpinBox, QSplitter, QStyle, QStyleOptionViewItem,
                               QStackedWidget, QStyledItemDelegate, QTableView, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from material_catalog import builtin_materials
from material_library import MaterialCard
from doe_planner import DoENavigation, SELECTOR_BUTTON_WIDTH
from doe_studio import ExperimentWindow
from file_dialog import choose_analysis_results_folder
from learning_page import LearningPage
from new_doe_operations import (FAMILY_PATH, MAX_ROWS, OPERATIONS, TYPE_PATH, explicit_numbers, launch, lhs_matrix,
                                matrix, matrix_request, parameters, snapshot, structure_choices, structure_families,
                                structure_levels, validate)
from new_doe_report import (LEARNING_CSV_NAME, REPORT_OPTIONS_NAME, RESULT_OUTPUTS,
                            experiment_name, experiment_title, write_doe_report, write_learning_csv)
from structure_library import ALL_STRUCTURES_BY_FAMILY, STRUCTURE_FAMILIES, resolve_family_and_name
from studio_style import (COMBO_WIDTH, CONTROL_HEIGHT, CompactComboBox, CompactSpinBox, NumericLineEdit,
                          SidebarGroupBox)
from truba_remote import RemoteContext, validate_walltime
from window_state import show_restored_window
from ui_language import translate, turkish
from model import CONTACT_NUMERICAL_FIELDS, GEOMETRY_FIELDS, MATERIAL_FIELDS

NUMBER_WIDTH = 110
VALUE_EDITOR_WIDTH = COMBO_WIDTH - 10
CONTROL_GAP = 3
SETTINGS_PADDING = 1
DEFAULT_SETTINGS_WIDTH = 330
DEFAULT_VARIABLES_WIDTH = 370
# The shared table style uses 3 px of horizontal padding, 1 px vertically and a 1 px grid line.
CELL_HORIZONTAL_ALLOWANCE = 7 + 2 * SETTINGS_PADDING
CELL_VERTICAL_ALLOWANCE = 3 + 2 * SETTINGS_PADDING
LABELS = {"grid": "Voxels per axis", "void_ratio": "Void / solid stiffness", "distribution": "WSL distribution",
          "structure_family": "Structure family", "structure_name": "Type", "tpms_morphology": "Morphology",
          "young_modulus": "Young’s modulus (MPa)", "cell_size": "Cell size (mm)",
          "solid_fraction": "Solid fraction (%)", "size_x": "Outer X (mm)", "size_y": "Outer Y (mm)",
          "stl_resolution": "STL Resolution",
          "size": "Outer Z (mm)", "material_card": "Material card",
          "fluid_material_card": "Material card", "solid_material_card": "Material card"}

AUTOMATIC_NUMBER_FIELDS = {"minimum_substeps", "maximum_substeps", "stl_resolution"}
MATERIAL_CARD_FIELDS = {("settings", "material_card"), ("flow", "fluid_material_card"),
                        ("thermal", "solid_material_card")}
FLOW_MATERIAL_PROPERTIES = {("flow", "density"): "density", ("flow", "dynamic_viscosity"): "dynamic_viscosity"}
FEM_MESH_FIELDS = ("mesh_resolution", "mesh_type", "tetra_strategy", "local_mesh_size")
FLOW_MESH_FIELDS = ("cells_across", "mesh_method", "surface_refinement", "boundary_layers", "max_fitted_cells")
FLOW_SOLVER_FIELDS = ("inlet_speed", "iterations", "turbulence", "distribution", "foam_bashrc")
FFT_GROUP = "FFT Homogenization"
PREVIEW_BUTTONS = {"Structure": "Preview structure", "Mesh": "Preview mesh"}
STRUCTURE_FIELD_FAMILIES = {("settings", "tpms_morphology"): {"tpms", "porous"},
                            ("settings", "random_seed"): {"porous"}}
THERMAL_FLUID_PROPERTIES = {("thermal", "water_cp"): "heat_capacity",
                            ("thermal", "water_conductivity"): "conductivity"}
THERMAL_SOLID_PROPERTIES = {("thermal", "solid_density"): "density", ("thermal", "solid_cp"): "heat_capacity",
                            ("thermal", "solid_conductivity"): "conductivity"}


def material_requirements(path, op):
    if path[0] == "settings":
        required = ("young_modulus", "poisson_ratio")
        return "solid", required if op == "fft_solve" else (*required, "density")
    if path[0] == "thermal":
        return "solid", tuple(THERMAL_SOLID_PROPERTIES.values())
    required = tuple(FLOW_MATERIAL_PROPERTIES.values())
    if op == "thermal_solve":
        required += tuple(THERMAL_FLUID_PROPERTIES.values())
    return "fluid", required


def parameter_group(path, op):
    key = path[-1]
    if path in (("options", "resolution"), ("mpm", "grid_mm"), ("mpm", "points_per_axis")):
        return "Mesh"
    if path[0] == "settings":
        if key in ("test_profile", "specimen_architecture", "core_fraction"):
            return "Standard test"
        if key in FEM_MESH_FIELDS:
            return "Mesh"
        if key in GEOMETRY_FIELDS:
            return "Structure"
        if key in MATERIAL_FIELDS:
            return "Solid phase material" if op == "fft_solve" else "Solid material"
        if key.startswith("kratos_"):
            return "Kratos · nonlinear solution"
        if key.startswith(("bottom_platen", "top_platen", "self_")) or "contact" in key or key in CONTACT_NUMERICAL_FIELDS:
            return "Contact and friction"
        return "Solver and loading"
    if path[0] == "mpm":
        return "MPM solid material" if key in ("young_mpa", "poisson_ratio", "density_kg_m3") else "Loading and discretization"
    if path[0] == "thermal":
        if key.startswith("solid_"):
            return "Solid material"
        return "Fluid material" if key.startswith("water_") else "Thermal (CHT)"
    if path[0] == "flow":
        if key in ("density", "dynamic_viscosity", "fluid_material_card"):
            return "Fluid material"
        if key in FLOW_MESH_FIELDS:
            return "Mesh"
        return "Channel · Isothermal CFD"
    return "Peridynamics" if path[0] == "options" else FFT_GROUP


def field_sources(host, op):
    if op == "fft_solve":
        material = host.fft_material_editor
        return dict(grid=host.fft_grid, void_ratio=host.fft_void_ratio, cell_size=host.fft_cell_size,
                    solid_fraction=host.fft_solid_fraction, tpms_morphology=host.fft_morphology_combo,
                    distribution=host.fft_distribution, material_name=material.name,
                    poisson_ratio=material.controls["poisson_ratio"],
                    young_modulus=material.controls["young_modulus"] if material.stress_unit.currentData() == 1 else None,
                    **host.fft_outer_sizes)
    if op == "peridynamic_solve":
        controls = host.peridynamic_settings.controls
        return dict(controls, size_x=controls["size"], size_y=controls["size"])
    sources = dict(host.controls,
                   tpms_morphology=host.morphology_combo,
                   test_profile=host.test_profile_combo, specimen_architecture=host.architecture_combo)
    if op == "mechanical":
        sources.update(host.kratos_panel.fields)
        sources.update(solver_backend=host.solver_combo, loading_mode=host.loading_mode_combo,
                       mesh_type=host.mesh_type_combo, tetra_strategy=host.tetra_strategy_combo,
                       self_contact_mode=host.self_contact_combo, contact_formulation=host.contact_formulation_combo,
                       bottom_platen_contact=host.platen_contact_combos["bottom"],
                       top_platen_contact=host.platen_contact_combos["top"], material_model=host.material_editor.model)
        # Material controls can display stresses in units other than the stored MPa.
        for key in host.material_editor.controls:
            sources.pop(key, None)
    elif op == "mpm_solve":
        sources.update(host.mpm_workspace.controls)
    else:
        ws = host.flow_workspace if op == "flow_solve" else host.thermal_workspace
        sources.update(ws.controls, mesh_method=ws.mesh_method, channel_shape=ws.channel_shape,
                       turbulence=ws.model, distribution=ws.distribution, foam_bashrc=ws.bashrc,
                       empty_pipe=ws.empty, allow_bypass=ws.allow_bypass)
        sources.update(getattr(ws, "thermal_controls", {}))
    return sources


def display(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def parameter_value(request, path):
    return (request if len(path) == 1 else request[path[0]])[path[-1]]


def name_component(value):
    if isinstance(value, float) and isfinite(value):
        decimal = format(Decimal(str(value)), "f")
        return decimal.rstrip("0").rstrip(".") if "." in decimal else decimal
    if isinstance(value, dict):
        value = value.get("name")
    return (display(value).strip() if value is not None else "") or "Automatic"


def names_from_rule(rows, rule):
    paths = [key.split("/") for key in rule]
    return ["_".join(name_component(parameter_value(row, path)) for path in paths) for row in rows]


def number(value, source, bounds=None):
    if bounds is not None:
        return NumericLineEdit(value, *bounds, width=VALUE_EDITOR_WIDTH)
    if isinstance(source, (QSpinBox, QDoubleSpinBox)):
        return NumericLineEdit(value, min(value, source.minimum()), max(value, source.maximum()),
                               width=VALUE_EDITOR_WIDTH)
    bound = 2147483647 if type(value) is int else max(1e15, abs(value))
    return NumericLineEdit(value, -bound, bound, width=VALUE_EDITOR_WIDTH)


def text_field(value=""):
    field = QLineEdit(value)
    field.setFixedHeight(CONTROL_HEIGHT)
    return field


class Factor:
    def __init__(self, table, row, variations, variation_row, path, value, source, op, changed, *, sampling=False):
        self.value = value
        self.path = path
        key = path[-1]
        self.label = LABELS.get(key, key.replace("_", " ").capitalize())
        if source is not None and key not in LABELS:
            parent = source.parentWidget()
            if parent is not None:
                label = next((label for label in parent.findChildren(QLabel)
                              if label.buddy() is source), None)
                if label is not None:
                    self.label = label.text()
        for view, cell in ((table, (row, 1)), (variations, (variation_row, 0))):
            item = QTableWidgetItem(self.label)
            item.setToolTip(translate(self.label))
            view.setItem(*cell, item)
        self.variable = QCheckBox()
        self.variable.setAccessibleName(f"{translate('Variable')} · {translate(self.label)}")
        self.variable.setToolTip(translate("Variable"))
        self.variations = variations
        self.variation_row = variation_row
        self.table = table
        self.row = row
        self.applicable = True
        self.choices = []
        self.material_card = path in MATERIAL_CARD_FIELDS
        if path == FAMILY_PATH:
            self.choices = [(STRUCTURE_FAMILIES[family], family) for family in structure_families(op)]
        elif path == TYPE_PATH:
            self.choices = structure_choices(op)
        elif isinstance(source, QComboBox):
            self.choices = [(source.itemText(i), source.itemData(i)) for i in range(source.count())
                            if source.itemData(i) is not None and source.model().item(i).isEnabled()]
            if not self.choices and isinstance(value, str) and source.findText(value) >= 0:
                self.choices = [(source.itemText(i), source.itemText(i)) for i in range(source.count())
                                if source.model().item(i).isEnabled()]
        elif key in ("automatic_contact_parameters", "automatic_cores"):
            self.choices = [("Automatic", None), ("True", True), ("False", False)]
        elif key == "imported_geometry_role":
            self.choices = [("Compression", "compression"), ("General geometry", "general")]
        elif type(value) is bool:
            self.choices = [("True", True), ("False", False)]
        self.numeric = not self.choices and type(value) in (int, float)
        self.optional_number = value is None and key in AUTOMATIC_NUMBER_FIELDS
        self.sampling = sampling
        self.can_vary = not sampling or self.numeric or self.optional_number
        if path in (FAMILY_PATH, TYPE_PATH):
            self.can_vary = len(self.choices) > 1
        if self.can_vary:
            table.setCellWidget(row, 0, self.variable)
        else:
            self.variable.setParent(table)
            self.variable.setEnabled(False)
            self.variable.hide()
        self.levels_seeded = False
        if self.choices:
            self.fixed = CompactComboBox()
            self.selection = QPushButton("Select values")
            self.selection.setFixedHeight(CONTROL_HEIGHT)
            self.selection.setProperty("managesLocalizedWidth", True)
            self.menu = QMenu(self.selection)
            self.selection.setMenu(self.menu)
            for title, data in self.choices:
                self.fixed.addItem(title, data)
                action = self.menu.addAction(title)
                action.setCheckable(True)
                action.setChecked(data == value)
                action.setData(data)
                action.toggled.connect(changed)
            index = self.fixed.findData(value)
            self.fixed.setCurrentIndex(max(0, index) if path == FAMILY_PATH else index)
            self.fixed.currentIndexChanged.connect(changed)
        elif self.numeric or self.optional_number:
            initial = value if self.numeric else (0.1 if key == "stl_resolution" else 1)
            bounds = None
            if path == ("options", "resolution"):
                # A DoE can vary the specimen geometry independently of the main workspace.
                from peridynamic_analysis import MAX_PARTICLE_INTERVALS, MIN_PARTICLE_INTERVALS

                bounds = (MIN_PARTICLE_INTERVALS, MAX_PARTICLE_INTERVALS)
            self.first = number(initial, source, bounds)
            self.last = number(initial, source, bounds)
            self.mode = CompactComboBox()
            self.mode.setFixedWidth(VALUE_EDITOR_WIDTH)
            self.mode.addItem("Min / max", "bounds")
            self.mode.addItem("Value list", "list")
            self.selection = text_field()
            self.selection.setPlaceholderText("16, 24, 40" if type(initial) is int else "0.5, 1, 2.5")
            self.selection.setToolTip("Separate values with commas. For decimal commas, use a semicolon between values.")
            self.selection.setAccessibleName(self.label + " " + translate("Value list"))
            self.selection.textChanged.connect(changed)
            if self.numeric:
                self.fixed = number(initial, source, bounds)
                self.fixed.valueChanged.connect(changed)
            else:
                self.fixed = text_field()
                self.fixed.setPlaceholderText("Automatic")
                self.fixed.textChanged.connect(changed)
            self.bounds = QWidget()
            bounds = QHBoxLayout(self.bounds)
            bounds.setContentsMargins(0, 0, 0, 0)
            bounds.setSpacing(CONTROL_GAP)
            for box, label in ((self.first, "Lower bound"), (self.last, "Upper bound")):
                box.setAccessibleName(f"{translate(self.label)} · {translate(label)}")
                box.setToolTip(translate(label))
                bounds.addWidget(box)
                box.valueChanged.connect(changed)
            bounds.addStretch()
            self.level_entry = QStackedWidget()
            self.level_entry.addWidget(self.bounds)
            self.level_entry.addWidget(self.selection)
            self.mode.currentIndexChanged.connect(self.update_level_entry)
            self.mode.currentIndexChanged.connect(changed)
        else:
            if self.material_card:
                # Keep the existing JSON level editor and stored sweeps for material cards.
                self.fixed = CompactComboBox()
                self.fixed.addItem("Custom material", None)
                kind, required = material_requirements(path, op)
                for entry in builtin_materials():
                    if entry.kind == kind and all(prop in entry.properties for prop in required):
                        self.fixed.addItem(entry.name, entry.card().to_dict())
                self.select_material(value)
                self.fixed.setToolTip(translate(self.fixed.currentText()))
                self.fixed.currentTextChanged.connect(lambda title: self.fixed.setToolTip(translate(title)))
                self.fixed.currentIndexChanged.connect(changed)
            else:
                self.fixed = text_field(display(value))
                self.fixed.textChanged.connect(changed)
            self.selection = text_field()
            self.selection.setPlaceholderText('["value 1", "value 2"]')
            self.selection.setToolTip("Enter the levels as a JSON list.")
            self.selection.textChanged.connect(changed)
        self.fixed.setFixedWidth(VALUE_EDITOR_WIDTH)
        self.selection.setFixedWidth(VALUE_EDITOR_WIDTH)
        levels = QWidget()
        controls = QVBoxLayout(levels)
        controls.setContentsMargins(SETTINGS_PADDING, SETTINGS_PADDING, SETTINGS_PADDING, SETTINGS_PADDING)
        controls.setSpacing(1)
        height = CONTROL_HEIGHT
        if self.numeric or self.optional_number:
            if sampling:
                self.mode.setParent(levels)
                self.mode.hide()
            else:
                controls.addWidget(self.mode, alignment=Qt.AlignmentFlag.AlignLeft)
                height += CONTROL_HEIGHT + controls.spacing()
            controls.addWidget(self.level_entry)
        else:
            controls.addWidget(self.selection, alignment=Qt.AlignmentFlag.AlignLeft)
        variations.setCellWidget(variation_row, 1, levels)
        variations.setRowHeight(variation_row, height + CELL_VERTICAL_ALLOWANCE)
        table.setCellWidget(row, 2, self.fixed)
        self.toggle(False)
        self.variable.toggled.connect(self.toggle)
        self.variable.toggled.connect(changed)
        for editor in (self.fixed, self.selection):
            editor.setAccessibleName(self.label + " " + editor.accessibleName())
            if isinstance(editor, QPushButton):
                editor.setAutoDefault(False)

    def toggle(self, enabled):
        self.variations.setRowHidden(self.variation_row, not (enabled and self.applicable))
        self.fixed.setEnabled(not enabled)
        if enabled and not self.levels_seeded:
            if self.choices:
                for action in self.menu.actions():
                    action.setChecked(action.data() == self.fixed.currentData())
            elif self.numeric:
                self.first.setValue(self.fixed.value())
                self.last.setValue(self.fixed.value())
            self.levels_seeded = True

    def set_applicable(self, applicable):
        self.applicable = applicable
        self.table.setRowHidden(self.row, not applicable)
        self.variations.setRowHidden(self.variation_row, not (applicable and self.variable.isChecked()))

    def update_level_entry(self):
        self.level_entry.setCurrentWidget(self.selection if self.mode.currentData() == "list" else self.bounds)

    def update_structure_choices(self, family):
        previous = self.fixed.currentData()
        choices = ALL_STRUCTURES_BY_FAMILY[family]
        with QSignalBlocker(self.fixed):
            self.fixed.clear()
            for name in choices:
                self.fixed.addItem(name, name)
            self.fixed.setCurrentIndex(max(0, self.fixed.findData(previous)))

    def selected_choices(self):
        if self.variable.isChecked():
            return [action.data() for action in self.menu.actions() if action.isChecked()]
        return [self.fixed.currentData()]

    def draft(self):
        state = {"variable": self.variable.isChecked(), "seeded": self.levels_seeded}
        if self.choices:
            state.update(fixed=self.fixed.currentData(),
                         choices=[action.data() for action in self.menu.actions() if action.isChecked()])
        elif self.material_card:
            state.update(fixed=self.fixed.currentData(), levels=self.selection.text())
        else:
            fixed = self.fixed.value() if self.numeric else self.fixed.text()
            if self.optional_number and not fixed.strip():
                fixed = None
            state.update(fixed=fixed, levels=self.selection.text())
            if self.numeric or self.optional_number:
                state.update(mode=self.mode.currentData(), lower=self.first.value(), upper=self.last.value())
        return state

    def restore_draft(self, state):
        if not isinstance(state, dict):
            return
        fixed = state.get("fixed")
        if self.choices:
            choices = state.get("choices")
            legacy_levels = state.get("levels")
            if isinstance(legacy_levels, str):
                if fixed == "null" and self.value is None:
                    fixed = None
                try:
                    choices = json.loads(legacy_levels)
                except ValueError:
                    pass
            index = self.fixed.findData(fixed)
            if index >= 0:
                self.fixed.setCurrentIndex(index)
            if isinstance(choices, list):
                for action in self.menu.actions():
                    action.setChecked(action.data() in choices)
        else:
            if self.material_card and "fixed" in state:
                if isinstance(fixed, str):
                    try:
                        fixed = json.loads(fixed)
                    except ValueError:
                        fixed = self.value
                if fixed is None or isinstance(fixed, dict):
                    self.select_material(fixed)
            elif self.numeric:
                self.restore_number(self.fixed, fixed)
            elif self.optional_number and fixed in (None, "null"):
                self.fixed.clear()
            elif isinstance(fixed, str):
                self.fixed.setText(fixed)
            elif self.optional_number and type(fixed) in (int, float):
                self.fixed.setText(display(fixed))
            levels = state.get("levels")
            if isinstance(levels, str):
                self.selection.setText(levels)
            if self.numeric or self.optional_number:
                self.restore_number(self.first, state.get("lower"))
                self.restore_number(self.last, state.get("upper"))
                index = self.mode.findData(state.get("mode"))
                if not self.sampling and index >= 0:
                    self.mode.setCurrentIndex(index)
        self.levels_seeded = state.get("seeded") is True or state.get("variable") is True
        self.variable.setChecked(self.can_vary and state.get("variable") is True)

    def select_material(self, data):
        self.selected_material = data
        for index in range(self.fixed.count()):
            if self.fixed.itemData(index) == data:
                self.fixed.setCurrentIndex(index)
                return
        self.fixed.addItem(data.get("name") or "Material card", data)
        self.fixed.setCurrentIndex(self.fixed.count() - 1)

    @staticmethod
    def restore_number(control, value):
        if type(value) in (int, float) and control.minimum() <= value <= control.maximum() and isfinite(value):
            control.setValue(value)

    def levels_for_matrix(self, *, fixed=False):
        varying = self.variable.isChecked() and not fixed
        if self.choices:
            values = self.selected_choices() if varying else [self.fixed.currentData()]
        elif (self.numeric or self.optional_number) and varying:
            if not self.sampling and self.mode.currentData() == "list":
                values = explicit_numbers(self.selection.text(), type(self.first.value()),
                                          self.first.minimum(), self.first.maximum())
            else:
                if self.last.value() <= self.first.value():
                    raise ValueError("The upper bound must exceed the lower bound.")
                values = [self.first.value(), self.last.value()]
        elif self.numeric:
            values = [self.fixed.value()]
        elif varying:
            values = json.loads(self.selection.text())
        elif self.material_card:
            values = [self.fixed.currentData()]
        else:
            text = self.fixed.text()
            if self.optional_number and not text.strip():
                values = [None]
            else:
                values = [text if isinstance(self.value, str) else json.loads(text)]
        if not isinstance(values, list) or not values or (varying and len(values) < 2):
            raise ValueError("Choose at least two distinct levels for a variable.")
        if varying and len(set(map(display, values))) != len(values):
            raise ValueError("Each level must be distinct.")
        if isinstance(self.value, str) and not all(isinstance(v, str) for v in values):
            raise ValueError("Enter text values.")
        return values


class ExperimentMatrix(QAbstractTableModel):
    """Display every frozen input without allocating a Qt item per cell."""

    def __init__(self, parent):
        super().__init__(parent)
        self.reset([], [])

    def reset(self, rows, factors, names=()):
        self.beginResetModel()
        self.rows = rows
        self.names = names
        self.columns = sorted(factors, key=lambda f: not f.variable.isChecked())
        self.states = ["Ready"] * len(rows)
        self.details = {}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 2 + len(self.columns)

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Vertical:
                return experiment_name(section + 1)
            if section < 2:
                return translate(("Status", "Name")[section])
            return translate(self.columns[section - 2].label)

    def data(self, index, role):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        row, column = index.row(), index.column()
        if column == 0:
            if role == Qt.ItemDataRole.ToolTipRole and self.details.get(row):
                return self.details[row]
            return translate(self.states[row])
        if column == 1:
            return self.names[row]
        path = self.columns[column - 2].path
        value = parameter_value(self.rows[row], path)
        if value is None and path[-1] in AUTOMATIC_NUMBER_FIELDS:
            return translate("Automatic")
        return display(value)

    def set_state(self, row, state, detail=""):
        self.states[row] = state
        self.details[row] = detail
        index = self.index(row, 0)
        self.dataChanged.emit(index, index)

    def set_names(self, names):
        self.names = names
        self.dataChanged.emit(self.index(0, 1), self.index(len(names) - 1, 1))


class ExperimentNameDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.wrapped = {}

    def displayText(self, value, locale):
        return translate(super().displayText(value, locale))

    def paint(self, painter, option, index):
        name = self.wrapped.get(index.row())
        if name is None:
            super().paint(painter, option, index)
            return
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        item.text = name
        item.features &= ~QStyleOptionViewItem.ViewItemFeature.WrapText
        item.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, item.widget)


class ExperimentMatrixView(QTableView):
    """Fit identifier columns in the viewport and wrap names that need more room."""

    def __init__(self, preferences, *, widths_key):
        super().__init__()
        self.setModel(ExperimentMatrix(self))
        self.setAccessibleName("Experiment matrix")
        self.setMinimumWidth(220)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setDefaultSectionSize(26)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.names = ExperimentNameDelegate(self)
        self.setItemDelegateForColumn(1, self.names)
        self._preferences = preferences
        self._widths_key = widths_key
        saved_widths = preferences.value(widths_key, {}) if preferences is not None else {}
        self._manual_widths = ({key: width for key, width in saved_widths.items() if type(width) is int and width > 0}
                               if isinstance(saved_widths, dict) else {})
        self._auto_sizing = False
        self._name_layout = None
        self._fit_timer = QTimer(self, interval=30, singleShot=True)
        self._fit_timer.timeout.connect(self.fit_identity_columns)
        self.horizontalHeader().sectionResized.connect(self._column_resized)
        self.model().modelAboutToBeReset.connect(self._begin_column_reset)
        self.model().modelReset.connect(self._restore_column_widths)
        self.model().dataChanged.connect(lambda *_: self._fit_timer.start())
        self.viewport().installEventFilter(self)
        manager = getattr(QApplication.instance(), "_rustmech_language", None)
        if manager is not None:
            manager.changed.connect(self._language_changed)
        self._restore_column_widths()

    def eventFilter(self, watched, event):
        if watched is self.viewport() and event.type() == QEvent.Type.Resize:
            self._fit_timer.start()
        return super().eventFilter(watched, event)

    def _language_changed(self, _):
        self._name_layout = None
        self.fit_identity_columns()
        self.horizontalHeader().viewport().update()

    def _column_key(self, column):
        if column < 2:
            return ("status", "name")[column]
        return "parameter/" + "/".join(self.model().columns[column - 2].path)

    def _column_resized(self, column, _old, width):
        if self._auto_sizing or width <= 0 or not 0 <= column < self.model().columnCount():
            return
        self._manual_widths[self._column_key(column)] = width
        if self._preferences is not None:
            self._preferences.setValue(self._widths_key, self._manual_widths)
        if column < 2:
            self._fit_timer.start()

    def _begin_column_reset(self):
        self._auto_sizing = True

    def _restore_column_widths(self):
        model = self.model()
        metrics = self.fontMetrics()
        self._auto_sizing = True
        try:
            for column in range(model.columnCount()):
                width = self._manual_widths.get(self._column_key(column))
                if width is None and column >= 2:
                    label = model.columns[column - 2].label
                    content = max(metrics.horizontalAdvance(text) for text in (label, turkish(label)))
                    width = max(100, content + 20)
                if width is not None:
                    self.setColumnWidth(column, width)
        finally:
            self._auto_sizing = False
        self.fit_identity_columns()

    def fit_identity_columns(self):
        model = self.model()
        header = self.horizontalHeader()
        metrics = self.fontMetrics()
        text_padding = 2 * self.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin) + 6
        self._auto_sizing = True
        try:
            if "status" not in self._manual_widths:
                content = max((metrics.horizontalAdvance(translate(state)) for state in set(model.states)), default=0)
                self.setColumnWidth(0, max(header.sectionSizeHint(0), content + text_padding))
            if "name" not in self._manual_widths:
                available = self.viewport().width() - self.columnWidth(0)
                name_width = header.sectionSizeHint(1)
                for name in model.names:
                    name_width = max(name_width, metrics.horizontalAdvance(translate(name)) + text_padding)
                    if name_width >= available:
                        break
                self.setColumnWidth(1, max(header.minimumSectionSize(), min(name_width, available)))
        finally:
            self._auto_sizing = False

        width = max(1, self.columnWidth(1) - text_padding)
        previous = self._name_layout
        if previous is not None and previous[0] is model.names and previous[1] == width:
            return
        self._name_layout = (model.names, width)
        wrapped = {}
        heights = {}
        default_height = self.verticalHeader().defaultSectionSize()
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        for row, name in enumerate(model.names):
            text = translate(name)
            if metrics.horizontalAdvance(text) <= width:
                continue
            layout = QTextLayout(text, self.font())
            layout.setTextOption(options)
            layout.beginLayout()
            boundaries = []
            # QTextLine reports UTF-16 offsets, including for characters outside the BMP.
            encoded = text.encode("utf-16-le")
            while (line := layout.createLine()).isValid():
                line.setLineWidth(width)
                start = line.textStart()
                end = start + line.textLength()
                boundaries.append(encoded[2 * start:2 * end].decode("utf-16-le").rstrip())
            layout.endLayout()
            wrapped[row] = "\u2028".join(boundaries)
            heights[row] = max(default_height, metrics.lineSpacing() * len(boundaries) + 8)
        changed_rows = self.names.wrapped.keys() | wrapped.keys()
        self.names.wrapped = wrapped
        for row in changed_rows:
            if row < model.rowCount():
                self.setRowHeight(row, heights.get(row, default_height))
        self.viewport().update()


class DoeTrubaJobsWindow(QMainWindow):
    """Slurm jobs confirmed for runs submitted from this page."""

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("doeTrubaJobsWindow")
        self.setWindowTitle("DoE · TRUBA jobs")
        self.resize(600, 320)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(7)
        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName("TRUBA jobs")
        self.table.setHorizontalHeaderLabels(["Experiments", "Slurm ID", "Status", "Results folder", "Time limit"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(CONTROL_HEIGHT)
        self.table.setColumnWidth(0, 120)
        self.table.setColumnWidth(1, 105)
        self.table.setColumnWidth(2, 190)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        self.notice = QLabel()
        self.notice.setObjectName("mutedHintLabel")
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.results_button = QPushButton("Open result folder")
        self.results_button.setStyleSheet("padding: 0 8px;")
        self.results_button.setAutoDefault(False)
        self.results_button.setEnabled(False)
        self.results_button.clicked.connect(self.open_selected_results)
        layout.addWidget(self.results_button, alignment=Qt.AlignmentFlag.AlignRight)
        self.table.itemSelectionChanged.connect(self.update_results_button)
        self.setCentralWidget(content)
        self.job_rows = {}
        self.notice_directory = None

    def selected_results_directory(self):
        rows = self.table.selectionModel().selectedRows(0)
        if rows:
            directory = rows[0].data(Qt.ItemDataRole.UserRole)
            if directory and Path(directory).is_dir():
                return directory
        return None

    def update_results_button(self):
        self.results_button.setEnabled(self.selected_results_directory() is not None)

    def open_selected_results(self):
        directory = self.selected_results_directory()
        if directory is None:
            self.results_button.setEnabled(False)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(directory))

    def begin(self, directory):
        self.notice_directory = directory
        self.notice.setText(f"{directory.name} · {translate('Submitting analysis to TRUBA…')}")
        show_restored_window(self)

    def update_job(self, directory, experiment, record):
        job_id = record.get("job_id")
        if not job_id:
            return
        from truba_job_list import background_status, job_walltime

        key = (directory, experiment)
        row = self.job_rows.get(key)
        if row is None:
            row = self.table.rowCount()
            self.job_rows[key] = row
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(experiment))
            self.table.setItem(row, 1, QTableWidgetItem())
            self.table.setItem(row, 2, QTableWidgetItem())
            folder = QTableWidgetItem(directory.name)
            folder.setToolTip(str(directory))
            self.table.setItem(row, 3, folder)
            self.table.setItem(row, 4, QTableWidgetItem())
        self.table.item(row, 1).setText(str(job_id))
        self.table.item(row, 4).setText(job_walltime(record) or "—")
        state = record.get("state", "")
        local_directory = record.get("local_directory")
        results = str(Path(local_directory) / "output") if state == "downloaded" and local_directory else None
        self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, results)
        self.update_results_button()
        stage = state.partition(" · Running experiment ")[0]
        status = "Cancelled" if stage.lower() == "cancelled" else background_status({"state": stage})
        self.table.item(row, 2).setText(status)
        self.table.item(row, 2).setToolTip(state)
        if directory == self.notice_directory:
            self.notice.clear()


class DoeRunDialog(QDialog):
    def __init__(self, parent, target, batch_size, parallel_experiments, walltime, *, run):
        super().__init__(parent)
        self.setObjectName("doeRunSettings")
        self.setWindowTitle("Run settings")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(7)
        form = QFormLayout()
        form.setVerticalSpacing(3)
        layout.addLayout(form)
        self.target = CompactComboBox()
        self.target.addItem("Local", "local")
        self.target.addItem("TRUBA", "truba")
        self.target.addItem("TRUBA (one job)", "truba_matrix")
        self.target.setCurrentIndex(max(0, self.target.findData(target)))
        target_label = QLabel("Run location")
        target_label.setBuddy(self.target)
        self.target.setAccessibleName(target_label.text())
        form.addRow(target_label, self.target)

        self.walltime = QLineEdit(walltime)
        self.walltime.setFixedSize(NUMBER_WIDTH, CONTROL_HEIGHT)
        self.walltime.setPlaceholderText("HH:MM:SS")
        walltime_label = QLabel("Time limit (HH:MM:SS)")
        walltime_label.setBuddy(self.walltime)
        self.walltime.setAccessibleName(walltime_label.text())
        self.walltime.setToolTip(translate("Maximum runtime for each Slurm job."))
        form.addRow(walltime_label, self.walltime)
        time_error = QLabel()
        time_error.setWordWrap(True)
        form.addRow(time_error)

        self.batch_size = CompactSpinBox()
        self.batch_size.setFixedSize(NUMBER_WIDTH, CONTROL_HEIGHT)
        self.batch_size.setRange(1, MAX_ROWS)
        self.batch_size.setValue(batch_size)
        batch_label = QLabel("Experiments per script")
        batch_label.setBuddy(self.batch_size)
        self.batch_size.setAccessibleName(batch_label.text())
        form.addRow(batch_label, self.batch_size)

        self.parallel_experiments = CompactSpinBox()
        self.parallel_experiments.setFixedSize(NUMBER_WIDTH, CONTROL_HEIGHT)
        self.parallel_experiments.setRange(1, 224)
        self.parallel_experiments.setValue(parallel_experiments)
        parallel_label = QLabel("Concurrent experiments")
        parallel_label.setBuddy(self.parallel_experiments)
        self.parallel_experiments.setAccessibleName(parallel_label.text())
        self.parallel_experiments.setToolTip(translate("Experiments share the CPU cores and RAM of one Slurm job."))
        form.addRow(parallel_label, self.parallel_experiments)

        def update_controls():
            target = self.target.currentData()
            self.batch_size.setEnabled(target == "truba")
            batch_label.setEnabled(self.batch_size.isEnabled())
            self.parallel_experiments.setEnabled(target == "truba_matrix")
            parallel_label.setEnabled(self.parallel_experiments.isEnabled())
            remote = target != "local"
            self.walltime.setEnabled(remote)
            walltime_label.setEnabled(remote)
            error = ""
            if remote:
                try:
                    validate_walltime(self.walltime.text().strip())
                except ValueError as exception:
                    error = translate(str(exception))
            time_error.setText(error)
            time_error.setVisible(bool(error))
            self.confirm.setEnabled(not error)

        layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("Cancel")
        self.confirm = QPushButton("Run" if run else "Save")
        self.confirm.setProperty("primary", True)
        width = max(button.fontMetrics().horizontalAdvance(label)
                    for button in (cancel, self.confirm)
                    for label in (button.text(), turkish(button.text()))) + 24
        for button in (cancel, self.confirm):
            button.setAutoDefault(False)
            button.setProperty("managesLocalizedWidth", True)
            button.setFixedSize(width, CONTROL_HEIGHT)
            actions.addWidget(button)
        cancel.clicked.connect(self.reject)
        self.confirm.clicked.connect(self.accept)
        layout.addLayout(actions)
        self.target.currentIndexChanged.connect(update_controls)
        self.walltime.textChanged.connect(update_controls)
        update_controls()


class DoeRenameDialog(QDialog):
    def __init__(self, parent, factors, rule, rows, default_names):
        super().__init__(parent)
        self.setObjectName("doeRenameSamples")
        self.setWindowTitle("Rename samples")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(500, 345)
        self.rows = rows
        self.default_names = default_names
        self.labels = {}
        self.pickers = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        form = QFormLayout()
        form.setVerticalSpacing(3)
        layout.addLayout(form)
        labels = [translate(factor.label) for factor in factors]
        variable_paths = set()
        for factor, label in zip(factors, labels, strict=True):
            if labels.count(label) > 1:
                label = f"{label} · {translate(parameter_group(factor.path, rows[0]['operation']))}"
            first = parameter_value(rows[0], factor.path)
            if factor.variable.isChecked() or any(parameter_value(row, factor.path) != first for row in rows):
                variable_paths.add(factor.path)
            else:
                value = name_component(first)
                if len(value) > 24:
                    value = value[:23] + "…"
                label = f"{label} · {translate(value)}"
            self.labels["/".join(factor.path)] = label
        for variable, title in ((False, "Fixed parameters"), (True, "Variable parameters")):
            combo = CompactComboBox()
            combo.setFixedWidth(COMBO_WIDTH)
            for factor in factors:
                if (factor.path in variable_paths) == variable:
                    key = "/".join(factor.path)
                    combo.addItem(self.labels[key], key)
            combo.setPlaceholderText(translate("Select parameter"))
            combo.setCurrentIndex(-1)
            add = QPushButton("Add")
            add.setAutoDefault(False)
            add.setFixedHeight(CONTROL_HEIGHT)
            self.pickers.append((combo, add))
            combo.currentIndexChanged.connect(self.update_add_buttons)
            add.clicked.connect(lambda _checked=False, combo=combo: self.add_component(combo.currentData()))
            controls = QHBoxLayout()
            controls.addWidget(combo)
            controls.addWidget(add)
            controls.addStretch()
            label = QLabel(title)
            label.setBuddy(combo)
            combo.setAccessibleName(title)
            form.addRow(label, controls)

        layout.addWidget(QLabel("Naming order"))
        self.order = QListWidget()
        self.order.setObjectName("doeNameParts")
        self.order.setAccessibleName("Naming order")
        self.order.setToolTip("Drag parameters to change the order.")
        self.order.setFlow(QListView.Flow.LeftToRight)
        self.order.setWrapping(False)
        self.order.setSpacing(2)
        self.order.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.order.setDragDropOverwriteMode(False)
        self.order.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.order.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.order.setFixedHeight(CONTROL_HEIGHT + 6)
        self.order.horizontalScrollBar().rangeChanged.connect(self.resize_order)
        layout.addWidget(self.order)
        editing = QHBoxLayout()
        for label, action in (("Move left", lambda: self.move_component(-1)),
                              ("Move right", lambda: self.move_component(1)),
                              ("Remove", self.remove_component)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.setFixedHeight(CONTROL_HEIGHT)
            button.clicked.connect(action)
            editing.addWidget(button)
        editing.addStretch()
        layout.addLayout(editing)

        layout.addWidget(QLabel("Preview"))
        self.preview = QListWidget()
        self.preview.setAccessibleName("Preview")
        self.preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.preview, 1)
        self.warning = QLabel("Some sample names repeat.")
        layout.addWidget(self.warning)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel, self.confirm = QPushButton("Cancel"), QPushButton("Apply")
        width = max(button.fontMetrics().horizontalAdvance(label)
                    for button in (cancel, self.confirm)
                    for label in (button.text(), turkish(button.text()))) + 24
        for button, callback in ((cancel, self.reject), (self.confirm, self.accept)):
            button.setAutoDefault(False)
            button.setProperty("managesLocalizedWidth", True)
            button.setFixedSize(width, CONTROL_HEIGHT)
            button.clicked.connect(callback)
            actions.addWidget(button)
        self.confirm.setProperty("primary", True)
        layout.addLayout(actions)

        for key in rule:
            self.add_component(key, refresh=False)
        self.order.model().rowsMoved.connect(self.refresh_preview)
        self.refresh_preview()

    def rule(self):
        return tuple(self.order.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.order.count()))

    def resize_order(self, minimum, maximum):
        scrollbar_height = self.order.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        self.order.setFixedHeight(CONTROL_HEIGHT + 6 + (scrollbar_height if maximum > minimum else 0))

    def add_component(self, key, *, refresh=True):
        if key not in self.labels or key in self.rule():
            return
        label = self.labels[key]
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, key)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
        item.setSizeHint(QSize(self.order.fontMetrics().horizontalAdvance(label) + 24, CONTROL_HEIGHT))
        self.order.addItem(item)
        self.order.setCurrentItem(item)
        if refresh:
            self.refresh_preview()

    def move_component(self, step):
        index = self.order.currentRow()
        target = index + step
        if index >= 0 and 0 <= target < self.order.count():
            self.order.model().moveRow(QModelIndex(), index, QModelIndex(), target + (step > 0))
            self.order.setCurrentRow(target)

    def remove_component(self):
        if self.order.currentRow() >= 0:
            self.order.takeItem(self.order.currentRow())
            self.refresh_preview()

    def update_add_buttons(self, *_):
        selected = self.rule()
        for combo, button in self.pickers:
            key = combo.currentData()
            button.setEnabled(key is not None and key not in selected)

    def refresh_preview(self, *_):
        rule = self.rule()
        self.update_add_buttons()
        self.names = names_from_rule(self.rows, rule) if rule else self.default_names
        self.preview.clear()
        self.preview.addItems(self.names[:5])
        self.warning.setVisible(len(set(self.names)) != len(self.names))


class NewDoePage(QWidget):
    def __init__(self, host, preferences=None, *, sampling=False, header=None):
        super().__init__()
        self.host = host
        self.preferences = preferences
        self.sampling = sampling
        self.preference_prefix = "deepLearning" if sampling else "doe"
        self._loaded_operation = None
        self._drafts = {}
        self._name_rule = ()
        self._run_options = {}
        self._parallel_experiments = {}
        self._walltimes = {}
        self._draft_timer = QTimer(self, interval=300, singleShot=True)
        self._draft_timer.timeout.connect(self.save_draft)
        self.rows = []
        self.matrix_current = False
        self.factors = []
        self.active_runs = []
        self.blocking_run = self.latest_run = self.preview_run = None
        self.truba_jobs_window = None
        self.loaded = False
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self.advance)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(2)
        self.operation = CompactComboBox()
        for title, op in OPERATIONS.items():
            self.operation.addItem(title, op)
        self.operation.setAccessibleName("Analysis Type")
        self.operation.setToolTip("Analysis Type")
        self.operation.setCurrentIndex(self.operation.findData("fft_solve"))
        self.inputs = QScrollArea()
        self.inputs.setWidgetResizable(True)
        self.analysis_settings = QWidget()
        analysis_layout = QVBoxLayout(self.analysis_settings)
        analysis_layout.setContentsMargins(0, 0, 0, 0)
        analysis_layout.setSpacing(0)
        operation_bar = QWidget()
        operation_row = QHBoxLayout(operation_bar)
        operation_row.setContentsMargins(0, 0, 0, 0)
        operation_row.setSpacing(CONTROL_GAP)
        analysis_layout.addWidget(self.inputs, 1)
        self.variations = self.table(["Parameter", "Values"])
        self.variations.setAccessibleName("Variable Settings")
        self.variations.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        operation_row.addWidget(self.operation)
        operation_row.addStretch()
        self.rename = QPushButton("Rename")
        self.rename.setObjectName("doeRenameButton")
        self.rename.setAutoDefault(False)
        self.rename.setProperty("managesLocalizedWidth", True)
        self.rename.setFixedSize(SELECTOR_BUTTON_WIDTH, CONTROL_HEIGHT)
        self.rename.setEnabled(False)
        self.rename.clicked.connect(self.open_rename)
        operation_row.addWidget(self.rename)
        if header is None:
            layout.addWidget(operation_bar)
        else:
            header.addWidget(operation_bar)
        self.sections = {}
        self.run = QPushButton("Run")
        self.run.clicked.connect(lambda: self.open_run_options(run=True))
        self.stop = QPushButton("Stop")
        self.stop.clicked.connect(self.cancel)
        self.open = QPushButton("Results")
        self.open.setToolTip("Results folder")
        self.open.clicked.connect(self.open_results)
        self.commands = (self.run, self.stop, self.open)
        for button in self.commands:
            button.setAutoDefault(False)
            button.setProperty("managesLocalizedWidth", True)
            button.setFixedHeight(CONTROL_HEIGHT)
        gear = QIcon(str(Path(__file__).resolve().parent / "assets" / "ui" / "run-settings.svg"))
        self.run_settings = QPushButton(gear, "")
        self.run_settings.setToolTip("Run settings")
        self.run_settings.setAccessibleName("Run settings")
        self.run_settings.setAutoDefault(False)
        self.run_settings.setProperty("managesLocalizedWidth", True)
        self.run_settings.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
        self.run_settings.setStyleSheet("QPushButton { padding: 0; }")
        self.run_settings.clicked.connect(lambda: self.open_run_options())

        settings_panel = QWidget()
        settings_layout = QVBoxLayout(settings_panel)
        settings_layout.setContentsMargins(SETTINGS_PADDING, 0, SETTINGS_PADDING, 0)
        settings_layout.setSpacing(2)
        settings_panel.setMinimumWidth(DEFAULT_SETTINGS_WIDTH)
        settings_layout.addWidget(self.analysis_settings, 1)
        if sampling:
            self.lhs_count = NumericLineEdit(100, 2, 5000)
            self.lhs_seed = NumericLineEdit(42, 1, 999999)
            sampling_group = SidebarGroupBox("LHS parameters")
            form = QFormLayout(sampling_group.content)
            form.setContentsMargins(4, 2, 4, 4)
            form.setSpacing(CONTROL_GAP)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
            form.addRow("LHS samples per structure", self.lhs_count)
            form.addRow("Seed", self.lhs_seed)
            settings_layout.addWidget(sampling_group)
            for control in (self.lhs_count, self.lhs_seed):
                control.valueChanged.connect(self.inputs_changed)
        self.apply_label = "Generate ML matrix" if sampling else "Apply"
        self.apply_button = QPushButton(self.apply_label)
        self.apply_button.setProperty("primary", True)
        self.apply_button.setFixedHeight(CONTROL_HEIGHT)
        self.apply_button.setAutoDefault(False)
        self.apply_button.setProperty("managesLocalizedWidth", True)
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.create)
        settings_layout.addWidget(self.apply_button, alignment=Qt.AlignmentFlag.AlignRight)
        matrix_panel = QWidget()
        matrix_layout = QVBoxLayout(matrix_panel)
        matrix_layout.setContentsMargins(0, 0, 0, 0)
        matrix_layout.setSpacing(0)
        if sampling:
            self.export_csv = QPushButton("Export CSV")
            self.export_csv.setFixedHeight(CONTROL_HEIGHT)
            self.export_csv.setAutoDefault(False)
            self.export_csv.setEnabled(False)
            self.export_csv.clicked.connect(self.export_learning_results)
        self.preview = ExperimentMatrixView(preferences, widths_key=f"{self.preference_prefix}/matrixColumnWidths")
        self.sheet = self.preview.model()
        matrix_layout.addWidget(self.preview, 1)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("learningOperationSettingsAndMatrix" if sampling else "newDoeSettingsAndMatrix")
        self.splitter.setHandleWidth(9)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(settings_panel)
        variables_panel = QWidget()
        variables_layout = QVBoxLayout(variables_panel)
        variables_layout.setContentsMargins(0, 0, 0, 0)
        variables_layout.setSpacing(2)
        self.variations.setMinimumWidth(340)
        variables_layout.addWidget(self.variations, 1)
        # Keep the existing settings divider state and save the new divider separately.
        self.variables_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.variables_splitter.setObjectName(
            "learningOperationVariablesAndMatrix" if sampling else "newDoeVariablesAndMatrix")
        self.variables_splitter.setHandleWidth(9)
        self.variables_splitter.setChildrenCollapsible(False)
        self.variables_splitter.addWidget(variables_panel)
        self.variables_splitter.addWidget(matrix_panel)
        self.variables_splitter.setStretchFactor(1, 1)
        self.variables_splitter.setSizes([DEFAULT_VARIABLES_WIDTH, 480])
        results_panel = QWidget()
        command_layout = QVBoxLayout(results_panel)
        command_layout.setContentsMargins(0, 0, 0, 0)
        command_layout.setSpacing(0)
        command_layout.addWidget(self.variables_splitter, 1)
        self.splitter.addWidget(results_panel)
        self.splitter.setSizes([DEFAULT_SETTINGS_WIDTH, DEFAULT_VARIABLES_WIDTH + 480])
        self.splitter.setStretchFactor(1, 1)
        layout.addWidget(self.splitter, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.truba_jobs_button = QPushButton("TRUBA jobs")
        self.truba_jobs_button.setAutoDefault(False)
        self.truba_jobs_button.hide()
        self.truba_jobs_button.clicked.connect(self.open_truba_jobs)
        command_row = QHBoxLayout()
        command_row.setSpacing(4)
        command_row.addWidget(self.status, 1)
        if sampling:
            command_row.addWidget(self.export_csv)
        command_row.addWidget(self.truba_jobs_button)
        command_row.addWidget(self.run_settings)
        for button in self.commands:
            command_row.addWidget(button)
        command_layout.addLayout(command_row)
        self.run.setEnabled(False)
        self.stop.setEnabled(False)
        self.open.setEnabled(False)
        if host is None:
            self.operation.setEnabled(False)
            self.run_settings.setEnabled(False)
        if self.preferences is not None:
            last_operation = self.preferences.value(f"{self.preference_prefix}/lastOperation", "", type=str)
            index = self.operation.findData(last_operation)
            if index >= 0:
                self.operation.setCurrentIndex(index)
        self.operation.currentIndexChanged.connect(self.load)

    def run_options(self, operation):
        target = "truba" if self.host is not None and self.host.remote_controller.requested else "local"
        if self.preferences is None:
            return self._run_options.get(operation, (target, 2))
        key = f"{self.preference_prefix}/runOptions/{operation}"
        paired = self.preferences.value(f"{self.preference_prefix}/pairTrubaExperiments/{operation}", True, type=bool)
        return (self.preferences.value(f"{key}/target", target, type=str),
                self.preferences.value(f"{key}/batchSize", 2 if paired else 1, type=int))

    def open_run_options(self, *, run=False):
        operation = self.operation.currentData()
        key = f"{self.preference_prefix}/runOptions/{operation}"
        parallel = (self._parallel_experiments.get(operation, 1) if self.preferences is None else
                    self.preferences.value(f"{key}/parallelExperiments", 1, type=int))
        controller = getattr(self.host, "remote_controller", None)
        default_walltime = (controller.controls["walltime"].text().strip()
                            if controller is not None else RemoteContext().walltime)
        walltime = (self._walltimes.get(operation, default_walltime) if self.preferences is None else
                    self.preferences.value(f"{key}/walltime", default_walltime, type=str))
        dialog = DoeRunDialog(self, *self.run_options(operation), parallel, walltime, run=run)
        dialog.setWindowIcon(self.run_settings.icon())

        def confirm():
            target, size = dialog.target.currentData(), dialog.batch_size.value()
            parallel = dialog.parallel_experiments.value()
            walltime = None if target == "local" else dialog.walltime.text().strip()
            if self.preferences is None:
                self._run_options[operation] = (target, size)
                self._parallel_experiments[operation] = parallel
                if walltime is not None:
                    self._walltimes[operation] = walltime
            else:
                self.preferences.setValue(f"{key}/target", target)
                self.preferences.setValue(f"{key}/batchSize", size)
                self.preferences.setValue(f"{key}/parallelExperiments", parallel)
                if walltime is not None:
                    self.preferences.setValue(f"{key}/walltime", walltime)
            if run:
                self.start(remote=target != "local", separate=target != "truba_matrix", batch_size=size,
                           parallel_experiments=parallel, walltime=walltime)

        dialog.accepted.connect(confirm)
        show_restored_window(dialog)
        return dialog

    def open_rename(self):
        if not self.matrix_current or not self.rows or self.blocking_run is not None:
            return
        dialog = DoeRenameDialog(self, self.sheet.columns, self.current_name_rule(self.sheet.columns),
                                 self.rows, self.default_names())

        def apply():
            self._name_rule = dialog.rule()
            self.sheet.set_names(dialog.names)
            self.save_draft()

        dialog.accepted.connect(apply)
        show_restored_window(dialog)
        return dialog

    @staticmethod
    def table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.verticalHeader().setMinimumSectionSize(25)
        table.verticalHeader().setDefaultSectionSize(26)
        return table

    def showEvent(self, event):
        super().showEvent(event)
        self.size_operation()
        command_width = max(button.fontMetrics().horizontalAdvance(label)
                            + (24 if button.menu() else 16)
                            for button in self.commands
                            for label in (button.text(), turkish(button.text())))
        for button in self.commands:
            button.setFixedWidth(command_width)
        apply_width = max(self.apply_button.fontMetrics().horizontalAdvance(text)
                          for text in (self.apply_label, turkish(self.apply_label))) + 16
        self.apply_button.setFixedWidth(apply_width)
        if self.host is not None and not self.loaded:
            self.load()
        self.align_matrix_top()

    def align_matrix_top(self, *_):
        viewport = self.inputs.viewport()
        top = viewport.mapTo(self.splitter, QPoint()).y()
        first = next(iter(self.sections.values()), None)
        if first is not None:
            top += self.inputs.widget().layout().contentsMargins().top() + first.header_rect().top()
        for table in (self.variations, self.preview):
            table.horizontalHeader().setFixedHeight(CONTROL_HEIGHT)
            panel = table.parentWidget()
            layout = panel.layout()
            inset = max(0, top - panel.mapTo(self.splitter, QPoint()).y() - table.frameWidth())
            if layout.contentsMargins().top() != inset:
                layout.setContentsMargins(0, inset, 0, 0)
                layout.activate()

    def size_operation(self):
        metrics = self.operation.fontMetrics()
        width = max(metrics.horizontalAdvance(label)
                    for title in OPERATIONS
                    for label in (title, turkish(title))) + 34
        self.operation.setFixedWidth(width)

    def invalidate(self, *_):
        self.preview_run = None
        self.matrix_current = False
        self.run.setEnabled(False)
        self.rename.setEnabled(False)
        self.status.clear()

    def inputs_changed(self, *_):
        if self.loaded:
            self.invalidate()
            self._draft_timer.start()

    def save_draft(self, *, commit=False):
        if not self.loaded:
            return
        if commit:
            for field in self.findChildren(NumericLineEdit):
                field.interpretText()
        self._draft_timer.stop()
        op = self._loaded_operation
        draft = {"/".join(factor.path): factor.draft() for factor in self.factors}
        draft["results"] = {"outputs": self.selected_outputs(), "prefix": self.test_prefix.text().strip()}
        if self._name_rule:
            draft["nameRule"] = list(self._name_rule)
        if self.sampling:
            draft["sampling"] = {"count": self.lhs_count.value(), "seed": self.lhs_seed.value()}
        if self._drafts.get(op) != draft:
            self._drafts[op] = draft
            if self.preferences is not None:
                self.preferences.setValue(f"{self.preference_prefix}/operationDrafts/{op}", json.dumps(draft, ensure_ascii=False))
        if self.preferences is not None:
            self.preferences.sync()

    def load(self, *_):
        if self.host is None:
            return
        self.save_draft(commit=True)
        self.loaded = False
        self.rows = []
        self.sheet.reset([], [])
        if self.sampling:
            self.export_csv.setEnabled(False)
        self.invalidate()
        expanded = {title: not section.content.isHidden() for title, section in self.sections.items()}
        self.sections.clear()
        self.factors.clear()
        self.variations.setRowCount(0)
        panel = QWidget()
        stack = QVBoxLayout(panel)
        stack.setContentsMargins(2, 2, 2, 2)
        stack.setSpacing(2)
        stack.setAlignment(Qt.AlignmentFlag.AlignTop)
        stack.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.inputs.setWidget(panel)
        try:
            op = self.operation.currentData()
            draft = self._drafts.get(op)
            if draft is None and self.preferences is not None:
                try:
                    key = f"{self.preference_prefix}/operationDrafts/{op}"
                    draft = json.loads(self.preferences.value(key, "{}", type=str))
                except ValueError:
                    draft = None
            if not isinstance(draft, dict):
                draft = {}
            self._drafts[op] = draft
            rule = draft.get("nameRule", [])
            self._name_rule = (tuple(dict.fromkeys(rule))
                               if isinstance(rule, list) and all(isinstance(key, str) for key in rule) else ())
            if self.sampling:
                options = draft.get("sampling", {})
                self.lhs_count.setValue(100)
                self.lhs_seed.setValue(42)
                if isinstance(options, dict):
                    for control, name in ((self.lhs_count, "count"), (self.lhs_seed, "seed")):
                        if type(options.get(name)) is int:
                            Factor.restore_number(control, options[name])
            self.base = snapshot(self.host, op)
            sources = field_sources(self.host, op)
            groups = {title: [] for title in ("Standard test", "Structure", "Mesh")}
            fields = list(parameters(self.base))
            variation_rows = {path: index for index, (path, _) in enumerate(fields)}
            self.variations.setRowCount(len(fields))
            for path, value in fields:
                groups.setdefault(parameter_group(path, op), []).append((path, value))
            factors = {}
            for title, members in groups.items():
                if not members:
                    continue
                section = SidebarGroupBox(title)
                self.sections[title] = section
                stack.addWidget(section)
                body = QVBoxLayout(section.content)
                body.setContentsMargins(2, 0, 2, 1)
                if title == "Solid phase material":
                    actions = QHBoxLayout()
                    width = max(self.fontMetrics().horizontalAdvance(text) for label in ("Library", "Load")
                                for text in (label, turkish(label))) + 26
                    for label, callback in (("Library", self.open_fft_material_library),
                                            ("Load", self.load_fft_material)):
                        button = QPushButton(label)
                        button.setAutoDefault(False)
                        button.setProperty("managesLocalizedWidth", True)
                        button.setFixedWidth(width)
                        button.clicked.connect(callback)
                        actions.addWidget(button)
                    actions.addStretch()
                    body.addLayout(actions)
                table = self.table(["", "Parameter", "Fixed value"])
                table.horizontalHeaderItem(0).setToolTip(translate("Variable"))
                header = table.horizontalHeader()
                header.setMinimumSectionSize(0)
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
                header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
                header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
                table.setColumnWidth(0, 24)
                table.setColumnWidth(2, VALUE_EDITOR_WIDTH + CELL_HORIZONTAL_ALLOWANCE)
                body.addWidget(table)
                if title == "Structure":
                    members.sort(key=lambda member: {FAMILY_PATH: 0, TYPE_PATH: 1}.get(member[0], 2))
                table.setRowCount(len(members))
                for row, (path, value) in enumerate(members):
                    factor = Factor(table, row, self.variations, variation_rows[path], path, value,
                                    sources.get(path[-1]), op, self.inputs_changed, sampling=self.sampling)
                    state = draft.get("/".join(path))
                    if path == FAMILY_PATH and state is None:
                        # Previous drafts stored the family implicitly through the fixed type.
                        saved = draft.get("/".join(TYPE_PATH), {})
                        name = saved.get("fixed") if isinstance(saved, dict) else None
                        if isinstance(name, str):
                            family, _ = resolve_family_and_name(value, name)
                            state = {"fixed": family}
                    if path == TYPE_PATH:
                        factor.update_structure_choices(factors[FAMILY_PATH].fixed.currentData())
                    factor.restore_draft(state)
                    factors[path] = factor
                table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.fit_parameter_table(table)
                if title == "Structure":
                    family, structure = factors[FAMILY_PATH], factors[TYPE_PATH]
                    geometry = [factors[path] for path in STRUCTURE_FIELD_FAMILIES if path in factors]

                    def refresh_structure(*_):
                        self.update_structure_fields(family, structure, geometry)

                    def change_family(*_):
                        structure.update_structure_choices(family.fixed.currentData())
                        refresh_structure()

                    family.fixed.currentIndexChanged.connect(change_family)
                    structure.fixed.currentIndexChanged.connect(refresh_structure)
                    for factor in (family, structure):
                        factor.variable.toggled.connect(refresh_structure)
                        for action in factor.menu.actions():
                            action.toggled.connect(refresh_structure)
                    refresh_structure()
                preview_group = "Mesh" if title == FFT_GROUP else title
                if preview_group in PREVIEW_BUTTONS:
                    actions = QHBoxLayout()
                    actions.setSpacing(4)
                    actions.addStretch()
                    preview = QPushButton(PREVIEW_BUTTONS[preview_group])
                    preview.setObjectName("structurePreviewBtn" if preview_group == "Structure" else "meshPreviewBtn")
                    preview.setAutoDefault(False)
                    preview.setProperty("managesLocalizedWidth", True)
                    width = max(preview.fontMetrics().horizontalAdvance(text)
                                for label in PREVIEW_BUTTONS.values()
                                for text in (label, turkish(label))) + 24
                    preview.setFixedSize(width, CONTROL_HEIGHT)
                    preview.clicked.connect(
                        lambda _checked=False, mesh=preview_group == "Mesh": self.open_input_preview(mesh))
                    actions.addWidget(preview)
                    body.addLayout(actions)
                if title == "Structure":
                    button = QPushButton("Apply")
                    button.setObjectName("structureApplyBtn")
                    button.setAutoDefault(False)
                    button.setFixedSize(max(button.fontMetrics().horizontalAdvance(text)
                                            for text in ("Apply", turkish("Apply"))) + 24, CONTROL_HEIGHT)
                    button.clicked.connect(self.create)
                    actions.addWidget(button)
                section.set_expanded(expanded.get(title, op == "fft_solve" or title == "Structure"))
            # Keep matrix combinations and CSV columns in the operation's parameter order.
            self.factors = [factors[path] for path, _ in fields]
            self.add_results_section(stack, op, draft.get("results"), expanded.get("Results", True))
            for factor in self.factors:
                if factor.material_card:
                    factor.fixed.activated.connect(
                        lambda index, factor=factor: self.apply_selected_material(factor.fixed.itemData(index),
                                                                                 factor.path))
            values_width = 2 * VALUE_EDITOR_WIDTH + CONTROL_GAP
            self.variations.setColumnWidth(1, values_width + CELL_HORIZONTAL_ALLOWANCE)
            self.loaded = True
            self._loaded_operation = op
            if self.preferences is not None:
                self.preferences.setValue(f"{self.preference_prefix}/lastOperation", op)
        except Exception as error:
            self.status.setText(str(error))
            self.loaded = False
        self.apply_button.setEnabled(self.loaded)
        self.align_matrix_top()

    def add_results_section(self, stack, operation, options, expanded):
        options = options if isinstance(options, dict) else {}
        selected = options.get("outputs")
        section = SidebarGroupBox("Results")
        self.sections["Results"] = section
        stack.addWidget(section)
        body = QVBoxLayout(section.content)
        body.setContentsMargins(4, 2, 4, 4)
        body.setSpacing(CONTROL_GAP)
        prefix_row = QHBoxLayout()
        label = QLabel("Test name prefix")
        prefix_row.addWidget(label)
        self.test_prefix = text_field(options.get("prefix", ""))
        self.test_prefix.setFixedWidth(NUMBER_WIDTH)
        self.test_prefix.setMaxLength(60)
        self.test_prefix.setPlaceholderText("Optional")
        self.test_prefix.setAccessibleName("Test name prefix")
        self.test_prefix.textChanged.connect(self.inputs_changed)
        label.setBuddy(self.test_prefix)
        prefix_row.addWidget(self.test_prefix)
        prefix_row.addStretch()
        body.addLayout(prefix_row)
        self.result_checks = {}
        for output in RESULT_OUTPUTS[operation]:
            control = QCheckBox(output.label)
            control.setChecked(not isinstance(selected, list) or output.filename in selected)
            control.toggled.connect(self.inputs_changed)
            self.result_checks[output.filename] = control
            body.addWidget(control, alignment=Qt.AlignmentFlag.AlignLeft)
        section.set_expanded(expanded)

    def selected_outputs(self):
        return [filename for filename, control in self.result_checks.items() if control.isChecked()]

    @staticmethod
    def fit_parameter_table(table):
        height = table.horizontalHeader().sizeHint().height() + table.verticalHeader().length()
        table.setFixedHeight(height + 2 * table.frameWidth())

    def update_structure_fields(self, family, structure, geometry):
        vary_family = family.variable.isChecked()
        vary_type = structure.variable.isChecked()
        family.fixed.setEnabled(not (vary_family or vary_type))
        if vary_family:
            families = set(family.selected_choices())
        else:
            names = set(structure.selected_choices())
            families = {key for key, members in ALL_STRUCTURES_BY_FAMILY.items() if names.intersection(members)}
        if not families:
            families = {family.fixed.currentData()}
        for factor in geometry:
            factor.set_applicable(bool(families & STRUCTURE_FIELD_FAMILIES[factor.path]))
        self.fit_parameter_table(structure.table)

    def open_input_preview(self, mesh):
        from doe_preview import DoeInputPreview

        if not self.loaded:
            return
        op = self.base["operation"]
        dimensions = {}
        notes = []
        varying = False
        request = error_message = None

        def preview_levels(factor):
            nonlocal varying
            try:
                levels = factor.levels_for_matrix()
            except (ValueError, TypeError) as error:
                if not mesh or not factor.variable.isChecked():
                    raise ValueError(f"{factor.label}: {error}") from error
                levels = factor.levels_for_matrix(fixed=True)
                notes.append(translate("Using fixed value for {name}: {value} ({error})").format(
                    name=translate(factor.label), value=display(levels[0]), error=translate(str(error))))
            else:
                varying |= factor.variable.isChecked()
            return levels

        try:
            for factor in self.factors:
                if factor.path in (FAMILY_PATH, TYPE_PATH):
                    dimensions[factor.path] = preview_levels(factor)
            family, name = structure_levels(self.base, dimensions)[0]
            dimensions[FAMILY_PATH], dimensions[TYPE_PATH] = [family], [name]
            for factor in self.factors:
                if factor.path in (FAMILY_PATH, TYPE_PATH):
                    continue
                group, key = factor.path[0], factor.path[-1]
                section = parameter_group(factor.path, op)
                if group == "settings":
                    relevant = section in ("Standard test", "Structure") or (mesh and section == "Mesh")
                else:
                    relevant = mesh and (section == "Mesh" or (op == "fft_solve" and factor.path == ("grid",)) or
                                         (group == "flow" and section == "Channel · Isothermal CFD"
                                          and key not in FLOW_SOLVER_FIELDS))
                families = STRUCTURE_FIELD_FAMILIES.get(factor.path)
                if not relevant or (families is not None and family not in families):
                    continue
                if isinstance(factor.fixed, NumericLineEdit):
                    factor.fixed.interpretText()
                if factor.variable.isChecked() and (factor.numeric or factor.optional_number):
                    factor.first.interpretText()
                    factor.last.interpretText()
                dimensions[factor.path] = preview_levels(factor)[:1]
            request = next(matrix(self.base, dimensions))
        except (TypeError, ValueError) as error:
            if not mesh:
                self.status.setText(translate(str(error)))
                return
            error_message = str(error)
        for previous in self.findChildren(DoeInputPreview, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if previous.objectName() == ("mesh" if mesh else "structure"):
                previous.close()
        dialog = DoeInputPreview(self, request, mesh=mesh, varying=varying, notes=notes, error=error_message)
        show_restored_window(dialog)
        return dialog

    def open_fft_material_library(self):
        from material_library_dialog import MaterialLibraryDialog
        from window_state import show_restored_window

        if not hasattr(self, "fft_material_library"):
            self.fft_material_library = MaterialLibraryDialog(
                self, required=("young_modulus", "poisson_ratio"))
            self.fft_material_library.material_added.connect(self.apply_fft_material)
        show_restored_window(self.fft_material_library)

    def load_fft_material(self):
        from file_dialog import QFileDialog
        from material_library import read_material_card

        path, _ = QFileDialog.getOpenFileName(
            self, "Load material", str(Path(__file__).resolve().parent / "materials"),
            "Material card (*.json *.csv)")
        if path:
            try:
                self.apply_fft_material(read_material_card(path))
            except (OSError, TypeError, ValueError) as error:
                self.status.setText(str(error))

    def apply_fft_material(self, card):
        if self.operation.currentData() != "fft_solve" or self.blocking_run is not None:
            return
        self.apply_selected_material(card.to_dict(), ("settings", "material_card"))

    def apply_selected_material(self, data, path):
        fields = {factor.path: factor for factor in self.factors}
        factor = fields[path]
        if data is None:
            factor.select_material(data)
            return
        op = self.operation.currentData()
        try:
            card = MaterialCard.from_dict(data)
            kind, required = material_requirements(path, op)
            if card.kind != kind:
                raise ValueError(f"Expected a {kind} material card.")
            if path[0] == "settings":
                if op == "fft_solve":
                    properties = card.evaluate(293.15, required)
                    values = dict(material_name=card.name, young_modulus=properties["young_modulus"] / 1e6,
                                  poisson_ratio=properties["poisson_ratio"])
                else:
                    values = card.mechanical_values()
                    del values["material_card"]
                assignments = {("settings", key): value for key, value in values.items()}
            else:
                temperature = 293.15
                if path[0] == "thermal":
                    properties = THERMAL_SOLID_PROPERTIES
                    temperature = fields[("thermal", "initial_solid_c")].fixed.value() + 273.15
                else:
                    properties = FLOW_MATERIAL_PROPERTIES
                    if op == "thermal_solve":
                        properties = {**properties, **THERMAL_FLUID_PROPERTIES}
                        temperature = fields[("thermal", "inlet_temperature_c")].fixed.value() + 273.15
                values = card.evaluate(temperature, required)
                assignments = {field: values[key] for field, key in properties.items()}
            for field, value in assignments.items():
                editor = fields[field].fixed
                if isinstance(editor, NumericLineEdit) and not editor.minimum() <= value <= editor.maximum():
                    raise ValueError(f"{fields[field].label}: material value is outside the supported range.")
        except (TypeError, ValueError) as error:
            factor.select_material(factor.selected_material)
            self.status.setText(str(error))
            return
        factor.select_material(data)
        for field, value in assignments.items():
            editor = fields[field].fixed
            if isinstance(editor, QComboBox):
                editor.setCurrentIndex(editor.findData(value))
            elif isinstance(editor, NumericLineEdit):
                editor.setValue(value)
            else:
                editor.setText(display(value))

    def default_names(self):
        prefix = self.test_prefix.text()
        return [experiment_title(experiment_name(i), row["operation"], row["settings"], prefix)
                for i, row in enumerate(self.rows, 1)]

    def current_name_rule(self, factors):
        available = {"/".join(factor.path) for factor in factors}
        return self._name_rule if available.issuperset(self._name_rule) else ()

    def create(self):
        if not self.loaded or self.blocking_run is not None:
            return
        for field in self.findChildren(NumericLineEdit):
            field.interpretText()
        self.invalidate()
        dimensions = {}
        active_factors = [factor for factor in self.factors if factor.applicable]
        try:
            for factor in active_factors:
                try:
                    dimensions[factor.path] = factor.levels_for_matrix()
                except (ValueError, TypeError) as error:
                    raise ValueError(f"{factor.label}: {error}") from error
            rows = []
            requests = (lhs_matrix(self.base, dimensions, self.lhs_count.value(), self.lhs_seed.value())
                        if self.sampling else matrix(self.base, dimensions))
            for row in requests:
                try:
                    validate(row)
                except (ValueError, TypeError) as error:
                    raise ValueError(f"Experiment {len(rows) + 1}: {error}") from error
                rows.append(row)
        except (TypeError, ValueError) as error:
            self.status.setText(translate(str(error)))
            return
        self.rows = rows
        rule = self.current_name_rule(active_factors)
        names = names_from_rule(rows, rule) if rule else self.default_names()
        self.sheet.reset(rows, active_factors, names)
        if self.sampling:
            self.export_csv.setEnabled(False)
        self.matrix_current = True
        self.run.setEnabled(True)
        self.rename.setEnabled(True)
        self.status.setText(f"{len(rows)} experiments ready.")
        self.save_draft()

    def start(self, *, remote=None, separate=True, batch_size=None, parallel_experiments=1, walltime=None):
        if not self.matrix_current or not self.rows or self.blocking_run is not None:
            return
        directory = choose_analysis_results_folder(self)
        if directory is None:
            return
        controller = self.host.remote_controller
        if remote is None:
            remote = controller.requested
        if remote:
            if controller.auth() is None:
                self.status.setText(translate("Connect to TRUBA, then run the matrix again."))
                return
            try:
                request = matrix_request(self.rows)
            except ValueError as error:
                self.status.setText(translate(str(error)))
                return
        try:
            (directory / REPORT_OPTIONS_NAME).write_text(json.dumps({
                "outputs": self.selected_outputs(),
                "names": {experiment_name(i): name for i, name in enumerate(self.sheet.names, 1)},
            }, ensure_ascii=False), encoding="utf-8")
            with (directory / "matrix.csv").open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                active_factors = [factor for factor in self.factors if factor.applicable]
                writer.writerow(["Sample", "Operation", *[".".join(f.path) for f in active_factors]])
                for i, row in enumerate(self.rows, 1):
                    writer.writerow([experiment_name(i), row["operation"],
                                     *(display(parameter_value(row, factor.path)) for factor in active_factors)])
        except OSError as error:
            self.status.setText(str(error))
            return
        if batch_size is None:
            _, batch_size = self.run_options(self.operation.currentData())
        run = DoeRun(self, directory, controller if remote else None, separate, batch_size, walltime if remote else None)
        self.active_runs.append(run)
        self.blocking_run = self.latest_run = self.preview_run = run
        for i in range(len(self.rows)):
            self.sheet.set_state(i, "Queued")
        self.open.setEnabled(True)
        self.lock(True)
        if remote:
            self.truba_jobs_button.show()
            self._ensure_truba_jobs_window().begin(directory)
        if run.grouped_remote:
            try:
                if parallel_experiments > 1 and len(self.rows) > 1:
                    request["parallel_experiments"] = min(parallel_experiments, len(self.rows))
                run.job = launch(request, directory, controller, walltime=run.walltime)
            except Exception as error:
                run.finish_remote("Failed", str(error))
                return
            self.status.setText(translate("Running experiment matrix on TRUBA."))
        self.timer.start()
        if not run.grouped_remote:
            run.advance()

    @property
    def directory(self):
        return self.latest_run.directory if self.latest_run else None

    def _ensure_truba_jobs_window(self):
        if self.truba_jobs_window is None:
            owner = self.host if not self.sampling and isinstance(self.host, QWidget) else self.window()
            self.truba_jobs_window = DoeTrubaJobsWindow(owner)
            if self.sampling:
                self.truba_jobs_window.setObjectName("learningTrubaJobsWindow")
        return self.truba_jobs_window

    def open_truba_jobs(self):
        show_restored_window(self._ensure_truba_jobs_window())

    def lock(self, busy):
        for widget in (self.operation, self.analysis_settings, self.variations, self.apply_button, self.run_settings):
            widget.setEnabled(not busy)
        self.run.setEnabled(not busy and self.matrix_current)
        self.rename.setEnabled(not busy and self.matrix_current)
        self.stop.setEnabled(self.latest_run in self.active_runs)
        if busy and self.sampling:
            self.export_csv.setEnabled(False)

    def advance(self):
        for run in tuple(self.active_runs):
            run.advance()

    def release_editor(self, run):
        if self.blocking_run is run:
            self.blocking_run = None
            self.lock(False)

    def run_finished(self, run, message):
        self.active_runs.remove(run)
        if not self.active_runs:
            self.timer.stop()
        self.release_editor(run)
        if self.latest_run is run:
            self.stop.setEnabled(False)
            if self.sampling:
                self.export_csv.setEnabled(True)
        run.show_status(message)
        if run.controller is not None and self.truba_jobs_window.notice_directory == run.directory:
            self.truba_jobs_window.notice.setText(f"{run.directory.name} · {message}")

    def detach_remote(self):
        jobs = []
        for run in tuple(self.active_runs):
            job = run.detach_remote()
            if job is not None:
                jobs.append(job)
        return jobs

    def cancel(self):
        if self.latest_run in self.active_runs:
            self.latest_run.cancel()

    def cancel_all_runs(self):
        for run in reversed(self.active_runs.copy()):
            run.cancel()

    def open_results(self):
        from new_doe_report import REPORT_NAME

        report = self.directory / REPORT_NAME
        target = report if report.is_file() else self.directory
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def export_learning_results(self):
        from file_dialog import QFileDialog

        if not self.export_csv.isEnabled():
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export CSV", str(self.directory / LEARNING_CSV_NAME), "CSV (*.csv)")
        if not filename:
            return
        target = Path(filename if filename.lower().endswith(".csv") else filename + ".csv")
        try:
            run = self.latest_run
            write_learning_csv(run.directory, target, states=run.states, details=run.details,
                               grouped_output=run.grouped_output)
        except (OSError, ValueError, TypeError) as error:
            self.status.setText(f"{translate('CSV export failed')}: {error}")
            return
        self.status.setText(translate("CSV exported."))


class DoeRun:
    """Submission and result state for one saved matrix."""

    def __init__(self, page, directory, controller, separate, batch_size, walltime):
        self.page = page
        self.directory = directory
        self.controller = controller
        self.walltime = walltime
        self.grouped_remote = controller is not None and not separate
        self.separate_remote = controller is not None and separate
        self.batch_size = batch_size if self.separate_remote else 1
        self.rows = page.rows.copy()
        self.states = ["Queued"] * len(self.rows)
        self.details = {}
        self.job = self.grouped_output = None
        self.submission_size = 1
        self.submitted_rows = {}
        self.pending_checks = deque()
        self.remote_id = self.predecessor_job_id = None
        self.stop_requested = False
        self.index = self.failures = 0

    def set_state(self, index, state, detail=""):
        self.states[index] = state
        self.details[index] = detail
        if self.page.preview_run is self:
            self.page.sheet.set_state(index, state, detail)

    def show_status(self, message):
        if self.page.preview_run is self:
            self.page.status.setText(message)

    def record(self, state, *, index=None, **details):
        index = self.index if index is None else index
        case = self.directory / f"row_{index + 1:05d}"
        self.set_state(index, state, str(details.get("error", details.get("results", ""))))
        data = dict(experiment=index + 1, state=state, execution_target="truba" if self.controller else "local",
                    inputs=self.rows[index], **details)
        if self.remote_id and not self.separate_remote:
            data["slurm_job_id"] = self.remote_id
        from truba_jobs import write_record
        write_record(case / "experiment.json", data)

    def finish_remote(self, state, message):
        for index in range(len(self.rows)):
            self.set_state(index, state, message)
        self.finish(message)

    @staticmethod
    def experiment_range(index, count):
        return f"{index + 1}–{index + count}" if count > 1 else str(index + 1)

    def update_current_truba_job(self, record):
        experiment = (self.experiment_range(0, len(self.rows)) if self.grouped_remote
                      else self.experiment_range(self.index, self.submission_size))
        self.page.truba_jobs_window.update_job(self.directory, experiment, record)

    def show_remote_progress(self):
        record = self.job.remote_status() or {}
        if not record.get("job_id"):
            return
        self.remote_id = record["job_id"]
        self.update_current_truba_job(record)
        if not self.grouped_remote:
            experiments = self.experiment_range(self.index, self.submission_size)
            self.show_status(f"TRUBA #{self.remote_id} · DoE {experiments}/{len(self.rows)} · {record['state']}")
            return
        self.page.release_editor(self)
        number = record.get("experiment_index")
        if type(number) is int and 1 <= number <= len(self.rows):
            last = record.get("experiment_end", number)
            if self.index <= number - 1:
                for previous in range(self.index, number - 1):
                    self.set_state(previous, "Awaiting results")
                self.index = number - 1
                for active in range(self.index, last):
                    if self.states[active] != "Running":
                        self.set_state(active, "Running")
            stage = record['state'].partition(' · Running experiment')[0]
            experiments = self.experiment_range(number - 1, last - number + 1)
            self.show_status(f"TRUBA #{self.remote_id} · DoE {experiments}/{len(self.rows)} · {stage}")
        else:
            self.show_status(f"TRUBA #{self.remote_id} · {record['state']}")

    def advance_remote(self):
        done = self.job.done()
        self.show_remote_progress()
        if not done:
            return
        job, self.job = self.job, None
        try:
            output = Path(job.result())
        except Exception as error:
            self.finish_remote("Failed", str(error))
            return
        for index in range(len(self.rows)):
            case = output / f"row_{index + 1:05d}"
            try:
                record = json.loads((case / "experiment.json").read_text(encoding="utf-8"))
                state = record["state"]
                if state not in ("Completed", "Failed"):
                    raise ValueError("Incomplete experiment record.")
                detail = record.get("error") or str(case)
            except (OSError, KeyError, ValueError) as error:
                state, detail = "Failed", str(error)
            self.set_state(index, state, detail)
            self.failures += state == "Failed"
        self.finish(f"{len(self.rows)} experiments finished · {self.failures} failed.", grouped_output=output)

    def update_submitted_row(self, record):
        request_id = record.get("request_id")
        if request_id not in self.submitted_rows:
            return
        from truba_job_list import terminal_record
        from truba_remote import doe_row_result

        index, size = self.submitted_rows[request_id]
        self.page.truba_jobs_window.update_job(self.directory, self.experiment_range(index, size), record)
        state = record.get("state", "")
        job_id = record.get("job_id")
        details = {"slurm_job_id": job_id} if job_id else {}
        if state == "downloaded":
            output = Path(record["local_directory"]) / "output"
            for offset in range(size):
                if size > 1:
                    row_state, result = doe_row_result(output / f"row_{offset + 1:05d}")
                else:
                    row_state, result = "Completed", {"results": str(output)}
                self.record(row_state, index=index + offset, **result, **details)
                self.failures += row_state == "Failed"
        elif terminal_record(record):
            self.failures += size
            label = "Stopped" if state.upper().startswith("CANCELLED") else "Failed"
            for row in range(index, index + size):
                self.record(label, index=row, error=state, **details)
        else:
            label = "Running" if state.startswith("RUNNING") else "Queued"
            detail = f"TRUBA #{job_id or '…'} · {state}"
            for row in range(index, index + size):
                if self.details.get(row) != detail:
                    self.record(label, index=row, **details)
                    self.set_state(row, label, detail)
            return
        del self.submitted_rows[request_id]

    def track_submission(self, record):
        self.submitted_rows[record["request_id"]] = (self.index, self.submission_size)
        job_id = record.get("job_id")
        # A fast job can finish between the submission reply and this UI tick.
        path = self.case / "truba" / "remote_job.json"
        if path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
        self.update_submitted_row(record)
        self.pending_checks.append((monotonic() + 2, record["request_id"]))
        return record.get("job_id") or job_id

    def skip_dependent_batches(self, error):
        for index in range(self.index, len(self.rows)):
            self.record("Skipped", index=index, error=str(error))
        self.index = len(self.rows)

    def refresh_submitted_rows(self):
        # SSH polling and result downloads are owned by TrubaSession. Read only
        # durable local snapshots here, including cancellations from the Jobs panel.
        now = monotonic()
        for _ in range(min(16, len(self.pending_checks))):
            due, request_id = self.pending_checks[0]
            if due > now:
                break
            self.pending_checks.popleft()
            if request_id not in self.submitted_rows:
                continue
            index, _ = self.submitted_rows[request_id]
            path = self.directory / f"row_{index + 1:05d}" / "truba" / "remote_job.json"
            if path.is_file():
                self.update_submitted_row(json.loads(path.read_text(encoding="utf-8")))
            if request_id in self.submitted_rows:
                self.pending_checks.append((now + 2, request_id))

    def advance(self):
        if self.stop_requested:
            return
        if self.grouped_remote:
            self.advance_remote()
            return
        try:
            if self.separate_remote:
                self.refresh_submitted_rows()
            if self.job is not None:
                if self.controller is not None:
                    self.show_remote_progress()
                if not self.job.done():
                    return
                job, self.job = self.job, None
                try:
                    result = job.result()
                    if result is None:
                        raise RuntimeError("Solver returned without results.")
                    if self.separate_remote:
                        if self.batch_size > 1 and not result.get("job_id"):
                            raise RuntimeError("Slurm did not confirm the preceding batch.")
                        self.predecessor_job_id = self.track_submission(result)
                    else:
                        path = result["directory"] if isinstance(result, dict) else str(result)
                except Exception as error:
                    durable = self.case / "truba" / "remote_job.json"
                    saved = json.loads(durable.read_text(encoding="utf-8")) if self.separate_remote and durable.is_file() else {}
                    if saved.get("job_id") or saved.get("submission_attempted"):
                        self.predecessor_job_id = self.track_submission(saved)
                    else:
                        self.failures += self.submission_size
                        for index in range(self.index, self.index + self.submission_size):
                            self.record("Failed", index=index, error=str(error))
                    if self.batch_size > 1 and not saved.get("job_id"):
                        self.index += self.submission_size
                        self.skip_dependent_batches(error)
                        return
                else:
                    if not self.separate_remote:
                        self.record("Completed", results=path)
                self.index += self.submission_size
            if self.index == len(self.rows):
                skipped = self.states.count("Skipped")
                suffix = f" · {skipped} " + translate("not submitted") if skipped else ""
                if self.submitted_rows:
                    self.page.release_editor(self)
                    job_count = (len(self.rows) + self.batch_size - 1) // self.batch_size
                    self.show_status(f"TRUBA · {len(self.submitted_rows)} / {job_count} "
                                     + translate("jobs pending or running") + suffix)
                    return
                self.finish(f"{self.index - skipped} experiments finished · {self.failures} failed." + suffix)
                return
            self.case = self.directory / f"row_{self.index + 1:05d}"
            self.submission_size = min(self.batch_size, len(self.rows) - self.index)
            self.remote_id = None
            end = self.index + self.submission_size
            for index in range(self.index, end):
                (self.directory / f"row_{index + 1:05d}").mkdir()
                self.record("Submitting" if self.separate_remote else "Running", index=index)
            if self.separate_remote:
                experiments = self.experiment_range(self.index, self.submission_size)
                self.show_status(f"TRUBA · {translate('Submitting')} · DoE {experiments}/{len(self.rows)}")
            else:
                self.show_status(f"Running experiment {self.index + 1} / {len(self.rows)}")
            try:
                row = (matrix_request(self.rows[self.index:end])
                       if self.submission_size > 1 else self.rows[self.index])
                if self.controller is not None:
                    row = dict(row, experiment_index=self.index + 1, experiment_count=len(self.rows))
                if self.batch_size > 1 and self.predecessor_job_id is not None:
                    row["predecessor_job_id"] = self.predecessor_job_id
                self.job = launch(row, self.case, self.controller, walltime=self.walltime)
            except Exception as error:
                for index in range(self.index, end):
                    self.record("Failed", index=index, error=str(error))
                self.failures += self.submission_size
                self.index = end
                if self.batch_size > 1:
                    self.skip_dependent_batches(error)
        except OSError as error:
            self.finish(f"Cannot save experiment progress: {error} · {self.directory}")

    def finish(self, message, *, grouped_output=None):
        try:
            write_doe_report(self.directory, states=self.states, details=self.details,
                             grouped_output=grouped_output)
        except (OSError, ValueError, TypeError, ImportError) as error:
            message += f" · {translate('Excel report could not be saved')}: {error}"
        try:
            write_learning_csv(self.directory, states=self.states, details=self.details,
                               grouped_output=grouped_output, only_finished=True)
        except (OSError, ValueError, TypeError) as error:
            message += f" · {translate('CSV export failed')}: {error}"
        self.grouped_output = grouped_output
        self.page.run_finished(self, message)

    def detach_remote(self):
        if self.separate_remote:
            # Slurm and the durable background monitor now own every accepted job.
            first_unsent = self.index + (self.submission_size if self.job is not None else 0)
            message = translate("Remote experiment detached.")
            try:
                for i in range(first_unsent, len(self.rows)):
                    self.record("Skipped", index=i)
            except OSError as error:
                message += f" · {error}"
            self.submitted_rows.clear()
            self.finish(message)
        elif self.job is not None and self.job.is_remote:
            self.finish_remote("Detached", translate("Remote experiment detached."))
        else:
            return None
        job, self.job = self.job, None
        return job

    def cancel(self):
        self.stop_requested = self.separate_remote
        if self.job is not None:
            try:
                self.job.force_stop()
            except Exception as error:
                self.show_status(str(error))
                return
            self.job = None
            if self.controller is not None:
                directory = self.directory if self.grouped_remote else self.case
                try:
                    record = json.loads((directory / "truba" / "remote_job.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
                else:
                    self.update_current_truba_job(record)
            if self.grouped_remote:
                self.finish_remote("Stopped", translate("Experiment matrix stopped."))
                return
            try:
                for index in range(self.index, self.index + self.submission_size):
                    self.record("Stopped", index=index)
            except OSError as error:
                self.finish(str(error))
                return
        if self.separate_remote:
            from truba_jobs import cancel_remote
            for i in range(self.index, len(self.rows)):
                if self.states[i] == "Queued":
                    self.set_state(i, "Skipped")
            self.index = len(self.rows)
            errors = []
            submitted = list(self.submitted_rows.values())
            if self.batch_size > 1:
                # Cancel dependent jobs before their predecessors can release them.
                submitted.reverse()
            for index, _ in submitted:
                path = self.directory / f"row_{index + 1:05d}" / "truba" / "remote_job.json"
                try:
                    cancel_remote(path, self.controller.auth())
                    self.update_submitted_row(json.loads(path.read_text(encoding="utf-8")))
                except Exception as error:
                    errors.append(str(error))
                    if self.batch_size > 1:
                        break
            if errors:
                self.show_status(errors[0])
                return
        for i in range(self.index, len(self.rows)):
            if self.states[i] == "Queued":
                self.set_state(i, "Skipped")
        self.finish("Stopped. Finished results are saved.")


class DoEStudioWindow(ExperimentWindow):
    def __init__(self, host, preferences):
        workspace = QWidget()
        super().__init__(workspace, host)
        self.setObjectName("doeStudioWindow")
        self.setWindowTitle("Experimental Design · RustMech")

        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(2)
        pages = QStackedWidget()
        controls = QStackedWidget()
        self.doe = NewDoePage(host, preferences, header=controls)
        self.lhs = NewDoePage(host, preferences, sampling=True, header=controls)
        self.training = LearningPage(host, preferences)
        pages.addWidget(self.doe)
        pages.addWidget(self.lhs)
        pages.addWidget(self.training)
        controls.addWidget(QWidget())
        pages.currentChanged.connect(controls.setCurrentIndex)
        self.navigation = DoENavigation(pages, ("DoE", "LHS", "Training"))
        self.navigation.buttons.idClicked.connect(self.select_page)
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(8, 0, 0, 0)
        header_layout.setSpacing(CONTROL_GAP)
        header_layout.addWidget(self.navigation)
        header_layout.addWidget(controls, 1)
        layout.addLayout(header_layout)
        layout.addWidget(pages, 1)
        header_controls = (
            *(self.navigation.buttons.button(index) for index in range(3)),
            self.doe.operation, self.doe.rename,
            self.lhs.operation, self.lhs.rename,
        )
        for current, following in zip(header_controls, header_controls[1:]):
            QWidget.setTabOrder(current, following)

        store = getattr(QApplication.instance(), "_rustmech_window_state", None)
        if store is None:
            return
        key = f"{store.key(self)}/splitters/{self.lhs.splitter.objectName()}"
        previous = ("windows/DeepLearningStudioWindow/deepLearningStudioWindow/splitters/"
                    + self.lhs.splitter.objectName())
        if not store.settings.contains(key) and store.settings.contains(previous):
            store.settings.setValue(key, store.settings.value(previous))

    def select_page(self, index):
        if index == 2:
            datasets = [page.directory / LEARNING_CSV_NAME for page in (self.doe, self.lhs)
                        if page.directory is not None and (page.directory / LEARNING_CSV_NAME).is_file()]
            self.training.restore_source(datasets)

    def closeEvent(self, event):
        for page in (self.doe, self.lhs):
            page.save_draft(commit=True)
        super().closeEvent(event)
