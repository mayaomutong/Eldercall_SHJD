from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget


COLORS = {
    "online": "#168477",
    "offline": "#637981",
    "waiting": "#a85624",
    "active": "#465ea6",
    "retired": "#8a7185",
}
SIGNALS = {
    "online": "#6de1bb",
    "offline": "#a2bac3",
    "waiting": "#ffb770",
    "active": "#bac5fc",
    "retired": "#cfb7ca",
}
INK = "#142e33"
MUTED = "#4e686d"
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


@dataclass(frozen=True)
class Node:
    key: str
    name: str
    detail: str = ""
    state: str = "online"
    status: str = ""
    icon: str = "community"
    kind: str = "leaf"


def draw_text(painter, rect, value, color, size, *, bold=False, alignment=LEFT):
    font = painter.font()
    font.setPixelSize(size)
    font.setBold(bold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    text = QFontMetrics(font).elidedText(value, Qt.TextElideMode.ElideRight, max(0, int(rect.width())))
    painter.drawText(rect, alignment, text)


def rounded(painter, rect, radius, fill, border=None, width=1):
    painter.setBrush(QColor(fill))
    painter.setPen(QPen(QColor(border), width) if border else Qt.PenStyle.NoPen)
    painter.drawRoundedRect(rect, radius, radius)


def stroke(painter, points, color, width=1.25):
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


def icon(painter, kind, x, y, color, scale=1.0):
    painter.save()
    painter.translate(x, y)
    painter.scale(scale, scale)
    pen = QPen(QColor(color), 1.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "server":
        for top in (-8, 1):
            painter.drawRoundedRect(QRectF(-9, top, 18, 7), 2, 2)
            painter.drawPoint(QPointF(-5, top + 3.5))
    elif kind == "care":
        painter.drawEllipse(QPointF(0, -4), 4, 4)
        path = QPainterPath(QPointF(-8, 8))
        path.cubicTo(-8, 1, 8, 1, 8, 8)
        painter.drawPath(path)
    elif kind == "family":
        stroke(painter, [(-9, -1), (0, -8), (9, -1), (7, -1), (7, 7), (-7, 7), (-7, -1)], color, 1.5)
        stroke(painter, [(-2, 7), (-2, 2), (2, 2), (2, 7)], color, 1.5)
    else:
        painter.drawRoundedRect(QRectF(-8, -7, 16, 14), 2, 2)
        for column in (-4, 0, 4):
            painter.drawLine(QPointF(column, -3), QPointF(column, 3))
    painter.restore()


class MapNode(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.node = None
        self.selected = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def set_node(self, node, selected):
        if self.node == node and self.selected == selected:
            return
        self.node, self.selected = node, selected
        text = "，".join(value for value in (node.name, node.detail, node.status) if value)
        self.setText(node.name)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.update()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.node.kind in ("hub", "orb"):
            self.draw_orb(painter)
        else:
            self.draw_card(painter)

    def draw_orb(self, painter):
        node = self.node
        hub = node.kind == "hub"
        x, y = self.width() / 2, 33
        radius = 28 if hub else 23
        signal = SIGNALS[node.state]
        highlight = self.selected or self.hasFocus() or self.underMouse()
        if hub or highlight:
            painter.setPen(QPen(QColor("#59817e" if hub else signal), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(x, y), radius + 4, radius + 4)
        painter.setPen(QPen(QColor(signal), 2.0 if highlight or hub else 1.5))
        painter.setBrush(QColor("#284847" if highlight or hub else "#183238"))
        painter.drawEllipse(QPointF(x, y), radius, radius)
        icon(painter, node.icon, x, y, "#e5f4ef", 1.2 if hub else 1)
        if node.status:
            painter.setPen(QPen(QColor("#172e34"), 2))
            painter.setBrush(QColor(signal))
            painter.drawEllipse(QPointF(x + radius * 0.72, y + radius * 0.71), 5.4, 5.4)
        draw_text(painter, QRectF(3, 62, self.width() - 6, 20), node.name, "#f2faf7", 14, bold=True, alignment=CENTER)
        draw_text(painter, QRectF(3, 83, self.width() - 6, 15), node.detail,
                  signal if node.status else "#a8c3bf", 11, alignment=CENTER)

    def draw_card(self, painter):
        node = self.node
        width, height = self.width(), self.height()
        focused = self.selected or self.hasFocus()
        root = node.kind == "root"
        branch = node.kind == "branch"
        if root:
            background, border = "#193c40", "#193c40"
            name, detail, icon_color, tile = "#f3fbf8", "#b3cec7", "#a8ead4", "#2a5152"
        else:
            background = "#e8f4ee" if focused else "#f3f9f5" if self.underMouse() or branch else "#ffffff"
            border = "#367a6e" if focused else "#d4e3dc"
            name, detail, icon_color, tile = INK, MUTED, "#237667", "#e9f4ec"
        rounded(painter, QRectF(0.5, 0.5, width - 1, height - 1), 12, background, border, 1.4 if focused else 1)
        rounded(painter, QRectF(9, (height - 30) / 2, 30, 30), 9, tile)
        icon(painter, node.icon, 24, height / 2, icon_color, 0.9)
        status_width = 0
        if node.status:
            font = painter.font()
            font.setPixelSize(11)
            status_width = QFontMetrics(font).horizontalAdvance(node.status) + 14
            status_x = width - status_width - 8
            color = COLORS[node.state]
            tone = {"waiting": "#fff0da", "active": "#edf0fb", "online": "#e6f6ee"}.get(node.state, "#edf1f2")
            rounded(painter, QRectF(status_x, (height - 22) / 2, status_width, 22), 7, tone)
            draw_text(painter, QRectF(status_x, (height - 22) / 2, status_width, 22), node.status, color, 11, alignment=CENTER)
        available = width - 55 - status_width - (5 if status_width else 0) - (18 if branch else 0)
        draw_text(painter, QRectF(47, 7, available, 18), node.name, name, 13, bold=True)
        draw_text(painter, QRectF(47, 26, available, 16), node.detail, detail, 11)
        if branch:
            x, y = width - 15, height / 2
            points = [(x - 3, y - 2), (x, y + 1), (x + 3, y - 2)] if node.state == "online" else [
                (x - 1, y - 3), (x + 2, y), (x - 1, y + 3)]
            stroke(painter, points, "#4a7169", 1.5)


class MapCanvas(QWidget):
    activated = Signal(str)

    def __init__(self):
        super().__init__()
        self.nodes = {}
        self.items = ()
        self.selection = None

    def set_nodes(self, items, selection=None):
        items = tuple(items)
        if items == self.items and selection == self.selection:
            return
        self.items, self.selection = items, selection
        active = {node.key for node in items}
        for key in list(self.nodes):
            if key not in active:
                node = self.nodes.pop(key)
                node.hide()
                node.deleteLater()
        for node in items:
            if node.key not in self.nodes:
                control = MapNode(self)
                control.clicked.connect(lambda checked=False, key=node.key: self.activated.emit(key))
                self.nodes[node.key] = control
            button = self.nodes[node.key]
            button.set_node(node, node.key == selection)
            button.show()
        keys = [node.key for node in items]
        for first, second in zip(keys, keys[1:]):
            QWidget.setTabOrder(self.nodes[first], self.nodes[second])
        self.position_nodes()
        self.update()

    def resizeEvent(self, event):
        self.position_nodes()
        super().resizeEvent(event)


class NetworkMap(MapCanvas):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("后端与社区节点网络")
        self.setMinimumSize(425, 265)
        self.centers = {}

    def position_nodes(self):
        clients = [node for node in self.items if node.kind != "hub"]
        w, h = self.width(), self.height()
        cy = (h - 23) / 2
        cx = w * (0.33 if len(clients) < 3 else 0.5)
        self.centers = {"server": (cx, cy)}
        for index, node in enumerate(clients):
            if len(clients) <= 2:
                x = w * 0.70
                y = cy if len(clients) == 1 else cy + (index * 2 - 1) * min(72, h * 0.18)
            else:
                angle = 2 * math.pi * index / len(clients)
                x = cx + (w / 2 - 88) * math.cos(angle)
                y = cy + (h / 2 - 77) * math.sin(angle)
            self.centers[node.key] = x, y
        for key, button in self.nodes.items():
            x, y = self.centers[key]
            button.setGeometry(round(x - 72), round(y - 33), 144, 101)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor("#18383c"))
        gradient.setColorAt(1, QColor("#0d252c"))
        painter.fillRect(self.rect(), gradient)
        painter.setPen(QPen(QColor("#325156"), 2))
        for x in range(16, self.width(), 24):
            for y in range(16, self.height(), 24):
                painter.drawPoint(x, y)
        if not self.items:
            draw_text(painter, QRectF(self.rect()), "等待后端数据…", "#b9d0cd", 15, alignment=CENTER)
            return
        origin_x, origin_y = self.centers["server"]
        for node in self.items:
            if node.kind == "hub":
                continue
            end_x, end_y = self.centers[node.key]
            selected = node.key == self.selection
            color = SIGNALS[node.state] if selected else "#628487"
            if abs(origin_y - end_y) > 5:
                line = QPainterPath(QPointF(origin_x, origin_y))
                length = end_x - origin_x
                line.cubicTo(origin_x + length * 0.48, origin_y, end_x - length * 0.46, end_y, end_x, end_y)
                painter.setPen(QPen(QColor(color), 2.0 if selected else 1.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(line)
            else:
                stroke(painter, [(origin_x, origin_y), (end_x, end_y)], color, 2 if selected else 1.2)
        if len(self.items) == 1:
            draw_text(painter, QRectF(self.width() * 0.48, origin_y - 12, self.width() * 0.48, 25),
                      "暂无社区。可新增社区开始登记。", "#b9d0cd", 13, alignment=CENTER)


class CommunityTree(MapCanvas):
    BRANCH_TOP = 75
    BRANCH_HEIGHT = 47
    FIRST_LEAF = 136
    LEAF_HEIGHT = 47
    LEAF_STEP = 52

    def __init__(self):
        super().__init__()
        self.setAccessibleName("本社区的家庭终端与护理人员树图")
        self.setMinimumWidth(411)
        self.setMinimumHeight(235)
        self.shown_groups = ()
        self.empty = ""

    def set_tree(self, root, groups, selected, empty):
        self.empty = empty
        self.shown_groups = [(branch, tuple(leaves)) for branch, leaves in groups]
        leaves_count = max((len(leaves) for _, leaves in self.shown_groups), default=0)
        bottom = self.FIRST_LEAF + (leaves_count - 1) * self.LEAF_STEP + self.LEAF_HEIGHT
        self.setMinimumHeight(max(220, bottom + 7))
        nodes = (root, *(node for branch, leaves in self.shown_groups for node in (branch, *leaves))) if root else ()
        self.set_nodes(nodes, selected)
        self.update()

    def position_nodes(self):
        if not self.items:
            return
        width = self.width()
        self.nodes[self.items[0].key].setGeometry(width // 2 - 94, 8, 188, 48)
        half = width // 2
        for index, (branch, leaves) in enumerate(self.shown_groups):
            x = index * half + 10
            self.nodes[branch.key].setGeometry(x + 5, self.BRANCH_TOP, half - 30, self.BRANCH_HEIGHT)
            for row, leaf in enumerate(leaves):
                y = self.FIRST_LEAF + row * self.LEAF_STEP
                self.nodes[leaf.key].setGeometry(x + 24, y, half - 48, self.LEAF_HEIGHT)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#f7faf7"))
        if not self.items:
            draw_text(painter, QRectF(self.rect()), "等待社区数据…", MUTED, 15, alignment=CENTER)
            return
        root_x = self.width() / 2
        root_bottom = self.nodes[self.items[0].key].geometry().bottom() + 1
        fork = (self.BRANCH_TOP + root_bottom) / 2
        for branch, leaves in self.shown_groups:
            geometry = self.nodes[branch.key].geometry()
            branch_x = geometry.center().x()
            stroke(painter, [(root_x, root_bottom), (root_x, fork), (branch_x, fork),
                             (branch_x, self.BRANCH_TOP)], "#9dbcb0", 1.4)
            if not leaves:
                if branch.state == "online":
                    draw_text(painter, QRectF(geometry.x(), self.FIRST_LEAF, geometry.width(), 25),
                              self.empty, MUTED, 12, alignment=CENTER)
                continue
            rail = geometry.x() + 7
            last = self.nodes[leaves[-1].key].geometry()
            stroke(painter, [(rail, geometry.bottom() + 1), (rail, last.center().y())], "#a9c6bb")
            for leaf in leaves:
                card = self.nodes[leaf.key].geometry()
                color = COLORS[leaf.state] if leaf.key == self.selection else "#a9c6bb"
                stroke(painter, [(rail, card.center().y()), (card.x(), card.center().y())], color, 1.4)


class AvailabilityDial(QWidget):
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.online = self.total = 0
        self.setFixedHeight(104)
        self.setMinimumWidth(94)
        self.set_count(0, 0)

    def set_count(self, online, total):
        self.online, self.total = online, total
        self.setAccessibleName(f"{self.name}，{online} / {total}")
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = self.width() / 2
        ring = QRectF(x - 34, 6, 68, 68)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#dce9e5"), 5))
        painter.drawEllipse(ring)
        if self.total:
            pen = QPen(QColor(COLORS["online"]), 5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(ring, 90 * 16, -round(360 * 16 * self.online / self.total))
        text = f"{self.online}/{self.total}" if self.total else "—"
        draw_text(painter, QRectF(x - 32, 27, 64, 25), text, INK, 16, bold=True, alignment=CENTER)
        draw_text(painter, QRectF(0, 82, self.width(), 17), self.name, MUTED, 12, alignment=CENTER)
