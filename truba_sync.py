"""RustMech's TRUBA session and analysis file synchronization window."""

from datetime import datetime
from pathlib import Path, PurePosixPath
import posixpath
from stat import S_ISDIR, S_ISLNK

from paramiko import SSHException
from PySide6.QtCore import QDir, QEvent, QObject, QSize, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPalette
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileSystemModel, QFrame, QGraphicsColorizeEffect, QGroupBox,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QScrollArea,
    QSplitter, QSizePolicy, QStackedWidget, QStyle,
    QTableWidget, QTableWidgetItem, QToolButton, QToolTip, QTreeView, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from file_dialog import QFileDialog, _style_dialog_buttons
from studio_style import CONTROL_HEIGHT, STUDIO_STYLESHEET
from truba_credentials import state_directory
from truba_desktop import DesktopSessionMonitor, DesktopStatus
from truba_job_list import BackgroundJobSync, job_description, tracked_analysis, unfinished_records
from truba_jobs import validated_remote_path
from truba_remote import analysis_code
from truba_shared_session import DesktopSSHClient
from ui_language import translate


class TrubaSession(QObject):
    connection_changed = Signal(bool)
    status_changed = Signal(object)
    background_updated = Signal(dict, object)
    sync_enabled_changed = Signal(bool)

    def __init__(self, parent, preferences=None):
        super().__init__(parent)
        self.preferences = preferences
        self.sync_enabled = preferences.value("truba/syncEnabled", True, type=bool) if preferences is not None else True
        self.state_dir = state_directory()
        self.status = DesktopStatus()
        self.monitor = DesktopSessionMonitor(self)
        self.monitor.updated.connect(self._status_changed)
        self.sync_worker = None
        self.submitting = False
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(self.sync_background)

    @property
    def connected(self):
        return self.status.session is not None

    def analysis_auth(self):
        return self.status.session

    def set_sync_enabled(self, enabled):
        if enabled == self.sync_enabled:
            return
        self.sync_enabled = enabled
        if self.preferences is not None:
            self.preferences.setValue("truba/syncEnabled", enabled)
        if not enabled and self.sync_worker is not None:
            self.sync_worker.requestInterruption()
        self.sync_enabled_changed.emit(enabled)
        if enabled:
            self.sync_background()

    def start(self):
        self.monitor.start()
        self.timer.start()

    def _status_changed(self, status):
        previous = self.status
        self.status = status
        self.status_changed.emit(status)
        if (status.session, status.other_cluster) != (previous.session, previous.other_cluster):
            self.connection_changed.emit(self.connected)
            self.sync_background()

    def sync_background(self):
        auth = self.analysis_auth()
        if not self.sync_enabled or auth is None or self.sync_worker is not None:
            return
        records = [(path, record) for path, record in unfinished_records(self.state_dir)
                   if tracked_analysis(record) and record.get("submission_attempted")
                   and not (self.submitting and record.get("state") == "submitting")
                   and record.get("username") == auth.username]
        if records:
            self.sync_worker = BackgroundJobSync(records, auth, self)
            self.sync_worker.updated.connect(self.background_updated)
            self.sync_worker.finished.connect(self._sync_finished)
            self.sync_worker.start()

    def _sync_finished(self):
        self.sync_worker.deleteLater()
        self.sync_worker = None

    def shutdown(self):
        self.timer.stop()
        self.monitor.stop()
        if self.sync_worker is not None:
            self.sync_worker.requestInterruption()
            self.sync_worker.wait()


