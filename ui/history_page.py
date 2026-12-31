"""运行记录页面: 展示历史执行统计指标、详细记录表及导出/清空功能。"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from behavior import format_duration
from ui.icons import svg_icon
from ui.widgets import MetricCard


class HistoryPage(QWidget):
    """任务运行历史与统计页面。"""

    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._records: List[Dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 20)
        layout.setSpacing(14)

        # 顶部 4 张汇总指标卡片
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.m_runs = MetricCard("累计执行次数", "0", "#0F172A", self)
        self.m_sections = MetricCard("累计处理小节", "0", "#2563EB", self)
        self.m_duration = MetricCard("累计模拟时长", "0 秒", "#059669", self)
        self.m_rate = MetricCard("任务综合成功率", "--", "#0284C7", self)
        for card in (self.m_runs, self.m_sections, self.m_duration, self.m_rate):
            metrics.addWidget(card, 1)
        layout.addLayout(metrics)

        # 表格卡片
        card = QFrame(self)
        card.setObjectName("Card")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 16)
        c_lay.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("近期任务执行明细", card)
        title.setObjectName("CardTitle")
        self.export_btn = QPushButton("导出 CSV", card)
        self.export_btn.setIcon(svg_icon("download", "#334155", 15))
        self.export_btn.clicked.connect(self._export_csv)
        self.clear_btn = QPushButton("清空记录", card)
        self.clear_btn.setIcon(svg_icon("trash", "#DC2626", 15))
        self.clear_btn.setObjectName("DangerBtn")
        self.clear_btn.clicked.connect(self._confirm_clear)
        head.addWidget(title)
        head.addStretch()
        head.addWidget(self.export_btn)
        head.addWidget(self.clear_btn)
        c_lay.addLayout(head)

        self.table = QTableWidget(0, 8, card)
        self.table.setHorizontalHeaderLabels([
            "完成时间", "课程名称", "模式", "拟人档位",
            "处理/规划", "成/败/跳", "模拟时长", "状态",
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        c_lay.addWidget(self.table, 1)

        layout.addWidget(card, 1)

    def set_records(self, records: List[Dict[str, Any]]) -> None:
        self._records = list(records)
        self.table.setRowCount(len(self._records))

        total_proc = 0
        total_ok = 0
        total_fail = 0
        total_sec = 0

        for row, rec in enumerate(self._records):
            proc = int(rec.get("processed", 0))
            plan = int(rec.get("total", 0))
            ok = int(rec.get("succeed", 0))
            fail = int(rec.get("failed", 0))
            skip = int(rec.get("skipped", 0))
            sec = int(rec.get("simulated_seconds", 0))

            total_proc += proc
            total_ok += ok
            total_fail += fail
            total_sec += sec

            vals = [
                str(rec.get("timestamp", "")),
                str(rec.get("course", "")),
                str(rec.get("mode_label", "")),
                str(rec.get("preset_label", "")),
                f"{proc} / {plan}",
                f"{ok} / {fail} / {skip}",
                format_duration(sec),
                str(rec.get("status", "")),
            ]
            for col, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if col in (0, 2, 3, 4, 5, 6, 7):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)

        self.m_runs.set_value(str(len(self._records)))
        self.m_sections.set_value(str(total_proc))
        self.m_duration.set_value(format_duration(total_sec))
        denom = total_ok + total_fail
        self.m_rate.set_value(f"{(total_ok / denom * 100):.1f}%" if denom > 0 else "--")

    def _export_csv(self) -> None:
        if not self._records:
            QMessageBox.information(self, "提示", "当前暂无可导出的运行记录。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出运行记录", "welearn_jiefang_history.csv", "CSV 文件 (*.csv)"
        )
        if not path:
            return
        headers = ["timestamp", "course", "mode_label", "preset_label", "processed", "total", "succeed", "failed", "skipped", "simulated_seconds", "status"]
        try:
            with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
                writer.writeheader()
                for record in self._records:
                    writer.writerow({
                        key: "'" + val if isinstance(val, str) and val.lstrip().startswith(("=", "+", "-", "@")) else val
                        for key, val in record.items()
                    })
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", f"无法写入 CSV，请关闭占用文件的应用后重试。\n{exc}")
            return
        QMessageBox.information(self, "导出成功", f"已成功导出 {len(self._records)} 条记录。")

    def _confirm_clear(self) -> None:
        if not self._records:
            return
        reply = QMessageBox.question(
            self,
            "确认清空",
            "确定要清空全部本地历史运行记录吗？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_requested.emit()
