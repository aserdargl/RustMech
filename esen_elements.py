"""Periodic-table selection and atomic percentages for MD preparation."""

from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QValidator
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from app_settings import PERIODIC_TABLE_DEFAULT_FONT_SIZE, PERIODIC_TABLE_FAMILY_COLORS
from studio_style import ActionFlowLayout, CONTROL_HEIGHT, CompactDoubleSpinBox, stepper_with_unit


# A dot reserves an empty group. Lanthanides and actinides are shown below.
PERIODS = (
    "H . . . . . . . . . . . . . . . . He",
    "Li Be . . . . . . . . . . B C N O F Ne",
    "Na Mg . . . . . . . . . . Al Si P S Cl Ar",
    "K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr",
    "Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe",
    "Cs Ba . Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn",
    "Fr Ra . Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og",
    ". . La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu",
    ". . Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr",
)


FAMILY_COLORS = {
    "Alkali metals": "#B4233F",
    "Alkaline earth metals": "#B45309",
    "d-block metals": "#2563A4",
    "Other metals": "#64748B",
    "Metalloids": "#827014",
    "Other nonmetals": "#15803D",
    "Halogens": "#0E7490",
    "Noble gases": "#7C3DB4",
    "Lanthanoids": "#BA377E",
    "Actinoids": "#875238",
}
FAMILY_BORDER_STYLE = "\n".join(
    f'QToolButton[elementFamily="{family}"] {{ border-width: 2px; border-color: {color}; }}'
    for family, color in FAMILY_COLORS.items()
) + """
QToolButton[elementFamily]:hover, QToolButton[elementFamily]:focus { border-color: #2563EB; }
"""


def _element_family(period, group, symbol):
    if period >= 7:
        return ("Lanthanoids", "Actinoids")[period - 7]
    if symbol in {"H", "C", "N", "O", "P", "S", "Se"}:
        return "Other nonmetals"
    if symbol in {"B", "Si", "Ge", "As", "Sb", "Te"}:
        return "Metalloids"
    return {0: "Alkali metals", 1: "Alkaline earth metals", 16: "Halogens", 17: "Noble gases"}.get(
        group, "d-block metals" if 2 <= group <= 11 else "Other metals",
    )


class MeamOrderButton(QToolButton):
    move_requested = Signal(int)
    drag_moved = Signal(QPoint, QPoint)
    drag_finished = Signal(QPoint)
    drag_canceled = Signal()

    def __init__(self, symbol):
        super().__init__()
        self.setObjectName("meamOrderButton")
        self.setProperty("preserveLabelText", True)
        self.setText(symbol)
        self.setAccessibleName(symbol)
        self.setToolTip("Drag or use the arrow keys to change the MEAM element order.")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
        self._press = None
        self._dragging = False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if (self._press is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (self._dragging or (position - self._press).manhattanLength() >= QApplication.startDragDistance())):
            if not self._dragging:
                self._dragging = True
                self.setDown(False)
                self.grabMouse()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.drag_moved.emit(event.globalPosition().toPoint(), self._press)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            if self._dragging:
                self._end_drag()
                self.drag_finished.emit(event.globalPosition().toPoint())
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self._dragging and event.key() == Qt.Key.Key_Escape:
            self._cancel_drag()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.move_requested.emit(-1 if event.key() == Qt.Key.Key_Left else 1)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self._cancel_drag()
        super().focusOutEvent(event)

    def _cancel_drag(self):
        if self._dragging:
            self._end_drag()
            self.drag_canceled.emit()

    def _end_drag(self):
        self._press = None
        self._dragging = False
        self.releaseMouse()
        self.setCursor(Qt.CursorShape.OpenHandCursor)