class RemoteFileListing(QThread):
    def __init__(self, auth, folder, parent, *, browse=False):
        super().__init__(parent)
        self.auth = auth
        self.folder = folder
        self.browse = browse
        self.files = None

    def run(self):
        try:
            if self.browse:
                path = PurePosixPath(self.folder)
                if path.root != "/" or ".." in path.parts or "\0" in self.folder:
                    return
                folder = str(path)
            else:
                folder = validated_remote_path(self.folder, self.auth.username)
            with DesktopSSHClient(self.auth).open_sftp() as sftp:
                entries = sftp.listdir_attr(folder)
                self.files = sorted(
                    ((entry.filename, self._is_directory(sftp, folder, entry)) for entry in entries
                     if entry.filename not in (".", "..") and "/" not in entry.filename),
                    key=lambda item: (not item[1], item[0].casefold()),
                )
        except (OSError, ValueError, RuntimeError, EOFError, SSHException):
            pass

    @staticmethod
    def _is_directory(sftp, folder, entry):
        mode = entry.st_mode or 0
        if S_ISLNK(mode):
            try:
                mode = sftp.stat(str(PurePosixPath(folder) / entry.filename)).st_mode or 0
            except OSError:
                return False
        return S_ISDIR(mode)


def _folder_button(icon, label, action):
    button = QToolButton()
    button.setIcon(button.style().standardIcon(icon))
    button.setIconSize(QSize(16, 16))
    button.setFixedWidth(30)
    button.setToolTip(label)
    button.setAccessibleName(label)
    if action is not None:
        button.clicked.connect(action)
    return button


class LocalFolderView(QTreeView):
    def __init__(self, title):
        super().__init__(headerHidden=True)
        self.setProperty("preserveItemText", True)
        self.setAccessibleName(title)
        self.file_model = QFileSystemModel(self)
        self.file_model.setReadOnly(True)
        self.file_model.setFilter(QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot | QDir.Filter.Hidden)
        self.activated.connect(self._open_file)

    def show_folder(self, folder):
        if not folder or not Path(folder).is_dir():
            self.setModel(None)
            return
        if self.model() is None:
            self.setModel(self.file_model)
            for column in range(1, self.file_model.columnCount()):
                self.hideColumn(column)
        self.setRootIndex(self.file_model.setRootPath(folder))

    def _open_file(self, index):
        info = self.file_model.fileInfo(index)
        if info.isFile():
            QDesktopServices.openUrl(QUrl.fromLocalFile(info.absoluteFilePath()))


