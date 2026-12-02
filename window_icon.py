"""Render square, proportional artwork for captions and Windows taskbar icons."""

from collections import OrderedDict

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBitmap, QIcon, QImage, QPainter, QPixmap, QRegion


_ICON_SIZES = (16, 20, 24, 25, 30, 32, 35, 40, 45, 48, 50, 60, 64, 96, 128, 256)
_CACHE = OrderedDict()


def _square_pixmap(icon, size):
    # Rasterize scalable artwork above the target size for clean small edges.
    source = icon.pixmap(QSize(size * 2, size * 2), 1.0).toImage()
    if source.isNull():
        return QPixmap()
    mask = source.createAlphaMask(Qt.ImageConversionFlag.ThresholdDither)
    if not mask.isNull():
        visible = QRegion(QBitmap.fromImage(mask)).boundingRect()
        if not visible.isEmpty():
            source = source.copy(visible.adjusted(-1, -1, 1, 1).intersected(source.rect()))
    padding = max(1, size // 16)
    span = size - 2 * padding
    artwork = source.scaled(span, span, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.drawImage((size - artwork.width()) // 2, (size - artwork.height()) // 2, artwork)
    painter.end()
    return QPixmap.fromImage(image)


def square_window_icon(icon):
    """Provide square frames up to 256 px without distorting the artwork."""
    if icon.isNull():
        return icon
    key = icon.cacheKey()
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    square = QIcon()
    for size in _ICON_SIZES:
        pixmap = _square_pixmap(icon, size)
        if not pixmap.isNull():
            square.addPixmap(pixmap)
    _CACHE[key] = square
    _CACHE[square.cacheKey()] = square
    while len(_CACHE) > 64:
        _CACHE.popitem(last=False)
    return square


def set_square_window_icon(window, icon=None):
    current = window.windowIcon()
    icon = current if icon is None else icon
    if icon.isNull() or icon.cacheKey() == current.cacheKey() == getattr(window, "_square_window_icon_key", None):
        return
    square = square_window_icon(icon)
    if square.isNull():
        return
    window._square_window_icon_key = square.cacheKey()
    if square.cacheKey() != current.cacheKey() or not window.testAttribute(Qt.WidgetAttribute.WA_SetWindowIcon):
        window.setWindowIcon(square)
