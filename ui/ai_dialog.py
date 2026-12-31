"""AI 助答与扩展作业自动化策略配置弹窗（支持任意 OpenAI 兼容接口，API Key 仅驻留内存不落盘）。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ai_assistant import AI_PROVIDER_PRESETS, AIAssistantConfig
from ui.workers import AITestWorker


class AIConfigDialog(QDialog):
    """为试卷作答、主观写作、讨论回帖与口语稿提供可选 AI 助答配置。"""

    def __init__(self, current: AIAssistantConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 助答与扩展作业策略配置")
        self.setMinimumWidth(520)
        self._initial = AIAssistantConfig.from_dict({**current.to_safe_dict(), "api_key": current.api_key})
        self._test_worker: Optional[AITestWorker] = None
        self._build_ui()
        self._load_values(self._initial)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        intro = QLabel(
            "配置任意 OpenAI 兼容接口（如 DeepSeek、通义千问、Kimi、智谱、OpenAI 或本地 Ollama）后，"
            "系统可在处理独立试卷、主观写作、讨论互评与口语任务时按真实题目要求智能生成答案与正文。\n"
            "安全提示：API Key 仅保存在当前运行内存中，关闭窗口后绝不写入本地明文配置文件。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #475569; font-size: 12px;")
        root.addWidget(intro)

        self.enabled_cb = QCheckBox("启用 AI 智能助答与写作生成", self)
        self.enabled_cb.setStyleSheet("font-weight: 600; color: #0F172A;")
        self.enabled_cb.toggled.connect(self._update_field_states)
        root.addWidget(self.enabled_cb)

        form = QFormLayout()
        form.setSpacing(10)

        self.provider_combo = QComboBox(self)
        for key, meta in AI_PROVIDER_PRESETS.items():
            self.provider_combo.addItem(meta["name"], key)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("接口预设", self.provider_combo)

        self.base_url_edit = QLineEdit(self)
        self.base_url_edit.textEdited.connect(self._on_endpoint_edited)
        self.base_url_edit.setPlaceholderText("例如 https://api.deepseek.com/v1")
        form.addRow("API Base URL", self.base_url_edit)

        self.model_edit = QLineEdit(self)
        self.model_edit.setPlaceholderText("例如 deepseek-chat / qwen-plus / gpt-4o-mini")
        form.addRow("模型名称", self.model_edit)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.api_key_edit = QLineEdit(self)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("填入 API Key（本地 Ollama 可留空）")
        self.show_key_cb = QCheckBox("显示", self)
        self.show_key_cb.toggled.connect(
            lambda on: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.show_key_cb)
        form.addRow("API Key", key_row)

        root.addLayout(form)

        self.auto_submit_exam_cb = QCheckBox(
            "独立试卷答题完成后自动提交交卷（取消勾选则仅保存答案草稿 JSON 到本地供人工核对）",
            self,
        )
        self.auto_generate_assets_cb = QCheckBox(
            "未绑定本地文件时自动生成素材（附件作业自动生成 Word .docx，口语作业离线合成英文朗读 .wav）",
            self,
        )
        root.addWidget(self.auto_submit_exam_cb)
        root.addWidget(self.auto_generate_assets_cb)

        self.status_lbl = QLabel("", self)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
        root.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.test_btn = QPushButton("测试接口连接", self)
        self.test_btn.clicked.connect(self._on_test_clicked)
        btn_row.addWidget(self.test_btn)
        btn_row.addStretch()

        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("应用配置", self)
        save_btn.setObjectName("PrimaryBtn")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _load_values(self, cfg: AIAssistantConfig) -> None:
        self.enabled_cb.setChecked(cfg.enabled)
        self.provider_combo.blockSignals(True)
        idx = self.provider_combo.findData(cfg.provider)
        self.provider_combo.setCurrentIndex(max(0, idx))
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(cfg.base_url)
        self.model_edit.setText(cfg.model)
        self.api_key_edit.setText(cfg.api_key)
        self.auto_submit_exam_cb.setChecked(cfg.auto_submit_exam)
        self.auto_generate_assets_cb.setChecked(cfg.auto_generate_assets)
        self._update_field_states(cfg.enabled)

    def _on_endpoint_edited(self, _value: str) -> None:
        if self.api_key_edit.text():
            self.api_key_edit.clear()
            self.show_key_cb.setChecked(False)
            self.status_lbl.setText("接口地址已变化，请重新填写对应的 API Key。")

    def _on_provider_changed(self, _idx: int) -> None:
        self._on_endpoint_edited("")
        key = str(self.provider_combo.currentData() or "custom")
        preset = AI_PROVIDER_PRESETS.get(key)
        if preset and key != "custom":
            self.base_url_edit.setText(preset["base_url"])
            self.model_edit.setText(preset["model"])

    def _update_field_states(self, enabled: bool) -> None:
        for w in (self.provider_combo, self.base_url_edit, self.model_edit, self.api_key_edit, self.show_key_cb, self.test_btn):
            w.setEnabled(enabled and self._test_worker is None)

    def build_config(self) -> AIAssistantConfig:
        return AIAssistantConfig(
            enabled=self.enabled_cb.isChecked(),
            provider=str(self.provider_combo.currentData() or "custom"),
            base_url=self.base_url_edit.text().strip(),
            api_key=self.api_key_edit.text().strip(),
            model=self.model_edit.text().strip(),
            timeout_seconds=self._initial.timeout_seconds,
            auto_submit_exam=self.auto_submit_exam_cb.isChecked(),
            auto_generate_assets=self.auto_generate_assets_cb.isChecked(),
        )

    def _on_test_clicked(self) -> None:
        if self._test_worker is not None:
            return
        cfg = self.build_config()
        if not cfg.is_ready():
            QMessageBox.warning(self, "配置不完整", "请先填写 API Base URL、模型名称和 API Key。")
            return
        self.test_btn.setEnabled(False)
        self.status_lbl.setStyleSheet("color: #2563EB; font-size: 12px;")
        self.status_lbl.setText("正在向模型发送连通性测试请求...")
        owner = self.parentWidget()
        managed = hasattr(owner, "_track_worker")
        worker = AITestWorker(cfg, owner if managed else self)
        worker.finished_test.connect(self._on_test_finished)
        self._test_worker = worker
        self._update_field_states(False)
        if managed:
            owner._track_worker(worker)
        else:
            worker.finished.connect(worker.deleteLater)
            worker.start()

    def _on_test_finished(self, ok: bool, msg: str) -> None:
        if self.sender() is not self._test_worker:
            return
        self._test_worker = None
        self._update_field_states(self.enabled_cb.isChecked())
        if ok:
            self.status_lbl.setStyleSheet("color: #059669; font-size: 12px; font-weight: 600;")
            self.status_lbl.setText(msg)
        else:
            self.status_lbl.setStyleSheet("color: #DC2626; font-size: 12px;")
            self.status_lbl.setText(f"测试失败: {msg}")

    def _stop_test_worker(self) -> None:
        worker = self._test_worker
        self._test_worker = None
        if worker is not None:
            try:
                worker.finished_test.disconnect(self._on_test_finished)
            except Exception:
                pass
            if worker.parent() is self and worker.isRunning():
                worker.wait()

    def done(self, r: int) -> None:
        self._stop_test_worker()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._stop_test_worker()
        super().closeEvent(event)