class FolderPath(QStackedWidget):
    folder_clicked = Signal(str)

    def __init__(self, title):
        super().__init__()
        self.folder = ""
        self.editor = QLineEdit()
        self.editor.setAccessibleName(title)
        self.editor.installEventFilter(self)
        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setObjectName("syncFolderPath")
        self.scroll.setAccessibleName(title)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().installEventFilter(self)
        self.scroll.setStyleSheet("""
            QScrollArea#syncFolderPath { background: palette(base); border: 1px solid #A6B8CA; border-radius: 4px; }
            QToolButton#syncFolderPart {
                background: transparent; border: none; padding: 0; margin: 0;
                color: #212121; text-decoration: none;
            }
            QToolButton#syncFolderPart:focus { color: #555555; }
            QLabel { color: #212121; }
        """)
        self.crumbs = QWidget()
        # Keep Windows text antialiasing from drawing colored edges on folder names.
        grayscale = QGraphicsColorizeEffect(self.crumbs)
        grayscale.setColor(QColor("#000000"))
        self.crumbs.setGraphicsEffect(grayscale)
        self.crumbs.setBackgroundRole(QPalette.ColorRole.Base)
        self.crumbs.setAutoFillBackground(True)
        self.parts = QHBoxLayout(self.crumbs)
        self.parts.setContentsMargins(2, 0, 2, 0)
        self.parts.setSpacing(0)
        self.parts.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.scroll.setWidget(self.crumbs)
        scrollbar = self.scroll.horizontalScrollBar()
        scrollbar.rangeChanged.connect(lambda _minimum, maximum: scrollbar.setValue(maximum))
        self.addWidget(self.scroll)
        self.addWidget(self.editor)
        self.setCurrentWidget(self.editor)
        self.setFixedHeight(25)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def show_folder(self, folder, path_type=Path):
        if folder == self.folder:
            return
        self.folder = folder
        self.editor.setText(folder)
        self.editor.setModified(False)
        self.setToolTip(folder)
        while self.parts.count():
            widget = self.parts.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        parts = path_type(folder).parts if folder else ()
        for index, part in enumerate(parts):
            if index and parts[index - 1] != "/":
                separator = QLabel("\\", self.crumbs)
                separator.ensurePolished()
                separator.setFixedWidth(separator.fontMetrics().horizontalAdvance(separator.text()))
                self.parts.addWidget(separator)
            name = part
            if part == "/":
                name = "\\"
            elif index == 0 and len(parts) > 1:
                name = part.removesuffix("\\")
            target = str(path_type(*parts[:index + 1]))
            crumb = QToolButton(self.crumbs)
            crumb.setObjectName("syncFolderPart")
            crumb.setProperty("preserveLabelText", True)
            crumb.setText(name.replace("&", "&&"))
            crumb.setAccessibleName(name)
            crumb.setToolTip(target)
            crumb.setAutoRaise(True)
            crumb.setCursor(Qt.CursorShape.PointingHandCursor)
            crumb.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            crumb.installEventFilter(self)
            crumb.ensurePolished()
            crumb.setFixedSize(crumb.fontMetrics().horizontalAdvance(name), 17)
            if index == len(parts) - 1:
                crumb.clicked.connect(self.edit_path)
            else:
                crumb.clicked.connect(lambda checked=False, target=target: self.folder_clicked.emit(target))
            self.parts.addWidget(crumb)
        self.setCurrentWidget(self.scroll if parts else self.editor)

    def edit_path(self):
        self.setCurrentWidget(self.editor)
        self.editor.setFocus()
        if not self.editor.isModified():
            self.editor.selectAll()

    def finish_edit(self):
        self.editor.setText(self.folder)
        self.editor.setModified(False)
        if self.parts.count():
            self.setCurrentWidget(self.scroll)
            self.parts.itemAt(self.parts.count() - 1).widget().setFocus()

    def _leave_editor(self):
        if self.parts.count() and not self.editor.hasFocus():
            self.setCurrentWidget(self.scroll)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and watched is self.scroll.viewport():
            scrollbar = self.scroll.horizontalScrollBar()
            if scrollbar.maximum():
                pixels = event.pixelDelta()
                angles = event.angleDelta()
                delta = pixels.x() or pixels.y() or round((angles.x() or angles.y()) * scrollbar.singleStep() / 120)
                scrollbar.setValue(scrollbar.value() - delta)
                return True
        if event.type() == QEvent.Type.FocusIn and isinstance(watched, QToolButton):
            self.scroll.ensureWidgetVisible(watched, 0, 0)
        if watched is not self.editor:
            return super().eventFilter(watched, event)
        if event.type() == QEvent.Type.FocusOut and self.parts.count():
            QTimer.singleShot(0, self, self._leave_editor)
        elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and self.parts.count():
            self.finish_edit()
            return True
        return super().eventFilter(watched, event)


