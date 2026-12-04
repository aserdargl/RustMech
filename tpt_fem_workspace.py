"""The RustMech workspace for tpt-fem elasticity and mechanical tests."""
from dataclasses import replace
import json
from pathlib import Path

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFormLayout, QGroupBox, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QSplitter, QVBoxLayout, QWidget)

from analysis_process import AnalysisProcess
from file_dialog import QFileDialog, choose_analysis_results_folder
from material_editor import MaterialEditor
from model import MATERIAL_FIELDS, Settings, settings_from_dict
from operation_progress import OperationProgress
from studio_style import (ActionFlowLayout, CompactComboBox, CompactDoubleSpinBox, CompactSpinBox, CONTROL_HEIGHT,
                          configure_form, field_label, stepper_with_unit)
from tpt_fem import make_request, solve
from tpt_fem_tests import MODES, TestOptions, read_curve, run_remote_test, run_test
from truba_remote import run_remote_operation
from ui_language import translate


class TptFemWorkspace(QWidget):
    SETTINGS_KEY = 'tptFem/testSetup'

    def __init__(self, parent, settings_provider=None, *, preferences=None):
        super().__init__(parent)
        self.setObjectName('tptFemWorkspace')
        self.settings_provider = settings_provider
        self.preferences = preferences
        self.remote_controller = None
        self.job = None
        self.directory = None
        self.result_path = None
        self.curves = None
        self._copied_model = False
        self._opened = False
        self._saved_stress_unit = 'MPa'

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName('tptFemWorkspaceSplitter')
        self.splitter.setHandleWidth(3)
        self.splitter.setChildrenCollapsible(False)
        layout.addWidget(self.splitter, 1)

        sidebar_shell = QWidget()
        sidebar_layout = QVBoxLayout(sidebar_shell)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(4)
        sidebar = QScrollArea()
        sidebar.setWidgetResizable(True)
        sidebar.setMinimumWidth(275)
        sidebar.setAccessibleName('tpt-fem settings')
        sidebar_contents = QWidget()
        sidebar_contents.setObjectName('sidebarPanel')
        left = QVBoxLayout(sidebar_contents)
        left.setContentsMargins(7, 5, 7, 5)
        left.setSpacing(4)
        sidebar.setWidget(sidebar_contents)
        sidebar_layout.addWidget(sidebar, 1)
        self.splitter.addWidget(sidebar_shell)

        panel = QGroupBox('Linear elasticity')
        form = QFormLayout(panel)
        configure_form(form)
        self.target = CompactComboBox()
        self.target.addItem('Local', False)
        self.target.addItem('TRUBA', True)
        form.addRow(field_label('Execution target', self.target), self.target)
        self.mode = CompactComboBox()
        self.mode.addItem('TOML case', None)
        if settings_provider is not None:
            for mode, label in MODES.items():
                self.mode.addItem(label, mode)
        form.addRow(field_label('Test type', self.mode), self.mode)
        left.addWidget(panel)

        self.test_panel = QGroupBox('Model specimen · Displacement control')
        test_layout = QVBoxLayout(self.test_panel)
        test_form = QFormLayout()
        configure_form(test_form)
        self.travel = CompactDoubleSpinBox()
        self.travel.setDecimals(4)
        self.travel.setRange(.0001, 10000.)
        self.travel.setValue(.01)
        test_form.addRow(field_label('Travel', self.travel), stepper_with_unit(self.travel, 'mm'))
        self.steps = CompactSpinBox()
        self.steps.setRange(1, 200)
        self.steps.setValue(20)
        test_form.addRow(field_label('Increments', self.steps), self.steps)
        self.area = CompactDoubleSpinBox()
        self.area.setDecimals(4)
        self.area.setRange(0., 1e9)
        self.area.setSpecialValueText('Automatic')
        test_form.addRow(field_label('Reference area', self.area), stepper_with_unit(self.area, 'mm²'))
        test_layout.addLayout(test_form)
        self.copy_button = self._button('Copy Model values', self.copy_model)
        test_layout.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.fixture_note = QLabel()
        self.fixture_note.setObjectName('mutedHintLabel')
        self.fixture_note.setWordWrap(True)
        test_layout.addWidget(self.fixture_note)
        left.addWidget(self.test_panel)

        self._loading_controls = {'travel': self.travel, 'steps': self.steps, 'area': self.area}
        for control in self._loading_controls.values():
            control.setKeyboardTracking(False)
        material = self._restore_setup()
        self.material_editor = MaterialEditor(material, library_settings=preferences,
                                              elastic_only=True, allow_elastic_save=True)
        self.material_editor.setTitle('Linear elastic material')
        self.material_editor.setAccessibleName('Linear elastic material')
        self.material_editor.stress_unit.setCurrentText(self._saved_stress_unit)
        poisson = self.material_editor.controls['poisson_ratio']
        poisson.setRange(-.9999, .4999)
        poisson.setValue(material.poisson_ratio)
        left.addWidget(self.material_editor)

        actions = ActionFlowLayout(equal_width=True)
        self.run_button = self._button('Run TOML case…', self.run, primary=True)
        self.stop_button = self._button('Stop', self.cancel)
        self.open_button = self._button('Open result folder', self.open_result)
        for button in (self.run_button, self.stop_button, self.open_button):
            actions.addWidget(button)
        left.addStretch(1)
        sidebar_layout.addLayout(actions)

        results = QGroupBox('Analysis results')
        right = QVBoxLayout(results)
        self.result_hint = QLabel()
        self.result_hint.setObjectName('mutedHintLabel')
        self.result_hint.setWordWrap(True)
        right.addWidget(self.result_hint, 1, Qt.AlignmentFlag.AlignTop)
        self.figure = Figure(figsize=(7, 2.6), layout='constrained', facecolor='#FFFFFF')
        self.chart = FigureCanvasQTAgg(self.figure)
        self.chart.setMinimumWidth(180)
        self.chart.hide()
        right.addWidget(self.chart, 1)
        self.splitter.addWidget(results)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([330, 870])
        self.status = QLabel('Select a TOML elasticity case. Keep its Gmsh file in the same folder.')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.operation_progress = OperationProgress(self, provider=lambda: (self.job is not None, self.status.text()))
        layout.addWidget(self.operation_progress)
        self.timer = QTimer(self, interval=300)
        self.timer.timeout.connect(self.poll)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        for control in self._loading_controls.values():
            control.valueChanged.connect(self._save_setup)
        self.material_editor.changed.connect(self._save_setup)
        for key in ('young_modulus', 'poisson_ratio'):
            self.material_editor.controls[key].valueChanged.connect(self._save_setup)
        self.mode_changed()
        self.update_buttons()

    @staticmethod
    def _button(label, action, *, primary=False):
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setObjectName('primaryActionBtn' if primary else 'secondaryActionBtn')
        button.clicked.connect(action)
        return button

    def _restore_setup(self):
        defaults = Settings(material_model='linear_elastic')
        if self.preferences is None:
            return defaults
        try:
            saved = json.loads(self.preferences.value(self.SETTINGS_KEY, 'null', type=str))
            if saved is None:
                return defaults
            material = settings_from_dict(saved['material'])
            loading = {key: saved[key] for key in self._loading_controls}
            for key, control in self._loading_controls.items():
                if not control.minimum() <= loading[key] <= control.maximum():
                    raise ValueError('Invalid saved tpt-fem loading')
            for key, value in loading.items():
                self._loading_controls[key].setValue(value)
        except (KeyError, TypeError, ValueError, OverflowError):
            return defaults
        self._saved_stress_unit = saved.get('stressUnit', 'MPa')
        if not isinstance(self._saved_stress_unit, str):
            self._saved_stress_unit = 'MPa'
        self._copied_model = True
        return material

    def _save_setup(self, *_):
        if self.preferences is not None:
            material = self.material_editor.material_settings()
            loading = {key: control.value() for key, control in self._loading_controls.items()}
            self.preferences.setValue(self.SETTINGS_KEY, json.dumps({**loading,
                'stressUnit': self.material_editor.stress_unit.currentText(), 'material': {
                key: getattr(material, key) for key in MATERIAL_FIELDS}}))

    def copy_model(self):
        settings = self.settings_provider()
        self.travel.setValue(settings.compression)
        self.steps.setValue(settings.substeps)
        self.material_editor.set_current_material({key: getattr(settings, key) for key in MATERIAL_FIELDS})
        self._copied_model = True

    def activate(self):
        if self._opened or self.settings_provider is None:
            return
        self._opened = True
        settings = self.settings_provider()
        if settings.test_profile == 'iso178_preferred':
            return
        mode = 'tension' if settings.test_profile == 'astm_e8_subsize' else (
            'platens' if settings.mesh_type in ('HEX8', 'TET4') else 'compression')
        self.mode.setCurrentIndex(self.mode.findData(mode))

    def mode_changed(self):
        mode = self.mode.currentData()
        self.test_panel.setVisible(mode is not None)
        self.material_editor.setVisible(mode is not None)
        self.run_button.setText(translate('Run test' if mode else 'Run TOML case…'))
        self.size_action_buttons()
        if self.result_path is None:
            self.result_hint.setText(translate('Run a test to view the force–displacement and stress–strain curves.'
                                               if mode else 'Run a TOML case to export the VTK result.'))
        if mode is None:
            self.status.setText(translate('Select a TOML elasticity case. Keep its Gmsh file in the same folder.'))
        else:
            if not self._copied_model:
                self.copy_model()
            self.status.clear()
            self.fixture_note.setText(translate('Coulomb friction from Model · HEX8 or TET4' if mode == 'platens'
                                               else 'Bonded end faces · Z-axis loading'))

    def size_action_buttons(self):
        buttons = self.run_button, self.stop_button, self.open_button
        width = max(button.fontMetrics().horizontalAdvance(button.text()) for button in buttons) + 24
        for button in buttons:
            button.setFixedSize(width, CONTROL_HEIGHT)

    def update_buttons(self):
        busy = self.job is not None
        self.stop_button.setEnabled(busy)
        self.target.setEnabled(not busy)
        self.mode.setEnabled(not busy)
        self.test_panel.setEnabled(not busy)
        self.material_editor.setEnabled(not busy)
        self.run_button.setEnabled(not busy)
        self.open_button.setEnabled(self.result_path is not None)

    def run(self):
        if self.job is not None:
            return
        try:
            mode = self.mode.currentData()
            if mode:
                settings = self.settings_provider()
                material = self.material_editor.material_settings()
                settings = replace(settings, material_name=material.material_name,
                                   young_modulus=material.young_modulus, poisson_ratio=material.poisson_ratio)
                options = TestOptions(mode, self.travel.value(), self.steps.value(), material.young_modulus,
                                      material.poisson_ratio, self.area.value())
                options.validate(settings)
            else:
                filename, _ = QFileDialog.getOpenFileName(self, 'Open tpt-fem case', '', 'TOML (*.toml)')
                if not filename:
                    return
                request = make_request(Path(filename))
            remote = self.target.currentData()
            if remote:
                capability = 'tpt_fem_test' if mode else 'tpt_fem'
                context, auth = self.remote_controller.require_analysis(capability, explicit_target=True)
            folder = choose_analysis_results_folder(self)
            if folder is None:
                return
            if remote:
                target, inputs = (run_remote_test, (settings, options)) if mode else (run_remote_operation, (request,))
                self.job = AnalysisProcess(target, *inputs, context, remote_auth=auth,
                                           remote_options={'directory': folder / 'TRUBA'})
            else:
                self.directory = folder
                self.job = AnalysisProcess(run_test, settings, options, folder) if mode else AnalysisProcess(solve, request, folder)
            self.status.setText('Submitting to TRUBA…' if remote else 'Running tpt-fem…')
            self.update_buttons()
            self.timer.start()
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))

    def poll(self):
        if not self.job.done():
            if self.job.is_remote:
                record = self.job.remote_status() or {}
                self.status.setText(f"TRUBA job {record.get('job_id', 'pending')} · {record.get('state', 'preparing')}")
            return
        job, self.job = self.job, None
        self.timer.stop()
        try:
            result = job.result()
            if job.is_remote:
                folder = Path(result)
                result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
            else:
                folder = self.directory
            self.load_result(folder, result)
        except Exception as error:
            self.status.setText(str(error))
        self.update_buttons()

    def load_result(self, folder, result):
        self.result_path = folder / result['tpt_fem_vtk']
        self.status.setText(str(self.result_path))
        self.curves = None
        if 'force_displacement' in result and 'stress_strain' in result:
            self.curves = (
                read_curve(folder / result['force_displacement'], 'displacement_mm', 'force_n'),
                read_curve(folder / result['stress_strain'], 'engineering_strain', 'engineering_stress_mpa'),
            )
            self.draw_curves()
        self.chart.setVisible(self.curves is not None)
        self.result_hint.setVisible(self.curves is None)
        if self.curves is None:
            self.result_hint.setText(translate('Open the result folder to view the VTK output.'))
        self.update_buttons()

    def draw_curves(self):
        if self.curves is None:
            return
        self.figure.clear()
        axes = self.figure.subplots(1, 2)
        labels = (('Fixture displacement (mm)', 'Axial force (N)'),
                  ('Engineering strain', 'Engineering stress (MPa)'))
        for axis, (x, y), (xlabel, ylabel) in zip(axes, self.curves, labels):
            axis.plot(x, y, color='#2563EB')
            axis.set_xlabel(translate(xlabel))
            axis.set_ylabel(translate(ylabel))
            axis.grid(alpha=.25)
        self.chart.draw_idle()

    def open_result(self):
        if self.result_path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.result_path.parent)))

    def cancel(self):
        if self.job is None:
            return
        try:
            self.job.force_stop()
        except (OSError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        self.job = None
        self.timer.stop()
        self.status.setText('tpt-fem analysis stopped.')
        self.update_buttons()
