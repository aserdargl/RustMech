"""The RustMech workspace for tpt-fem elasticity and mechanical tests."""
import json
from pathlib import Path

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from analysis_process import AnalysisProcess
from file_dialog import QFileDialog, choose_analysis_results_folder
from studio_style import CompactComboBox, CompactDoubleSpinBox, CompactSpinBox, configure_form, stepper_with_unit
from tpt_fem import make_request, solve
from tpt_fem_tests import MODES, TestOptions, read_curve, run_remote_test, run_test
from truba_remote import run_remote_operation
from ui_language import translate


class TptFemWorkspace(QWidget):
    def __init__(self, parent, settings_provider=None):
        super().__init__(parent)
        self.settings_provider = settings_provider
        self.remote_controller = None
        self.job = None
        self.directory = None
        self.result_path = None
        self.curves = None
        self._copied_model = False

        layout = QVBoxLayout(self)
        panel = QGroupBox('Linear elasticity')
        form = QFormLayout(panel)
        configure_form(form)
        self.target = CompactComboBox()
        self.target.addItem('Local', False)
        self.target.addItem('TRUBA', True)
        form.addRow('Execution target', self.target)
        self.mode = CompactComboBox()
        self.mode.setFixedWidth(200)
        self.mode.addItem('TOML case', None)
        if settings_provider is not None:
            for mode, label in MODES.items():
                self.mode.addItem(label, mode)
        form.addRow('Test type', self.mode)

        self.test_panel = QGroupBox('Model specimen · Displacement control')
        test_layout = QVBoxLayout(self.test_panel)
        test_form = QFormLayout()
        configure_form(test_form)
        self.travel = CompactDoubleSpinBox()
        self.travel.setDecimals(4)
        self.travel.setRange(.0001, 10000.)
        self.travel.setValue(.01)
        test_form.addRow('Travel', stepper_with_unit(self.travel, 'mm'))
        self.steps = CompactSpinBox()
        self.steps.setRange(1, 200)
        self.steps.setValue(20)
        test_form.addRow('Increments', self.steps)
        self.area = CompactDoubleSpinBox()
        self.area.setDecimals(4)
        self.area.setRange(0., 1e9)
        self.area.setSpecialValueText('Automatic')
        test_form.addRow('Reference area', stepper_with_unit(self.area, 'mm²'))
        test_layout.addLayout(test_form)

        material = QGroupBox('Linear elastic material')
        material_form = QFormLayout(material)
        configure_form(material_form)
        self.young = CompactDoubleSpinBox()
        self.young.setDecimals(3)
        self.young.setRange(.001, 1e9)
        self.young.setValue(200000.)
        material_form.addRow('Young’s modulus', stepper_with_unit(self.young, 'MPa'))
        self.poisson = CompactDoubleSpinBox()
        self.poisson.setDecimals(4)
        self.poisson.setRange(-.9999, .4999)
        self.poisson.setValue(.3)
        material_form.addRow('Poisson ratio', self.poisson)
        test_layout.addWidget(material)
        self.copy_button = QPushButton('Copy Model values')
        self.copy_button.clicked.connect(self.copy_model)
        test_form.addRow(self.copy_button)
        self.fixture_note = QLabel()
        self.fixture_note.setWordWrap(True)
        test_layout.addWidget(self.fixture_note)
        form.addRow(self.test_panel)

        actions = QHBoxLayout()
        self.run_button = QPushButton('Run TOML case…')
        self.run_button.setObjectName('primaryActionBtn')
        self.stop_button = QPushButton('Stop')
        self.open_button = QPushButton('Open result folder')
        self.run_button.clicked.connect(self.run)
        self.stop_button.clicked.connect(self.cancel)
        self.open_button.clicked.connect(self.open_result)
        width = max(button.sizeHint().width() for button in (self.run_button, self.stop_button, self.open_button))
        for button in (self.run_button, self.stop_button, self.open_button):
            button.setMinimumWidth(width)
            actions.addWidget(button)
        actions.addStretch(1)
        form.addRow(actions)
        self.status = QLabel('Select a TOML elasticity case. Keep its Gmsh file in the same folder.')
        self.status.setWordWrap(True)
        form.addRow(self.status)
        layout.addWidget(panel)
        self.figure = Figure(figsize=(7, 2.6), layout='constrained')
        self.chart = FigureCanvasQTAgg(self.figure)
        self.chart.hide()
        layout.addWidget(self.chart, 1)
        layout.addStretch(1)
        self.timer = QTimer(self, interval=300)
        self.timer.timeout.connect(self.poll)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.mode_changed()
        self.update_buttons()

    def copy_model(self):
        settings = self.settings_provider()
        self.travel.setValue(settings.compression)
        self.steps.setValue(settings.substeps)
        self.young.setValue(settings.young_modulus)
        self.poisson.setValue(settings.poisson_ratio)
        self._copied_model = True

    def mode_changed(self):
        mode = self.mode.currentData()
        self.test_panel.setVisible(mode is not None)
        self.run_button.setText(translate('Run test' if mode else 'Run TOML case…'))
        if mode is None:
            self.status.setText(translate('Select a TOML elasticity case. Keep its Gmsh file in the same folder.'))
        else:
            if not self._copied_model:
                self.copy_model()
            self.status.clear()
            self.fixture_note.setText(translate('Rigid, frictionless platens · HEX8 or TET4' if mode == 'platens'
                                               else 'Bonded end faces · Z-axis loading'))

    def update_buttons(self):
        busy = self.job is not None
        self.stop_button.setEnabled(busy)
        self.target.setEnabled(not busy)
        self.mode.setEnabled(not busy)
        self.test_panel.setEnabled(not busy)
        self.run_button.setEnabled(not busy)
        self.open_button.setEnabled(self.result_path is not None)

    def run(self):
        if self.job is not None:
            return
        try:
            mode = self.mode.currentData()
            if mode:
                settings = self.settings_provider()
                options = TestOptions(mode, self.travel.value(), self.steps.value(), self.young.value(),
                                      self.poisson.value(), self.area.value())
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
