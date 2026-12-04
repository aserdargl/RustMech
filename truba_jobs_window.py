"""History and status filters for jobs submitted to TRUBA from RustMech."""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHeaderView, QHBoxLayout, QLabel, QMainWindow, QPushButton, QSizeGrip, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from esen_jobs import result_directory
from studio_style import CONTROL_HEIGHT, CompactComboBox
from truba_job_list import TERMINAL, job_date, job_description, job_history, job_state, job_walltime
from ui_language import translate


QUEUED = {'SUBMITTED', 'SUBMITTING', 'PENDING', 'QUEUED', 'CONFIGURING',
          'REQUEUED', 'REQUEUE_HOLD', 'REQUEUE_FED', 'RESV_DEL_HOLD'}
IN_PROGRESS = {'RUNNING', 'COMPLETING', 'SUSPENDED', 'STOPPED', 'RESIZING',
               'SIGNALING', 'STAGE_OUT', 'DOWNLOADING', 'CANCELLATION'}
COMPLETED = {'COMPLETED', 'DOWNLOADED'}
CANCELLED = {'CANCELLED', 'RELEASED'}
FINISHED = TERMINAL | {'INTERRUPTED', 'SUPERSEDED', 'SPECIAL_EXIT'}
FAILED = FINISHED - COMPLETED - CANCELLED - {'ENDED', 'SUPERSEDED'}
FILTERS = (
    ('All jobs', None), ('Queued', QUEUED), ('In progress', IN_PROGRESS),
    ('Finished jobs', FINISHED), ('Completed', COMPLETED), ('Failed', FAILED), ('Cancelled', CANCELLED),
)
DATE_COLUMN = 4
STATUS_LABELS = {
    'DOWNLOADED': 'Completed', 'TIMEOUT': 'Time limit reached',
    'CANCELLATION': 'Cancellation requested', 'SUPERSEDED': 'Continued in another job',
}


class JobDateItem(QTableWidgetItem):
    def __init__(self, when, source):
        super().__init__(when.strftime('%Y-%m-%d %H:%M:%S') if when is not None else '—')
        self.setData(Qt.ItemDataRole.UserRole, when.timestamp() if when is not None else float('-inf'))
        self.setToolTip(translate(source) if source else '')

    def __lt__(self, other):
        return self.data(Qt.ItemDataRole.UserRole) < other.data(Qt.ItemDataRole.UserRole)


def _result_path(record):
    folder = record.get('local_directory')
    if not isinstance(folder, str) or not folder:
        return None
    folder = Path(folder)
    if record.get('kind') == 'esen':
        return result_directory(folder, record)
    return next((path for path in (folder / 'output', folder / 'results') if path.is_dir()), None)


class TrubaJobsWindow(QMainWindow):
    def __init__(self, state_dir, language_manager, parent):
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setObjectName('trubaJobsWindow')
        self.setWindowTitle('TRUBA jobs')
        self.resize(760, 430)
        self.state_dir = state_dir
        self.language_manager = language_manager
        self.records = None

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)
        filter_row = QHBoxLayout()
        label = QLabel('Status')
        filter_row.addWidget(label)
        self.status_filter = CompactComboBox()
        self.status_filter.setFixedHeight(CONTROL_HEIGHT)
        self.status_filter.setAccessibleName('Status')
        label.setBuddy(self.status_filter)
        filter_row.addWidget(self.status_filter)
        filter_row.addStretch()
        layout.addLayout(filter_row)

        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName('TRUBA jobs')
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(CONTROL_HEIGHT)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.sortItems(DATE_COLUMN, Qt.SortOrder.DescendingOrder)
        self.table.setSortingEnabled(True)
        self.table.itemSelectionChanged.connect(self._update_result_button)
        layout.addWidget(self.table)

        actions = QHBoxLayout()
        self.notice = QLabel()
        self.notice.setObjectName('mutedHintLabel')
        actions.addWidget(self.notice, 1)
        self.results_button = QPushButton('Open result folder')
        self.results_button.setObjectName('secondaryActionBtn')
        self.results_button.setFixedHeight(CONTROL_HEIGHT)
        self.results_button.setAutoDefault(False)
        self.results_button.clicked.connect(self._open_results)
        actions.addWidget(self.results_button)
        self.resize_grip = QSizeGrip(central)
        actions.addWidget(self.resize_grip, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(actions)

        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self.refresh)
        self.status_filter.currentIndexChanged.connect(self._render)
        language_manager.changed.connect(self._language_changed)
        self._language_changed()

    def _language_changed(self, *_):
        self.language_manager.localize_tree(self)
        index = max(0, self.status_filter.currentIndex())
        self.status_filter.blockSignals(True)
        self.status_filter.clear()
        self.status_filter.addItems([translate(label) for label, _ in FILTERS])
        self.status_filter.setCurrentIndex(index)
        self.status_filter.blockSignals(False)
        self.status_filter.setFixedWidth(max(100, self.status_filter.sizeHint().width()))
        self.table.setHorizontalHeaderLabels([translate(title) for title in
                                             ('Slurm job ID', 'Analysis', 'Status', 'Time limit', 'Date / Time')])
        self._render()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        records = job_history(self.state_dir)
        if records != self.records:
            self.records = records
            self._render()

    def _render(self):
        _, states = FILTERS[self.status_filter.currentIndex()]
        current = self.table.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole + 1) if current is not None else None
        rows = []
        for path, record in self.records or ():
            state = job_state({'state': record.get('terminal_state') or record.get('state')})
            if state == 'SESSION':
                state = 'RUNNING' if record['state'] == 'session · running' else 'QUEUED'
            if states is None or state in states:
                rows.append((path, record, state))

        self.table.blockSignals(True)
        try:
            self.table.setSortingEnabled(False)
            self.table.clearContents()
            self.table.setRowCount(len(rows))
            selected_item = None
            for row, (path, record, state) in enumerate(rows):
                key = (str(path), record.get('remote_directory'), str(record['job_id']))
                status = translate(STATUS_LABELS.get(state, state.replace('_', ' ').title())) if state else '—'
                values = (str(record['job_id']), translate(job_description(record)), status, job_walltime(record) or '—')
                when, source = job_date(path, record)
                items = [*(QTableWidgetItem(value) for value in values), JobDateItem(when, source)]
                folder = _result_path(record)
                items[0].setData(Qt.ItemDataRole.UserRole, str(folder) if folder is not None else '')
                for column, item in enumerate(items):
                    item.setData(Qt.ItemDataRole.UserRole + 1, key)
                    self.table.setItem(row, column, item)
                items[1].setToolTip(values[1])
                items[2].setToolTip(str(record.get('state') or status))
                if key == selected:
                    selected_item = items[0]
            self.table.setSortingEnabled(True)
            if selected_item is not None:
                self.table.selectRow(selected_item.row())
            else:
                self.table.setCurrentCell(-1, -1)
        finally:
            self.table.blockSignals(False)
        self.notice.setText('' if rows else translate(
            'No matching TRUBA jobs.' if self.records else 'No saved TRUBA jobs.'))
        self._update_result_button()

    def _selected_results(self):
        rows = self.table.selectionModel().selectedRows(0)
        if rows:
            folder = rows[0].data(Qt.ItemDataRole.UserRole)
            if folder and Path(folder).is_dir():
                return folder
        return ''

    def _update_result_button(self):
        self.results_button.setEnabled(bool(self._selected_results()))

    def _open_results(self):
        folder = self._selected_results()
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
