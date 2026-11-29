"""Molecular dynamics preparation and execution window."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from math import cbrt, isclose, prod
from pathlib import Path
import re

from PySide6.QtCore import QEvent, QRect, QSettings, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLayout, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStyle, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from app_settings import PERIODIC_TABLE_FAMILY_COLORS, periodic_table_font_size, show_application_settings
from esen_elements import AlloyElements, MeamElementOrder
import esen_jobs as jobs
import esen_md as md
import esen_md_suite as md_suite
from esen_md_project import MdProject, load_md_project, resolve_md_path, save_md_project, store_md_path
from esen_meam_catalog import (
    LAMMPS_MEAM, POSTECH_MEAM, download_meam_source, load_nist_catalog, load_openkim_catalog, matching_sources,
)
from file_dialog import QFileDialog
from studio_style import (
    ActionFlowLayout, CompactComboBox, CompactDoubleSpinBox, CompactSpinBox, CONTROL_HEIGHT,
    STUDIO_STYLESHEET, configure_form, field_label, stepper_with_unit,
)
from ui_language import translate


WORKSPACE_TITLE = "Molecular Dynamics"
DEFAULT_MD_PROJECT = MdProject()
ACTIVE_TRUBA_STATES = frozenset({"Submitting", "Submitted", "Queued", "Running", "Cancellation requested"})
PANEL_PADDING = 7

ESEN_STYLE = """
QDialog#esenWorkspace { background: #F5F5F3; }
QFrame[esenCard="true"] { background: #FCFCFB; border: 1px solid #D5DBE2; border-radius: 7px; }
QFrame[esenCard="paper"] { background: #FFFFFF; border: 1px solid #D5DBE2; border-radius: 7px; }
#esenSection, QFrame#esenSourceHeader { background: #E5ECF4; border: 1px solid #D5DBE2; border-radius: 5px; }
#esenSection { color: #0F172A; font-size: 13px; padding: 0 5px; }
#esenSourceTitle { color: #0F172A; font-size: 13px; }
QFrame#esenSourceHeader[collapsed="true"] { background: transparent; border-color: transparent; }
QFrame[esenCard="sourceCollapsed"] { background: #DCEBFA; border: 1px solid #B9CFE8; border-radius: 7px; }
#esenWorkspace QPlainTextEdit, #esenWorkspace QListWidget {
    background: #FFFFFF; border: 1px solid #DCE3EC; border-radius: 3px;
}
#esenWorkspace QPlainTextEdit { font-family: Consolas; font-size: 12px; }
#esenFieldLabel { color: #475569; font-size: 11px; }
#esenWorkspace QPushButton { padding: 0 7px; }
#esenWorkspace QPushButton#mdFileIcon { padding: 0; }
QToolButton#meamOrderButton { padding: 0; }
QToolButton#meamOrderButton::menu-indicator { image: none; width: 0; height: 0; }
QFrame#meamOrderField { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; }
#mdCompositionDivider, #mdSettingsDivider { background: #D5DBE2; border: none; }
#mdPeriodicTable QToolButton { padding: 0; min-height: -1px; max-height: -1px; }
#mdPeriodicTable QToolButton[elementFamily]::menu-indicator { image: none; width: 0; height: 0; }
#mdPeriodicTable QToolButton[elementFamily]:checked { background: #1E40AF; color: #FFFFFF; border-color: #1E3A8A; }
#mdPeriodicTable QToolButton[elementFamily]:hover, #mdPeriodicTable QToolButton[elementFamily]:focus { border-color: #2563EB; }
#mdPeriodicTable QToolButton[elementFamily]:pressed { background: #93C5FD; }
#mdPeriodicTable QToolButton[elementFamily]:checked:pressed { background: #1E3A8A; }
#mdPeriodicFamilyColors:checked { background: #DBEAFE; border-color: #2563EB; }
#esenRun { color: #FFFFFF; background: #285EA6; }
#esenRun:hover { background: #245692; }
#esenRun:focus { border-color: #0F172A; }
#esenRun:pressed { background: #1E477C; }
#esenRun:disabled { background: #EBEBEB; color: #808080; border-color: #D6D6D6; }
"""


def panel(title="", *, paper=False, scrollable=False, header_action=None):
    card = QFrame()
    card.setProperty("esenCard", "paper" if paper else "true")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING)
    layout.setSpacing(5)
    if title:
        header = QLabel(title)
        header.setObjectName("esenSection")
        header.setFixedHeight(CONTROL_HEIGHT)
        if header_action is None:
            layout.addWidget(header)
        else:
            header_row = QHBoxLayout()
            header_row.setSpacing(4)
            header_row.addWidget(header, 1)
            header_row.addWidget(header_action)
            layout.addLayout(header_row)
    if scrollable:
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(card)
        return scroll, layout
    return card, layout


def command(text, slot=None, *, role="", hint=""):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setDefault(False)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.setProperty("managesLocalizedWidth", True)
    button.setFixedHeight(CONTROL_HEIGHT)
    if role:
        button.setObjectName(role)
    if hint:
        button.setToolTip(hint)
    if slot is not None:
        button.clicked.connect(slot)
    return button


def md_file_command(name, icon, slot=None, *, hint=""):
    button = command("", slot, role="mdFileIcon", hint=hint or name)
    button.setAccessibleName(name)
    button.setIcon(icon)
    button.setIconSize(QSize(16, 16))
    button.setFixedWidth(CONTROL_HEIGHT + 7)
    return button


def button_row(*buttons):
    layout = ActionFlowLayout(equal_width=True)
    for button in buttons:
        layout.addWidget(button)
    return layout


def compact_combo(options):
    box = CompactComboBox()
    for label, value in options:
        box.addItem(label, value)
    return box


def code_view(name):
    edit = QPlainTextEdit()
    edit.setReadOnly(True)
    edit.setAccessibleName(name)
    edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return edit


def source_header_icon(path, size):
    icon = QIcon()
    for mode, color in ((QIcon.Mode.Normal, "#315B87"), (QIcon.Mode.Selected, "#2563EB")):
        pixmap = QPixmap(size * 2, size * 2)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(color), 1.3, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)
        icon.addPixmap(pixmap, mode)
    return icon


def open_source_icon():
    path = QPainterPath()
    path.moveTo(6, 4)
    path.lineTo(2, 4)
    path.lineTo(2, 12)
    path.lineTo(10, 12)
    path.lineTo(10, 8)
    path.moveTo(6, 8)
    path.lineTo(12, 2)
    path.lineTo(8, 2)
    path.moveTo(12, 2)
    path.lineTo(12, 6)
    return source_header_icon(path, 14)


def source_toggle_icon(points_down):
    chevron = QPainterPath()
    points = ((1, 2.5), (4, 5.5), (7, 2.5)) if points_down else ((2.5, 1), (5.5, 4), (2.5, 7))
    chevron.moveTo(*points[0])
    chevron.lineTo(*points[1])
    chevron.lineTo(*points[2])
    return source_header_icon(chevron, 8)


class SourceHeaderAction(QPushButton):
    def __init__(self, icon_size):
        super().__init__()
        self.setAutoDefault(False)
        self.setIconSize(QSize(icon_size, icon_size))
        self.setFixedSize(21, CONTROL_HEIGHT - 4)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        target = QRect(0, 0, self.iconSize().width(), self.iconSize().height())
        target.moveCenter(self.rect().center())
        mode = QIcon.Mode.Selected if self.hasFocus() else QIcon.Mode.Normal
        if not self.isEnabled():
            mode = QIcon.Mode.Disabled
        with QPainter(self) as painter:
            self.icon().paint(painter, target, Qt.AlignmentFlag.AlignCenter, mode)


class VerticalSourceLabel(QLabel):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.translate(0, self.height())
            painter.rotate(-90)
            painter.drawText(QRect(0, 0, self.height(), self.width()), Qt.AlignmentFlag.AlignCenter, self.text())

    def sizeHint(self):
        return super().sizeHint().transposed()

    def minimumSizeHint(self):
        return self.sizeHint()


class MeamSourceCard(QFrame):
    def __init__(self, title, open_source, status_row, entries):
        super().__init__()
        self.title = title
        self.header = QFrame()
        self.header.setObjectName("esenSourceHeader")
        self.header.setFixedHeight(CONTROL_HEIGHT)
        self.heading = QLabel(title)
        self.heading.setObjectName("esenSourceTitle")
        self.vertical_title = VerticalSourceLabel(title)
        self.toggle = SourceHeaderAction(8)
        heading_row = QHBoxLayout(self.header)
        heading_row.setContentsMargins(1, 1, 1, 1)
        heading_row.setSpacing(0)
        heading_row.addWidget(self.toggle)
        heading_row.addWidget(self.heading, 1)
        heading_row.addWidget(open_source)

        layout = QVBoxLayout(self)
        layout.setSpacing(5)
        layout.addWidget(self.header)
        details = QWidget()
        body = QVBoxLayout(details)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(5)
        body.addLayout(status_row)
        body.addWidget(entries, 1)
        layout.addWidget(details, 1)
        layout.addWidget(self.vertical_title, 1)
        self.expanded_widgets = (self.heading, open_source, details)
        self.collapsed = False

    def set_collapsed(self, collapsed):
        self.collapsed = collapsed
        self.setProperty("esenCard", "sourceCollapsed" if collapsed else "paper")
        self.style().unpolish(self)
        self.style().polish(self)
        self.header.setProperty("collapsed", collapsed)
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)
        for widget in self.expanded_widgets:
            widget.setVisible(not collapsed)
        self.vertical_title.setVisible(collapsed)
        padding = 5 if collapsed else PANEL_PADDING
        self.layout().setContentsMargins(padding, PANEL_PADDING, padding, PANEL_PADDING)
        if collapsed:
            self.setFixedWidth(CONTROL_HEIGHT + 2 * (padding + self.frameWidth()))
        else:
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
        self.toggle.setIcon(source_toggle_icon(points_down=collapsed))
        self.localize_toggle()
        self.updateGeometry()

    def localize_toggle(self):
        action = translate("Expand {source}" if self.collapsed else "Collapse {source}").format(source=self.title)
        self.toggle.setAccessibleName(action)
        self.toggle.setToolTip(action)


class MeamSourceRow(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("esenMdPotentialSources")
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(7)

    def event(self, event):
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Show):
            self.balance_columns()
        return super().event(event)

    def resizeEvent(self, event):
        self.balance_columns()
        super().resizeEvent(event)

    def balance_columns(self):
        grid = self.layout()
        cards = [grid.itemAt(i).widget() for i in range(grid.count())]
        expanded = [card for card in cards if not card.collapsed]
        width = max((card.minimumSizeHint().width() for card in expanded), default=0)
        for column, card in enumerate(cards):
            grid.setColumnMinimumWidth(column, card.maximumWidth() if card.collapsed else width)
            grid.setColumnStretch(column, int(not card.collapsed))
        grid.setColumnStretch(len(cards), int(not expanded))
        fixed = sum(card.maximumWidth() for card in cards if card.collapsed)
        spacing = grid.horizontalSpacing() * max(0, len(cards) - 1)
        padding = (self.width() - fixed - spacing) % len(expanded) if expanded else 0
        if grid.contentsMargins().right() != padding:
            grid.setContentsMargins(0, 0, padding, 0)


class EsenWorkspace(QDialog):
    # The class and object names are part of the saved window-state key.
    def __init__(self, truba, parent=None, *, history=None, standalone=False):
        super().__init__(parent)
        self.setObjectName("esenWorkspace")
        self.setWindowTitle(WORKSPACE_TITLE)
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint)
        self.setStyleSheet(STUDIO_STYLESHEET + ESEN_STYLE)
        self.resize(1520, 920)
        self.truba = truba
        self.standalone = standalone
        self.history_root = history if history is not None else jobs.jobs_directory()
        self.preferences = QSettings("RustMech", "RustMech")
        self.md_default_plans_root = self.history_root.parent / "md-preparations"
        saved_folder = self.preferences.value("esen/md/projectFolder", "", type=str)
        self.md_project_folder = None
        self.md_project_dirty = False
        saved_aliases = self.preferences.value("esen/md/meamAliases", {})
        self.md_aliases = saved_aliases if isinstance(saved_aliases, dict) else {}
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="md")
        self.md_task = None
        self.md_prepared = None
        self.md_download_task = None
        self.md_catalog_task = None
        self.md_nist_sources = None
        self.md_catalog_failed = False
        self.md_openkim_task = None
        self.md_openkim_elements = frozenset()
        self.md_openkim_sources = ()
        self.md_openkim_failures = 0
        self.remote_task = None
        self.md_local_task = None
        self.md_local_output = None
        self._active_truba_jobs = {}
        self._disposed = False

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("esenWorkspaceTabs")
        self.tabs.tabBar().setExpanding(False)
        if standalone:
            corner = QWidget()
            actions = QHBoxLayout(corner)
            actions.setContentsMargins(0, 0, 0, 0)
            actions.setSpacing(4)
            hpc = command("HPC", self._open_truba_connection,
                          hint="Open the Connection tab in the TRUBA application")
            settings = command("Settings", lambda: show_application_settings(
                self, self.preferences, on_periodic_colors_changed=self.md_elements.set_family_colors_enabled,
                on_periodic_font_changed=self.md_elements.set_symbol_font_size,
            ))
            actions.addWidget(hpc)
            actions.addWidget(settings)
            self.tabs.setCornerWidget(corner)
        shell.addWidget(self.tabs)
        self.tabs.addTab(self._build_md(), WORKSPACE_TITLE)
        self.tabs.addTab(self._build_md_run(), "MD Tests and Run")

        self.md_save_timer = QTimer(self)
        self.md_save_timer.setSingleShot(True)
        self.md_save_timer.setInterval(250)
        self.md_save_timer.timeout.connect(self._save_md_project)
        if saved_folder:
            self._open_md_project(Path(saved_folder))
        self.md_elements.changed.connect(self._schedule_md_project_save)
        self.md_crystal.currentIndexChanged.connect(self._schedule_md_project_save)
        self.md_order.textChanged.connect(self._save_md_order)
        for field in self._md_project_number_fields():
            field.valueChanged.connect(self._schedule_md_project_save)

        language = getattr(QApplication.instance(), "_rustmech_language", None)
        if language is not None:
            for button in (self.md_preview_button, self.md_prepare, self.md_run, self.md_open_run,
                           self.md_pick_project, *self.md_run_path_buttons,
                           *self.md_file_buttons, *self.md_plan_buttons):
                language.localize(button)
            language.changed.connect(self._localize_md)
        self._localize_md()
        self._load_active_jobs()

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(5000)
        self.poll_timer.timeout.connect(self._poll_remote)
        self.poll_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_md_plans()
        if self.md_nist_sources is None and not self.md_catalog_failed:
            self._load_md_sources()
        self._load_md_openkim()

    def _open_truba_connection(self):
        from truba_desktop import open_truba_desktop

        try:
            open_truba_desktop()
        except OSError as error:
            QMessageBox.warning(self, "HPC", translate(str(error)))

    def _build_md(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        page_layout.addWidget(scroll, 1)
        columns = QWidget()
        scroll.setWidget(columns)
        outer = QHBoxLayout(columns)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(7)
        sections = QSplitter(Qt.Orientation.Vertical)
        sections.setObjectName("esenMdSettingsAndResults")
        sections.setChildrenCollapsible(False)
        sections.setHandleWidth(7)

        alloy, alloy_layout = panel("Alloy Elements", scrollable=True)
        alloy.setObjectName("esenMdAlloyElements")
        self.md_elements = AlloyElements(DEFAULT_MD_PROJECT.elements,
                                        symbol_font_size=periodic_table_font_size(self.preferences),
                                        preferences=self.preferences)
        self.md_elements.set_family_colors_enabled(self.preferences.value(PERIODIC_TABLE_FAMILY_COLORS, True, type=bool))
        alloy_layout.addWidget(self.md_elements)
        sources = MeamSourceRow()
        self._build_md_sources(sources)
        alloy_layout.addSpacing(6)
        alloy_layout.addWidget(sources, 1)

        alloy.setFixedWidth(alloy.widget().minimumSizeHint().width() + alloy.verticalScrollBar().sizeHint().width())
        for provider, card in self.md_source_cards.items():
            card.set_collapsed(self.preferences.value(f"esen/md/sourceCollapsed/{provider}", False, type=bool))
        sources.balance_columns()
        outer.addWidget(alloy)
        outer.addWidget(sections, 1)

        self.md_preview_button = command("Preview Model", self._md_preview)
        inputs, settings_layout = panel("Package Settings")
        self.md_form = QWidget()
        form = QFormLayout(self.md_form)
        form.setContentsMargins(0, 0, 0, 0)
        configure_form(form)
        settings_layout.addWidget(self.md_form)
        settings_layout.addStretch()
        sections.addWidget(inputs)

        numbers = QHBoxLayout()
        numbers.setSpacing(6)
        box_form = QFormLayout()
        self.md_model_form = QFormLayout()
        for column in (box_form, self.md_model_form):
            configure_form(column)
            column.setHorizontalSpacing(2)
        column_divider = QFrame()
        column_divider.setObjectName("mdSettingsDivider")
        column_divider.setFixedWidth(1)
        numbers.addLayout(box_form)
        numbers.addWidget(column_divider)
        numbers.addLayout(self.md_model_form)
        numbers.addStretch()
        form.addRow(numbers)

        self.md_dimensions = []
        for (axis, label, name), default in zip(
            (("x", "Box X", "Box Length X"), ("y", "Box Y", "Box Length Y"), ("z", "Box Z", "Box Length Z")),
            DEFAULT_MD_PROJECT.dimensions,
        ):
            dimension = CompactDoubleSpinBox()
            dimension.setDecimals(5)
            dimension.setRange(0.00001, 10_000)
            dimension.setSingleStep(0.1)
            dimension.setValue(self.preferences.value(f"esen/md/box/{axis}", default, type=float))
            self._md_number_row(box_form, label, name, dimension, "nm")
            dimension.editingFinished.connect(
                lambda field=dimension, key=axis: self._save_md_draft_setting(f"box/{key}", field.value())
            )
            self.md_dimensions.append(dimension)
        self.md_lattice = CompactDoubleSpinBox()
        self.md_lattice.setDecimals(4)
        self.md_lattice.setRange(0.0001, 100.0)
        self.md_lattice.setValue(DEFAULT_MD_PROJECT.lattice)
        self._md_number_row(self.md_model_form, "Lattice", "Lattice Parameter", self.md_lattice, "Å")
        self.md_temperature = CompactSpinBox()
        self.md_temperature.setRange(1, 10000)
        self.md_temperature.setValue(DEFAULT_MD_PROJECT.temperature)
        self._md_number_row(self.md_model_form, "Temp.", "Temperature", self.md_temperature, "K")
        self.md_grains = CompactSpinBox()
        self.md_grains.setRange(2, md.MAX_GRAINS)
        self.md_grains.setValue(DEFAULT_MD_PROJECT.grains)
        self.md_grains.setToolTip("Number of Voronoi grains in the periodic box.")
        self._md_number_row(self.md_model_form, "Grains", "Grain Count", self.md_grains)
        self.md_seed = CompactSpinBox()
        self.md_seed.setRange(1, 900_000_000)
        self.md_seed.setValue(DEFAULT_MD_PROJECT.seed)
        self._md_number_row(self.md_model_form, "Seed", "Random Seed", self.md_seed)

        settings_divider = QFrame()
        settings_divider.setObjectName("mdSettingsDivider")
        settings_divider.setFixedHeight(1)
        form.addRow(settings_divider)

        file_rows = QGridLayout()
        file_rows.setHorizontalSpacing(form.horizontalSpacing())
        file_rows.setVerticalSpacing(form.verticalSpacing())
        file_rows.setColumnStretch(4, 1)
        form.addRow(file_rows)

        self.md_project_path = QLineEdit(str(self.md_project_folder or ""))
        self.md_project_path.setReadOnly(True)
        self.md_project_path.setAccessibleName("Project Folder")
        folder_icon = QIcon(str(Path(__file__).resolve().parent / "assets" / "ui" / "folder.svg"))
        browse_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon)
        self.md_pick_project = md_file_command("Choose Project Folder", browse_icon, self._choose_md_project)
        project_label = self._form_label("Project Folder", self.md_project_path)
        project_label.setAccessibleName("Project Folder")
        project_label.setFixedHeight(CONTROL_HEIGHT)
        project_label.setPixmap(folder_icon.pixmap(QSize(16, 16), self.devicePixelRatioF()))
        file_rows.addWidget(project_label, 0, 0, Qt.AlignmentFlag.AlignVCenter)
        file_rows.addWidget(self.md_project_path, 0, 1)
        file_rows.addWidget(self.md_pick_project, 0, 2, Qt.AlignmentFlag.AlignLeft)

        self.md_file_buttons = []
        for row, (key, title) in enumerate((("library", "MEAM Library"), ("parameters", "MEAM Parameters")), 1):
            field = QLineEdit()
            field.setReadOnly(True)
            field.setText(str(self.preferences.value(f"esen/md/{key}", "")))
            field.setToolTip(field.text())
            setattr(self, f"md_{key}", field)
            browse_name = "Browse MEAM Library" if key == "library" else "Browse MEAM Parameters"
            pick = md_file_command(browse_name, browse_icon,
                                   lambda _checked=False, k=key, label=title: self._pick_md_meam(k, label))
            source_name = "MEAM Library Sources" if key == "library" else "MEAM Parameter Sources"
            sources = md_file_command(
                source_name, open_source_icon(),
                hint="Find the MEAM library and parameters supplied together for your alloy.",
            )
            menu = QMenu(sources)
            for label, url in (
                ("LAMMPS Potential Files", "https://github.com/lammps/lammps/tree/develop/potentials"),
                ("NIST Potentials By Element System", "https://www.ctcms.nist.gov/potentials/system/"),
                ("LAMMPS MEAM File Guide", "https://docs.lammps.org/stable/pair_meam.html"),
            ):
                menu.addAction(label, lambda _checked=False, link=url: QDesktopServices.openUrl(QUrl(link)))
            sources.setMenu(menu)
            self.md_file_buttons.extend((pick, sources))
            file_rows.addWidget(self._form_label(title, field), row, 0)
            file_rows.addWidget(field, row, 1)
            file_rows.addWidget(pick, row, 2, Qt.AlignmentFlag.AlignLeft)
            file_rows.addWidget(sources, row, 3, Qt.AlignmentFlag.AlignLeft)

        self.md_crystal = compact_combo((("BCC Single Crystal", "single"), ("BCC Polycrystal", "poly")))
        self._form_row(form, "Crystal Type", self.md_crystal)
        self.md_order = MeamElementOrder()
        self.md_order.setAccessibleName("MEAM Element Order")
        order_label = QLabel("MEAM Element Order")
        order_label.setObjectName("esenFieldLabel")
        form.addRow(order_label, self.md_order)
        self.md_order.setText(self.preferences.value("esen/md/order", "", type=str))
        self._sync_md_order()
        self.md_elements.selection_changed.connect(self._sync_md_order)

        self.md_elements.changed.connect(self._md_preview)
        for stepper in self._md_project_number_fields():
            stepper.editingFinished.connect(self._md_preview)
        self.md_prepare = command("Prepare Package", self._start_md, role="esenPrepare")
        self.md_prepare.setProperty("primary", True)
        footer = QHBoxLayout()
        footer.setContentsMargins(8, 0, 8, 8)
        footer.addStretch()
        footer.addWidget(self.md_prepare)
        page_layout.addLayout(footer)

        card, layout = panel("Model Preview", paper=True, header_action=self.md_preview_button)
        self.md_note = QLabel()
        self.md_note.setTextFormat(Qt.TextFormat.PlainText)
        self.md_note.setWordWrap(True)
        self.md_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.md_note)
        self.md_preview = code_view("Model Preview")
        self.md_preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.md_preview.setMinimumHeight(125)
        layout.addWidget(self.md_preview, 1)
        sections.addWidget(card)

        sections.setSizes([inputs.sizeHint().height(), 337])
        self.md_crystal.currentIndexChanged.connect(self._md_preview)
        return page

    def _build_md_run(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(8, 8, 8, 8)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setObjectName("esenMdPlansAndTruba")
        split.setChildrenCollapsible(False)
        split.setHandleWidth(7)
        outer.addWidget(split)

        card, layout = panel("Job Settings", scrollable=True)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        configure_form(form)
        self.md_target = compact_combo((("TRUBA", "remote"), ("Local", "local")))
        target = self.preferences.value("esen/md/target", "remote")
        self.md_target.setCurrentIndex(max(0, self.md_target.findData(target)))
        self._form_row(form, "Execution Target", self.md_target)
        self.md_queue = compact_combo([(name, name) for name in jobs.MODULES])
        queue_index = self.md_queue.findData(self.preferences.value("esen/md/queue", jobs.DEFAULT_PARTITION))
        self.md_queue.setCurrentIndex(max(0, queue_index))
        self._form_row(form, "TRUBA Queue", self.md_queue)
        self.md_run_path_buttons = []
        self.md_local_folder = self._md_run_path(form, "Local Run Folder", "localFolder", self._pick_md_run_folder)
        self.md_local_exe = self._md_run_path(form, "LAMMPS Executable", "localExecutable", self._pick_md_executable)
        self.md_local_exe.setPlaceholderText("Auto-detect LAMMPS on PATH")
        self.md_target_form = form
        layout.addLayout(form)

        layout.addWidget(QLabel("MD Tests"))
        tests = QGridLayout()
        tests.setColumnStretch(2, 1)
        saved = self.preferences.value("esen/md/tests", ["tension"], type=list)
        self.md_tests = {}
        for index, (key, title) in enumerate(md_suite.TESTS.items()):
            check = QCheckBox(title)
            check.setChecked(key in saved)
            check.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            check.toggled.connect(self._update_md_run_controls)
            tests.addWidget(check, index // 2, index % 2)
            self.md_tests[key] = check
        layout.addLayout(tests)

        params = QFormLayout()
        configure_form(params)
        self.md_param_form = params
        self.md_test_fields = {}
        for key, title, unit, low, high, default, digits in (
            ("strain", "Maximum Strain", "%", 0.1, 50, 50, 2),
            ("rate", "Strain Rate", "×10⁹ s⁻¹", 0.1, 100, 10, 2),
            ("relaxation", "Relaxation Strain", "%", 0.1, 20, 2, 2),
            ("creep", "Creep Stress", "GPa", 0.01, 100, 1, 2),
            ("hold", "Hold Time", "ps", 1, 1000, 50, 1),
        ):
            control = CompactDoubleSpinBox()
            control.setDecimals(digits)
            control.setRange(low, high)
            control.setValue(self.preferences.value(f"esen/md/run/{key}", default, type=float))
            control.setFixedWidth(90)
            control.valueChanged.connect(lambda value, name=key: self.preferences.setValue(f"esen/md/run/{name}", value))
            self._form_row(params, title, control, field_layout=stepper_with_unit(control, unit))
            self.md_test_fields[key] = control
        layout.addLayout(params)
        self.md_run = command("Run", self._run_md, role="esenRun")
        self.md_open_run = command("Open Run Folder", self._open_md_run_folder)
        self.md_open_run.setEnabled(False)
        layout.addLayout(button_row(self.md_run, self.md_open_run))
        self.md_remote_note = QLabel()
        self.md_remote_note.setTextFormat(Qt.TextFormat.PlainText)
        self.md_remote_note.setWordWrap(True)
        self.md_remote_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.md_remote_note)
        self.md_local_note = QLabel()
        self.md_local_note.setTextFormat(Qt.TextFormat.PlainText)
        self.md_local_note.setWordWrap(True)
        self.md_local_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.md_local_note)
        layout.addStretch()

        split.addWidget(self._build_md_plans())
        split.addWidget(card)
        split.setSizes([630, 450])
        self.md_target.currentIndexChanged.connect(self._update_md_run_controls)
        self._update_md_run_controls()
        return page

    def _md_run_path(self, form, title, key, picker):
        row = QHBoxLayout()
        field = QLineEdit(self.preferences.value(f"esen/md/{key}", "", type=str))
        field.textChanged.connect(lambda text: self.preferences.setValue(f"esen/md/{key}", text))
        row.addWidget(field, 1)
        browse = command("Browse", picker)
        self.md_run_path_buttons.append(browse)
        row.addWidget(browse)
        self._form_row(form, title, field, field_layout=row)
        return field

    def _pick_md_run_folder(self):
        directory = self.md_local_folder.text() or str(self.md_project_folder or Path.home())
        path = QFileDialog.getExistingDirectory(self, translate("Local Run Folder"), directory)
        if path:
            self.md_local_folder.setText(path)

    def _pick_md_executable(self):
        path, _ = QFileDialog.getOpenFileName(self, translate("LAMMPS Executable"), self.md_local_exe.text(),
                                              translate("Executables (*.exe);;All Files (*)"))
        if path:
            self.md_local_exe.setText(path)

    def _selected_md_tests(self):
        return tuple(key for key, check in self.md_tests.items() if check.isChecked())

    def _update_md_run_controls(self, *_):
        local = self.md_target.currentData() == "local"
        tests = self._selected_md_tests()
        self.preferences.setValue("esen/md/target", self.md_target.currentData())
        self.preferences.setValue("esen/md/tests", list(tests))
        for row, visible in enumerate((True, not local, local, local)):
            self.md_target_form.setRowVisible(row, visible)
        self.md_remote_note.setVisible(not local)
        self.md_local_note.setVisible(local)
        self.md_open_run.setVisible(local)
        ramp = any(test in tests for test in ("tension", "compression", "shear", "notch"))
        for row, visible in enumerate((ramp, ramp or "relaxation" in tests, "relaxation" in tests,
                                       "creep" in tests, "relaxation" in tests or "creep" in tests)):
            self.md_param_form.setRowVisible(row, visible)
        self._update_md_run_button()

    def _update_md_run_button(self):
        busy = self.md_target.currentData() == "local" and self.md_local_task is not None
        self.md_run.setEnabled(not busy and bool(self._selected_md_tests()) and self.md_plans.currentItem() is not None)

    def _open_md_run_folder(self):
        if self.md_local_output and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.md_local_output))):
            self.md_local_note.setText(str(self.md_local_output))

    def _build_md_sources(self, sources):
        grid = sources.layout()
        self.md_source_groups = {}
        self.md_source_cards = {}
        link_icon = open_source_icon()
        self.md_retry_sources = self._source_action(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload),
                                                     self._load_md_sources)
        self.md_retry_openkim = self._source_action(self.md_retry_sources.icon(), self._retry_md_openkim)
        self.md_retry_sources.hide()
        self.md_retry_openkim.hide()
        for column, (provider, title) in enumerate((
            ("nist", "NIST"), ("lammps", "LAMMPS"), ("postech", "POSTECH"), ("openkim", "OpenKIM"),
        )):
            entries = QListWidget()
            entries.setAccessibleName(f"{title} MEAM")
            entries.setMinimumHeight(90)
            entries.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            entries.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            entries.setWordWrap(True)
            entries.itemClicked.connect(self._select_md_source)
            entries.itemActivated.connect(self._select_md_source)
            open_source = SourceHeaderAction(14)
            open_source.setIcon(link_icon)
            open_source.clicked.connect(
                lambda _checked=False, source=entries: self._open_md_source(source.currentItem())
            )
            status = QLabel()
            status.setWordWrap(True)
            status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            status_row = QHBoxLayout()
            status_row.setSpacing(3)
            status_row.addWidget(status, 1)
            if provider == "nist":
                status_row.addWidget(self.md_retry_sources)
            elif provider == "openkim":
                status_row.addWidget(self.md_retry_openkim)
            card = MeamSourceCard(title, open_source, status_row, entries)
            card.set_collapsed(False)
            card.toggle.clicked.connect(lambda _checked=False, key=provider: self._toggle_md_source(key, sources))
            entries.currentItemChanged.connect(
                lambda current, _previous, button=open_source: button.setEnabled(current is not None)
            )
            grid.addWidget(card, 0, column)
            self.md_source_groups[provider] = entries, status, open_source
            self.md_source_cards[provider] = card
        self.md_elements.selection_changed.connect(self._md_source_elements_changed)

    @staticmethod
    def _source_action(icon, slot):
        button = QToolButton()
        button.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
        button.setIconSize(QSize(15, 15))
        button.setIcon(icon)
        button.clicked.connect(slot)
        return button

    def _toggle_md_source(self, provider, sources):
        card = self.md_source_cards[provider]
        card.set_collapsed(not card.collapsed)
        self.preferences.setValue(f"esen/md/sourceCollapsed/{provider}", card.collapsed)
        sources.balance_columns()

    def _md_source_elements_changed(self):
        self._load_md_openkim()
        self._refresh_md_sources()

    def _load_md_openkim(self):
        selected = frozenset(self.md_elements.rows)
        if (self._disposed or not self.isVisible() or not selected or self.md_openkim_task is not None
                or selected == self.md_openkim_elements):
            return
        self.md_openkim_elements = selected
        self.md_openkim_sources = ()
        self.md_openkim_failures = 0
        self.md_openkim_task = self.executor.submit(load_openkim_catalog, selected)
        self._refresh_md_sources()

    def _retry_md_openkim(self):
        self.md_openkim_elements = frozenset()
        self._load_md_openkim()

    def _load_md_sources(self):
        if self.md_catalog_task is not None or self._disposed:
            return
        self.md_catalog_failed = False
        self.md_catalog_task = self.executor.submit(load_nist_catalog)
        self._refresh_md_sources()

    def _check_md_sources(self):
        if self.md_openkim_task is not None and self.md_openkim_task.done():
            task, self.md_openkim_task = self.md_openkim_task, None
            if self.md_openkim_elements == self.md_elements.rows.keys():
                try:
                    self.md_openkim_sources, self.md_openkim_failures = task.result()
                except Exception:
                    self.md_openkim_failures = 1
            self._load_md_openkim()
            self._refresh_md_sources()
        if self.md_catalog_task is None or not self.md_catalog_task.done():
            return
        task, self.md_catalog_task = self.md_catalog_task, None
        try:
            self.md_nist_sources = task.result()
        except Exception:
            self.md_catalog_failed = True
        self._refresh_md_sources()

    def _refresh_md_sources(self):
        selected = frozenset(self.md_elements.rows)
        current_openkim = selected == self.md_openkim_elements
        self.md_retry_sources.setVisible(self.md_catalog_failed)
        self.md_retry_openkim.setVisible(current_openkim and bool(self.md_openkim_failures))
        for provider, catalog in (("nist", self.md_nist_sources or ()), ("lammps", LAMMPS_MEAM),
                                  ("postech", POSTECH_MEAM), ("openkim", self.md_openkim_sources if current_openkim else ())):
            entries, status, open_source = self.md_source_groups[provider]
            matches = matching_sources(catalog, selected)
            previous = entries.currentItem()
            previous_source = previous.data(Qt.ItemDataRole.UserRole) if previous is not None else None
            entries.clear()
            for entry in matches:
                elements = "–".join(sorted(entry.elements))
                item = QListWidgetItem(f"{elements}\n{entry.name}")
                item.setToolTip(item.text())
                item.setData(Qt.ItemDataRole.UserRole, entry)
                entries.addItem(item)
                if entry == previous_source:
                    entries.setCurrentItem(item)
            if matches and entries.currentItem() is None:
                entries.setCurrentRow(0)
            open_source.setEnabled(bool(matches))

            if provider == "nist" and self.md_catalog_failed:
                message = "NIST catalog unavailable."
            elif provider == "nist" and self.md_nist_sources is None:
                message = "Loading NIST catalog…"
            elif not selected:
                message = "Add elements to filter MEAM potentials."
            elif provider == "openkim" and (self.md_openkim_task is not None or not current_openkim):
                message = "Searching OpenKIM…"
            elif provider == "openkim" and self.md_openkim_failures:
                message = "{count} matches · retry OpenKIM" if matches else "OpenKIM search incomplete."
            elif not matches:
                message = "No MEAM potentials cover all selected elements."
            elif len(matches) == 1:
                message = "1 MEAM match"
            else:
                message = "{count} MEAM matches"
            status.setText(translate(message).format(count=len(matches)))

    @staticmethod
    def _open_md_source(item):
        if item is not None:
            QDesktopServices.openUrl(QUrl(item.data(Qt.ItemDataRole.UserRole).url))

    @property
    def md_plans_root(self):
        if self.md_project_folder is not None:
            return self.md_project_folder / "md-preparations"
        return self.md_default_plans_root

    def _choose_md_project(self):
        initial = str(self.md_project_folder or Path.home())
        folder = QFileDialog.getExistingDirectory(self, translate("Choose Project Folder"), initial)
        return self._open_md_project(Path(folder)) if folder else False

    def _open_md_project(self, path):
        if not self._save_md_project(commit_edits=True):
            return False
        try:
            path = path.resolve()
            if not path.is_dir():
                raise ValueError("Choose an existing project folder.")
            project = load_md_project(path)
            if project is None:
                project = self._capture_md_project(path) if self.md_project_folder is None else DEFAULT_MD_PROJECT
                save_md_project(path, project)
            if any(symbol not in self.md_elements.cells for symbol, _ in project.elements):
                raise ValueError("Invalid Molecular Dynamics project settings.")
            library = resolve_md_path(path, project.library)
            parameters = resolve_md_path(path, project.parameters)
        except (OSError, ValueError) as error:
            message = translate("Could not open the Molecular Dynamics project.")
            self.md_note.setText(f"{message}\n{translate(str(error))}")
            return False
        self.md_project_folder = path
        self.md_project_path.setText(str(path))
        self.preferences.setValue("esen/md/projectFolder", str(path))
        self.md_prepared = None
        self._apply_md_project(project, library, parameters)
        self._refresh_md_plans()
        missing = [Path(filename).name for filename in (library, parameters)
                   if filename and not Path(filename).is_file()]
        self.md_note.setText(translate("MEAM files missing: {files}").format(files=", ".join(missing)) if missing else "")
        return True

    def _md_project_number_fields(self):
        return (*self.md_dimensions, self.md_grains, self.md_lattice, self.md_temperature, self.md_seed)

    def _capture_md_project(self, folder):
        return MdProject(
            elements=self.md_elements.percentages(), crystal=self.md_crystal.currentData(),
            dimensions=tuple(field.value() for field in self.md_dimensions), grains=self.md_grains.value(),
            lattice=self.md_lattice.value(), temperature=self.md_temperature.value(), seed=self.md_seed.value(),
            library=store_md_path(folder, self.md_library.text()),
            parameters=store_md_path(folder, self.md_parameters.text()),
            order=self.md_order.text(), aliases=self.md_aliases,
        )

    def _apply_md_project(self, project, library, parameters):
        numeric_fields = self._md_project_number_fields()
        with ExitStack() as signals:
            for widget in (self.md_elements, self.md_crystal, self.md_order, *numeric_fields):
                signals.enter_context(QSignalBlocker(widget))
            if self.md_elements.percentages() != project.elements:
                for symbol in tuple(self.md_elements.rows):
                    self.md_elements.remove_element(symbol, focus=False, remember=False)
                for symbol, percentage in project.elements:
                    self.md_elements.add_element(symbol, percentage)
            self.md_crystal.setCurrentIndex(self.md_crystal.findData(project.crystal))
            values = (*project.dimensions, project.grains, project.lattice, project.temperature, project.seed)
            for field, value in zip(numeric_fields, values):
                field.setValue(value)
            self._set_md_meam_file("library", library)
            self._set_md_meam_file("parameters", parameters)
            self._set_md_meam_aliases(project.aliases)
            self.md_order.setText(project.order)
        self._md_preview()
        self._refresh_md_sources()

    def _schedule_md_project_save(self, *_):
        if self.md_project_folder is not None:
            self.md_project_dirty = True
            self.md_save_timer.start()

    def _save_md_project(self, *, commit_edits=False):
        if commit_edits:
            for field in self._md_project_number_fields():
                field.interpretText()
            for _, percentage in self.md_elements.rows.values():
                percentage.interpretText()
        self.md_save_timer.stop()
        if not self.md_project_dirty:
            return True
        try:
            save_md_project(self.md_project_folder, self._capture_md_project(self.md_project_folder))
        except (OSError, ValueError) as error:
            message = translate("Could not save the Molecular Dynamics project.")
            self.md_note.setText(f"{message}\n{translate(str(error))}")
            return False
        self.md_project_dirty = False
        return True

    def _select_md_source(self, item):
        if self.md_download_task is not None or self.md_task is not None or self._disposed:
            return
        source = item.data(Qt.ItemDataRole.UserRole)
        if ((self.md_project_folder is None or not self.md_project_folder.is_dir())
                and not self._choose_md_project()):
            return
        if not source.elements.issuperset(self.md_elements.rows):
            self.md_note.setText(translate("Choose a MEAM potential for the restored elements."))
            return
        self.md_download_task = self.executor.submit(download_meam_source, source, self.md_project_folder)
        self._set_md_inputs_enabled(False)
        self.md_note.setText(translate("Downloading MEAM files for {name}…").format(name=source.name))

    def _check_md_download(self):
        if self.md_download_task is None or not self.md_download_task.done():
            return
        task, self.md_download_task = self.md_download_task, None
        self._set_md_inputs_enabled(True)
        try:
            downloaded = task.result()
        except Exception as error:
            message = translate("Could not download the MEAM files.")
            self.md_note.setText(f"{message}\n{translate(str(error))}")
            return
        self.md_prepared = None
        self._set_md_meam_file("library", downloaded.library)
        self._set_md_meam_file("parameters", downloaded.parameters)
        self._set_md_meam_aliases(downloaded.aliases)
        self.md_order.setText(" ".join(downloaded.order))
        self._schedule_md_project_save()
        self.md_note.setText(translate("MEAM files saved in {path}").format(path=downloaded.library.parent))

    def _build_md_plans(self):
        card, layout = panel("Saved MD Plans", paper=True)
        card.setMinimumWidth(220)
        self.md_add_plan = command("Add Package", self._add_md_plan)
        self.md_open_plan = command("Open Folder", self._open_md_plan)
        self.md_plan_buttons = (self.md_add_plan, self.md_open_plan)
        layout.addLayout(button_row(*self.md_plan_buttons))

        self.md_plan_hint = QLabel()
        self.md_plan_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.md_plan_hint.setWordWrap(True)
        layout.addWidget(self.md_plan_hint)
        self.md_plans = QListWidget()
        self.md_plans.setAccessibleName("Saved MD Plans")
        self.md_plans.setWordWrap(True)
        self.md_plans.setMinimumHeight(95)
        self.md_plans.currentItemChanged.connect(self._show_md_plan)
        layout.addWidget(self.md_plans, 1)

        self.md_plan_file = compact_combo([("Model Details", ""), *((name, name) for name in md.PLAN_FILES)])
        self.md_plan_file.setAccessibleName("MD Package File")
        self.md_plan_file.currentIndexChanged.connect(self._show_md_plan)
        layout.addWidget(self.md_plan_file, alignment=Qt.AlignmentFlag.AlignLeft)
        self.md_plan_source = code_view("MD Package File")
        self.md_plan_source.setMinimumHeight(100)
        self.md_plan_source.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.md_plan_source, 2)
        self._show_md_plan()
        return card

    def _refresh_md_plans(self, selected=None):
        previous = self.md_plans.currentItem()
        if selected is None and previous is not None:
            selected = previous.data(Qt.ItemDataRole.UserRole)
        imported = self.preferences.value("esen/md/importedPlans", [], type=list)
        folders = {Path(path) for path in imported}
        for root in {self.md_plans_root, self.md_default_plans_root}:
            if root.is_dir():
                folders.update(root.glob("md-bcc-*"))
        plans = []
        for folder in folders:
            try:
                model = md.read_plan(folder)
                plans.append((folder, model, (folder / md.PLAN_METADATA).stat().st_mtime))
            except (OSError, ValueError):
                continue
        with QSignalBlocker(self.md_plans):
            self.md_plans.clear()
            for folder, model, modified in sorted(plans, key=lambda plan: (-plan[2], str(plan[0]))):
                title = "–".join(model["elements"])
                crystal = translate("BCC Polycrystal" if model["grains"] > 1 else "BCC Single Crystal")
                date = datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M")
                item = QListWidgetItem(f'{title} · {model["temperature"]} K\n'
                                       f'{crystal} · {model["atoms"]:,} {translate("atoms")}\n{date}')
                item.setData(Qt.ItemDataRole.UserRole, folder)
                item.setData(Qt.ItemDataRole.UserRole + 1, model)
                item.setToolTip(str(folder))
                self.md_plans.addItem(item)
                if folder == selected:
                    self.md_plans.setCurrentItem(item)
            if self.md_plans.currentRow() == -1 and self.md_plans.count():
                self.md_plans.setCurrentRow(0)
        self._show_md_plan()

    def _add_md_plan(self):
        folder = QFileDialog.getExistingDirectory(self, translate("Add Package"))
        if not folder:
            return
        try:
            path = Path(folder).resolve()
            md.read_plan(path)
        except (OSError, ValueError) as error:
            self.md_plan_hint.setText(f'{translate("Choose a complete MD package folder.")}\n{error}')
            self.md_plan_hint.show()
            return
        imported = self.preferences.value("esen/md/importedPlans", [], type=list)
        if str(path) not in imported:
            self.preferences.setValue("esen/md/importedPlans", [*imported, str(path)])
        self._refresh_md_plans(path)

    def _show_md_plan(self, *_):
        item = self.md_plans.currentItem()
        self.md_open_plan.setEnabled(item is not None)
        self.md_plan_file.setEnabled(item is not None)
        self._update_md_run_button()
        self.md_plan_hint.setVisible(item is None)
        if item is None:
            self.md_plan_hint.setText(translate("Prepare a package or add an existing MD package folder."))
            self.md_plan_source.clear()
            return
        filename = self.md_plan_file.currentData()
        if not filename:
            model = item.data(Qt.ItemDataRole.UserRole + 1)
            details = []
            for key, label in (("requested_box_angstrom", "Requested Box Dimensions"),
                               ("box_angstrom", "Box Dimensions")):
                box = model.get(key)
                if (isinstance(box, list) and len(box) == 3
                        and all(type(edge) in (int, float) for edge in box)):
                    details.append(f"{translate(label)}  {self._box_in_nm(box)}")
            if model["grains"] > 1 and type(model.get("estimated_atoms")) is int:
                details.append(f'{translate("Estimated Atom Count")}  {model["estimated_atoms"]:,}')
            if "target_atoms" in model:
                details.append(f'{translate("Target Atom Count")}  {model["target_atoms"]}')
            details.extend([
                f'{translate("Prepared Atom Count")}  {model["atoms"]:,}',
                f'{translate("Grain Count")}  {model["grains"]}',
                f'{translate("Temperature")}  {model["temperature"]} K',
                f'{translate("Lattice Parameter")}  {model.get("lattice", "—")} Å',
                f'{translate("Random Seed")}  {model.get("seed", "—")}',
                f'{translate("Protocol")}  {model.get("protocol", "—")}',
                "",
                translate("Prepared Composition"),
                *(f'{element}  {count:,}  ({100 * count / model["atoms"]:.4f} %)'
                  for element, count in zip(model["elements"], model["counts"])),
                "",
                translate("MEAM Element Order"),
                " ".join(model["meam_order"]),
            ])
            self.md_plan_source.setPlainText("\n".join(details))
            return
        path = item.data(Qt.ItemDataRole.UserRole) / filename
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                contents = source.read(65_537)
            if len(contents) > 65_536:
                contents = contents[:65_536] + "\n\n" + translate("Open the folder to read the full file.")
        except OSError as error:
            contents = str(error)
        self.md_plan_source.setPlainText(contents)

    def _open_md_plan(self):
        if item := self.md_plans.currentItem():
            path = item.data(Qt.ItemDataRole.UserRole)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.md_plan_hint.setText(f'{translate("Could not open the package folder.")}\n{path}')
                self.md_plan_hint.show()

    def _localize_md(self, *_):
        self._size_command_buttons()
        for provider, card in self.md_source_cards.items():
            card.localize_toggle()
            button = self.md_source_groups[provider][2]
            action = translate("Open Source")
            button.setAccessibleName(f"{action} ({card.title})")
            button.setToolTip(action)
        for button, action in ((self.md_retry_sources, "Retry NIST Catalog"),
                               (self.md_retry_openkim, "Retry OpenKIM Search")):
            button.setAccessibleName(translate(action))
            button.setToolTip(translate(action))
        with QSignalBlocker(self.md_elements):
            self.md_elements.update_total()
        self._md_preview()
        self._refresh_md_plans()
        self._refresh_md_sources()

    def _pick_md_meam(self, key, title):
        field = getattr(self, f"md_{key}")
        filename, _ = QFileDialog.getOpenFileName(self, translate(title), field.text(),
                                                  translate("MEAM files (*.meam);;All files (*)"))
        if filename:
            self.md_prepared = None
            self._set_md_meam_file(key, filename)
            self._set_md_meam_aliases({}, preserve_indices=False)
            try:
                order = md.documented_meam_order(Path(self.md_library.text()), Path(self.md_parameters.text()))
                if order:
                    self.md_order.setText(order)
                self.md_note.clear()
            except OSError as error:
                self.md_note.setText(str(error))
            self._schedule_md_project_save()

    def _set_md_meam_file(self, key, path):
        filename = str(path)
        field = getattr(self, f"md_{key}")
        field.setText(filename)
        field.setToolTip(filename)
        self._save_md_draft_setting(key, filename)

    def _set_md_meam_aliases(self, aliases, *, preserve_indices=True):
        self.md_aliases = aliases
        self._sync_md_order(preserve_indices=preserve_indices)
        self._save_md_draft_setting("meamAliases", aliases)

    def _sync_md_order(self, *, preserve_indices=True):
        self.md_order.set_elements(
            self.md_elements.rows, self.md_aliases,
            preserve_indices=preserve_indices and bool(self.md_library.text() and self.md_parameters.text()),
        )

    def _save_md_order(self, order):
        self._save_md_draft_setting("order", order)
        self._schedule_md_project_save()

    def _save_md_draft_setting(self, key, value):
        if self.md_project_folder is None:
            self.preferences.setValue(f"esen/md/{key}", value)

    def _md_model(self):
        for stepper in (*self.md_dimensions, self.md_grains, self.md_lattice, self.md_temperature, self.md_seed):
            stepper.interpretText()
        composition = self.md_elements.composition()
        if not composition:
            raise ValueError(translate("Add at least one element."))
        dimensions = tuple(10 * field.value() for field in self.md_dimensions)
        return md.plan_model(composition, dimensions, self.md_lattice.value(),
                             self.md_temperature.value(), self.md_seed.value(),
                             grains=self.md_grains.value() if self.md_crystal.currentData() == "poly" else 1)

    @staticmethod
    def _box_in_nm(box):
        return " × ".join(f"{edge / 10:.5f}".rstrip("0").rstrip(".") for edge in box) + " nm"

    def _md_preview(self):
        self.md_model_form.setRowVisible(self.md_grains, self.md_crystal.currentData() == "poly")
        try:
            model = self._md_model()
        except ValueError as error:
            self.md_preview.setPlainText(translate(str(error)))
            return
        lines = [f"{translate('Box Dimensions')}   {self._box_in_nm(model.box)}"]
        if model.grains > 1:
            mean_size = cbrt(prod(model.box) / model.grains) / 10
            lines.extend([translate("BCC Polycrystal"),
                          f"{translate('Estimated Atom Count')}   {model.atoms:,}",
                          f"{translate('Grain Count')}   {model.grains}",
                          f"{translate('Characteristic Grain Size')}   {mean_size:.3f} nm",
                          translate("Atom count and composition counts are estimates until Atomsk builds the grain boundaries.")])
        else:
            cell = " × ".join(map(str, model.repeats))
            lines.extend([f"{translate('BCC Supercell')}   {cell}",
                          f"{translate('Generated Atom Count')}   {model.atoms:,}"])
            if any(not isclose(requested, actual) for requested, actual in zip(model.requested_box_angstrom, model.box)):
                lines.append(translate("Box dimensions were rounded to whole BCC unit cells."))
        lines.extend([
            "",
            *(f"{element:<3}  {count:>10,}    {100 * count / model.atoms:8.4f} %"
              for element, count in zip(model.elements, model.counts)),
            "",
            translate("Atomsk → Minimization → Equilibration → Tension And CNA"),
        ])
        self.md_preview.setPlainText("\n".join(lines))

    def _start_md(self):
        if self.md_task is not None or self.md_download_task is not None:
            return
        self._md_preview()
        try:
            if self.md_project_folder is not None and not self.md_project_folder.is_dir():
                raise ValueError("Choose an existing project folder.")
            model = self._md_model()
            atom_symbols = (self.md_aliases.get(element, element) for element in model.elements)
            order = md.meam_order(self.md_order.text(), atom_symbols)
            library, parameters = Path(self.md_library.text()), Path(self.md_parameters.text())
            if not library.is_file() or not parameters.is_file():
                raise ValueError(translate("Choose the MEAM library and parameter files."))
            inputs = (model, library, parameters, order)
            request = (inputs, tuple(path.stat().st_mtime_ns for path in (library, parameters)), self.md_aliases)
            if self.md_prepared is not None and self.md_prepared[0] == request and self.md_prepared[1].is_dir():
                self._finish_md(self.md_prepared[1])
                return
            executable = md.atomsk_executable()
            future = self.executor.submit(md.prepare_job, self.md_plans_root, *inputs, executable,
                                          aliases=self.md_aliases)
        except (OSError, ValueError) as error:
            self.md_note.setText(translate(str(error)))
            return
        self.md_task = future, request
        self._set_md_inputs_enabled(False)
        self.md_note.setText(translate("Generating the structure with Atomsk…"))

    def _check_md(self):
        if self.md_task is None or not self.md_task[0].done():
            return
        future, request = self.md_task
        self.md_task = None
        self._set_md_inputs_enabled(True)
        try:
            folder = future.result()
            self.md_prepared = request, folder
            self._finish_md(folder)
        except Exception as error:
            folder = self.md_prepared[1] if self.md_prepared and self.md_prepared[0] == request else None
            self.md_note.setText(f"{error}\n{folder}" if folder is not None else str(error))

    def _set_md_inputs_enabled(self, enabled):
        for widget in (self.md_elements, self.md_form, self.md_prepare,
                       *(entries for entries, _, _ in self.md_source_groups.values())):
            widget.setEnabled(enabled)

    def _remote_settings(self, partition, auth):
        # MD submission previously inherited these values from saved LAMMPS profiles.
        profile_queue = self.preferences.value("esen/queue")
        if profile_queue is None:
            legacy_queue = self.preferences.value("esen/partition")
            profile_queue = jobs.DEFAULT_PARTITION if legacy_queue == "debug" else legacy_queue
        if profile_queue not in jobs.CPU_QUEUES:
            profile_queue = jobs.DEFAULT_PARTITION
        module = str(self.preferences.value("esen/module", jobs.DEFAULT_MODULE)).strip()
        if partition != profile_queue or module == jobs.DEFAULT_MODULE:
            module = jobs.MODULES[partition]
        launcher = self.preferences.value("esen/remote_mpi", "mpirun")
        return dict(
            partition=partition,
            account=str(self.preferences.value("esen/account", "")).strip() or auth.username,
            module=module,
            executable=str(self.preferences.value("esen/remote_exe", "lmp")).strip(),
            launcher=launcher if launcher in ("mpirun", "srun") else "mpirun",
            resume_input=md.RESTART,
        )

    def _finish_md(self, folder):
        self._refresh_md_plans(folder)
        self.md_note.setText(translate("Package prepared at {path}").format(path=folder))

    def _run_md(self):
        if (item := self.md_plans.currentItem()) is None:
            return
        local = self.md_target.currentData() == "local"
        note = self.md_local_note if local else self.md_remote_note
        try:
            for field in self.md_test_fields.values():
                field.interpretText()
            values = {key: field.value() for key, field in self.md_test_fields.items()}
            selection = md_suite.TestSelection(self._selected_md_tests(), values["strain"], values["rate"] * 1e9,
                                              values["relaxation"], values["creep"], values["hold"])
            selection.validate()
            folder = item.data(Qt.ItemDataRole.UserRole)
            md.read_plan(folder)
            if local:
                self._start_md_locally(folder, selection)
                return

            auth = self.truba.analysis_auth() if self.truba is not None else None
            if auth is None:
                raise ValueError("Open HPC and connect to TRUBA." if self.standalone else
                                 "Connect using the main TRUBA button.")
            if self.remote_task is not None:
                raise ValueError(translate("TRUBA is busy. Try again when the current operation is complete."))
            partition = self.md_queue.currentData()
            settings = self._remote_settings(partition, auth)
            # Keep the original checkpoint chain for the unmodified E20 tensile run.
            legacy = selection.tests == ("tension",) and selection.strain_percent == 50 and selection.rate_per_second == 1e10
            entry = md.ENTRY if legacy else md_suite.ENTRY
            if not legacy:
                settings.pop("resume_input")
            ranks, memory, walltime = jobs.full_node_resources(partition, jobs.BASELINES)
            jobs.remote_script(entry, ranks, memory=memory, walltime=walltime, **settings)
            self.preferences.setValue("esen/md/queue", partition)
            directory, record = jobs.new_job(folder, entry, "remote", None, parent=self.history_root,
                                             batch_folder=folder.name)
            if legacy:
                extra = tuple(name for name in md.REQUIRED_PACKAGE_FILES if name != entry)
                self._submit_remote(directory, record, (folder, entry, extra, False), settings, auth)
            else:
                future = self.executor.submit(jobs.submit_md_suite, directory, record, folder, selection, settings, auth)
                self.remote_task = directory, future, True
        except (OSError, ValueError) as error:
            note.setText(translate(str(error)))
            return
        self.md_remote_note.setText(translate("Submitting the MD job to TRUBA…"))

    def _start_md_locally(self, package, selection):
        if self.md_local_task is not None:
            return
        folder = self.md_local_folder.text().strip()
        if not folder or not Path(folder).is_dir():
            raise ValueError("Choose an existing local run folder.")
        executable = jobs.lammps_executable(self.md_local_exe.text().strip())
        directory, record = jobs.new_job(package, md_suite.ENTRY, "local", 1, parent=self.history_root)
        work = Path(folder).resolve() / f"MD-{directory.name}"
        future = self.executor.submit(jobs.run_md_locally, directory, record, package, work, selection, executable)
        self.md_local_task = directory, future, work
        self.md_local_output = work
        self.md_open_run.setEnabled(False)
        self._update_md_run_button()
        self.md_local_note.setText(translate("Starting LAMMPS in {path}").format(path=work))

    def _check_md_local(self):
        if self.md_local_task is None:
            return
        directory, future, work = self.md_local_task
        self.md_open_run.setEnabled(work.is_dir())
        if not future.done():
            step = jobs.local_md_step(work)
            if step:
                current = translate("Local MD running: {step}").format(step=translate(step))
                self.md_local_note.setText(f"{current}\n{work}")
            return
        self.md_local_task = None
        self._update_md_run_button()
        try:
            future.result()
            record = jobs.read_job(directory)
            status = (translate("Local MD completed.") if record["state"] == "Completed" else
                      translate(record.get("detail") or "Failed"))
        except Exception as error:
            status = str(error)
        self.md_local_note.setText(f"{status}\n{work}")

    def _size_command_buttons(self):
        for group in (self.md_run_path_buttons, self.md_plan_buttons, (self.md_run, self.md_open_run)):
            width = max(button.sizeHint().width() for button in group) + 2
            for button in group:
                button.setFixedWidth(width)

    @staticmethod
    def _form_label(name, field):
        label = field_label(name, field)
        label.setObjectName("esenFieldLabel")
        if isinstance(field, CompactComboBox):
            field.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if isinstance(field, QLineEdit) and not field.toolTip():
            label.setToolTip(name)
            field.textChanged.connect(field.setToolTip)
            field.setToolTip(field.text())
        return label

    def _form_row(self, form, name, field, *, field_layout=None):
        form.addRow(self._form_label(name, field), field if field_layout is None else field_layout)

    def _md_number_row(self, form, short_name, name, field, unit=""):
        label = self._form_label(short_name, field)
        label.setFixedSize(52, CONTROL_HEIGHT)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        label.setToolTip(name)
        field.lineEdit().setAccessibleName(name)
        form.addRow(label, stepper_with_unit(field, unit) if unit else field)

    def _load_active_jobs(self):
        for path in self.history_root.glob("*/job.json"):
            if not re.fullmatch(r"[0-9a-f]{32}", path.parent.name):
                continue
            try:
                record = jobs.read_job(path.parent)
            except (OSError, ValueError):
                continue
            self._update_tracked_job(path.parent, record)

    def _update_tracked_job(self, directory, record):
        username = record.get("username")
        if (record["target"] != "remote" or not username
                or record.get("remote_run") or record.get("hidden_from_history")):
            self._active_truba_jobs.pop(directory, None)
            return
        exported = jobs.result_directory(directory, record)
        needs_export = (record["state"] == "Completed" and exported is not None
                        and not exported.is_dir() and not record.get("result_export_error"))
        if record["state"] in ACTIVE_TRUBA_STATES or needs_export:
            self._active_truba_jobs[directory] = username
        else:
            self._active_truba_jobs.pop(directory, None)

    def _submit_remote(self, directory, record, files, settings, auth):
        future = self.executor.submit(jobs.submit_full_node, directory, record, files, settings, auth)
        self.remote_task = directory, future, True

    def _tick(self):
        self._check_md_sources()
        self._check_md_download()
        self._check_md_local()
        if self.remote_task is not None and self.remote_task[1].done():
            directory, future, submitting = self.remote_task
            self.remote_task = None
            try:
                future.result()
                record = jobs.read_job(directory)
                self._update_tracked_job(directory, record)
            except Exception as error:
                if submitting:
                    self.md_remote_note.setText(str(error))
            else:
                if submitting:
                    if record["state"] in ACTIVE_TRUBA_STATES:
                        self.md_remote_note.setText(translate(
                            "Follow the job in TRUBA. Downloaded results are saved in the package's Results folder."
                            if self.standalone else
                            "Follow the job in TRUBA and open downloaded results from Results."
                        ))
                    else:
                        self.md_remote_note.setText(record.get("detail") or translate("Failed"))
        self._check_md()

    def _poll_remote(self):
        auth = self.truba.analysis_auth() if self.truba is not None else None
        if self.remote_task is not None or not auth:
            return
        directory = next((path for path, username in self._active_truba_jobs.items()
                          if username == auth.username), None)
        if directory is None:
            return
        # Rotate tracked jobs so each gets a turn even if an earlier job is still running.
        self._active_truba_jobs[directory] = self._active_truba_jobs.pop(directory)
        try:
            record = jobs.read_job(directory)
        except (OSError, ValueError):
            self._active_truba_jobs.pop(directory, None)
            return

        def refresh():
            if record["state"] not in jobs.TERMINAL:
                jobs.refresh_remote(directory, record, auth)
                if record["state"] in jobs.TERMINAL:
                    jobs.remote_files(directory, record, auth)
            if (record["state"] == "Completed" and jobs.result_directory(directory, record) is not None
                    and not record.get("result_export_error")):
                try:
                    jobs.export_remote_results(directory, record, auth)
                except Exception as error:
                    jobs.save_job(directory, record, result_export_error=str(error))

        self.remote_task = directory, self.executor.submit(refresh), False

    def dispose(self):
        if not self._disposed:
            self._disposed = True
            if self.md_project_folder is not None:
                self._save_md_project(commit_edits=True)
            self.timer.stop()
            self.poll_timer.stop()
            self.executor.shutdown(wait=False, cancel_futures=True)
            self.close()

    def closeEvent(self, event):
        if self.md_project_folder is not None:
            self._save_md_project(commit_edits=True)
        super().closeEvent(event)