class MeamElementOrder(QWidget):
    textChanged = Signal(str)
    VERTICAL_OVERHANG = 3
    HORIZONTAL_OVERHANG = CONTROL_HEIGHT + 7

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tokens = {}
        self._order = []
        self.buttons = {}
        self._drag_preview = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, self.HORIZONTAL_OVERHANG, 0)
        layout.setSpacing(2)
        self.field = QFrame()
        self.field.setObjectName("meamOrderField")
        self.field.setMinimumHeight(CONTROL_HEIGHT + 8)
        self._tiles = ActionFlowLayout(self.field)
        self._tiles.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.field)
        self.preview = QLabel()
        self.preview.setObjectName("esenFieldLabel")
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview.setProperty("preserveLabelText", True)
        layout.addWidget(self.preview)

    def text(self):
        return " ".join(self._order)

    def setText(self, text):
        self._set_order(text.replace(",", " ").split())

    def set_elements(self, elements, aliases, *, preserve_indices=False):
        tokens = {symbol: aliases.get(symbol, symbol) for symbol in elements}
        replacements = {token: tokens[symbol] for symbol, token in self._tokens.items() if symbol in tokens}
        order = (replacements.get(token, token) for token in self._order)
        self._tokens = tokens
        if not preserve_indices:
            order = (token for token in order if token in tokens.values())
        self._set_order(order)

    def _set_order(self, tokens):
        previous = self.text()
        self._order = list(dict.fromkeys((*tokens, *self._tokens.values())))
        symbols = {token: symbol for symbol, token in self._tokens.items()}
        visible = [symbols[token] for token in self._order if token in symbols]
        visible.extend(symbol for symbol in self._tokens if symbol not in visible)
        if visible != self._visible_order():
            self._show_buttons(visible)
        self.preview.setVisible(bool(visible))
        self.preview.setText("-".join(visible))
        self.preview.setToolTip(self.text())
        self._fit_rows()
        if self.text() != previous:
            self.textChanged.emit(self.text())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._fit_rows()

    def _fit_rows(self):
        # Keep wrapped tiles and their preview visible at the splitter's minimum.
        width = max(1, self.width() - self.HORIZONTAL_OVERHANG)
        margins = self.field.contentsMargins()
        tile_width = max(1, width - margins.left() - margins.right())
        tile_height = self._tiles.heightForWidth(tile_width)
        field_height = max(CONTROL_HEIGHT + 8, tile_height + margins.top() + margins.bottom())
        self.field.setMinimumHeight(field_height)
        preview_height = 0 if self.preview.isHidden() else self.preview.heightForWidth(width) + self.layout().spacing()
        self.setMinimumHeight(field_height + preview_height)

    def _show_buttons(self, symbols):
        while self._tiles.count():
            self._tiles.takeAt(0)
        for symbol in tuple(self.buttons):
            if symbol not in symbols:
                button = self.buttons.pop(symbol)
                button.hide()
                button.deleteLater()
        for symbol in symbols:
            button = self.buttons.get(symbol)
            if button is None:
                button = MeamOrderButton(symbol)
                button.move_requested.connect(lambda offset, key=symbol: self._move(key, offset))
                button.drag_moved.connect(lambda position, hotspot, tile=button: self._drag(tile, position, hotspot))
                button.drag_finished.connect(lambda position, tile=button: self._drop(tile, position))
                button.drag_canceled.connect(self._clear_drag_preview)
                self.buttons[symbol] = button
            self._tiles.addWidget(button)
            button.show()
        for first, second in zip(symbols, symbols[1:]):
            QWidget.setTabOrder(self.buttons[first], self.buttons[second])
        self._tiles.invalidate()
        self._tiles.activate()

    def _visible_order(self):
        return [self._tiles.itemAt(index).widget().text() for index in range(self._tiles.count())]

    def _move(self, symbol, offset):
        visible = self._visible_order()
        source = visible.index(symbol)
        self._move_to(visible, source, source + offset)

    def _move_to(self, visible, source, target):
        if source == target or not 0 <= target < len(visible):
            return
        visible.insert(target, visible.pop(source))
        selected = set(self._tokens.values())
        reordered = iter(dict.fromkeys(self._tokens[symbol] for symbol in visible))
        self._set_order(next(reordered) if token in selected else token for token in self._order)

    def _drag(self, button, position, hotspot):
        if self._drag_preview is None:
            self._drag_preview = QLabel(self.window())
            self._drag_preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._drag_preview.setPixmap(button.grab())
            self._drag_preview.setFixedSize(button.size())
            self._drag_preview.raise_()
            self._drag_hotspot = hotspot
        self._position_drag_preview(position)
        self._drag_preview.show()

    def _position_drag_preview(self, position):
        preview = self._drag_preview
        local = self.field.mapFromGlobal(position) - self._drag_hotspot
        x = min(max(local.x(), -self.HORIZONTAL_OVERHANG),
                self.field.width() + self.HORIZONTAL_OVERHANG - preview.width())
        y = min(max(local.y(), -self.VERTICAL_OVERHANG),
                self.field.height() + self.VERTICAL_OVERHANG - preview.height())
        preview.move(self.field.mapTo(self.window(), QPoint(x, y)))
        return QPoint(x + preview.width() // 2, y + preview.height() // 2)

    def _drop(self, button, position):
        if self._drag_preview is None:
            return
        center = self._position_drag_preview(position)
        self._clear_drag_preview()
        visible = self._visible_order()
        # Choose the closest row first, then the closest tile within that row.
        def distance(symbol):
            offset = self.buttons[symbol].geometry().center() - center
            return abs(offset.y()), abs(offset.x())

        target = min(visible, key=distance)
        self._move_to(visible, visible.index(button.text()), visible.index(target))

    def _clear_drag_preview(self):
        if self._drag_preview is not None:
            self._drag_preview.hide()
            self._drag_preview.deleteLater()
            self._drag_preview = None


class AlloyElements(QWidget):
    changed = Signal()
    selection_changed = Signal()
    ROWS_PER_COLUMN = 3
    CELL_SIZE = 45

    def __init__(self, defaults, parent=None, *, symbol_font_size=PERIODIC_TABLE_DEFAULT_FONT_SIZE, preferences=None):
        super().__init__(parent)
        self._symbol_font_size = symbol_font_size
        self._preferences = preferences
        self._last_shares = {}
        self.cells = {}
        self.rows = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        table = QWidget()
        self.table = table
        table.setObjectName("mdPeriodicTable")
        table.setAccessibleName("Periodic Table")
        table.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(1)
        for period, symbols in enumerate(PERIODS):
            for group, symbol in enumerate(symbols.split()):
                if symbol != ".":
                    self._add_cell(grid, period, group, symbol)
        grid.setRowMinimumHeight(7, self.CELL_SIZE + 3)
        self.family_colors_button = QToolButton()
        self.family_colors_button.setObjectName("mdPeriodicFamilyColors")
        self.family_colors_button.setCheckable(True)
        self.family_colors_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.family_colors_button.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
        self.family_colors_button.setIconSize(QSize(15, 15))
        icon = Path(__file__).resolve().parent / "assets" / "ui" / "periodic-family-colors.svg"
        self.family_colors_button.setIcon(QIcon(str(icon)))
        description = "Color periodic table borders by element family"
        self.family_colors_button.setAccessibleName(description)
        self.family_colors_button.setToolTip(description)
        self.family_colors_button.clicked.connect(self._toggle_family_colors)
        grid.addWidget(self.family_colors_button, grid.rowCount() - 1, 0,
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        layout.addWidget(table, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(6)
        divider = QFrame()
        divider.setObjectName("mdCompositionDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addSpacing(6)
        self.list_layout = QGridLayout()
        self.list_layout.setVerticalSpacing(2)
        self.list_layout.setHorizontalSpacing(7)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(self.list_layout)
        total_row = QHBoxLayout()
        total_row.setSpacing(4)
        label = QLabel("Total")
        self.total_field = QLineEdit()
        self.total_field.setObjectName("mdCompositionTotal")
        self.total_field.setReadOnly(True)
        self.total_field.setFixedSize(112, CONTROL_HEIGHT)
        label.setBuddy(self.total_field)
        total_row.addWidget(label)
        total_row.addWidget(self.total_field)
        total_row.addStretch()
        layout.addLayout(total_row)
        for symbol, share in defaults:
            self.add_element(symbol, share)
        self.update_total()
        self._update_table_style()

    def set_family_colors_enabled(self, enabled):
        self.family_colors_button.setChecked(enabled)
        self._update_table_style()

    def _toggle_family_colors(self, enabled):
        if self._preferences is not None:
            self._preferences.setValue(PERIODIC_TABLE_FAMILY_COLORS, enabled)
            self._preferences.sync()
        self._update_table_style()

    def set_symbol_font_size(self, size):
        self._symbol_font_size = size
        self._update_table_style()

    def _update_table_style(self):
        font = f"QToolButton {{ font-size: {self._symbol_font_size}px; }}"
        borders = FAMILY_BORDER_STYLE if self.family_colors_button.isChecked() else ""
        self.table.setStyleSheet(font + borders)

    def _add_cell(self, grid, period, group, symbol):
        cell = QToolButton()
        cell.setProperty("preserveLabelText", True)
        cell.setText(symbol)
        cell.setAccessibleName(symbol)
        cell.setCheckable(True)
        family = _element_family(period, group, symbol)
        cell.setProperty("elementFamily", family)
        cell.setToolTip(family)
        cell.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        cell.setFixedSize(self.CELL_SIZE, self.CELL_SIZE)
        cell.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        action = QAction("Add", cell)
        action.triggered.connect(lambda _checked=False: self.add_element(symbol))
        cell.addAction(action)
        cell.clicked.connect(lambda checked: self._set_selected(symbol, checked))
        self.cells[symbol] = cell, action
        grid.addWidget(cell, period, group)

    def _set_selected(self, symbol, checked):
        if checked:
            self.add_element(symbol)
        else:
            self.remove_element(symbol)

    def _mark_added(self, symbol, added):
        cell, action = self.cells[symbol]
        action.setEnabled(not added)
        cell.setChecked(added)

    def _remember_share(self, symbol, value):
        if self._preferences is None:
            self._last_shares[symbol] = value
        else:
            self._preferences.setValue(f"esen/md/lastElementShare/{symbol}", value)

    def add_element(self, symbol, share=None):
        if symbol in self.rows:
            return
        if share is None:
            share = (self._last_shares.get(symbol, 0.0) if self._preferences is None else
                     self._preferences.value(f"esen/md/lastElementShare/{symbol}", 0.0, type=float))
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        label = QLabel(symbol)
        label.setProperty("preserveLabelText", True)
        label.setFixedWidth(26)
        layout.addWidget(label)
        percent = CompactDoubleSpinBox()
        percent.setDecimals(4)
        percent.setRange(0, 100)
        percent.setValue(share)
        percent.setAccessibleName(f"{symbol} (%)")
        label.setBuddy(percent)
        field = stepper_with_unit(percent, "%")
        field.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(field)
        remove = QPushButton("Remove")
        remove.setAutoDefault(False)
        remove.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        remove.setFixedHeight(CONTROL_HEIGHT)
        remove.clicked.connect(lambda _checked=False: self.remove_element(symbol))
        layout.addWidget(remove)
        self._place_row(row, len(self.rows))
        self.rows[symbol] = row, percent
        self._mark_added(symbol, True)
        percent.valueChanged.connect(self.update_total)
        percent.valueChanged.connect(lambda value: self._remember_share(symbol, value))
        percent.editingFinished.connect(self.update_total)
        percent.lineEdit().textEdited.connect(lambda text: self._show_edit_total(percent, text))
        self.update_total()
        self.selection_changed.emit()

    def _place_row(self, row, index):
        column, line = divmod(index, self.ROWS_PER_COLUMN)
        if column and line == 0 and self.list_layout.itemAtPosition(0, 2 * column - 1) is None:
            divider = QFrame()
            divider.setObjectName("mdCompositionDivider")
            divider.setFixedWidth(1)
            self.list_layout.addWidget(divider, 0, 2 * column - 1, self.ROWS_PER_COLUMN, 1)
        self.list_layout.addWidget(row, line, 2 * column)

    def remove_element(self, symbol, *, focus=True, remember=True):
        row, percent = self.rows[symbol]
        if remember:
            percent.interpretText()
            self._remember_share(symbol, percent.value())
        del self.rows[symbol]
        self.list_layout.removeWidget(row)
        row.hide()
        row.deleteLater()
        for index, (remaining, _) in enumerate(self.rows.values()):
            self.list_layout.removeWidget(remaining)
            self._place_row(remaining, index)
        columns, remainder = divmod(len(self.rows), self.ROWS_PER_COLUMN)
        if columns and remainder == 0:
            divider = self.list_layout.itemAtPosition(0, 2 * columns - 1).widget()
            self.list_layout.removeWidget(divider)
            divider.hide()
            divider.deleteLater()
        self._mark_added(symbol, False)
        if focus:
            self.cells[symbol][0].setFocus()
        self.update_total()
        self.selection_changed.emit()

    def composition(self):
        return ", ".join(f"{symbol}:{percent.value():.4f}" for symbol, (_, percent) in self.rows.items())

    def percentages(self):
        return tuple((symbol, percent.value()) for symbol, (_, percent) in self.rows.items())

    def _show_edit_total(self, edited, text):
        state, _, _ = edited.validate(text, len(text))
        if state == QValidator.State.Acceptable:
            self._show_total(edited, edited.valueFromText(text))

    def _show_total(self, edited=None, pending=0):
        total = sum((Decimal(f"{pending if percent is edited else percent.value():.4f}")
                     for _, percent in self.rows.values()), Decimal(0))
        text = format(total.normalize(), "f").replace(".", self.locale().decimalPoint())
        self.total_field.setText(f"{text} %")
        self.total_field.setStyleSheet("color: #0F172A;" if total == 100 else "color: #991B1B;")

    def update_total(self, *_):
        self._show_total()
        self.changed.emit()
