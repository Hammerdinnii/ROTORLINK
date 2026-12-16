"""OPENDJ's app icon and the coloured initials on each plugin card.

The icon is drawn in code, so the window, the Windows ``.ico``
(``tools/make_app_icon.py`` writes ``packaging/windows/opendj.ico`` from this)
and any size in between come from one design: a pair of goggles on a blue tile.
"""
from __future__ import annotations

import hashlib
import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap

#: Colours for the initials tiles. OPENDJ's own plugins take them in order;
#: a third-party plugin gets one from its id, so it keeps it across restarts.
TILE_COLORS = ("#2f81f7", "#8957e5", "#1f9d8b", "#d4762c", "#c2417a", "#3f9b48",
               "#5b6bd6", "#b0861a")


def paint_app_icon(p: QPainter, size: int) -> None:
    """Draw the icon into a ``size`` × ``size`` square at the painter's origin."""
    s = size / 256.0
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)

    tile = QRectF(8 * s, 8 * s, 240 * s, 240 * s)
    grad = QLinearGradient(tile.topLeft(), tile.bottomRight())
    grad.setColorAt(0.0, QColor("#4a97ff"))
    grad.setColorAt(1.0, QColor("#1546b3"))
    p.setBrush(grad)
    p.drawRoundedRect(tile, 58 * s, 58 * s)

    # the goggles: a white body with a nose cut-out, two dark lenses
    body = QPainterPath()
    body.addRoundedRect(QRectF(30 * s, 78 * s, 196 * s, 104 * s), 46 * s, 46 * s)
    nose = QPainterPath()
    nose.addEllipse(QPointF(128 * s, 186 * s), 28 * s, 34 * s)
    p.setBrush(QColor("#ffffff"))
    p.drawPath(body.subtracted(nose))

    p.setBrush(QColor("#0f2a63"))
    for x in (52, 140):
        p.drawRoundedRect(QRectF(x * s, 100 * s, 64 * s, 54 * s), 24 * s, 24 * s)
    p.setBrush(QColor(255, 255, 255, 110))                      # a glint on each lens
    for x in (64, 152):
        p.drawEllipse(QRectF(x * s, 108 * s, 18 * s, 12 * s))


def app_icon_image(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    paint_app_icon(p, size)
    p.end()
    return img


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(app_icon_image(size)))
    return icon


def initials(name: str) -> str:
    """Two letters for a plugin's tile: "Sim Display" → "SD", "On-goggles Menu"
    → "OM", "Picture-in-picture" → "PP", "Timer" → "Ti"."""
    words = [w for w in re.split(r"[\s/&+,]+", name) if re.search(r"[A-Za-z0-9]", w)]
    if not words:
        return "?"
    if len(words) == 1:
        parts = [p for p in re.split(r"[^A-Za-z0-9]+", words[0]) if p]
        if len(parts) > 1:
            return (parts[0][0] + parts[-1][0]).upper()
        return parts[0][:2].capitalize() if parts else "?"
    first, second = (re.sub(r"[^A-Za-z0-9]", "", w) for w in words[:2])
    return (first[:1] + second[:1]).upper()


def tile_color(plugin_id: str, index: int, built_in: bool) -> str:
    if built_in:
        return TILE_COLORS[index % len(TILE_COLORS)]
    digest = hashlib.sha256(plugin_id.encode("utf-8")).digest()
    return TILE_COLORS[digest[0] % len(TILE_COLORS)]
