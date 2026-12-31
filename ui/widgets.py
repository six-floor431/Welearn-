"""自定义现代桌面控件: 平滑开关、状态胶囊、分段选择器、拟人预设卡片与指标卡片。"""
from __future__ import annotations

from typing import List, Tuple

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class ToggleSwitch(QAbstractButton):
    """自绘现代圆角滑动开关，带平滑过渡动画。"""

    def __init__(self, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._offset = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def get_offset(self) -> float:
        return self._offset

    def set_offset(self, value: float) -> None:
        self._offset = value
        self.update()

    offset = Property(float, get_offset, set_offset)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        self._offset = 1.0 if checked else 0.0
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        r = h / 2.0

        if not self.isEnabled():
            track_color = QColor("#CBD5E1")
        elif self.isChecked():
            track_color = QColor("#2563EB")
        else:
            track_color = QColor("#CBD5E1")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), r, r)
        p.drawPath(path)

        margin = 3.0
        knob_d = h - margin * 2
        x = margin + (w - margin * 2 - knob_d) * self._offset
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x, margin, knob_d, knob_d))
        p.end()


class StatusBadge(QFrame):
    """带彩色指示圆点的状态胶囊。"""

    STYLES = {
        "idle": ("#F1F5F9", "#CBD5E1", "#475569", "#94A3B8"),
        "info": ("#EFF6FF", "#BFDBFE", "#1D4ED8", "#2563EB"),
        "safe": ("#ECFDF5", "#A7F3D0", "#047857", "#10B981"),
        "warn": ("#FFFBEB", "#FDE68A", "#B45309", "#F59E0B"),
        "danger": ("#FEF2F2", "#FECACA", "#B91C1C", "#EF4444"),
    }

    def __init__(self, text: str = "待命", tone: str = "idle", parent: QWidget | None = None):
        super().__init__(parent)
        self._dot = QLabel(self)
        self._dot.setFixedSize(8, 8)
        self._label = QLabel(text, self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 12, 0)
        layout.setSpacing(7)
        layout.addWidget(self._dot)
        layout.addWidget(self._label)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_state(text, tone)

    def set_state(self, text: str, tone: str = "idle") -> None:
        bg, border, fg, dot = self.STYLES.get(tone, self.STYLES["idle"])
        self._label.setText(text)
        self.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 13px; }}"
            f"QLabel {{ border: none; background: transparent; color: {fg}; font-size: 12px; font-weight: 600; }}"
        )
        self._dot.setStyleSheet(f"background-color: {dot}; border-radius: 4px; border: none;")

    def text(self) -> str:
        return self._label.text()


class SegmentedControl(QFrame):
    """多选项分段切换器。"""

    changed = Signal(str)

    def __init__(self, options: List[Tuple[str, str]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SegmentedBox")
        self._buttons: dict[str, QPushButton] = {}
        self._current = ""

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)

        for key, label in options:
            btn = QPushButton(label, self)
            btn.setObjectName("SegBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self.set_current(k, emit_signal=True))
            layout.addWidget(btn, 1)
            self._buttons[key] = btn

        if options:
            self.set_current(options[0][0], emit_signal=False)

    def current(self) -> str:
        return self._current

    def set_current(self, key: str, emit_signal: bool = False) -> None:
        if key not in self._buttons:
            return
        changed = key != self._current
        self._current = key
        for k, btn in self._buttons.items():
            btn.setProperty("active", k == key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if emit_signal and changed:
            self.changed.emit(key)

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        for btn in self._buttons.values():
            btn.setEnabled(enabled)


class PresetCard(QFrame):
    """可点击的拟人策略预设卡片。"""

    clicked = Signal(str)

    def __init__(self, key: str, title: str, badge: str, desc: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("PresetCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        top = QHBoxLayout()
        top.setSpacing(6)
        title_lbl = QLabel(title, self)
        title_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #0F172A; border: none; background: transparent;")
        badge_lbl = QLabel(badge, self)
        badge_lbl.setStyleSheet(
            "background-color: #DBEAFE; color: #1D4ED8; border-radius: 9px; "
            "padding: 2px 8px; font-size: 11px; font-weight: 600; border: none;"
        )
        top.addWidget(title_lbl)
        top.addStretch()
        top.addWidget(badge_lbl)

        desc_lbl = QLabel(desc, self)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size: 12px; color: #475569; border: none; background: transparent; line-height: 1.4;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addWidget(desc_lbl)
        layout.addStretch()

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mousePressEvent(event)


class MetricCard(QFrame):
    """简洁的统计数值卡片。"""

    def __init__(self, label: str, value: str = "0", accent: str = "#0F172A", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Card")
        self._title = QLabel(label, self)
        self._title.setStyleSheet("color: #64748B; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        self._value = QLabel(value, self)
        self._value.setStyleSheet(
            f"color: {accent}; font-size: 22px; font-weight: 700; border: none; background: transparent;"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        layout.addWidget(self._title)
        layout.addWidget(self._value)

    def set_value(self, value: str) -> None:
        self._value.setText(value)