class RemoteFolderView(QTreeWidget):
    folder_activated = Signal(str)
    folder_loaded = Signal(bool)

    def __init__(self):
        super().__init__(headerHidden=True, rootIsDecorated=False)
        self.setProperty("preserveItemText", True)
        self.setAccessibleName("TRUBA files")
        self.request = None
        self.worker = None
        self.status = ""
        self.itemActivated.connect(self._activate_item)

    def show_folder(self, auth, folder, *, browse=False, reload=False):
        request = (auth, folder, browse) if auth and folder else None
        if request == self.request and not reload:
            return
        self.request = request
        self.folder_loaded.emit(False)
        if request:
            self._show_status("Loading TRUBA files…")
        elif auth:
            self._show_status("Enter a TRUBA folder path.")
        else:
            self._show_status("Connect in TRUBA.")
        self._start_listing()

    def _show_status(self, status):
        self.clear()
        self.status = status
        item = QTreeWidgetItem([translate(status)])
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addTopLevelItem(item)

    def retranslate_status(self):
        if self.status:
            self.topLevelItem(0).setText(0, translate(self.status))

    def _start_listing(self):
        if self.request is None or self.worker is not None:
            return
        auth, folder, browse = self.request
        self.worker = RemoteFileListing(auth, folder, self, browse=browse)
        self.worker.finished.connect(self._listing_finished)
        self.worker.start()

    def _listing_finished(self):
        worker, self.worker = self.worker, None
        if (worker.auth, worker.folder, worker.browse) != self.request:
            self._start_listing()
        elif worker.files is None:
            self._show_status("TRUBA files could not be listed.")
        else:
            if worker.files:
                self.clear()
                self.status = ""
                style = self.style()
                folder_icon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
                file_icon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
                items = []
                for name, directory in worker.files:
                    item = QTreeWidgetItem([name])
                    item.setIcon(0, folder_icon if directory else file_icon)
                    if directory:
                        item.setData(0, Qt.ItemDataRole.UserRole, str(PurePosixPath(worker.folder) / name))
                    items.append(item)
                self.addTopLevelItems(items)
            else:
                self._show_status("Folder is empty.")
            self.folder_loaded.emit(True)
        worker.deleteLater()

    def _activate_item(self, item, _column):
        folder = item.data(0, Qt.ItemDataRole.UserRole)
        if folder:
            self.folder_activated.emit(folder)

    def shutdown(self):
        if self.worker is not None:
            self.worker.finished.disconnect(self._listing_finished)
            self.worker.wait()


class TrubaFolderDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("trubaFolderDialog")
        self.setWindowTitle("Choose TRUBA folder")
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.resize(520, 380)
        self.auth = None
        self.folder = ""
        layout = QVBoxLayout(self)
        address = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setAccessibleName("TRUBA folder path")
        self.path.returnPressed.connect(lambda: self._browse(self.path.text()))
        address.addWidget(self.path)
        self.up_button = _folder_button(
            QStyle.StandardPixmap.SP_FileDialogToParent, "Parent folder",
            lambda: self._browse(str(PurePosixPath(self.folder).parent)),
        )
        address.addWidget(self.up_button)
        layout.addLayout(address)
        self.view = RemoteFolderView()
        self.view.folder_activated.connect(self._browse)
        layout.addWidget(self.view)

        self.actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.select_button = self.actions.addButton("Select folder", QDialogButtonBox.ButtonRole.AcceptRole)
        self.view.folder_loaded.connect(
            lambda loaded: self.select_button.setEnabled(loaded and self.path.text() == self.folder),
        )
        self.path.textEdited.connect(lambda: self.select_button.setEnabled(False))
        self.actions.accepted.connect(self.accept)
        self.actions.rejected.connect(self.reject)
        for button in self.actions.buttons():
            button.setAutoDefault(False)
        layout.addWidget(self.actions)

    def _browse(self, folder):
        self.folder = folder
        self.path.setText(folder)
        parent = str(PurePosixPath(folder).parent)
        self.up_button.setEnabled(parent.startswith("/") and parent != folder)
        self.view.show_folder(self.auth, folder, browse=True, reload=True)

    def choose(self, auth, folder):
        self.auth = auth
        self._browse(folder)
        return self.folder if self.exec() == QDialog.DialogCode.Accepted else ""


