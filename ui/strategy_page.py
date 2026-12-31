"""拟人策略中心页面: 预设切换、严格防并发说明、延迟/休息/心跳/配额精细配置与实时安全评分。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from behavior import HumanBehaviorConfig, PRESET_META
from ui.widgets import PresetCard, StatusBadge, ToggleSwitch


class StrategyPage(QWidget):
    """拟人化行为与防并发策略配置页。"""

    config_changed = Signal(object)     # HumanBehaviorConfig
    save_requested = Signal(object)     # HumanBehaviorConfig

    def __init__(self, initial_config: HumanBehaviorConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self._syncing = False
        self._config = HumanBehaviorConfig.from_dict(initial_config.to_dict())
        self._preset_cards: dict[str, PresetCard] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        main_layout = QVBoxLayout(content)
        main_layout.setContentsMargins(18, 14, 18, 16)
        main_layout.setSpacing(10)

        # 1. 顶部安全评估横幅
        banner = QFrame(content)
        banner.setObjectName("Card")
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(16, 11, 16, 11)
        b_lay.setSpacing(14)

        left_info = QVBoxLayout()
        left_info.setSpacing(4)
        b_title = QLabel("拟人行为安全引擎 · 强制单通道串行保护已启用", banner)
        b_title.setObjectName("CardTitle")
        b_sub = QLabel(
            "所有刷课与刷时长任务均严格按单节顺序执行，禁止一次性同步全并发刷完；"
            "通过读题停留、截断正态抖动、阶段疲劳休息和单次配额上限模拟真实学习轨迹。",
            banner,
        )
        b_sub.setWordWrap(True)
        b_sub.setObjectName("HintLabel")
        left_info.addWidget(b_title)
        left_info.addWidget(b_sub)

        right_score = QVBoxLayout()
        right_score.setSpacing(6)
        right_score.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        score_top = QHBoxLayout()
        score_top.setSpacing(8)
        self.safety_badge = StatusBadge("高仿真 · 稳健安全", "safe", banner)
        self.score_label = QLabel("92 / 100", banner)
        self.score_label.setStyleSheet("font-size: 16px; font-weight: 700; color: #0F172A;")
        score_top.addWidget(self.safety_badge)
        score_top.addWidget(self.score_label)

        self.score_bar = QProgressBar(banner)
        self.score_bar.setRange(0, 100)
        self.score_bar.setFixedWidth(220)
        self.score_bar.setFixedHeight(8)
        right_score.addLayout(score_top)
        right_score.addWidget(self.score_bar)

        b_lay.addLayout(left_info, 1)
        b_lay.addLayout(right_score)
        main_layout.addWidget(banner)

        # 2. 四档一键预设卡片
        preset_row = QHBoxLayout()
        preset_row.setSpacing(12)
        for key in ("steady", "immersive", "efficient", "custom"):
            meta = PRESET_META[key]
            card = PresetCard(key, meta["name"], meta["badge"], meta["desc"], content)
            card.clicked.connect(self._on_preset_clicked)
            self._preset_cards[key] = card
            preset_row.addWidget(card, 1)
        main_layout.addLayout(preset_row)

        # 3. 精细调参双列卡片
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        grid.addWidget(self._build_rhythm_card(content), 0, 0)
        grid.addWidget(self._build_rest_quota_card(content), 0, 1)
        grid.addWidget(self._build_authenticity_card(content), 1, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        main_layout.addLayout(grid)

        # 4. 底部保存操作栏
        footer = QFrame(content)
        footer.setObjectName("Card")
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(16, 12, 16, 12)
        self.summary_preview = QLabel("", footer)
        self.summary_preview.setObjectName("HintLabel")
        self.reset_btn = QPushButton("恢复推荐配置", footer)
        self.reset_btn.clicked.connect(self._restore_defaults)
        self.save_btn = QPushButton("保存为默认策略", footer)
        self.save_btn.setObjectName("PrimaryBtn")
        self.save_btn.clicked.connect(self._emit_save)

        f_lay.addWidget(self.summary_preview, 1)
        f_lay.addWidget(self.reset_btn)
        f_lay.addWidget(self.save_btn)
        main_layout.addWidget(footer)
        main_layout.addStretch()

        scroll.setWidget(content)
        root.addWidget(scroll)

        self.load_config(self._config)

    def _make_spin(self, lo: int, hi: int, suffix: str = " 秒") -> QSpinBox:
        sp = QSpinBox(self)
        sp.setRange(lo, hi)
        sp.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        sp.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if suffix:
            sp.setSuffix(suffix)
        sp.setFixedWidth(92)
        sp.setToolTip("可直接输入数字或滚动鼠标滚轮微调")
        sp.valueChanged.connect(self._on_field_edited)
        return sp

    def _range_row(self, min_sp: QSpinBox, max_sp: QSpinBox) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(min_sp)
        sep = QLabel("至")
        sep.setObjectName("HintLabel")
        row.addWidget(sep)
        row.addWidget(max_sp)
        row.addStretch()
        return row

    def _build_rhythm_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(9)

        title = QLabel("防并发与学习节奏", card)
        title.setObjectName("CardTitle")
        lay.addWidget(title)

        form = QGridLayout()
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(10)

        lbl_conc = QLabel("并发上限保护", card)
        lbl_conc.setObjectName("FieldLabel")
        conc_badge = StatusBadge("固定 1 节(严格串行，禁止同步全刷)", "safe", card)
        form.addWidget(lbl_conc, 0, 0)
        form.addWidget(conc_badge, 0, 1)

        lbl_ord = QLabel("小节执行顺序", card)
        lbl_ord.setObjectName("FieldLabel")
        self.order_combo = QComboBox(card)
        self.order_combo.addItem("按课程目录顺序依次学习", "sequential")
        self.order_combo.addItem("单元内小节随机穿插(模拟自由选做)", "shuffle_unit")
        self.order_combo.currentIndexChanged.connect(self._on_field_edited)
        form.addWidget(lbl_ord, 1, 0)
        form.addWidget(self.order_combo, 1, 1)

        lbl_dwell = QLabel("完成度单节作答停留", card)
        lbl_dwell.setObjectName("FieldLabel")
        self.dwell_min = self._make_spin(0, 600)
        self.dwell_max = self._make_spin(0, 1200)
        form.addWidget(lbl_dwell, 2, 0)
        form.addLayout(self._range_row(self.dwell_min, self.dwell_max), 2, 1)

        lbl_gap = QLabel("小节之间切换停顿", card)
        lbl_gap.setObjectName("FieldLabel")
        self.gap_min = self._make_spin(0, 300)
        self.gap_max = self._make_spin(0, 600)
        form.addWidget(lbl_gap, 3, 0)
        form.addLayout(self._range_row(self.gap_min, self.gap_max), 3, 1)

        lbl_ugap = QLabel("跨单元翻页额外停顿", card)
        lbl_ugap.setObjectName("FieldLabel")
        self.ugap_min = self._make_spin(0, 300)
        self.ugap_max = self._make_spin(0, 600)
        form.addWidget(lbl_ugap, 4, 0)
        form.addLayout(self._range_row(self.ugap_min, self.ugap_max), 4, 1)

        form.setColumnStretch(1, 1)
        lay.addLayout(form)
        lay.addStretch()
        return card

    def _build_rest_quota_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(9)

        title = QLabel("防疲劳休息与单次配额", card)
        title.setObjectName("CardTitle")
        lay.addWidget(title)

        form = QGridLayout()
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(10)

        lbl_rest = QLabel("阶段性防疲劳休息", card)
        lbl_rest.setObjectName("FieldLabel")
        self.rest_switch = ToggleSwitch(True, card)
        self.rest_switch.toggled.connect(self._on_field_edited)
        rest_wrap = QHBoxLayout()
        rest_wrap.setSpacing(10)
        rest_wrap.addWidget(self.rest_switch)
        rest_tip = QLabel("连续完成若干节后自动停顿休息", card)
        rest_tip.setObjectName("HintLabel")
        rest_wrap.addWidget(rest_tip)
        rest_wrap.addStretch()
        form.addWidget(lbl_rest, 0, 0)
        form.addLayout(rest_wrap, 0, 1)

        lbl_every = QLabel("触发休息频率", card)
        lbl_every.setObjectName("FieldLabel")
        self.rest_every = self._make_spin(1, 100, " 节")
        every_wrap = QHBoxLayout()
        every_wrap.addWidget(QLabel("每完成", card))
        every_wrap.addWidget(self.rest_every)
        every_wrap.addWidget(QLabel("休息一次", card))
        every_wrap.addStretch()
        form.addWidget(lbl_every, 1, 0)
        form.addLayout(every_wrap, 1, 1)

        lbl_rsec = QLabel("每次模拟休息时长", card)
        lbl_rsec.setObjectName("FieldLabel")
        self.rest_min = self._make_spin(0, 900)
        self.rest_max = self._make_spin(0, 1800)
        form.addWidget(lbl_rsec, 2, 0)
        form.addLayout(self._range_row(self.rest_min, self.rest_max), 2, 1)

        lbl_maxs = QLabel("单次最多处理小节数", card)
        lbl_maxs.setObjectName("FieldLabel")
        self.max_sections = self._make_spin(0, 500, " 节")
        self.max_sections.setSpecialValueText("不限制")
        maxs_wrap = QHBoxLayout()
        maxs_wrap.setSpacing(10)
        maxs_wrap.addWidget(self.max_sections)
        maxs_tip = QLabel("达上限自动收尾，防单次突击过量", card)
        maxs_tip.setObjectName("HintLabel")
        maxs_wrap.addWidget(maxs_tip)
        maxs_wrap.addStretch()
        form.addWidget(lbl_maxs, 3, 0)
        form.addLayout(maxs_wrap, 3, 1)

        lbl_maxm = QLabel("单次最长运行时长", card)
        lbl_maxm.setObjectName("FieldLabel")
        self.max_minutes = self._make_spin(0, 600, " 分钟")
        self.max_minutes.setSpecialValueText("不限制")
        maxm_wrap = QHBoxLayout()
        maxm_wrap.setSpacing(10)
        maxm_wrap.addWidget(self.max_minutes)
        maxm_tip = QLabel("超时将在当前小节完成后安全退出", card)
        maxm_tip.setObjectName("HintLabel")
        maxm_wrap.addWidget(maxm_tip)
        maxm_wrap.addStretch()
        form.addWidget(lbl_maxm, 4, 0)
        form.addLayout(maxm_wrap, 4, 1)

        form.setColumnStretch(1, 1)
        lay.addLayout(form)
        lay.addStretch()
        return card

    def _build_authenticity_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(9)

        title = QLabel("心跳保活与数据仿真细节", card)
        title.setObjectName("CardTitle")
        lay.addWidget(title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(8)

        # 左半列
        lbl_hb = QLabel("心跳上报随机抖动周期", card)
        lbl_hb.setObjectName("FieldLabel")
        self.hb_min = self._make_spin(20, 120)
        self.hb_max = self._make_spin(25, 180)
        grid.addWidget(lbl_hb, 0, 0)
        grid.addLayout(self._range_row(self.hb_min, self.hb_max), 0, 1)

        self.sync_time_sw = ToggleSwitch(True, card)
        self.sync_time_sw.toggled.connect(self._on_field_edited)
        grid.addWidget(self._switch_row("交卷写入真实作答耗时与匹配分值", "避免 session_time 恒为 0 与 raw 固定 100", self.sync_time_sw), 1, 0, 1, 2)

        self.sync_inter_sw = ToggleSwitch(True, card)
        self.sync_inter_sw.toggled.connect(self._on_field_edited)
        grid.addWidget(self._switch_row("交卷同步写入答题记录(推荐)", "拉取课件题目明细并保留原记录，防止点开答案空白", self.sync_inter_sw), 2, 0, 1, 2)

        self.gauss_sw = ToggleSwitch(True, card)
        self.gauss_sw.toggled.connect(self._on_field_edited)
        grid.addWidget(self._switch_row("启用正态分布采样(推荐)", "时长与正确率更自然地集中在区间中部", self.gauss_sw), 3, 0, 1, 2)

        # 右半列
        self.skip_done_sw = ToggleSwitch(True, card)
        self.skip_done_sw.toggled.connect(self._on_field_edited)
        grid.addWidget(self._switch_row("刷完成度时自动跳过已完成小节", "避免重复覆盖已达标成绩", self.skip_done_sw), 0, 2, 1, 2)

        self.save_stop_sw = ToggleSwitch(True, card)
        self.save_stop_sw.toggled.connect(self._on_field_edited)
        grid.addWidget(self._switch_row("刷时长中途停止时保存当前进度", "停留满 5 秒后点击停止可先上报已学时长", self.save_stop_sw), 1, 2, 1, 2)

        self.skip_time_sw = ToggleSwitch(False, card)
        self.skip_time_sw.toggled.connect(self._on_field_edited)
        self.min_exist_sp = self._make_spin(0, 7200)
        skip_t_box = QHBoxLayout()
        skip_t_box.setSpacing(10)
        skip_t_box.addWidget(self.skip_time_sw)
        skip_t_box.addWidget(QLabel("跳过已学满", card))
        skip_t_box.addWidget(self.min_exist_sp)
        skip_t_box.addWidget(QLabel("的章节(刷时长)", card))
        skip_t_box.addStretch()
        grid.addLayout(skip_t_box, 2, 2, 1, 2)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)
        return card

    def _switch_row(self, title: str, desc: str, sw: ToggleSwitch) -> QWidget:
        wrap = QWidget(self)
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(sw)
        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        t = QLabel(title, wrap)
        t.setStyleSheet("font-size: 13px; font-weight: 600; color: #1E293B;")
        d = QLabel(desc, wrap)
        d.setObjectName("HintLabel")
        text_col.addWidget(t)
        text_col.addWidget(d)
        lay.addLayout(text_col, 1)
        return wrap

    def load_config(self, cfg: HumanBehaviorConfig) -> None:
        self._syncing = True
        try:
            self._config = HumanBehaviorConfig.from_dict(cfg.to_dict())
            for k, card in self._preset_cards.items():
                card.set_selected(k == self._config.preset)

            idx = self.order_combo.findData(self._config.order_mode)
            self.order_combo.setCurrentIndex(max(0, idx))
            self.dwell_min.setValue(self._config.answer_dwell_min)
            self.dwell_max.setValue(self._config.answer_dwell_max)
            self.gap_min.setValue(self._config.section_gap_min)
            self.gap_max.setValue(self._config.section_gap_max)
            self.ugap_min.setValue(self._config.unit_gap_min)
            self.ugap_max.setValue(self._config.unit_gap_max)

            self.rest_switch.setChecked(self._config.rest_enabled)
            self.rest_every.setValue(self._config.rest_every_n)
            self.rest_min.setValue(self._config.rest_seconds_min)
            self.rest_max.setValue(self._config.rest_seconds_max)
            self.max_sections.setValue(self._config.max_sections_per_run)
            self.max_minutes.setValue(self._config.max_minutes_per_run)

            self.hb_min.setValue(self._config.heartbeat_min)
            self.hb_max.setValue(self._config.heartbeat_max)
            self.sync_time_sw.setChecked(self._config.sync_session_time)
            self.sync_inter_sw.setChecked(self._config.sync_interactions)
            self.gauss_sw.setChecked(self._config.gaussian_sampling)
            self.skip_done_sw.setChecked(self._config.skip_completed)
            self.save_stop_sw.setChecked(self._config.save_on_stop)
            self.skip_time_sw.setChecked(self._config.skip_sufficient_time)
            self.min_exist_sp.setValue(self._config.min_existing_seconds)

            self._update_rest_enabled_ui()
            self._refresh_assessment()
        finally:
            self._syncing = False

    def current_config(self) -> HumanBehaviorConfig:
        return HumanBehaviorConfig.from_dict(self._config.to_dict())

    def apply_preset(self, preset_key: str) -> None:
        if preset_key == "custom":
            self._config.preset = "custom"
            for k, card in self._preset_cards.items():
                card.set_selected(k == "custom")
            self.config_changed.emit(self.current_config())
            return
        cfg = HumanBehaviorConfig.from_preset(preset_key)
        self.load_config(cfg)
        self.config_changed.emit(self.current_config())

    def _on_preset_clicked(self, key: str) -> None:
        self.apply_preset(key)

    def _restore_defaults(self) -> None:
        self.apply_preset("steady")

    def _emit_save(self) -> None:
        self.save_requested.emit(self.current_config())

    def _update_rest_enabled_ui(self) -> None:
        on = self.rest_switch.isChecked()
        self.rest_every.setEnabled(on)
        self.rest_min.setEnabled(on)
        self.rest_max.setEnabled(on)
        self.min_exist_sp.setEnabled(self.skip_time_sw.isChecked())

    def _on_field_edited(self, *_args) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            # 自动纠正 min > max
            if self.dwell_min.value() > self.dwell_max.value():
                self.dwell_max.setValue(self.dwell_min.value())
            if self.gap_min.value() > self.gap_max.value():
                self.gap_max.setValue(self.gap_min.value())
            if self.ugap_min.value() > self.ugap_max.value():
                self.ugap_max.setValue(self.ugap_min.value())
            if self.rest_min.value() > self.rest_max.value():
                self.rest_max.setValue(self.rest_min.value())
            if self.hb_min.value() > self.hb_max.value():
                self.hb_max.setValue(self.hb_min.value())

            self._config.preset = "custom"
            self._config.order_mode = str(self.order_combo.currentData())
            self._config.answer_dwell_min = self.dwell_min.value()
            self._config.answer_dwell_max = self.dwell_max.value()
            self._config.section_gap_min = self.gap_min.value()
            self._config.section_gap_max = self.gap_max.value()
            self._config.unit_gap_min = self.ugap_min.value()
            self._config.unit_gap_max = self.ugap_max.value()
            self._config.rest_enabled = self.rest_switch.isChecked()
            self._config.rest_every_n = self.rest_every.value()
            self._config.rest_seconds_min = self.rest_min.value()
            self._config.rest_seconds_max = self.rest_max.value()
            self._config.max_sections_per_run = self.max_sections.value()
            self._config.max_minutes_per_run = self.max_minutes.value()
            self._config.heartbeat_min = self.hb_min.value()
            self._config.heartbeat_max = self.hb_max.value()
            self._config.sync_session_time = self.sync_time_sw.isChecked()
            self._config.sync_interactions = self.sync_inter_sw.isChecked()
            self._config.gaussian_sampling = self.gauss_sw.isChecked()
            self._config.skip_completed = self.skip_done_sw.isChecked()
            self._config.save_on_stop = self.save_stop_sw.isChecked()
            self._config.skip_sufficient_time = self.skip_time_sw.isChecked()
            self._config.min_existing_seconds = self.min_exist_sp.value()

            for k, card in self._preset_cards.items():
                card.set_selected(k == "custom")
            self._update_rest_enabled_ui()
            self._refresh_assessment()
        finally:
            self._syncing = False

        self.config_changed.emit(self.current_config())

    def _refresh_assessment(self) -> None:
        label, tone, score = self._config.assess_safety()
        self.safety_badge.set_state(label, tone)
        self.score_label.setText(f"{score} / 100")
        self.score_bar.setValue(score)
        color_map = {"safe": "#10B981", "info": "#2563EB", "warn": "#F59E0B", "danger": "#EF4444"}
        bar_col = color_map.get(tone, "#2563EB")
        self.score_bar.setStyleSheet(
            f"QProgressBar {{ background-color: #E2E8F0; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background-color: {bar_col}; border-radius: 4px; }}"
        )
        self.summary_preview.setText("当前策略摘要: " + self._config.summary_text())
