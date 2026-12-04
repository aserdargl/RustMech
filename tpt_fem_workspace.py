"""The RustMech workspace for portable tpt-fem elasticity cases."""
import json
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from analysis_process import AnalysisProcess
from file_dialog import QFileDialog, choose_analysis_results_folder
from studio_style import CompactComboBox, configure_form
from tpt_fem import make_request, solve
from truba_remote import run_remote_operation


class TptFemWorkspace(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.remote_controller = None
        self.job = None
        self.directory = None
        self.result_path = None

        layout = QVBoxLayout(self)
        panel = QGroupBox('Linear elasticity')
        form = QFormLayout(panel)
        configure_form(form)
        self.target = CompactComboBox()
        self.target.addItem('Local', False)
        self.target.addItem('TRUBA', True)
        form.addRow('Execution target', self.target)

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
        layout.addStretch(1)
        self.timer = QTimer(self, interval=300)
        self.timer.timeout.connect(self.poll)
        self.update_buttons()

    def update_buttons(self):
        busy = self.job is not None
        self.stop_button.setEnabled(busy)
        self.target.setEnabled(not busy)
        self.run_button.setEnabled(not busy)
        self.open_button.setEnabled(self.result_path is not None)

    def run(self):
        if self.job is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, 'Open tpt-fem case', '', 'TOML (*.toml)')
        if not filename:
            return
        try:
            request = make_request(Path(filename))
            remote = self.target.currentData()
            if remote:
                context, auth = self.remote_controller.require_analysis('tpt_fem', explicit_target=True)
            folder = choose_analysis_results_folder(self)
            if folder is None:
                return
            if remote:
                self.job = AnalysisProcess(run_remote_operation, request, context, remote_auth=auth,
                                           remote_options={'directory': folder / 'TRUBA'})
            else:
                self.directory = folder
                self.job = AnalysisProcess(solve, request, folder)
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
        self.update_buttons()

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