class TrubaSyncWindow(QDialog):
    def __init__(self, session, language_manager, parent=None):
        super().__init__(parent)
        self.session = session
        self.language_manager = language_manager
        self.records = []
        self.selected = None
        self.input_folder = ""
        self.output_folder = ""
        self.remote_folder = None
        self.folder_dialog = TrubaFolderDialog(self)
        self.setObjectName("trubaSyncWindow")
        self.setWindowTitle("SYNC")
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.setStyleSheet(STUDIO_STYLESHEET)
        self.resize(950, 525)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(7)

        columns = QSplitter(Qt.Orientation.Horizontal)
        columns.setObjectName("syncFileColumns")
        columns.setChildrenCollapsible(False)
        columns.setHandleWidth(7)
        self.inputs = LocalFolderView("Local inputs")
        self.outputs = LocalFolderView("Local outputs")
        self.remote = RemoteFolderView()
        self.remote.folder_activated.connect(self._set_remote_folder)
        self.input_path, self.input_button = self._add_column(
            columns, "Local inputs", self.inputs, "Open local inputs folder",
            chooser=("input_folder", "Choose local inputs folder"),
        )
        self.remote_path, self.remote_button = self._add_column(
            columns, "TRUBA files", self.remote, "Choose TRUBA folder", self._choose_remote_folder,
        )
        self.output_path, self.output_button = self._add_column(
            columns, "Local outputs", self.outputs, "Open local outputs folder",
            chooser=("output_folder", "Choose local outputs folder"),
        )
        self.input_path.editor.returnPressed.connect(lambda: self._apply_local_path("input_folder", self.input_path))
        self.input_path.folder_clicked.connect(lambda folder: self._apply_local_path("input_folder", self.input_path, folder))
        self.remote_path.editor.returnPressed.connect(self._apply_remote_path)
        self.remote_path.folder_clicked.connect(self._set_remote_folder)
        self.output_path.editor.returnPressed.connect(lambda: self._apply_local_path("output_folder", self.output_path))
        self.output_path.folder_clicked.connect(lambda folder: self._apply_local_path("output_folder", self.output_path, folder))
        columns.setSizes([275, 370, 275])

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setObjectName("syncFilesAndJobs")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(7)
        splitter.addWidget(columns)
        jobs = QGroupBox("RustMech analyses")
        jobs_layout = QVBoxLayout(jobs)
        self.job_table = QTableWidget(0, 5)
        self.job_table.verticalHeader().hide()
        self.job_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.job_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.job_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = self.job_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.job_table.currentCellChanged.connect(lambda row, *_: self._select(row))
        self.job_table.cellActivated.connect(lambda row, _column: self._select(row, reset_folders=True))
        jobs_layout.addWidget(self.job_table)
        splitter.addWidget(jobs)
        splitter.setSizes([290, 170])
        layout.addWidget(splitter)

        actions = QHBoxLayout()
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("mutedHintLabel")
        actions.addWidget(self.hint, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("secondaryActionBtn")
        self.refresh_button.setAutoDefault(False)
        self.refresh_button.clicked.connect(self._refresh_files)
        self.sync_toggle = QPushButton()
        self.sync_toggle.setObjectName("trubaSyncToggle")
        self.sync_toggle.setCheckable(True)
        self.sync_toggle.setAutoDefault(False)
        self.sync_toggle.toggled.connect(session.set_sync_enabled)
        for button in (self.refresh_button, self.sync_toggle):
            button.setFixedHeight(CONTROL_HEIGHT)
            button.setProperty("managesLocalizedWidth", True)
        actions.addWidget(self.sync_toggle)
        actions.addWidget(self.refresh_button)
        layout.addLayout(actions)

        self.timer = QTimer(self, interval=1500)
        self.timer.timeout.connect(self.refresh)
        session.connection_changed.connect(self._connection_changed)
        session.sync_enabled_changed.connect(self._update_sync_controls)
        language_manager.changed.connect(self._language_changed)
        self._language_changed()

    def _add_column(self, splitter, title, view, button_label, open_folder=None, *, chooser=None):
        card = QFrame()
        card.setObjectName("syncFileCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(5)
        heading = QLabel(title)
        heading.setObjectName("syncRemoteHeading" if chooser is None else "syncLocalHeading")
        heading.setFixedHeight(25)
        layout.addWidget(heading)
        path = FolderPath(title)
        button = _folder_button(QStyle.StandardPixmap.SP_DirOpenIcon, button_label, open_folder)
        button.setIcon(QIcon(str(Path(__file__).resolve().parent / "assets" / "ui" / "folder.svg")))
        button.setFixedSize(25, 25)
        button.setObjectName("syncAddressButton")
        address = QHBoxLayout()
        address.setSpacing(3)
        address.addWidget(path, 1)
        if chooser:
            attribute, label = chooser
            menu = QMenu(button)
            choose = menu.addAction(label, lambda: self._choose_local_folder(attribute, path, label, button.icon()))
            button.clicked.connect(lambda: self._open_local_folder(path, choose))
            button.setToolTip("Open in File Explorer. Right-click to choose a folder.")
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda pos: menu.popup(button.mapToGlobal(pos)))
        address.addWidget(button)
        layout.addLayout(address)
        layout.addWidget(view)
        splitter.addWidget(card)
        return path, button

    def _language_changed(self, *_):
        self.language_manager.localize_tree(self)
        self.job_table.setHorizontalHeaderLabels([translate(title) for title in
                                                  ("Analysis code", "Slurm job ID", "Analysis", "Status", "Date / Time")])
        self.job_table.horizontalHeaderItem(4).setToolTip(translate("Date modified"))
        self.remote.retranslate_status()
        self.folder_dialog.view.retranslate_status()
        _style_dialog_buttons(self.folder_dialog.actions)
        for path in (self.input_path, self.remote_path, self.output_path):
            path.editor.setAccessibleDescription(translate("Enter a folder path. Use .. for the parent folder."))
        for button in (self.input_button, self.output_button):
            button.setAccessibleDescription(button.toolTip())
        self._update_remote_button(self.session.analysis_auth())
        self._update_sync_controls()

    def _update_sync_controls(self):
        enabled = self.session.sync_enabled
        self.sync_toggle.setChecked(enabled)
        self.sync_toggle.setText("SYNC ON" if enabled else "SYNC OFF")
        self.sync_toggle.setAccessibleName(translate("Automatic result downloads"))
        self.sync_toggle.setToolTip(translate(
            "Pause automatic result downloads" if enabled else "Resume automatic result downloads",
        ))
        width = max(self.refresh_button.sizeHint().width(), self.sync_toggle.sizeHint().width())
        self.refresh_button.setFixedWidth(width)
        self.sync_toggle.setFixedWidth(width)
        self._update_hint()

    def _update_hint(self):
        if not self.session.sync_enabled:
            text = "Automatic result downloads are paused."
        elif not self.records:
            text = "No saved TRUBA jobs."
        elif not self.session.connected:
            text = "Connect in TRUBA to download completed results."
        else:
            text = "Completed results download to each analysis folder."
        self.hint.setText(translate(text))

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self._refresh_files()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        records = unfinished_records(self.session.state_dir, include_background_history=True,
                                     include_analysis_history=True)
        records = [(path, record, self._modified(path)) for path, record in records
                   if isinstance(record.get("local_directory"), str) and record["local_directory"]
                   and record.get("kind") != "rustmech_session"]
        records.sort(key=lambda item: item[2], reverse=True)
        if records == self.records:
            return
        current = next((row for row, (path, _, _) in enumerate(records) if path == self.selected),
                       0 if records else -1)
        self.records = records
        self.job_table.blockSignals(True)
        try:
            self.job_table.setRowCount(len(records))
            for row, (_, record, modified) in enumerate(records):
                date = "—"
                if modified:
                    date = datetime.fromtimestamp(modified // 1_000_000_000).strftime("%Y-%m-%d %H:%M:%S")
                values = (analysis_code(record) or "—", str(record.get("job_id") or "—"),
                          job_description(record), str(record.get("state") or "—"), date)
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    self.job_table.setItem(row, column, item)
            self.job_table.setCurrentCell(current, 0)
        finally:
            self.job_table.blockSignals(False)
        self._select(current)
        self._update_hint()

    @staticmethod
    def _modified(path):
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    def _select(self, row, *, reload=False, reset_folders=False):
        selection = self.records[row][:2] if 0 <= row < len(self.records) else (None, {})
        if reset_folders or selection[0] != self.selected:
            self.input_folder = self.output_folder = ""
            self.remote_folder = None
        self.selected, record = selection
        self._show_local_files(record.get("local_directory", ""))
        auth = self.session.analysis_auth()
        self._update_remote_button(auth)
        folder = record.get("remote_directory")
        folder = folder if isinstance(folder, str) else ""
        browse = False
        if auth and self.remote_folder and auth.username == self.remote_folder[0]:
            _, folder = self.remote_folder
            browse = True
        elif auth and not folder:
            folder = f"/arf/scratch/{auth.username}"
            browse = True
        elif auth and auth.username != record.get("username"):
            auth = None
        self.remote_path.show_folder(folder, PurePosixPath)
        self.remote.show_folder(auth, folder, browse=browse, reload=reload)

    def _show_local_files(self, directory):
        output = self.output_folder
        if not output and directory:
            root = Path(directory)
            output = next((str(path) for path in (root / "output", root / "results") if path.is_dir()), "")
        for path, view, folder in ((self.input_path, self.inputs, self.input_folder or directory),
                                   (self.output_path, self.outputs, output)):
            path.show_folder(folder)
            view.show_folder(folder)

    def _choose_local_folder(self, attribute, path, title, icon):
        chosen = QFileDialog.getExistingDirectory(
            self, title, path.folder or self.input_path.folder, window_icon=icon,
        )
        if chosen:
            setattr(self, attribute, chosen)
            self._select(self.job_table.currentRow())
            path.finish_edit()

    @staticmethod
    def _open_local_folder(path, choose):
        folder = path.folder
        if not folder or not Path(folder).is_dir():
            choose.trigger()
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
            QToolTip.showText(path.mapToGlobal(path.rect().bottomLeft()),
                              translate("Enter an existing local folder path."), path)

    def _apply_local_path(self, attribute, path, target=None):
        text = path.editor.text() if target is None else target
        try:
            if not text:
                raise ValueError
            folder = Path(text).expanduser()
            if not folder.is_absolute() and not path.folder:
                raise ValueError
            folder = (Path(path.folder) / folder).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError
        except (OSError, RuntimeError, ValueError):
            QToolTip.showText(path.mapToGlobal(path.rect().bottomLeft()),
                              translate("Enter an existing local folder path."), path)
            return
        setattr(self, attribute, str(folder))
        self._select(self.job_table.currentRow())
        path.finish_edit()

    def _update_remote_button(self, auth):
        self.remote_button.setEnabled(auth is not None)
        self.remote_path.setEnabled(auth is not None)
        self.remote_button.setToolTip(translate("Choose TRUBA folder" if auth else "Connect in TRUBA."))

    def _apply_remote_path(self):
        auth = self.session.analysis_auth()
        text = self.remote_path.editor.text()
        if auth is None or not text or "\0" in text:
            return
        folder = PurePosixPath(text)
        if not folder.is_absolute():
            base = self.remote.request[1] if self.remote.request else f"/arf/scratch/{auth.username}"
            folder = PurePosixPath(base) / folder
        self._set_remote_folder(posixpath.normpath(str(folder)))
        self.remote_path.finish_edit()

    def _choose_remote_folder(self):
        auth = self.session.analysis_auth()
        if auth is None:
            return
        start = self.remote.request[1] if self.remote.request else f"/arf/scratch/{auth.username}"
        self.folder_dialog.setWindowIcon(self.remote_button.icon())
        folder = self.folder_dialog.choose(auth, start)
        if folder and self.session.analysis_auth() == auth:
            self._set_remote_folder(folder)

    def _set_remote_folder(self, folder):
        auth = self.session.analysis_auth()
        if auth is not None:
            self.remote_folder = (auth.username, folder)
            self._select(self.job_table.currentRow())

    def _refresh_files(self):
        self.refresh()
        self._select(self.job_table.currentRow(), reload=True)
        self.session.sync_background()

    def _connection_changed(self, *_):
        if self.folder_dialog.isVisible():
            self.folder_dialog.reject()
            self.folder_dialog.view.show_folder(None, "")
        if self.isVisible():
            self._select(self.job_table.currentRow())
            self._update_hint()

    def shutdown(self):
        self.timer.stop()
        self.folder_dialog.reject()
        self.folder_dialog.view.shutdown()
        self.remote.shutdown()
