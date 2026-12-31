"""主窗口: 现代化多页面桌面应用工作台(课程学习 / 老师作业 / 拟人策略 / 运行记录)。"""
from __future__ import annotations

from collections import deque
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import welearn_common
from ai_assistant import AI_PROVIDER_PRESETS, AIAssistantConfig
from behavior import (
    AppSettings,
    HumanBehaviorConfig,
    PRESET_META,
    ProgressEvent,
    TaskController,
    append_history,
    clear_history,
    format_duration,
    load_history,
    load_settings,
    parse_cmi_seconds,
    save_settings,
)
from ui.ai_dialog import AIConfigDialog
from ui.history_page import HistoryPage
from ui.icons import app_icon, app_logo_pixmap, svg_icon
from ui.strategy_page import StrategyPage
from ui.widgets import SegmentedControl, StatusBadge, ToggleSwitch
from ui.workers import (
    HomeworkRunWorker,
    KeepAliveWorker,
    LoginWorker,
    RefreshCoursesWorker,
    SectionsWorker,
    StudyRunWorker,
    TaskItemsWorker,
    TasksListWorker,
    UnitsWorker,
)
from version import APP_NAME, APP_TITLE, PROJECT_REPO_LABEL, PROJECT_URL, __version__

MODE_LABELS = {
    "accuracy": "完成度与正确率",
    "time": "学习时长补录",
    "combo": "拟人全流程",
}

HW_MODE_LABELS = {
    "accuracy": "老师作业·完成度",
    "time": "老师作业·补时长",
    "combo": "老师作业·全流程",
}


class MainWindow(QMainWindow):
    """Welearn解放助手 主窗口。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(app_icon())
        self.resize(1260, 810)
        self.setMinimumSize(1060, 690)

        # 应用状态
        self.settings: AppSettings = load_settings()
        self.behavior: HumanBehaviorConfig = HumanBehaviorConfig.from_dict(
            self.settings.behavior.to_dict()
        )
        self.ai_config: AIAssistantConfig = AIAssistantConfig.from_dict(
            self.settings.ai_assistant
        )
        self.controller = TaskController()

        self.session: Any = None
        self.logged_user: str = ""
        self.logged_pwd: str = ""
        self.courses: List[dict] = []
        self.units: List[dict] = []
        self.current_cid: str = ""
        self.current_uid: str = ""
        self.current_classid: str = ""
        self.sections_cache: Dict[int, List[dict]] = {}

        # 老师作业状态
        self.hw_tasks: List[dict] = []
        self.hw_items_cache: Dict[str, List[dict]] = {}
        self._hw_queue: Deque[dict] = deque()
        self._hw_queued_set: set[str] = set()
        self._hw_worker_busy: bool = False
        self._hw_auto_select_todo: set[str] = set()
        self._hw_loading_list: bool = False
        self._refreshing_courses = False
        self._hw_tree_syncing: bool = False
        self._work_scope: str = "course"          # course | homework
        self._last_run_scope: str = "course"

        # 异步防竞态版本号与串行小节加载队列
        self._session_epoch: int = 0
        self._course_epoch: int = 0
        self._section_queue: Deque[int] = deque()
        self._section_queued_set: set[int] = set()
        self._section_worker_busy: bool = False
        self._auto_select_todo_units: set[int] = set()
        self._pending_restore_secs: Dict[int, set[int]] = {}
        self._restore_ids: Dict[int, Dict[int, str]] = {}
        self._restore_units: Dict[int, tuple] = {}

        self._tree_syncing = False
        self._running = False
        self._stopping = False
        self._closing = False
        self._active_workers: List[Any] = []
        self._study_worker: Optional[Any] = None
        self._units_worker: Optional[Any] = None
        self._hw_list_worker: Optional[Any] = None
        self._keepalive_worker: Optional[Any] = None
        self._keepalive_timer = QTimer(self)
        self._keepalive_timer.setInterval(180_000)
        self._keepalive_timer.timeout.connect(self._on_keepalive_tick)
        self._current_course_name: str = ""
        self._current_mode: str = self.settings.last_mode

        self._build_ui()
        self._apply_initial_settings()
        self._refresh_history_page()
        self._append_log("[系统] 桌面工作台已就绪，支持课程学习与老师发布作业，默认开启「严格串行 + 拟人节流」保护。")

    # =========================================================================
    # 界面构建
    # =========================================================================

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("RootCanvas")
        self.setCentralWidget(root)

        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_sidebar())

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        right_col.addWidget(self._build_topbar())

        self.stack = QStackedWidget(self)
        self.workbench_page = self._build_workbench_page()
        self.strategy_page = StrategyPage(self.behavior, self)
        self.strategy_page.config_changed.connect(self._on_behavior_changed)
        self.strategy_page.save_requested.connect(self._on_save_strategy)
        self.history_page = HistoryPage(self)
        self.history_page.clear_requested.connect(self._on_clear_history)

        self.stack.addWidget(self.workbench_page)
        self.stack.addWidget(self.strategy_page)
        self.stack.addWidget(self.history_page)
        right_col.addWidget(self.stack, 1)

        outer.addLayout(right_col, 1)
        self._switch_nav(0)

    def _build_sidebar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("Sidebar")
        bar.setFixedWidth(236)

        lay = QVBoxLayout(bar)
        lay.setContentsMargins(15, 18, 15, 14)
        lay.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo = QLabel(bar)
        logo.setPixmap(app_logo_pixmap(40))
        logo.setFixedSize(40, 40)
        b_text = QVBoxLayout()
        b_text.setSpacing(1)
        title = QLabel(APP_NAME, bar)
        title.setObjectName("BrandTitle")
        sub = QLabel(f"Desktop v{__version__}", bar)
        sub.setObjectName("BrandSubtitle")
        b_text.addWidget(title)
        b_text.addWidget(sub)
        brand_row.addWidget(logo)
        brand_row.addLayout(b_text, 1)
        lay.addLayout(brand_row)
        lay.addSpacing(16)

        self._nav_buttons: List[QPushButton] = []
        nav_items = [
            ("课程学习", "workbench"),
            ("老师作业", "homework"),
            ("拟人策略", "shield"),
            ("运行记录", "history"),
        ]
        for idx, (label, icon_name) in enumerate(nav_items):
            btn = QPushButton(f"  {label}", bar)
            btn.setObjectName("NavBtn")
            btn.setIcon(svg_icon(icon_name, "#E2E8F0", 17))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_nav(i))
            lay.addWidget(btn)
            self._nav_buttons.append(btn)

        lay.addStretch()

        strat_card = QFrame(bar)
        strat_card.setObjectName("SidebarCard")
        sc_lay = QVBoxLayout(strat_card)
        sc_lay.setContentsMargins(12, 9, 12, 9)
        sc_lay.setSpacing(3)
        sc_k = QLabel("行为防风控保护", strat_card)
        sc_k.setObjectName("SidebarMuted")
        self.side_preset_val = QLabel("稳健拟人 · 严格串行", strat_card)
        self.side_preset_val.setObjectName("SidebarValue")
        self.side_score_val = QLabel("安全仿真度: 92 / 100", strat_card)
        self.side_score_val.setStyleSheet("color: #34D399; font-size: 11.5px; font-weight: 600;")
        sc_lay.addWidget(sc_k)
        sc_lay.addWidget(self.side_preset_val)
        sc_lay.addWidget(self.side_score_val)
        lay.addWidget(strat_card)

        acc_card = QFrame(bar)
        acc_card.setObjectName("SidebarCard")
        ac_lay = QVBoxLayout(acc_card)
        ac_lay.setContentsMargins(12, 9, 12, 9)
        ac_lay.setSpacing(3)
        ac_k = QLabel("当前学习会话", acc_card)
        ac_k.setObjectName("SidebarMuted")
        self.side_user_val = QLabel("未登录账号", acc_card)
        self.side_user_val.setObjectName("SidebarValue")
        ac_lay.addWidget(ac_k)
        ac_lay.addWidget(self.side_user_val)
        lay.addWidget(acc_card)

        # 项目地址跳转按钮(简洁单纯标注项目地址)
        repo_short = PROJECT_REPO_LABEL.replace("github.com/", "")
        self.side_repo_btn = QPushButton(f" 项目地址\n {repo_short}", bar)
        self.side_repo_btn.setObjectName("SidebarLinkBtn")
        self.side_repo_btn.setIcon(svg_icon("external_link", "#93C5FD", 15))
        self.side_repo_btn.setToolTip(f"项目地址: {PROJECT_URL}（点击在浏览器打开）")
        self.side_repo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.side_repo_btn.clicked.connect(self._open_project_url)
        lay.addWidget(self.side_repo_btn)

        return bar

    def _build_topbar(self) -> QFrame:
        top = QFrame(self)
        top.setObjectName("TopBar")
        top.setFixedHeight(60)
        lay = QHBoxLayout(top)
        lay.setContentsMargins(20, 0, 20, 0)
        lay.setSpacing(10)

        t_col = QVBoxLayout()
        t_col.setSpacing(1)
        t_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.top_title = QLabel("课程学习", top)
        self.top_title.setObjectName("PageTitle")
        self.top_desc = QLabel("选择课程与小节，按人类真实学习节奏串行执行任务", top)
        self.top_desc.setObjectName("PageDesc")
        t_col.addWidget(self.top_title)
        t_col.addWidget(self.top_desc)

        self.global_status_badge = StatusBadge("待命", "idle", top)

        self.top_repo_btn = QPushButton(" 项目地址", top)
        self.top_repo_btn.setObjectName("TopLinkBtn")
        self.top_repo_btn.setIcon(svg_icon("external_link", "#2563EB", 14))
        self.top_repo_btn.setToolTip(f"打开项目地址: {PROJECT_URL}")
        self.top_repo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top_repo_btn.clicked.connect(self._open_project_url)

        self.top_logout_btn = QPushButton("切换账号", top)
        self.top_logout_btn.setIcon(svg_icon("logout", "#475569", 15))
        self.top_logout_btn.clicked.connect(self._on_logout)
        self.top_logout_btn.setVisible(False)

        lay.addLayout(t_col, 1)
        lay.addWidget(self.global_status_badge)
        lay.addWidget(self.top_repo_btn)
        lay.addWidget(self.top_logout_btn)
        return top

    def _build_workbench_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(12)

        self.header_stack = QStackedWidget(page)
        self.header_stack.setFixedHeight(68)
        self.header_stack.addWidget(self._build_login_bar(page))
        self.header_stack.addWidget(self._build_course_bar(page))
        lay.addWidget(self.header_stack)

        splitter = QSplitter(Qt.Orientation.Horizontal, page)
        splitter.addWidget(self._build_left_selector_card(page))
        splitter.addWidget(self._build_ops_column(page))
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 47)
        splitter.setStretchFactor(1, 53)
        splitter.setSizes([485, 555])
        lay.addWidget(splitter, 1)

        return page

    def _build_login_bar(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        icon_lbl = QLabel(card)
        icon_lbl.setPixmap(svg_icon("user", "#2563EB", 22).pixmap(22, 22))
        lay.addWidget(icon_lbl)

        self.user_input = QLineEdit(card)
        self.user_input.setPlaceholderText("请输入学习账号 / 手机号")
        self.user_input.setMinimumWidth(180)
        self.user_input.returnPressed.connect(lambda: self.pwd_input.setFocus())

        self.pwd_input = QLineEdit(card)
        self.pwd_input.setPlaceholderText("请输入登录密码")
        self.pwd_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd_input.setMinimumWidth(180)
        self.pwd_input.returnPressed.connect(self._on_login)

        self.show_pwd_btn = QPushButton("", card)
        self.show_pwd_btn.setCheckable(True)
        self.show_pwd_btn.setToolTip("显示/隐藏密码")
        self.show_pwd_btn.setFixedWidth(36)
        self.show_pwd_btn.setIcon(svg_icon("eye", "#64748B", 16))
        self.show_pwd_btn.toggled.connect(self._toggle_pwd_echo)

        self.remember_cb = QCheckBox("记住账号", card)

        self.login_btn = QPushButton("登录并同步课程", card)
        self.login_btn.setObjectName("PrimaryBtn")
        self.login_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.login_btn.clicked.connect(self._on_login)

        lay.addWidget(QLabel("账号", card))
        lay.addWidget(self.user_input, 2)
        lay.addWidget(QLabel("密码", card))
        lay.addWidget(self.pwd_input, 2)
        lay.addWidget(self.show_pwd_btn)
        lay.addWidget(self.remember_cb)
        lay.addWidget(self.login_btn)
        return card

    def _build_course_bar(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        icon_lbl = QLabel(card)
        icon_lbl.setPixmap(svg_icon("book", "#2563EB", 20).pixmap(20, 20))
        lay.addWidget(icon_lbl)

        lbl = QLabel("选择教材 / 课程", card)
        lbl.setObjectName("FieldLabel")
        self.course_count_badge = StatusBadge("共 0 本", "idle", card)
        self.course_combo = QComboBox(card)
        self.course_combo.setToolTip("点击选择要刷的教材/课程，切换后自动加载该书目录与作业")
        self.course_combo.currentIndexChanged.connect(self._on_course_changed)

        self.switch_course_btn = QPushButton("切换教材", card)
        self.switch_course_btn.setIcon(svg_icon("book", "#2563EB", 14))
        self.switch_course_btn.setToolTip("展开账号下全部教材/课程列表进行切换")
        self.switch_course_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.switch_course_btn.clicked.connect(self.course_combo.showPopup)

        self.refresh_btn = QPushButton("刷新教材与作业", card)
        self.refresh_btn.setIcon(svg_icon("refresh", "#334155", 15))
        self.refresh_btn.clicked.connect(lambda: self._on_refresh_courses(silent=False))

        lay.addWidget(lbl)
        lay.addWidget(self.course_count_badge)
        lay.addWidget(self.course_combo, 1)
        lay.addWidget(self.switch_course_btn)
        lay.addWidget(self.refresh_btn)
        return card

    def _build_left_selector_card(self, parent: QWidget) -> QFrame:
        """左侧双视图目标选择卡片: 课程目录(单元/小节) <-> 老师作业(作业任务/练习条目)。"""
        card = QFrame(parent)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.scope_seg = SegmentedControl([
            ("course", "课程目录"),
            ("homework", "老师作业"),
        ], card)
        self.scope_seg.changed.connect(self._on_scope_seg_changed)
        self.sel_count_badge = StatusBadge("未选择目标", "idle", card)
        head.addWidget(self.scope_seg, 1)
        head.addWidget(self.sel_count_badge)
        lay.addLayout(head)

        self.left_stack = QStackedWidget(card)
        self.left_stack.addWidget(self._build_course_tree_panel(card))
        self.left_stack.addWidget(self._build_homework_tree_panel(card))
        lay.addWidget(self.left_stack, 1)

        return card

    def _build_course_tree_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        ctrl1 = QHBoxLayout()
        ctrl1.setSpacing(8)
        self.tree_search = QLineEdit(panel)
        self.tree_search.setPlaceholderText("搜索单元或小节名称...")
        self.tree_search.setClearButtonEnabled(True)
        self.tree_search.textChanged.connect(self._filter_tree)

        all_lbl = QLabel("全部单元", panel)
        all_lbl.setObjectName("FieldLabel")
        self.all_units_sw = ToggleSwitch(False, panel)
        self.all_units_sw.toggled.connect(self._on_all_units_toggled)
        ctrl1.addWidget(self.tree_search, 1)
        ctrl1.addWidget(all_lbl)
        ctrl1.addWidget(self.all_units_sw)
        lay.addLayout(ctrl1)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.btn_sel_todo = QPushButton("仅选未完成", panel)
        self.btn_sel_todo.setObjectName("ChipBtn")
        self.btn_sel_todo.clicked.connect(self._select_incomplete_only)

        self.btn_sel_open = QPushButton("全选已开放单元", panel)
        self.btn_sel_open.setObjectName("ChipBtn")
        self.btn_sel_open.clicked.connect(self._select_all_open_units)

        self.btn_sel_clear = QPushButton("清空勾选", panel)
        self.btn_sel_clear.setObjectName("ChipBtn")
        self.btn_sel_clear.clicked.connect(self._clear_tree_selection)

        tip = QLabel("勾选单元表示整单元，勾选小节可缩小范围。", panel)
        self.repeat_selected = QCheckBox("本次包含已完成小节（补写答案/重刷，可能覆盖原成绩）", panel)
        self.repeat_selected.setToolTip("勾选后会对本次范围内的已完成小节重新写入（未开放小节始终跳过），任务结束后自动取消勾选。")
        self.repeat_selected.toggled.connect(self._update_plan_summary)
        tip.setObjectName("HintLabel")
        tools.addWidget(self.btn_sel_todo)
        tools.addWidget(self.btn_sel_open)
        tools.addWidget(self.btn_sel_clear)
        tools.addStretch()
        lay.addLayout(tools)
        lay.addWidget(tip)
        lay.addWidget(self.repeat_selected)

        self.unit_tree = QTreeWidget(panel)
        self.unit_tree.setColumnCount(3)
        self.unit_tree.setHeaderLabels(["单元 / 小节", "状态", "时长"])
        self.unit_tree.setAlternatingRowColors(True)
        self.unit_tree.setUniformRowHeights(True)
        self.unit_tree.setIndentation(14)
        hdr = self.unit_tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.unit_tree.setColumnWidth(1, 76)
        self.unit_tree.setColumnWidth(2, 86)
        self.unit_tree.itemChanged.connect(self._on_tree_item_changed)
        self.unit_tree.itemExpanded.connect(self._on_tree_item_expanded)
        lay.addWidget(self.unit_tree, 1)

        return panel

    def _build_homework_tree_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        ctrl1 = QHBoxLayout()
        ctrl1.setSpacing(8)
        self.hw_search = QLineEdit(panel)
        self.hw_search.setPlaceholderText("搜索老师发布的作业标题或练习...")
        self.hw_search.setClearButtonEnabled(True)
        self.hw_search.textChanged.connect(self._filter_hw_tree)

        all_lbl = QLabel("全部未完成", panel)
        all_lbl.setObjectName("FieldLabel")
        self.hw_all_todo_sw = ToggleSwitch(False, panel)
        self.hw_all_todo_sw.toggled.connect(self._on_hw_all_todo_toggled)
        ctrl1.addWidget(self.hw_search, 1)
        ctrl1.addWidget(all_lbl)
        ctrl1.addWidget(self.hw_all_todo_sw)
        lay.addLayout(ctrl1)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.btn_hw_todo = QPushButton("仅选未完成作业", panel)
        self.btn_hw_todo.setObjectName("ChipBtn")
        self.btn_hw_todo.clicked.connect(self._select_hw_incomplete_only)

        self.btn_hw_all = QPushButton("全选作业", panel)
        self.btn_hw_all.setObjectName("ChipBtn")
        self.btn_hw_all.clicked.connect(self._select_hw_all)

        self.btn_hw_clear = QPushButton("清空勾选", panel)
        self.btn_hw_clear.setObjectName("ChipBtn")
        self.btn_hw_clear.clicked.connect(self._clear_hw_selection)

        self.btn_hw_ai = QPushButton("AI 助答配置", panel)
        self.btn_hw_ai.setObjectName("ChipBtn")
        self.btn_hw_ai.setToolTip("配置 OpenAI 兼容接口，提升独立试卷、主观写作、讨论互评与口语稿的答题质量")
        self.btn_hw_ai.clicked.connect(self._open_ai_config_dialog)

        self.btn_hw_open_web = QPushButton("网页打开", panel)
        self.btn_hw_open_web.setObjectName("ChipBtn")
        self.btn_hw_open_web.setToolTip("在系统默认浏览器中直接打开当前选中的老师作业或课程任务页")
        self.btn_hw_open_web.clicked.connect(self._open_selected_hw_in_browser)

        self.btn_hw_refresh = QPushButton("刷新作业", panel)
        self.btn_hw_refresh.setObjectName("ChipBtn")
        self.btn_hw_refresh.clicked.connect(lambda: self._load_homework_tasks(silent=False))

        tools.addWidget(self.btn_hw_todo)
        tools.addWidget(self.btn_hw_all)
        tools.addWidget(self.btn_hw_clear)
        tools.addStretch()
        tools.addWidget(self.btn_hw_refresh)
        lay.addLayout(tools)
        extra_tools = QHBoxLayout()
        extra_tools.addWidget(self.btn_hw_ai)
        extra_tools.addWidget(self.btn_hw_open_web)
        extra_tools.addStretch()
        lay.addLayout(extra_tools)

        tip_box = QFrame(panel)
        tip_box.setObjectName("NoticeCard")
        tip_lay = QVBoxLayout(tip_box)
        tip_lay.setContentsMargins(10, 7, 10, 7)
        tip_lay.setSpacing(3)

        tip_ok = QLabel(
            "勾选作业或展开选择练习。正文和文件会用于本次勾选的所有适用作业。",
            tip_box,
        )
        tip_ok.setWordWrap(True)
        tip_ok.setObjectName("NoticeTitle")

        self.hw_unsupported_tip = QLabel(
            "遇到验证码、滑块、人脸识别或防切屏监考时会停止，请前往平台手动处理。",
            tip_box,
        )
        self.hw_unsupported_tip.setWordWrap(True)
        self.hw_unsupported_tip.setObjectName("NoticeText")

        tip_lay.addWidget(tip_ok)
        tip_lay.addWidget(self.hw_unsupported_tip)
        lay.addWidget(tip_box)

        self.hw_tree = QTreeWidget(panel)
        self.hw_tree.setColumnCount(3)
        self.hw_tree.setHeaderLabels(["老师作业 / 练习条目", "状态", "截止时间"])
        self.hw_tree.setAlternatingRowColors(True)
        self.hw_tree.setUniformRowHeights(True)
        self.hw_tree.setIndentation(14)
        hdr = self.hw_tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.hw_tree.setColumnWidth(1, 62)
        self.hw_tree.setColumnWidth(2, 108)
        self.hw_tree.itemChanged.connect(self._on_hw_item_changed)
        self.hw_tree.itemExpanded.connect(self._on_hw_item_expanded)
        lay.addWidget(self.hw_tree, 1)

        # 扩展作业素材区（作文/讨论自定义文本 + 本地附件/音频绑定，全部可选留空自动生成）
        mat_box = QFrame(panel)
        mat_box.setObjectName("SubCard")
        mat_lay = QVBoxLayout(mat_box)
        mat_lay.setContentsMargins(10, 7, 10, 7)
        mat_lay.setSpacing(6)

        row_txt = QHBoxLayout()
        row_txt.setSpacing(6)
        lbl_txt = QLabel("自定义正文", mat_box)
        lbl_txt.setObjectName("FieldLabel")
        self.hw_custom_text = QLineEdit(mat_box)
        self.hw_custom_text.setPlaceholderText("可选：作文/讨论回复/口语稿；留空将按题目由 AI 或离线模板自动生成")
        self.hw_custom_text.setClearButtonEnabled(True)
        row_txt.addWidget(lbl_txt)
        row_txt.addWidget(self.hw_custom_text, 1)
        mat_lay.addLayout(row_txt)

        row_file = QHBoxLayout()
        row_file.setSpacing(6)
        lbl_file = QLabel("附件/音频", mat_box)
        lbl_file.setObjectName("FieldLabel")
        self.hw_file_path = QLineEdit(mat_box)
        self.hw_file_path.setReadOnly(True)
        self.hw_file_path.setPlaceholderText("可选：留空时附件自动生成 Word(.docx)，口语离线合成英文朗读(.wav)")
        self.btn_hw_pick_file = QPushButton("选择文件", mat_box)
        self.btn_hw_pick_file.setObjectName("ChipBtn")
        self.btn_hw_pick_file.clicked.connect(self._pick_hw_material_file)
        self.btn_hw_clear_file = QPushButton("清空", mat_box)
        self.btn_hw_clear_file.setObjectName("ChipBtn")
        self.btn_hw_clear_file.clicked.connect(lambda: self.hw_file_path.clear())
        row_file.addWidget(lbl_file)
        row_file.addWidget(self.hw_file_path, 1)
        row_file.addWidget(self.btn_hw_pick_file)
        row_file.addWidget(self.btn_hw_clear_file)
        mat_lay.addLayout(row_file)

        lay.addWidget(mat_box)
        self._refresh_ai_button_label()

        return panel

    def _build_ops_column(self, parent: QWidget) -> QWidget:
        col = QWidget(parent)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        ctrl_card = QFrame(col)
        ctrl_card.setObjectName("Card")
        c_lay = QVBoxLayout(ctrl_card)
        c_lay.setContentsMargins(14, 10, 14, 10)
        c_lay.setSpacing(7)

        mode_head = QHBoxLayout()
        m_title = QLabel("任务模式与核心参数", ctrl_card)
        m_title.setObjectName("CardTitle")
        self.mode_seg = SegmentedControl([
            ("accuracy", "完成度与正确率"),
            ("time", "学习时长补录"),
            ("combo", "全流程（时长+完成）"),
        ], ctrl_card)
        self.mode_seg.changed.connect(self._on_mode_changed)
        mode_head.addWidget(m_title)
        mode_head.addStretch()
        c_lay.addLayout(mode_head)
        c_lay.addWidget(self.mode_seg)

        param_grid = QGridLayout()
        param_grid.setHorizontalSpacing(10)
        param_grid.setVerticalSpacing(8)

        self.acc_label = QLabel("正确率 (%)", ctrl_card)
        self.acc_label.setObjectName("FieldLabel")
        self.acc_input = QLineEdit(ctrl_card)
        self.acc_input.setPlaceholderText("例如 85,98 或 100")
        self.acc_input.textChanged.connect(self._update_plan_summary)
        self.acc_chips_wrap = QWidget(ctrl_card)
        acc_chips = QHBoxLayout(self.acc_chips_wrap)
        acc_chips.setContentsMargins(0, 0, 0, 0)
        acc_chips.setSpacing(5)
        for preset_val in ("80,95", "85,98", "92,100"):
            b = QPushButton(preset_val, self.acc_chips_wrap)
            b.setObjectName("ChipBtn")
            b.clicked.connect(lambda _=False, v=preset_val: self.acc_input.setText(v))
            acc_chips.addWidget(b)
        param_grid.addWidget(self.acc_label, 0, 0)
        param_grid.addWidget(self.acc_input, 0, 1)
        param_grid.addWidget(self.acc_chips_wrap, 0, 2)

        self.time_label = QLabel("每节时长 (秒)", ctrl_card)
        self.time_label.setObjectName("FieldLabel")
        self.time_input = QLineEdit(ctrl_card)
        self.time_input.setPlaceholderText("例如 45,95 或 60")
        self.time_input.textChanged.connect(self._update_plan_summary)
        self.time_chips_wrap = QWidget(ctrl_card)
        time_chips = QHBoxLayout(self.time_chips_wrap)
        time_chips.setContentsMargins(0, 0, 0, 0)
        time_chips.setSpacing(5)
        for preset_val in ("30,60", "45,95", "60,120"):
            b = QPushButton(f"{preset_val}s", self.time_chips_wrap)
            b.setObjectName("ChipBtn")
            b.clicked.connect(lambda _=False, v=preset_val: self.time_input.setText(v))
            time_chips.addWidget(b)
        param_grid.addWidget(self.time_label, 1, 0)
        param_grid.addWidget(self.time_input, 1, 1)
        param_grid.addWidget(self.time_chips_wrap, 1, 2)
        param_grid.setColumnStretch(1, 1)
        c_lay.addLayout(param_grid)

        strat_box = QFrame(ctrl_card)
        strat_box.setObjectName("SubCard")
        sb_lay = QVBoxLayout(strat_box)
        sb_lay.setContentsMargins(10, 6, 10, 6)
        sb_lay.setSpacing(4)

        sb_top = QHBoxLayout()
        sb_top.setSpacing(8)
        sb_lbl = QLabel("节奏", strat_box)
        sb_lbl.setObjectName("FieldLabel")
        self.quick_preset_combo = QComboBox(strat_box)
        for key in ("steady", "immersive", "efficient", "custom"):
            self.quick_preset_combo.addItem(PRESET_META[key]["name"], key)
        self.quick_preset_combo.setFixedWidth(112)
        self.quick_preset_combo.currentIndexChanged.connect(self._on_quick_preset_changed)

        self.quick_safety_badge = StatusBadge("高仿真", "safe", strat_box)
        self.goto_strategy_btn = QPushButton("精细调参", strat_box)
        self.goto_strategy_btn.setObjectName("GhostBtn")
        self.goto_strategy_btn.setIcon(svg_icon("sliders", "#2563EB", 14))
        self.goto_strategy_btn.clicked.connect(lambda: self._switch_nav(2))

        sb_top.addWidget(sb_lbl)
        sb_top.addWidget(self.quick_preset_combo)
        sb_top.addWidget(self.quick_safety_badge)
        sb_top.addStretch()
        sb_top.addWidget(self.goto_strategy_btn)

        self.behavior_summary_lbl = QLabel("", strat_box)
        self.behavior_summary_lbl.setObjectName("HintLabel")
        self.behavior_summary_lbl.setMinimumWidth(0)
        self.behavior_summary_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        self.eta_summary_lbl = QLabel("目标摘要: 尚未选择单元或小节", strat_box)
        self.eta_summary_lbl.setMinimumWidth(0)
        self.eta_summary_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.eta_summary_lbl.setStyleSheet("color: #1E3A8A; font-size: 12px; font-weight: 600;")
        sb_lay.addLayout(sb_top)
        sb_lay.addWidget(self.behavior_summary_lbl)
        sb_lay.addWidget(self.eta_summary_lbl)
        c_lay.addWidget(strat_box)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.start_btn = QPushButton(" 开始任务", ctrl_card)
        self.start_btn.setObjectName("RunBtn")
        self.start_btn.setIcon(svg_icon("play", "#FFFFFF", 14))
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self._on_start_task)

        self.pause_btn = QPushButton(" 暂停", ctrl_card)
        self.pause_btn.setObjectName("WarnBtn")
        self.pause_btn.setIcon(svg_icon("pause", "#B45309", 14))
        self.pause_btn.clicked.connect(self._on_toggle_pause)
        self.pause_btn.setEnabled(False)

        self.skip_btn = QPushButton(" 跳过等待", ctrl_card)
        self.skip_btn.setIcon(svg_icon("skip", "#334155", 14))
        self.skip_btn.clicked.connect(self._on_skip_wait)
        self.skip_btn.setEnabled(False)

        self.stop_btn = QPushButton(" 停止任务", ctrl_card)
        self.stop_btn.setObjectName("DangerBtn")
        self.stop_btn.setIcon(svg_icon("stop", "#DC2626", 13))
        self.stop_btn.clicked.connect(self._on_stop_task)
        self.stop_btn.setEnabled(False)

        act_row.addWidget(self.start_btn, 2)
        act_row.addWidget(self.pause_btn, 1)
        act_row.addWidget(self.skip_btn, 1)
        act_row.addWidget(self.stop_btn, 1)
        c_lay.addLayout(act_row)

        self.quick_fill_btn = QPushButton(" 一键填空答案（100% 回填真实答案）", ctrl_card)
        self.quick_fill_btn.setObjectName("PrimaryBtn")
        self.quick_fill_btn.setIcon(svg_icon("check", "#FFFFFF", 14))
        self.quick_fill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quick_fill_btn.setToolTip(
            "一键切换至「完成度与正确率」并将正确率设为 100%（避免随机填错），"
            "课程模式下自动勾选「本次包含已完成小节」，立即将当前勾选目标的真实答案回填写入（仍跳过未开放小节）。"
        )
        self.quick_fill_btn.clicked.connect(self._on_quick_fill_answers)
        c_lay.addWidget(self.quick_fill_btn)

        prog_box = QFrame(ctrl_card)
        prog_box.setObjectName("SubCard")
        p_lay = QVBoxLayout(prog_box)
        p_lay.setContentsMargins(10, 7, 10, 7)
        p_lay.setSpacing(4)

        p1_head = QHBoxLayout()
        self.overall_lbl = QLabel("总进度: 待命", prog_box)
        self.overall_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #1E293B;")
        self.overall_stats_lbl = QLabel("成功 0 · 跳过 0 · 失败 0 · 耗时 0 秒", prog_box)
        self.overall_stats_lbl.setObjectName("HintLabel")
        p1_head.addWidget(self.overall_lbl)
        p1_head.addStretch()
        p1_head.addWidget(self.overall_stats_lbl)

        self.overall_bar = QProgressBar(prog_box)
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setFixedHeight(8)

        p2_head = QHBoxLayout()
        self.step_lbl = QLabel("当前动作: 等待启动", prog_box)
        self.step_lbl.setObjectName("HintLabel")
        self.step_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.step_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.step_time_lbl = QLabel("--", prog_box)
        self.step_time_lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 12px; color: #334155;")
        p2_head.addWidget(self.step_lbl, 1)
        p2_head.addWidget(self.step_time_lbl)

        self.step_bar = QProgressBar(prog_box)
        self.step_bar.setObjectName("StepProgress")
        self.step_bar.setRange(0, 1000)
        self.step_bar.setValue(0)
        self.step_bar.setFixedHeight(7)

        self.retry_completed_btn = QPushButton("补写已完成小节（回填答案）", prog_box)
        self.retry_completed_btn.setObjectName("WarnBtn")
        self.retry_completed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_completed_btn.setToolTip(
            "对刚刚跳过的已完成小节开启「本次包含已完成小节」并立即重新写入答案（仍跳过未开放小节，可能覆盖原成绩）。"
        )
        self.retry_completed_btn.setVisible(False)
        self.retry_completed_btn.clicked.connect(self._on_retry_completed_clicked)

        p_lay.addLayout(p1_head)
        p_lay.addWidget(self.overall_bar)
        p_lay.addLayout(p2_head)
        p_lay.addWidget(self.step_bar)
        p_lay.addWidget(self.retry_completed_btn)
        c_lay.addWidget(prog_box)

        lay.addWidget(ctrl_card)

        log_card = QFrame(col)
        log_card.setObjectName("DarkConsoleCard")
        l_lay = QVBoxLayout(log_card)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(0)

        l_head = QFrame(log_card)
        l_head.setStyleSheet("background-color: #111A2E; border-bottom: 1px solid #1E293B; border-top-left-radius: 11px; border-top-right-radius: 11px;")
        lh_lay = QHBoxLayout(l_head)
        lh_lay.setContentsMargins(14, 8, 12, 8)
        lh_lay.setSpacing(8)
        lt = QLabel("实时运行日志", l_head)
        lt.setObjectName("DarkCardTitle")
        self.autoscroll_cb = QCheckBox("自动滚动", l_head)
        self.autoscroll_cb.setChecked(True)
        self.autoscroll_cb.setStyleSheet("color: #94A3B8; font-size: 11.5px;")
        self.export_log_btn = QPushButton("导出", l_head)
        self.export_log_btn.setObjectName("DarkGhostBtn")
        self.export_log_btn.clicked.connect(self._export_logs)
        self.clear_log_btn = QPushButton("清空", l_head)
        self.clear_log_btn.setObjectName("DarkGhostBtn")
        self.clear_log_btn.clicked.connect(lambda: self.log_console.clear())
        lh_lay.addWidget(lt)
        lh_lay.addStretch()
        lh_lay.addWidget(self.autoscroll_cb)
        lh_lay.addWidget(self.export_log_btn)
        lh_lay.addWidget(self.clear_log_btn)

        self.log_console = QPlainTextEdit(log_card)
        self.log_console.setObjectName("LogConsole")
        self.log_console.setMinimumHeight(42)
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumBlockCount(3000)

        l_lay.addWidget(l_head)
        l_lay.addWidget(self.log_console, 1)
        lay.addWidget(log_card, 1)

        return col

    # =========================================================================
    # 初始化、页面导航、项目地址跳转与策略联动
    # =========================================================================

    def _open_project_url(self) -> None:
        QDesktopServices.openUrl(QUrl(PROJECT_URL))

    def _apply_initial_settings(self) -> None:
        self.remember_cb.setChecked(self.settings.remember_username)
        if self.settings.remember_username and self.settings.last_username:
            self.user_input.setText(self.settings.last_username)
        self.acc_input.setText(self.settings.last_accuracy_param or "85,98")
        self.time_input.setText(self.settings.last_time_param or "45,95")
        self.mode_seg.set_current(self._current_mode, emit_signal=False)
        self._apply_mode_fields()
        self._sync_behavior_displays()
        self._update_controls_state()

    def _switch_nav(self, nav_index: int) -> None:
        """侧边栏四项导航: 0=课程学习, 1=老师作业, 2=拟人策略, 3=运行记录。"""
        if self._running and nav_index in (0, 1) and nav_index != int(self._work_scope == "homework"):
            return
        if nav_index in (0, 1):
            self.stack.setCurrentIndex(0)
            target_scope = "course" if nav_index == 0 else "homework"
            self._set_work_scope(target_scope, sync_nav=False)
        elif nav_index == 2:
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(2)

        meta = [
            ("课程学习", "选择课程单元与小节，按人类真实学习节奏串行执行任务"),
            ("老师作业", "同步并拟人化串行完成老师发布的课程作业任务，不止于自主刷课"),
            ("拟人策略中心", "自定义读题停留、节间停顿、防疲劳休息与单次配额，同时作用于刷课与作业"),
            ("运行记录", "查看历史执行明细、累计模拟时长与任务成功率统计"),
        ]
        title, desc = meta[nav_index]
        self.top_title.setText(title)
        self.top_desc.setText(desc)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", i == nav_index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _switch_page(self, index: int) -> None:
        """兼容历史页面索引映射: 0=课程学习, 1=拟人策略, 2=运行记录。"""
        mapping = {0: 0, 1: 2, 2: 3}
        self._switch_nav(mapping.get(index, 0))

    def _on_scope_seg_changed(self, scope: str) -> None:
        if self._running:
            self.scope_seg.set_current(self._work_scope, emit_signal=False)
            return
        self._set_work_scope(scope, sync_nav=True)

    def _set_work_scope(self, scope: str, sync_nav: bool = True) -> None:
        if scope not in ("course", "homework"):
            return
        if scope != self._work_scope:
            self.repeat_selected.setChecked(False)
            self.retry_completed_btn.setVisible(False)
        self._work_scope = scope
        self.scope_seg.set_current(scope, emit_signal=False)
        self.left_stack.setCurrentIndex(0 if scope == "course" else 1)

        if sync_nav and self.stack.currentIndex() == 0:
            nav_idx = 0 if scope == "course" else 1
            meta = [
                ("课程学习", "选择课程单元与小节，按人类真实学习节奏串行执行任务"),
                ("老师作业", "同步并拟人化串行完成老师发布的课程作业任务，不止于自主刷课"),
            ]
            self.top_title.setText(meta[nav_idx][0])
            self.top_desc.setText(meta[nav_idx][1])
            for i, btn in enumerate(self._nav_buttons):
                btn.setProperty("active", i == nav_idx)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

        self.start_btn.setText(" 开始完成作业" if scope == "homework" else " 开始任务")
        self._update_controls_state()
        self._update_plan_summary()

        if scope == "homework" and self.session and self.current_cid and not self.hw_tasks and not self._hw_loading_list:
            self._load_homework_tasks(silent=False)

    def _update_hw_nav_badge(self) -> None:
        todo_cnt = sum(1 for t in self.hw_tasks if not t.get("completed"))
        if len(self._nav_buttons) >= 2:
            self._nav_buttons[1].setText(f"  老师作业 ({todo_cnt})" if todo_cnt > 0 else "  老师作业")

    def _sync_behavior_displays(self) -> None:
        label, tone, score = self.behavior.assess_safety()
        preset_name = PRESET_META.get(self.behavior.preset, PRESET_META["custom"])["name"]

        self.quick_preset_combo.blockSignals(True)
        idx = self.quick_preset_combo.findData(self.behavior.preset)
        self.quick_preset_combo.setCurrentIndex(max(0, idx))
        self.quick_preset_combo.blockSignals(False)

        self.quick_safety_badge.set_state(f"仿真 {score} 分", tone)
        self.quick_safety_badge.setToolTip(label)
        self.behavior_summary_lbl.setText(self.behavior.summary_text().removeprefix("严格串行 · "))
        self.behavior_summary_lbl.setToolTip(self.behavior.summary_text())
        self.side_preset_val.setText(f"{preset_name} · 严格串行")
        self.side_score_val.setText(f"安全仿真度: {score} / 100")
        self._update_plan_summary()

    def _on_quick_preset_changed(self, _index: int) -> None:
        key = str(self.quick_preset_combo.currentData())
        self.strategy_page.apply_preset(key)

    def _on_behavior_changed(self, cfg: HumanBehaviorConfig) -> None:
        self.behavior = cfg
        self._sync_behavior_displays()

    def _on_save_strategy(self, cfg: HumanBehaviorConfig) -> None:
        self.behavior = cfg
        if not self._persist_settings():
            QMessageBox.warning(self, "保存失败", "当前策略仍可使用，未能写入本地配置。")
            return
        self._sync_behavior_displays()
        self._append_log(f"[策略] 已保存为默认拟人配置: {cfg.summary_text()}")
        QMessageBox.information(self, "保存成功", "当前拟人策略已保存为默认配置，下次启动将自动生效。")

    def _persist_settings(self) -> bool:
        self.settings.remember_username = self.remember_cb.isChecked()
        self.settings.last_username = self.user_input.text().strip() if self.settings.remember_username else ""
        self.settings.last_mode = self._current_mode
        self.settings.last_accuracy_param = self.acc_input.text().strip() or "85,98"
        self.settings.last_time_param = self.time_input.text().strip() or "45,95"
        self.settings.behavior = HumanBehaviorConfig.from_dict(self.behavior.to_dict())
        self.settings.ai_assistant = self.ai_config.to_safe_dict()
        try:
            save_settings(self.settings)
        except (OSError, ValueError) as exc:
            self._append_log(f"[警告] 无法保存本地偏好，当前设置仅在本次生效 ({exc})")
            return False
        return True

    def _refresh_ai_button_label(self) -> None:
        if not hasattr(self, "btn_hw_ai"):
            return
        if self.ai_config.is_ready():
            p_name = AI_PROVIDER_PRESETS.get(self.ai_config.provider, {}).get("name", "AI")
            short_name = p_name.split(" ", 1)[0]
            self.btn_hw_ai.setText(f"AI: {short_name}")
        elif self.ai_config.enabled:
            self.btn_hw_ai.setText("AI: 待填Key")
        else:
            self.btn_hw_ai.setText("AI 助答配置")

    def _open_ai_config_dialog(self) -> None:
        dlg = AIConfigDialog(self.ai_config, self)
        if dlg.exec() == AIConfigDialog.DialogCode.Accepted:
            self.ai_config = dlg.build_config()
            self._persist_settings()
            self._refresh_ai_button_label()
            state = f"已启用 ({self.ai_config.model})" if self.ai_config.is_ready() else "未启用(将使用内置模板/素材生成)"
            self._append_log(f"[AI] 助答配置已更新: {state}")
        dlg.deleteLater()

    def _pick_hw_material_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择作业附件或口语音频文件",
            "",
            "常用作业文件 (*.docx *.doc *.pdf *.pptx *.txt *.wav *.mp3 *.m4a *.jpg *.png *.zip);;所有文件 (*.*)",
        )
        if path:
            self.hw_file_path.setText(path)
            self._append_log(f"[素材] 已绑定本地上传文件: {path}")

    def _open_selected_hw_in_browser(self) -> None:
        cur = self.hw_tree.currentItem()
        target_url = ""
        if cur is not None:
            meta = cur.data(0, Qt.ItemDataRole.UserRole)
            if meta and meta[0] in ("hw_entry", "hw_extended", "hw_unsupported") and cur.parent() is not None:
                meta = cur.parent().data(0, Qt.ItemDataRole.UserRole)
            if meta and meta[0] == "hw_task":
                t_dict = self._find_hw_task_dict(meta[1])
                if t_dict:
                    target_url = str(t_dict.get("entry_url") or "")
        if not target_url and self.current_cid:
            target_url = f"https://welearn.sflep.com/student/course_info.aspx?cid={self.current_cid}"
        if not target_url:
            target_url = "https://welearn.sflep.com/student/index.aspx"
        if not welearn_common.url_host(target_url) or not QDesktopServices.openUrl(QUrl(target_url)):
            self._append_log("[警告] 无法打开作业链接，请检查网址和默认浏览器。")
            return
        self._append_log(f"[外链] 已在默认浏览器打开: {welearn_common.url_host(target_url)}")

    def _toggle_pwd_echo(self, checked: bool) -> None:
        self.pwd_input.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )

    def _on_mode_changed(self, mode: str) -> None:
        self._current_mode = mode
        self.repeat_selected.setChecked(False)
        self._apply_mode_fields()
        self._update_plan_summary()
        self._append_log(f"[模式] 已切换至「{MODE_LABELS.get(mode, mode)}」(复用当前登录会话)")

    def _apply_mode_fields(self) -> None:
        show_acc = self._current_mode in ("accuracy", "combo")
        show_time = self._current_mode in ("time", "combo")
        for w in (self.acc_label, self.acc_input, self.acc_chips_wrap):
            w.setVisible(show_acc)
        for w in (self.time_label, self.time_input, self.time_chips_wrap):
            w.setVisible(show_time)

    def _reset_progress_display(self) -> None:
        self.overall_bar.setValue(0)
        self.step_bar.setValue(0)
        self.overall_lbl.setText("总进度: 待命")
        self.overall_stats_lbl.setText("成功 0 · 跳过 0 · 失败 0 · 耗时 0 秒")
        self.step_lbl.setText("当前动作: 等待启动")
        self.step_time_lbl.setText("--")
        self.retry_completed_btn.setVisible(False)

    def _on_retry_completed_clicked(self) -> None:
        if self._running or not self.session or self._work_scope != "course" or self._current_mode == "time":
            return
        self.repeat_selected.setChecked(True)
        self._on_start_task()

    def _on_quick_fill_answers(self) -> None:
        if self._running or not self.session or self._refreshing_courses or self._selection_pending():
            return
        if self._work_scope == "homework" and self._hw_loading_list:
            return
        if self._current_mode == "time":
            self._current_mode = "accuracy"
            self.mode_seg.set_current("accuracy", emit_signal=False)
            self._apply_mode_fields()
            self._update_plan_summary()
        self.acc_input.setText("100")
        if self._work_scope == "course":
            self.repeat_selected.setChecked(True)
            self._append_log("[快捷] 已触发「一键填空答案」：正确率设为 100%，本次包含已完成小节。")
        else:
            self._append_log("[快捷] 已触发「一键填空答案」：老师作业正确率设为 100%。")
        self._on_start_task()

    # =========================================================================
    # 登录、课程、单元与老师作业异步拉取(带 epoch 防乱序)
    # =========================================================================

    def _track_worker(self, worker) -> None:
        self._active_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        worker.start()

    def _release_worker(self, worker) -> None:
        if worker in self._active_workers:
            self._active_workers.remove(worker)
        worker.deleteLater()

    def _clear_section_queue(self) -> None:
        self._section_queue.clear()
        self._section_queued_set.clear()

    def _clear_hw_queue(self) -> None:
        self._hw_queue.clear()
        self._hw_queued_set.clear()

    def _on_login(self) -> None:
        if self._running or not self.login_btn.isEnabled() or self.session is not None:
            return
        user = self.user_input.text().strip()
        pwd = self.pwd_input.text()
        if not user or not pwd:
            QMessageBox.warning(self, "信息不完整", "请输入账号和密码后再登录。")
            return

        self._session_epoch += 1
        epoch = self._session_epoch
        self.login_btn.setEnabled(False)
        self.user_input.setEnabled(False)
        self.pwd_input.setEnabled(False)
        self.login_btn.setText("登录中...")
        self.global_status_badge.set_state("正在登录...", "info")
        self._append_log("[会话] 正在登录...")

        worker = LoginWorker(epoch, user, pwd, self)
        worker.log_line.connect(self._append_log)
        worker.logged_in.connect(
            lambda ep, sess, courses: self._on_login_success(ep, user, pwd, sess, courses)
        )
        worker.failed.connect(self._on_login_failed)
        self._track_worker(worker)

    def _on_login_success(self, epoch: int, user: str, pwd: str, session: Any, courses: List[dict]) -> None:
        if epoch != self._session_epoch:
            if hasattr(session, "close"):
                session.close()
            return
        self._refreshing_courses = False
        old_session = self.session
        if old_session is not None and old_session is not session and hasattr(old_session, "close"):
            old_session.close()
        self.session = session
        self.logged_user = user
        self.logged_pwd = pwd
        self.pwd_input.clear()
        self.show_pwd_btn.setChecked(False)
        self.courses = courses
        self.units = []
        self.sections_cache.clear()
        self.hw_tasks = []
        self.hw_items_cache.clear()
        self._clear_section_queue()
        self._clear_hw_queue()
        self._auto_select_todo_units.clear()
        self._pending_restore_secs.clear()
        self._hw_auto_select_todo.clear()
        self._update_hw_nav_badge()
        self._keepalive_timer.start()

        self.login_btn.setEnabled(True)
        self.user_input.setEnabled(True)
        self.pwd_input.setEnabled(True)
        self.login_btn.setText("登录并同步课程")
        self.header_stack.setCurrentIndex(1)
        self.top_logout_btn.setVisible(True)
        self.side_user_val.setText(user)
        self.global_status_badge.set_state("已连接 · 待命", "safe")

        self._persist_settings()
        self._fill_courses(courses, keep_selection=False, silent=False)
        self._append_log(f"[会话] 登录成功，共同步 {len(courses)} 门课程。")
        self._update_controls_state()

    def _on_login_failed(self, epoch: int, err: str) -> None:
        if epoch != self._session_epoch:
            return
        self.login_btn.setEnabled(True)
        self.user_input.setEnabled(True)
        self.pwd_input.setEnabled(True)
        self.login_btn.setText("登录并同步课程")
        self.global_status_badge.set_state("登录失败", "danger")
        self._append_log(f"[错误] 登录失败: {err}")
        QMessageBox.warning(self, "登录失败", err)

    def _on_logout(self) -> None:
        if self._running:
            QMessageBox.warning(self, "任务运行中", "请先停止当前任务后再切换账号。")
            return
        self._keepalive_timer.stop()
        self._session_epoch += 1
        self._course_epoch += 1
        self._clear_section_queue()
        self._clear_hw_queue()
        self._auto_select_todo_units.clear()
        self._pending_restore_secs.clear()
        self._hw_auto_select_todo.clear()

        for w in (self._units_worker, self._hw_list_worker, self._keepalive_worker):
            if w is not None and hasattr(w, "request_stop"):
                w.request_stop()
        self._units_worker = None
        self._hw_list_worker = None
        self._hw_loading_list = False
        self.repeat_selected.setChecked(False)
        self._keepalive_worker = None
        self._refreshing_courses = False

        old_session = self.session
        self.session = None
        if old_session is not None and hasattr(old_session, "close"):
            old_session.close()
        self.logged_user = ""
        self.logged_pwd = ""
        self.pwd_input.clear()
        self.show_pwd_btn.setChecked(False)
        if not self.remember_cb.isChecked():
            self.user_input.clear()
        self.ai_config.api_key = ""
        self._refresh_ai_button_label()
        self.hw_custom_text.clear()
        self.hw_file_path.clear()
        self.tree_search.clear()
        self.hw_search.clear()
        self.course_combo.clear()
        self.course_count_badge.set_state("共 0 本", "idle")
        self.log_console.clear()
        self._current_course_name = ""
        self.courses = []
        self.units = []
        self.hw_tasks = []
        self.hw_items_cache.clear()
        self.current_cid = ""
        self.current_uid = ""
        self.current_classid = ""
        self.sections_cache.clear()
        self.unit_tree.clear()
        self.hw_tree.clear()
        self.all_units_sw.setChecked(False)
        self.hw_all_todo_sw.setChecked(False)
        self.header_stack.setCurrentIndex(0)
        self.top_logout_btn.setVisible(False)
        self.side_user_val.setText("未登录账号")
        self.global_status_badge.set_state("待命", "idle")
        self._update_hw_nav_badge()
        self._reset_progress_display()
        self._update_controls_state()
        self._update_plan_summary()
        self._append_log("[会话] 已退出当前账号。")

    def _fill_courses(self, courses: List[dict], keep_selection: bool, silent: bool = False) -> None:
        prev_cid = str(self.course_combo.currentData() or "") if keep_selection else ""
        self.course_combo.blockSignals(True)
        self.course_combo.clear()
        for c in courses:
            task_cnt = c.get("taskcount")
            try:
                t_int = int(task_cnt) if task_cnt is not None else 0
            except (TypeError, ValueError):
                t_int = 0
            cid_str = str(c.get("cid") or c.get("id") or "")
            cname = str(c.get("name") or c.get("coursename") or c.get("title") or f"教材 {cid_str}")
            hw_tag = f"  |  待办作业 {t_int} 项" if t_int > 0 else ""
            label = f"完成度 {str(c.get('per') or 0).rstrip('%'):>3}%{hw_tag}  |  {cname}"
            self.course_combo.addItem(label, cid_str)
            self.course_combo.setItemData(self.course_combo.count() - 1, cname, Qt.ItemDataRole.ToolTipRole)
        self.course_count_badge.set_state(f"共 {len(courses)} 本", "info" if courses else "idle")
        if prev_cid:
            idx = self.course_combo.findData(prev_cid)
            if idx >= 0:
                self.course_combo.setCurrentIndex(idx)
        self.course_combo.blockSignals(False)

        if courses:
            cid = str(self.course_combo.currentData())
            self._load_units(cid, preserve_selection=bool(prev_cid and cid == prev_cid), silent=silent)

    def _on_refresh_courses(self, silent: bool = False) -> None:
        if not self.session or self._running or self._refreshing_courses or self._units_worker is not None:
            return
        epoch = self._session_epoch
        self._refreshing_courses = True
        self._update_controls_state()
        if not silent:
            self.global_status_badge.set_state("刷新课程中...", "info")
        worker = RefreshCoursesWorker(epoch, self.session, self)
        worker.loaded.connect(lambda ep, cs: self._on_courses_refreshed(ep, cs, silent))
        worker.failed.connect(lambda ep, err: self._on_refresh_failed(ep, err, silent))
        self._track_worker(worker)

    def _on_courses_refreshed(self, epoch: int, courses: List[dict], silent: bool) -> None:
        if epoch != self._session_epoch:
            return
        self._refreshing_courses = False
        self._update_controls_state()
        self.courses = courses
        if not silent:
            self.global_status_badge.set_state("已连接 · 待命", "safe")
            self._append_log(f"[同步] 已刷新课程列表，共 {len(courses)} 门。")
        self._fill_courses(courses, keep_selection=True, silent=silent)

    def _on_refresh_failed(self, epoch: int, err: str, silent: bool) -> None:
        if epoch != self._session_epoch:
            return
        self._refreshing_courses = False
        self._update_controls_state()
        self._pump_section_queue()
        self._pump_hw_queue()
        self._append_log(f"[警告] 刷新课程失败: {err}")
        if not silent:
            self.global_status_badge.set_state("刷新失败", "warn")
            QMessageBox.warning(self, "刷新失败", err)

    def _on_course_changed(self, _index: int) -> None:
        cid = str(self.course_combo.currentData() or "")
        if cid and self.session and not self._running:
            self.retry_completed_btn.setVisible(False)
            self._load_units(cid, preserve_selection=False, silent=False)

    def _on_keepalive_tick(self) -> None:
        """空闲期间每 3 分钟轻探一次会话活性，遇服务端过期则静默单飞续期。"""
        if self.session is None or self._running or self._keepalive_worker is not None:
            return
        worker = KeepAliveWorker(self._session_epoch, self.session, self)
        worker.alive.connect(self._on_keepalive_done)
        self._keepalive_worker = worker
        self._track_worker(worker)

    def _on_keepalive_done(self, epoch: int, ok: bool) -> None:
        if epoch != self._session_epoch or self.session is None:
            return
        self._keepalive_worker = None
        if not ok and not self._running:
            self.global_status_badge.set_state("会话待重连", "warn")
            self._append_log("[警告] 会话保活检测异常，下次操作或重新登录将自动恢复会话。")

    def _load_units(self, cid: str, preserve_selection: bool = False, silent: bool = False) -> None:
        prev_sel = self._collect_selection() if preserve_selection else None
        self._restore_ids.clear()
        self._restore_units.clear()
        if prev_sel:
            for uno in prev_sel[1]:
                if 1 <= uno <= len(self.units):
                    self._restore_units[uno] = self._unit_identity(self.units[uno - 1])
            self._restore_ids = self._selected_section_ids(prev_sel[2])
        if not preserve_selection:
            self.hw_custom_text.clear()
            self.hw_file_path.clear()
            self._reset_progress_display()
            self.all_units_sw.setChecked(False)
            self.hw_all_todo_sw.setChecked(False)
            self.tree_search.clear()
            self.hw_search.clear()
        self.current_cid = self.current_uid = self.current_classid = ""
        self._course_epoch += 1
        c_epoch = self._course_epoch
        for w in (self._units_worker, self._hw_list_worker):
            if w is not None and hasattr(w, "request_stop"):
                w.request_stop()
        self._units_worker = None
        self._hw_list_worker = None
        self._hw_loading_list = False
        self.repeat_selected.setChecked(False)
        self._clear_section_queue()
        self._clear_hw_queue()
        self._auto_select_todo_units.clear()
        self._pending_restore_secs.clear()
        self._hw_auto_select_todo.clear()
        self.units = []
        self.sections_cache.clear()
        self.hw_tasks = []
        self.hw_items_cache.clear()
        self.hw_tree.clear()
        self._update_hw_nav_badge()

        if not preserve_selection:
            self._tree_syncing = True
            try:
                self.unit_tree.clear()
                loading_item = QTreeWidgetItem(self.unit_tree)
                loading_item.setText(0, "正在加载课程单元列表...")
                loading_item.setData(0, Qt.ItemDataRole.UserRole, ("unit_loading",))
                loading_item.setForeground(0, QBrush(QColor("#94A3B8")))
            finally:
                self._tree_syncing = False

        if not silent:
            self.global_status_badge.set_state("加载单元中...", "info")
        self.course_combo.setEnabled(False)
        worker = UnitsWorker(c_epoch, self.session, cid, self)
        worker.loaded.connect(
            lambda ep, c_id, uid, clsid, units: self._on_units_loaded(
                ep, c_id, uid, clsid, units, prev_sel, silent
            )
        )
        worker.failed.connect(lambda ep, err: self._on_units_failed(ep, err, silent))
        self._units_worker = worker
        self._update_controls_state()
        self._track_worker(worker)

    def _on_units_loaded(
        self,
        course_epoch: int,
        cid: str,
        uid: str,
        classid: str,
        units: List[dict],
        prev_sel: Optional[Tuple[bool, List[int], Dict[int, List[int]]]],
        silent: bool,
    ) -> None:
        if course_epoch != self._course_epoch:
            return
        self._units_worker = None
        self.course_combo.setEnabled(not self._running and len(self.courses) > 0)
        self.current_cid = cid
        self.current_uid = uid
        self.current_classid = classid
        self.units = units
        self.sections_cache.clear()
        self._clear_section_queue()

        for c in self.courses:
            if str(c.get("cid")) == cid:
                self._current_course_name = str(c.get("name", ""))
                break

        self._render_unit_tree(units)
        if prev_sel is not None:
            self._restore_selection(prev_sel)

        if not silent:
            self.global_status_badge.set_state("已连接 · 待命", "safe")
            self._append_log(f"[同步] 课程「{self._current_course_name}」已加载 {len(units)} 个单元。")
        self._update_controls_state()
        self._update_plan_summary()

        # 同步该课程下老师发布的作业列表(静默预加载，方便侧边栏即时显示待办作业数)
        self._load_homework_tasks(silent=True)

    def _on_units_failed(self, course_epoch: int, err: str, silent: bool) -> None:
        if course_epoch != self._course_epoch:
            return
        self._units_worker = None
        self.units = []
        self._tree_syncing = True
        try:
            self.unit_tree.clear()
            err_item = QTreeWidgetItem(self.unit_tree)
            err_item.setText(0, f"(加载课程单元失败: {err}，可切换其他课程或点击右上角「刷新」重试)")
            err_item.setData(0, Qt.ItemDataRole.UserRole, ("unit_error",))
            err_item.setForeground(0, QBrush(QColor("#D97706")))
        finally:
            self._tree_syncing = False
        if not silent:
            self.global_status_badge.set_state("加载异常", "warn")
        self._append_log(f"[错误] 加载单元失败: {err}")
        self._update_controls_state()
        self._update_plan_summary()

    # =========================================================================
    # 老师作业列表加载、树形渲染与单队列串行懒加载
    # =========================================================================

    def _load_homework_tasks(self, silent: bool = False) -> None:
        if not self.session or not self.current_cid or not self.current_uid or self._running:
            return
        if self._hw_loading_list or self._refreshing_courses or self._units_worker is not None:
            return
        self._hw_loading_list = True
        self.btn_hw_refresh.setEnabled(False)
        if not silent:
            self.global_status_badge.set_state("同步老师作业中...", "info")

        c_epoch = self._course_epoch
        worker = TasksListWorker(
            c_epoch, self.session, self.current_cid, self.current_uid, self.current_classid, self
        )
        worker.loaded.connect(lambda ep, tasks: self._on_hw_tasks_loaded(ep, tasks, silent))
        worker.failed.connect(lambda ep, err: self._on_hw_tasks_failed(ep, err, silent))
        self._hw_list_worker = worker
        self._update_controls_state()
        self._track_worker(worker)

    def _on_hw_tasks_loaded(self, course_epoch: int, tasks: List[dict], silent: bool) -> None:
        if course_epoch != self._course_epoch:
            return
        self._hw_loading_list = False
        self._hw_list_worker = None
        self._update_controls_state()

        self._hw_auto_select_todo.clear()
        # 无 taskid 的直链也需要独立的本地勾选键，不能把临时键作为服务器 ID 发送。
        self.hw_tasks = [dict(t, _row_key=str(t.get("taskid") or f"local:{i}"))
                         for i, t in enumerate(tasks)]
        self.hw_items_cache.clear()
        self._clear_hw_queue()
        self._render_hw_tree(self.hw_tasks)
        self._filter_hw_tree(self.hw_search.text())
        self._update_hw_nav_badge()

        todo_cnt = sum(1 for t in self.hw_tasks if not t.get("completed"))
        if not silent or todo_cnt > 0:
            self._append_log(
                f"[作业] 已同步老师作业 {len(self.hw_tasks)} 项（未完成 {todo_cnt} 项）。"
            )
        if not silent:
            self.global_status_badge.set_state("已连接 · 待命", "safe")
        self._update_controls_state()
        self._update_plan_summary()

    def _on_hw_tasks_failed(self, course_epoch: int, err: str, silent: bool) -> None:
        if course_epoch != self._course_epoch:
            return
        self._hw_loading_list = False
        self._hw_list_worker = None
        self._update_controls_state()
        self._update_plan_summary()
        self._append_log(f"[警告] 老师作业同步失败，不影响课程目录。{err}")
        if not silent:
            self.global_status_badge.set_state("作业加载异常", "warn")
        if not self.hw_tasks:
            self.hw_tree.clear()
            self._hw_tree_syncing = True
            try:
                err_item = QTreeWidgetItem(self.hw_tree)
                err_item.setText(0, f"(加载失败: {err}，请点击右上角「刷新作业」重试)")
                err_item.setToolTip(0, err_item.text(0))
                err_item.setData(0, Qt.ItemDataRole.UserRole, ("hw_error",))
                err_item.setForeground(0, QBrush(QColor("#D97706")))
            finally:
                self._hw_tree_syncing = False

    def _render_hw_tree(self, tasks: List[dict]) -> None:
        self._hw_tree_syncing = True
        try:
            self.hw_tree.clear()
            if not tasks:
                empty = QTreeWidgetItem(self.hw_tree)
                empty.setText(0, "(当前课程暂无老师发布的作业任务)")
                empty.setData(0, Qt.ItemDataRole.UserRole, ("hw_empty",))
                empty.setForeground(0, QBrush(QColor("#94A3B8")))
                return

            for idx, t in enumerate(tasks, start=1):
                tid = str(t.get("_row_key") or t.get("taskid") or "")
                cat = str(t.get("category") or welearn_common.classify_task(
                    href=str(t.get("href") or ""),
                    kind=str(t.get("kind") or ""),
                    title=str(t.get("title") or ""),
                ))
                cat_label = str(t.get("category_label") or welearn_common.TASK_CATEGORY_LABELS.get(cat, t.get("kind") or "作业"))
                title = str(t.get("title") or f"作业 #{idx}")
                completed = bool(t.get("completed"))
                status_text = str(t.get("status") or ("已完成" if completed else "未完成"))
                end_time = str(t.get("end_time") or "--")
                entry_url = str(t.get("entry_url") or "")

                display = f"[{cat_label}] {title}"
                item = QTreeWidgetItem(self.hw_tree)
                item.setText(0, display)
                item.setToolTip(0, f"{display}\n类型: {cat_label}\n状态: {status_text}\n截止: {end_time}\n入口: {entry_url or '--'}")
                item.setText(1, status_text)
                short_time = end_time
                for sep in ("-", "/"):
                    if len(end_time) >= 16 and end_time[4] == end_time[7] == sep and end_time[:4].isdigit():
                        short_time = end_time[5:16].replace("T", " ")
                        break
                item.setText(2, short_time)
                item.setToolTip(2, end_time)
                item.setData(0, Qt.ItemDataRole.UserRole, ("hw_task", tid, completed, idx - 1, cat))
                flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                item.setFlags(flags)
                item.setCheckState(0, Qt.CheckState.Unchecked)
                item.setForeground(1, QBrush(QColor("#059669" if completed else "#DC2626")))
                item.setForeground(2, QBrush(QColor("#64748B")))

                placeholder = QTreeWidgetItem(item)
                if cat in ("exam", "writing", "oral", "discuss", "attachment", "external"):
                    placeholder.setText(0, f"展开检测扩展任务({cat_label})，勾选主项即可直接串行执行...")
                else:
                    placeholder.setText(0, "展开或勾选此作业后自动加载练习条目...")
                placeholder.setData(0, Qt.ItemDataRole.UserRole, ("hw_placeholder", tid))
                placeholder.setForeground(0, QBrush(QColor("#94A3B8")))
        finally:
            self._hw_tree_syncing = False
        self._on_hw_all_todo_toggled(self.hw_all_todo_sw.isChecked())

    def _find_hw_task_item(self, taskid: str) -> Optional[QTreeWidgetItem]:
        for i in range(self.hw_tree.topLevelItemCount()):
            it = self.hw_tree.topLevelItem(i)
            meta = it.data(0, Qt.ItemDataRole.UserRole)
            if meta and meta[0] == "hw_task" and meta[1] == taskid:
                return it
        return None

    def _find_hw_task_dict(self, taskid: str) -> Optional[dict]:
        for t in self.hw_tasks:
            if str(t.get("_row_key") or t.get("taskid") or "") == taskid:
                return t
        return None

    def _enqueue_hw_items_load(self, taskid: str) -> None:
        if not self.session or not self.current_cid or not taskid:
            return
        if taskid in self.hw_items_cache or taskid in self._hw_queued_set:
            return
        task_dict = self._find_hw_task_dict(taskid)
        if task_dict is None:
            return
        self._hw_queue.append(task_dict)
        self._hw_queued_set.add(taskid)
        hw_item = self._find_hw_task_item(taskid)
        if hw_item is not None and hw_item.childCount() == 1:
            hw_item.child(0).setText(0, "排队加载作业练习条目...")
        self._pump_hw_queue()

    def _pump_hw_queue(self) -> None:
        if self._hw_worker_busy or self._running or not self._hw_queue or not self.session:
            return
        task_dict = self._hw_queue.popleft()
        tid = str(task_dict.get("_row_key") or task_dict.get("taskid") or "")
        self._hw_worker_busy = True
        hw_item = self._find_hw_task_item(tid)
        if hw_item is not None and hw_item.childCount() == 1:
            hw_item.child(0).setText(0, "正在加载作业练习条目...")

        pace = 0.30 if len(self._hw_queue) > 0 else 0.0
        worker = TaskItemsWorker(
            self._course_epoch,
            self.session,
            self.current_cid,
            task_dict,
            pace_delay=pace,
            parent=self,
        )
        # 同一门课刷新作业也会更换列表，旧详情不能写入新列表。
        snapshot = self.hw_tasks
        worker.loaded.connect(lambda ep, key, rows: self._on_hw_items_loaded(
            ep if snapshot is self.hw_tasks else -1, key, rows
        ))
        worker.failed.connect(lambda ep, key, msg: self._on_hw_items_failed(
            ep if snapshot is self.hw_tasks else -1, key, msg
        ))
        self._track_worker(worker)

    def _on_hw_items_loaded(self, course_epoch: int, taskid: str, items: List[dict]) -> None:
        self._hw_worker_busy = False
        if course_epoch != self._course_epoch:
            self._pump_hw_queue()
            return
        self._hw_queued_set.discard(taskid)

        self.hw_items_cache[taskid] = list(items)
        hw_item = self._find_hw_task_item(taskid)
        if hw_item is None:
            self._pump_hw_queue()
            return

        auto_todo = taskid in self._hw_auto_select_todo
        self._hw_auto_select_todo.discard(taskid)

        self._hw_tree_syncing = True
        try:
            hw_item.takeChildren()
            if not items:
                t_dict = self._find_hw_task_dict(taskid) or {}
                cat = str(t_dict.get("category") or welearn_common.classify_task(
                    href=str(t_dict.get("href") or ""),
                    kind=str(t_dict.get("kind") or ""),
                    title=str(t_dict.get("title") or ""),
                ))
                if cat in ("exam", "writing", "oral", "discuss", "attachment", "external"):
                    cat_label = welearn_common.TASK_CATEGORY_LABELS.get(cat, "扩展作业")
                    ext_hints = {
                        "exam": "自动解析题干与选项，调用 AI/标答作答并留存草稿，按配置自动交卷（遇强制监考/验证码自动暂停）",
                        "writing": "读取写作题干与字数要求，用自定义正文或 AI/模板拟人提交并保存本地草稿",
                        "oral": "优先上传指定本地音频，留空时离线合成英文朗读 WAV 自动上传并留存本地",
                        "discuss": "读取话题与同学回复，自动生成贴合语境的发帖/互评并拟人提交",
                        "attachment": "上传绑定附件，留空时自动生成规范 Word(.docx) 文档提交并留存本地",
                        "external": "拟人访问并停留阅读，站内任务自动确认提交，第三方登录外链引导网页直达",
                    }
                    info_node = QTreeWidgetItem(hw_item)
                    info_node.setText(0, f"扩展引擎已接管 [{cat_label}]：{ext_hints.get(cat, '勾选主项即可执行')}")
                    info_node.setToolTip(0, info_node.text(0))
                    info_node.setData(0, Qt.ItemDataRole.UserRole, ("hw_extended", taskid, cat))
                    info_node.setForeground(0, QBrush(QColor("#1D4ED8")))
                    if auto_todo and t_dict.get("completed"):
                        hw_item.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    empty = QTreeWidgetItem(hw_item)
                    empty.setText(0, "(未识别到可执行练习条目，可点击上方「网页打开」手动查看)")
                    empty.setData(0, Qt.ItemDataRole.UserRole, ("hw_unsupported", taskid))
                    empty.setForeground(0, QBrush(QColor("#B45309")))
                    if auto_todo:
                        hw_item.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                has_checked = False
                for idx, entry in enumerate(items, start=1):
                    scoid = str(entry.get("id") or "")
                    loc = str(entry.get("location") or scoid)
                    complete = welearn_common.completion_state(entry.get("complete", entry.get("iscomplete"))) is True
                    status_text = str(entry.get("status") or ("已完成" if complete else "未完成"))

                    child = QTreeWidgetItem(hw_item)
                    child.setText(0, f"{idx}. {loc}")
                    child.setToolTip(0, f"{idx}. {loc}")
                    child.setText(1, status_text)
                    child.setText(2, "已提交" if complete else "待完成")
                    child.setData(0, Qt.ItemDataRole.UserRole, ("hw_entry", taskid, scoid, complete))
                    child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                    want_check = auto_todo and not complete
                    child.setCheckState(0, Qt.CheckState.Checked if want_check else Qt.CheckState.Unchecked)
                    if want_check:
                        has_checked = True
                    child.setForeground(1, QBrush(QColor("#059669" if complete else "#DC2626")))
                    child.setForeground(2, QBrush(QColor("#64748B")))

                if auto_todo and not has_checked:
                    hw_item.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self._hw_tree_syncing = False

        if self.hw_search.text().strip():
            self._filter_hw_tree(self.hw_search.text())
        self._update_plan_summary()
        self._pump_hw_queue()

    def _on_hw_items_failed(self, course_epoch: int, taskid: str, err: str) -> None:
        self._hw_worker_busy = False
        if course_epoch == self._course_epoch:
            self._hw_queued_set.discard(taskid)
            hw_item = self._find_hw_task_item(taskid)
            if taskid in self._hw_auto_select_todo:
                self._hw_auto_select_todo.discard(taskid)
                if hw_item is not None:
                    hw_item.setCheckState(0, Qt.CheckState.Unchecked)
            if hw_item is not None and hw_item.childCount() == 1:
                hw_item.child(0).setText(0, f"加载失败: {err}")
            self._append_log(f"[警告] 作业 #{taskid} 加载详情失败: {err}")
            self._update_plan_summary()
        self._pump_hw_queue()

    def _on_hw_item_expanded(self, item: QTreeWidgetItem) -> None:
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if meta and meta[0] == "hw_task":
            self._enqueue_hw_items_load(meta[1])

    def _on_hw_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._hw_tree_syncing or column != 0:
            return
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not meta:
            return
        if meta[0] == "hw_task":
            tid = meta[1]
            self._hw_auto_select_todo.discard(tid)
            if item.checkState(0) == Qt.CheckState.Checked:
                item.setExpanded(True)
                self._enqueue_hw_items_load(tid)
            else:
                self._hw_tree_syncing = True
                try:
                    for j in range(item.childCount()):
                        ch = item.child(j)
                        cm = ch.data(0, Qt.ItemDataRole.UserRole)
                        if cm and cm[0] == "hw_entry":
                            ch.setCheckState(0, Qt.CheckState.Unchecked)
                finally:
                    self._hw_tree_syncing = False
        elif meta[0] == "hw_entry":
            parent = item.parent()
            if parent is not None:
                self._hw_tree_syncing = True
                try:
                    self._sync_parent_check(parent)
                finally:
                    self._hw_tree_syncing = False
        self._update_plan_summary()

    def _on_hw_all_todo_toggled(self, checked: bool) -> None:
        self.hw_tree.setEnabled(not checked and not self._running)
        self.btn_hw_todo.setEnabled(not checked and not self._running)
        self.btn_hw_all.setEnabled(not checked and not self._running)
        self.btn_hw_clear.setEnabled(not checked and not self._running)
        self._update_plan_summary()

    def _select_hw_incomplete_only(self) -> None:
        if not self.hw_tasks:
            return
        self._clear_hw_selection()
        to_load: List[str] = []
        self._hw_tree_syncing = True
        try:
            for i in range(self.hw_tree.topLevelItemCount()):
                it = self.hw_tree.topLevelItem(i)
                meta = it.data(0, Qt.ItemDataRole.UserRole)
                if not meta or meta[0] != "hw_task":
                    continue
                tid, completed = meta[1], meta[2]
                if completed:
                    it.setCheckState(0, Qt.CheckState.Unchecked)
                    continue
                if tid in self.hw_items_cache:
                    has_todo = False
                    is_ext = False
                    for j in range(it.childCount()):
                        ch = it.child(j)
                        cm = ch.data(0, Qt.ItemDataRole.UserRole)
                        if cm and cm[0] == "hw_entry":
                            want = not cm[3]
                            ch.setCheckState(0, Qt.CheckState.Checked if want else Qt.CheckState.Unchecked)
                            if want:
                                has_todo = True
                        elif cm and cm[0] == "hw_extended":
                            is_ext = True
                    want_parent = has_todo or is_ext
                    it.setCheckState(0, Qt.CheckState.Checked if want_parent else Qt.CheckState.Unchecked)
                    it.setExpanded(want_parent)
                else:
                    it.setCheckState(0, Qt.CheckState.Checked)
                    it.setExpanded(True)
                    to_load.append(tid)
        finally:
            self._hw_tree_syncing = False

        for tid in to_load:
            self._hw_auto_select_todo.add(tid)
            self._enqueue_hw_items_load(tid)
        self._update_plan_summary()

    def _select_hw_all(self) -> None:
        self._clear_hw_selection()
        self._hw_tree_syncing = True
        try:
            for i in range(self.hw_tree.topLevelItemCount()):
                it = self.hw_tree.topLevelItem(i)
                meta = it.data(0, Qt.ItemDataRole.UserRole)
                if meta and meta[0] == "hw_task":
                    it.setCheckState(0, Qt.CheckState.Checked)
        finally:
            self._hw_tree_syncing = False
        self._update_plan_summary()

    def _clear_hw_selection(self) -> None:
        self._hw_auto_select_todo.clear()
        self._hw_tree_syncing = True
        try:
            for i in range(self.hw_tree.topLevelItemCount()):
                it = self.hw_tree.topLevelItem(i)
                if it.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    it.setCheckState(0, Qt.CheckState.Unchecked)
                for j in range(it.childCount()):
                    ch = it.child(j)
                    if ch.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                        ch.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self._hw_tree_syncing = False
        self._update_plan_summary()

    def _filter_hw_tree(self, text: str) -> None:
        kw = text.strip().lower()
        for i in range(self.hw_tree.topLevelItemCount()):
            t_item = self.hw_tree.topLevelItem(i)
            t_match = (not kw) or (kw in t_item.text(0).lower())
            any_child_match = False
            for j in range(t_item.childCount()):
                ch = t_item.child(j)
                c_match = (not kw) or t_match or (kw in ch.text(0).lower())
                ch.setHidden(not c_match)
                if c_match:
                    any_child_match = True
            t_item.setHidden(not (t_match or any_child_match))

    def _collect_hw_selection(self) -> Tuple[List[dict], Dict[str, List[str]]]:
        """收集勾选的老师作业列表及指定子条目映射 {taskid: [scoid, ...]}。"""
        if self.hw_all_todo_sw.isChecked():
            todo_tasks = [t for t in self.hw_tasks if not t.get("completed")]
            return todo_tasks, {}
        selected_tasks: List[dict] = []
        selected_items_map: Dict[str, List[str]] = {}
        for i in range(self.hw_tree.topLevelItemCount()):
            it = self.hw_tree.topLevelItem(i)
            if it.checkState(0) != Qt.CheckState.Checked:
                continue
            meta = it.data(0, Qt.ItemDataRole.UserRole)
            if not meta or meta[0] != "hw_task":
                continue
            tid = meta[1]
            t_dict = self._find_hw_task_dict(tid)
            if t_dict is None or tid in self._hw_auto_select_todo:
                continue
            selected_tasks.append(t_dict)
            scos: List[str] = []
            for j in range(it.childCount()):
                ch = it.child(j)
                cm = ch.data(0, Qt.ItemDataRole.UserRole)
                if cm and cm[0] == "hw_entry" and ch.checkState(0) == Qt.CheckState.Checked:
                    scos.append(cm[2])
            if scos:
                selected_items_map[tid] = scos
        return selected_tasks, selected_items_map

    # =========================================================================
    # 课程单元 / 小节树渲染与单队列串行懒加载
    # =========================================================================

    def _render_unit_tree(self, units: List[dict]) -> None:
        self._tree_syncing = True
        try:
            self.unit_tree.clear()
            for idx, u in enumerate(units, start=1):
                visible = welearn_common.is_open(u)
                names = [str(u.get(k) or "").strip() for k in ("unitname", "name")]
                title = " ".join(dict.fromkeys(n for n in names if n)) or f"单元 {idx}"
                title = f"[NO.{idx:02d}] {title}"
                item = QTreeWidgetItem(self.unit_tree)
                item.setText(0, title)
                item.setToolTip(0, title)
                item.setText(1, "已开放" if visible else "未开放")
                item.setText(2, "")
                item.setData(0, Qt.ItemDataRole.UserRole, ("unit", idx, visible))
                flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                item.setFlags(flags)
                item.setCheckState(0, Qt.CheckState.Unchecked)
                if not visible:
                    item.setFlags(flags & ~Qt.ItemFlag.ItemIsUserCheckable)
                    gray = QBrush(QColor("#94A3B8"))
                    item.setForeground(0, gray)
                    item.setForeground(1, gray)
                else:
                    item.setForeground(1, QBrush(QColor("#059669")))

                placeholder = QTreeWidgetItem(item)
                placeholder.setText(0, "展开或勾选此单元后自动加载小节...")
                placeholder.setData(0, Qt.ItemDataRole.UserRole, ("placeholder", idx))
                placeholder.setForeground(0, QBrush(QColor("#94A3B8")))
        finally:
            self._tree_syncing = False
        self._filter_tree(self.tree_search.text())
        self._on_all_units_toggled(self.all_units_sw.isChecked())

    def _enqueue_sections_load(self, unit_no: int) -> None:
        """将单元加入串行拉取队列，杜绝同时并发发出多个单元请求。"""
        if not self.session or not self.current_cid:
            return
        if unit_no in self.sections_cache or unit_no in self._section_queued_set:
            return
        self._section_queue.append(unit_no)
        self._section_queued_set.add(unit_no)
        unit_item = self._find_unit_item(unit_no)
        if unit_item is not None and unit_item.childCount() == 1:
            unit_item.child(0).setText(0, "排队加载小节列表...")
        self._pump_section_queue()

    def _pump_section_queue(self) -> None:
        if self._section_worker_busy or self._running or not self._section_queue or not self.session:
            return
        unit_no = self._section_queue.popleft()
        self._section_worker_busy = True
        unit_item = self._find_unit_item(unit_no)
        if unit_item is not None and unit_item.childCount() == 1:
            unit_item.child(0).setText(0, "正在加载小节列表...")

        pace = 0.28 if len(self._section_queue) > 0 else 0.0
        worker = SectionsWorker(
            self._course_epoch,
            self.session,
            self.current_cid,
            self.current_uid,
            self.current_classid,
            unit_no,
            pace_delay=pace,
            parent=self,
        )
        worker.loaded.connect(self._on_sections_loaded)
        worker.failed.connect(self._on_sections_failed)
        self._track_worker(worker)

    def _find_unit_item(self, unit_no: int) -> Optional[QTreeWidgetItem]:
        for i in range(self.unit_tree.topLevelItemCount()):
            it = self.unit_tree.topLevelItem(i)
            meta = it.data(0, Qt.ItemDataRole.UserRole)
            if meta and meta[0] == "unit" and meta[1] == unit_no:
                return it
        return None

    def _on_sections_loaded(self, course_epoch: int, unit_no: int, raw_sections: List[dict]) -> None:
        self._section_worker_busy = False
        if course_epoch != self._course_epoch:
            self._pump_section_queue()
            return
        self._section_queued_set.discard(unit_no)

        self.sections_cache[unit_no] = raw_sections
        unit_item = self._find_unit_item(unit_no)
        if unit_item is None:
            self._pump_section_queue()
            return

        auto_todo = unit_no in self._auto_select_todo_units
        self._auto_select_todo_units.discard(unit_no)
        restore_secs = self._pending_restore_secs.pop(unit_no, None)
        restore_ids = self._restore_ids.pop(unit_no, {})
        if restore_secs is not None and restore_ids:
            old_count = len(restore_secs)
            restore_secs.difference_update(restore_ids)
            expected = set(restore_ids.values())
            restore_secs.update(i for i, row in enumerate(raw_sections, 1) if str(row.get("id")) in expected)
            if len(restore_secs) < old_count:
                self._append_log(f"[警告] 单元 {unit_no} 部分小节已移出目录，请核对勾选。")

        self._tree_syncing = True
        try:
            unit_item.takeChildren()
            if not raw_sections:
                empty = QTreeWidgetItem(unit_item)
                empty.setText(0, "(该单元暂无小节数据)")
                empty.setData(0, Qt.ItemDataRole.UserRole, ("empty", unit_no))
                empty.setForeground(0, QBrush(QColor("#94A3B8")))
                if auto_todo or restore_secs is not None:
                    unit_item.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                has_checked_child = False
                for sec_no, s in enumerate(raw_sections, start=1):
                    loc = str(s.get("location") or s.get("name") or f"小节 {sec_no}")
                    visible = unit_item.data(0, Qt.ItemDataRole.UserRole)[2] and welearn_common.is_open(s)
                    complete = welearn_common.completion_state(s.get("iscomplete"))
                    learnt_sec = parse_cmi_seconds(s.get("learntime", 0))

                    child = QTreeWidgetItem(unit_item)
                    child.setText(0, f"{sec_no}. {loc}")
                    child.setToolTip(0, f"{sec_no}. {loc}")
                    state = {True: "已完成", False: "未完成", None: "状态未知"}[complete]
                    child.setText(1, state if visible else "未开放")
                    child.setText(2, format_duration(learnt_sec) if learnt_sec > 0 else "0 秒")
                    child.setData(0, Qt.ItemDataRole.UserRole, ("section", unit_no, sec_no, complete, visible))

                    if visible:
                        child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                        if restore_secs is not None:
                            want_check = sec_no in restore_secs
                        else:
                            want_check = auto_todo and complete is False
                        child.setCheckState(0, Qt.CheckState.Checked if want_check else Qt.CheckState.Unchecked)
                        if want_check:
                            has_checked_child = True
                        color = {True: "#059669", False: "#DC2626", None: "#B45309"}[complete]
                        child.setForeground(1, QBrush(QColor(color)))
                    else:
                        child.setFlags(child.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                        gray = QBrush(QColor("#94A3B8"))
                        child.setForeground(0, gray)
                        child.setForeground(1, gray)
                        child.setForeground(2, gray)

                if auto_todo or restore_secs is not None:
                    unit_item.setCheckState(0, Qt.CheckState.Checked if has_checked_child else Qt.CheckState.Unchecked)
                    if restore_secs and not has_checked_child:
                        self._append_log(f"[警告] 单元 {unit_no} 原选小节已不可用，已取消该单元勾选。")
        finally:
            self._tree_syncing = False

        if self.tree_search.text().strip():
            self._filter_tree(self.tree_search.text())
        self._update_plan_summary()
        self._pump_section_queue()

    def _on_sections_failed(self, course_epoch: int, unit_no: int, err: str) -> None:
        self._section_worker_busy = False
        if course_epoch == self._course_epoch:
            self._section_queued_set.discard(unit_no)
            filtered = unit_no in self._auto_select_todo_units or unit_no in self._pending_restore_secs
            self._auto_select_todo_units.discard(unit_no)
            self._pending_restore_secs.pop(unit_no, None)
            unit_item = self._find_unit_item(unit_no)
            if unit_item is not None:
                if filtered:
                    unit_item.setCheckState(0, Qt.CheckState.Unchecked)
                if unit_item.childCount() == 1:
                    unit_item.child(0).setText(0, f"加载失败: {err}")
            self._append_log(f"[警告] 单元 {unit_no} 加载小节失败: {err}")
            self._update_plan_summary()
        self._pump_section_queue()

    @staticmethod
    def _sync_parent_check(parent: QTreeWidgetItem) -> None:
        # 取消最后一个子项时也取消父项，防止范围意外扩大为整单元或整份作业。
        checked = any(parent.child(i).checkState(0) == Qt.CheckState.Checked
                      for i in range(parent.childCount()))
        parent.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _on_tree_item_expanded(self, item: QTreeWidgetItem) -> None:
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if meta and meta[0] == "unit" and meta[2]:
            self._enqueue_sections_load(meta[1])

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._tree_syncing or column != 0:
            return
        meta = item.data(0, Qt.ItemDataRole.UserRole)
        if not meta:
            return
        if meta[0] == "unit":
            unit_no = meta[1]
            self._auto_select_todo_units.discard(unit_no)
            self._pending_restore_secs.pop(unit_no, None)
            if item.checkState(0) == Qt.CheckState.Checked:
                item.setExpanded(True)
                self._enqueue_sections_load(unit_no)
            else:
                self._tree_syncing = True
                try:
                    for j in range(item.childCount()):
                        ch = item.child(j)
                        cm = ch.data(0, Qt.ItemDataRole.UserRole)
                        if cm and cm[0] == "section" and (ch.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                            ch.setCheckState(0, Qt.CheckState.Unchecked)
                finally:
                    self._tree_syncing = False
        elif meta[0] == "section":
            parent = item.parent()
            if parent is not None:
                self._tree_syncing = True
                try:
                    self._sync_parent_check(parent)
                finally:
                    self._tree_syncing = False
        self._update_plan_summary()

    def _on_all_units_toggled(self, checked: bool) -> None:
        if checked:
            self.repeat_selected.setChecked(False)
        self.unit_tree.setEnabled(not checked and not self._running)
        self.btn_sel_todo.setEnabled(not checked and not self._running)
        self.btn_sel_open.setEnabled(not checked and not self._running)
        self.btn_sel_clear.setEnabled(not checked and not self._running)
        self._update_plan_summary()

    def _select_all_open_units(self) -> None:
        self._clear_tree_selection(reset_repeat=False)
        self._tree_syncing = True
        try:
            for i in range(self.unit_tree.topLevelItemCount()):
                it = self.unit_tree.topLevelItem(i)
                meta = it.data(0, Qt.ItemDataRole.UserRole)
                if meta and meta[0] == "unit" and meta[2]:
                    it.setCheckState(0, Qt.CheckState.Checked)
        finally:
            self._tree_syncing = False
        self._update_plan_summary()

    def _select_incomplete_only(self) -> None:
        if not self.units:
            return
        self._clear_tree_selection()
        to_load: List[int] = []
        self._tree_syncing = True
        try:
            for i in range(self.unit_tree.topLevelItemCount()):
                it = self.unit_tree.topLevelItem(i)
                meta = it.data(0, Qt.ItemDataRole.UserRole)
                if not meta or meta[0] != "unit":
                    continue
                unit_no, visible = meta[1], meta[2]
                if not visible:
                    it.setCheckState(0, Qt.CheckState.Unchecked)
                    continue
                if unit_no in self.sections_cache:
                    has_todo = False
                    for j in range(it.childCount()):
                        ch = it.child(j)
                        cm = ch.data(0, Qt.ItemDataRole.UserRole)
                        if cm and cm[0] == "section" and cm[4]:
                            want = cm[3] is False
                            ch.setCheckState(0, Qt.CheckState.Checked if want else Qt.CheckState.Unchecked)
                            if want:
                                has_todo = True
                    it.setCheckState(0, Qt.CheckState.Checked if has_todo else Qt.CheckState.Unchecked)
                    it.setExpanded(has_todo)
                else:
                    it.setCheckState(0, Qt.CheckState.Checked)
                    it.setExpanded(True)
                    to_load.append(unit_no)
        finally:
            self._tree_syncing = False

        for uno in to_load:
            self._auto_select_todo_units.add(uno)
            self._enqueue_sections_load(uno)
        self._update_plan_summary()

    def _clear_tree_selection(self, reset_repeat: bool = True) -> None:
        self._auto_select_todo_units.clear()
        self._pending_restore_secs.clear()
        if reset_repeat:
            self.repeat_selected.setChecked(False)
        self._tree_syncing = True
        try:
            for i in range(self.unit_tree.topLevelItemCount()):
                it = self.unit_tree.topLevelItem(i)
                it.setCheckState(0, Qt.CheckState.Unchecked)
                for j in range(it.childCount()):
                    ch = it.child(j)
                    if ch.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                        ch.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self._tree_syncing = False
        self._update_plan_summary()

    def _filter_tree(self, text: str) -> None:
        kw = text.strip().lower()
        for i in range(self.unit_tree.topLevelItemCount()):
            u_item = self.unit_tree.topLevelItem(i)
            u_match = (not kw) or (kw in u_item.text(0).lower())
            any_child_match = False
            for j in range(u_item.childCount()):
                ch = u_item.child(j)
                c_match = (not kw) or u_match or (kw in ch.text(0).lower())
                ch.setHidden(not c_match)
                if c_match:
                    any_child_match = True
            u_item.setHidden(not (u_match or any_child_match))

    def _collect_selection(self) -> Tuple[bool, List[int], Dict[int, List[int]]]:
        if self.all_units_sw.isChecked():
            return True, [], {}
        chosen_units: List[int] = []
        chosen_secs: Dict[int, List[int]] = {}
        for i in range(self.unit_tree.topLevelItemCount()):
            it = self.unit_tree.topLevelItem(i)
            if it.checkState(0) != Qt.CheckState.Checked:
                continue
            meta = it.data(0, Qt.ItemDataRole.UserRole)
            if not meta or meta[0] != "unit" or not meta[2]:
                continue
            unit_no = meta[1]
            if unit_no in self._auto_select_todo_units or unit_no in self._pending_restore_secs:
                continue
            chosen_units.append(unit_no)
            sec_list: List[int] = []
            for j in range(it.childCount()):
                ch = it.child(j)
                cm = ch.data(0, Qt.ItemDataRole.UserRole)
                if cm and cm[0] == "section" and ch.checkState(0) == Qt.CheckState.Checked:
                    sec_list.append(cm[2])
            if sec_list:
                chosen_secs[unit_no] = sec_list
        return False, chosen_units, chosen_secs

    @staticmethod
    def _unit_identity(row: dict) -> tuple:
        unit_id = row.get("unitid") or row.get("id")
        if unit_id:
            return ("id", str(unit_id))
        return ("name", row.get("unitname"), row.get("name"))

    def _selected_section_ids(self, selected: Dict[int, List[int]]) -> Dict[int, Dict[int, str]]:
        result = {}
        for uno, numbers in selected.items():
            rows = self.sections_cache.get(uno, [])
            ids = {no: str(rows[no - 1]["id"]) for no in numbers
                   if 1 <= no <= len(rows) and rows[no - 1].get("id")}
            if ids:
                result[uno] = ids
        return result

    def _restore_selection(self, sel: Tuple[bool, List[int], Dict[int, List[int]]]) -> None:
        """完整恢复单元与小节两级勾选状态，避免刷新后丢失指定小节勾选。"""
        all_u, units_list, secs_map = sel
        self.all_units_sw.setChecked(all_u)
        if all_u:
            return
        want = set(units_list)
        need_load: List[int] = []
        self._tree_syncing = True
        try:
            for i in range(self.unit_tree.topLevelItemCount()):
                it = self.unit_tree.topLevelItem(i)
                meta = it.data(0, Qt.ItemDataRole.UserRole)
                if meta and meta[0] == "unit" and meta[2] and meta[1] in want:
                    uno = meta[1]
                    if uno in self._restore_units and self._unit_identity(self.units[uno - 1]) != self._restore_units[uno]:
                        self._append_log(f"[警告] 单元 {uno} 的目录已变化，已取消对应勾选，请重新核对。")
                        continue
                    it.setCheckState(0, Qt.CheckState.Checked)
                    if uno in secs_map and secs_map[uno]:
                        self._pending_restore_secs[uno] = set(secs_map[uno])
                        it.setExpanded(True)
                        need_load.append(uno)
        finally:
            self._tree_syncing = False

        for uno in need_load:
            self._enqueue_sections_load(uno)
        self._update_plan_summary()

    def _estimate_selected_sections(self) -> int:
        if self._work_scope == "homework":
            tasks, items_map = self._collect_hw_selection()
            total = 0
            for t in tasks:
                tid = str(t.get("_row_key") or t.get("taskid") or "")
                if tid in items_map:
                    total += len(items_map[tid])
                elif tid in self.hw_items_cache:
                    total += max(len(self.hw_items_cache[tid]), 1)
                else:
                    total += 4
            return total

        all_u, chosen_units, chosen_secs = self._collect_selection()
        if all_u:
            chosen_units = [i for i, row in enumerate(self.units, 1) if welearn_common.is_open(row)]
        total = 0
        skip_complete = self.behavior.skip_completed and not self.repeat_selected.isChecked()
        for uno in chosen_units:
            if uno not in self.sections_cache:
                total += len(chosen_secs.get(uno, [])) or 5
                continue
            wanted = chosen_secs.get(uno)
            for no, row in enumerate(self.sections_cache[uno], 1):
                if (wanted and no not in wanted) or not welearn_common.is_open(row):
                    continue
                if self._current_mode == "time":
                    if (self.behavior.skip_sufficient_time and
                            parse_cmi_seconds(row.get("learntime")) >= self.behavior.min_existing_seconds):
                        continue
                elif skip_complete and welearn_common.completion_state(row.get("iscomplete")) is True:
                    continue
                total += 1
        return total

    def _selection_pending(self) -> bool:
        if self._work_scope == "homework":
            return not self.hw_all_todo_sw.isChecked() and bool(self._hw_auto_select_todo)
        return not self.all_units_sw.isChecked() and bool(
            self._auto_select_todo_units or self._pending_restore_secs
        )

    def _update_plan_summary(self) -> None:
        self.repeat_selected.setVisible(
            self._work_scope == "course" and self._current_mode != "time"
            and self.behavior.skip_completed
        )
        self._update_start_button()
        self.eta_summary_lbl.setToolTip("")
        if self._selection_pending():
            self.sel_count_badge.set_state("正在核对勾选", "info")
            self.eta_summary_lbl.setText("正在加载所选范围，完成后即可开始。")
            return
        if self._work_scope == "homework":
            tasks, items_map = self._collect_hw_selection()
            if not tasks:
                if self.hw_all_todo_sw.isChecked():
                    self.sel_count_badge.set_state("暂无未完成作业", "idle")
                    self.eta_summary_lbl.setText("目标摘要: 当前课程没有未完成的老师作业")
                else:
                    self.sel_count_badge.set_state("未选择作业", "idle")
                    self.eta_summary_lbl.setText("目标摘要: 请在左侧勾选老师发布的作业任务，或开启「全部未完成」")
                return
            entry_cnt = sum(len(v) for v in items_map.values())
            if entry_cnt > 0:
                target_txt = f"{len(tasks)} 项作业 / {entry_cnt} 道指定练习"
            else:
                target_txt = f"{len(tasks)} 项老师作业"
            self.sel_count_badge.set_state(target_txt, "info")
            mode_name = HW_MODE_LABELS[self._current_mode]
        else:
            all_u, chosen_units, chosen_secs = self._collect_selection()
            if all_u:
                if self.units:
                    count = sum(welearn_common.is_open(u) for u in self.units)
                    target_txt = f"全部 {count} 个开放单元"
                    self.sel_count_badge.set_state(target_txt, "info")
                else:
                    self.sel_count_badge.set_state("全部单元(待登录)", "idle")
                    target_txt = "全部单元"
            elif not chosen_units:
                self.sel_count_badge.set_state("未选择目标", "idle")
                self.eta_summary_lbl.setText("目标摘要: 请在左侧勾选要学习的单元或小节")
                return
            else:
                sec_cnt = sum(len(v) for v in chosen_secs.values())
                if sec_cnt > 0:
                    whole = len(chosen_units) - len(chosen_secs)
                    target_txt = (f"{whole} 整单元 + " if whole else "") + f"{sec_cnt} 个指定小节"
                else:
                    target_txt = f"{len(chosen_units)} 个整单元"
                self.sel_count_badge.set_state(target_txt, "info")
            mode_name = MODE_LABELS[self._current_mode]

        est_secs = self._estimate_selected_sections()
        if not est_secs and self._work_scope == "course" and self.units:
            if self._current_mode != "time" and self.behavior.skip_completed and not self.repeat_selected.isChecked():
                self.eta_summary_lbl.setText(
                    "所选开放小节均已标记「已完成」，默认将全部跳过；如需继续补写，请勾选上方「本次包含已完成小节」。"
                )
            else:
                self.eta_summary_lbl.setText("按当前设置预计全部跳过，开始时会重新核对。")
            self.eta_summary_lbl.setToolTip("请检查开放状态、完成状态和跳过设置。")
            return
        parsed_time = None
        if self._current_mode in ("time", "combo"):
            try:
                parsed_time = welearn_common.parse_numeric_param(self.time_input.text(), 1, 7200)
            except ValueError:
                parsed_time = None
        lo, hi = self.behavior.estimate_duration(est_secs, self._current_mode, parsed_time)
        eta_str = f"预估总耗时约 {format_duration(lo)} ~ {format_duration(hi)}" if hi > 0 else "预估即时完成"
        self.eta_summary_lbl.setText(f"{target_txt}  ·  {eta_str}")
        self.eta_summary_lbl.setToolTip(f"{target_txt}  ·  {mode_name}  ·  {eta_str}")

    # =========================================================================
    # 任务启动、暂停/继续、跳过等待与停止
    # =========================================================================

    def _update_start_button(self) -> None:
        if self._work_scope == "homework":
            ready = bool(self.hw_tasks) and not self._hw_loading_list
        else:
            ready = bool(self.units)
        can_start = (
            self.session is not None and ready and not self._running
            and not self._refreshing_courses and not self._selection_pending()
        )
        self.start_btn.setEnabled(can_start)
        if hasattr(self, "quick_fill_btn"):
            self.quick_fill_btn.setEnabled(can_start)

    def _update_controls_state(self) -> None:
        ready = not self._refreshing_courses and self._units_worker is None
        has_courses_list = ready and self.session is not None and len(self.courses) > 0
        has_course = ready and self.session is not None and len(self.units) > 0
        has_hw = ready and self.session is not None and len(self.hw_tasks) > 0 and not self._hw_loading_list

        self._update_start_button()
        self.repeat_selected.setEnabled(has_course and not self._running)
        self.pause_btn.setEnabled(self._running and not self._stopping)
        self.stop_btn.setEnabled(self._running and not self._stopping)
        if not self._running or self._stopping:
            self.skip_btn.setEnabled(False)
        for control in (self.btn_hw_ai, self.hw_custom_text, self.hw_file_path,
                        self.btn_hw_pick_file, self.btn_hw_clear_file):
            control.setEnabled(not self._running)
        self.mode_seg.setEnabled(not self._running)
        self.scope_seg.setEnabled(not self._running)
        self.quick_preset_combo.setEnabled(not self._running)
        self.strategy_page.setEnabled(not self._running)
        for field in (self.acc_input, self.time_input, self.acc_chips_wrap, self.time_chips_wrap):
            field.setEnabled(not self._running)
        self.course_combo.setEnabled(has_courses_list and not self._running)
        self.switch_course_btn.setEnabled(has_courses_list and not self._running)
        self.refresh_btn.setEnabled(ready and self.session is not None and not self._running)

        self.all_units_sw.setEnabled(has_course and not self._running)
        self.unit_tree.setEnabled(has_course and not self._running and not self.all_units_sw.isChecked())
        self.btn_sel_todo.setEnabled(has_course and not self._running and not self.all_units_sw.isChecked())
        self.btn_sel_open.setEnabled(has_course and not self._running and not self.all_units_sw.isChecked())
        self.btn_sel_clear.setEnabled(has_course and not self._running and not self.all_units_sw.isChecked())

        self.hw_all_todo_sw.setEnabled(has_hw and not self._running)
        self.hw_tree.setEnabled(ready and not self._hw_loading_list and not self._running and not self.hw_all_todo_sw.isChecked())
        self.btn_hw_todo.setEnabled(has_hw and not self._running and not self.hw_all_todo_sw.isChecked())
        self.btn_hw_all.setEnabled(has_hw and not self._running and not self.hw_all_todo_sw.isChecked())
        self.btn_hw_clear.setEnabled(has_hw and not self._running and not self.hw_all_todo_sw.isChecked())
        self.btn_hw_refresh.setEnabled(ready and self.session is not None and bool(self.current_cid) and not self._running and not self._hw_loading_list)

        self.top_logout_btn.setEnabled(not self._running)

    def _reset_pause_button(self) -> None:
        self.pause_btn.setText(" 暂停")
        self.pause_btn.setIcon(svg_icon("pause", "#B45309", 14))

    def _on_start_task(self) -> None:
        if self._running or not self.session or self._refreshing_courses or self._selection_pending():
            return
        if self._work_scope == "homework" and self._hw_loading_list:
            return

        acc_param = None
        time_param = None
        if self._current_mode in ("accuracy", "combo"):
            try:
                acc_param = welearn_common.parse_numeric_param(self.acc_input.text(), 0, 100)
            except ValueError as e:
                QMessageBox.warning(self, "正确率参数错误", str(e))
                self.acc_input.setFocus()
                return
        if self._current_mode in ("time", "combo"):
            try:
                time_param = welearn_common.parse_numeric_param(self.time_input.text(), 1, 7200)
            except ValueError as e:
                QMessageBox.warning(self, "学习时长参数错误", str(e))
                self.time_input.setFocus()
                return

        try:
            self.behavior.validate()
        except ValueError as e:
            QMessageBox.warning(self, "拟人策略参数异常", str(e))
            return

        if self._work_scope == "homework":
            selected_tasks, selected_items_map = self._collect_hw_selection()
            if not selected_tasks:
                QMessageBox.warning(
                    self,
                    "未选择老师作业",
                    "请在左侧勾选至少一项老师发布的作业任务，或打开「全部未完成」开关。",
                )
                return
            self._start_homework_worker(selected_tasks, selected_items_map, acc_param, time_param)
            return

        if not self.units:
            QMessageBox.warning(self, "无课程数据", "请先选择课程并等待单元加载完成。")
            return

        all_u, chosen_units, chosen_secs = self._collect_selection()
        if not all_u and not chosen_units:
            QMessageBox.warning(self, "未选择目标", "请在左侧勾选至少一个单元，或打开「全部单元」开关。")
            return

        self._persist_settings()
        self._running = True
        self._stopping = False
        self._reset_progress_display()
        self._last_run_scope = "course"
        self._reset_pause_button()
        self.stop_btn.setText(" 停止任务")
        self.overall_bar.setValue(0)
        self.step_bar.setValue(0)
        self.overall_lbl.setText("总进度: 正在初始化队列...")
        self.step_lbl.setText("当前动作: 准备启动任务")
        self.step_time_lbl.setText("--")
        self.global_status_badge.set_state("任务运行中", "info")
        self._update_controls_state()

        self._append_log(
            f"[启动] 模式={MODE_LABELS[self._current_mode]} | 课程={self._current_course_name} | "
            f"策略={PRESET_META.get(self.behavior.preset, PRESET_META['custom'])['name']}"
        )

        run_behavior = HumanBehaviorConfig.from_dict(self.behavior.to_dict())
        if self._current_mode != "time" and self.repeat_selected.isChecked():
            run_behavior.skip_completed = False
        if not all_u:
            self._append_log(f"[范围] 单元 {chosen_units}，指定小节 {chosen_secs or '无'}")
        if self._current_mode != "time":
            self._append_log("[范围] " + ("跳过已完成小节" if run_behavior.skip_completed else "包含已完成小节"))
        catalog = [dict(row) for row in self.units]
        for uno, ids in self._selected_section_ids(chosen_secs).items():
            catalog[uno - 1]["_expected_sections"] = ids
        worker = StudyRunWorker(
            mode=self._current_mode,
            username=self.logged_user,
            password=self.logged_pwd,
            session=self.session,
            cid=self.current_cid,
            uid=self.current_uid,
            classid=self.current_classid,
            units_meta=catalog,
            target_units=0 if all_u else chosen_units,
            target_sections=None if all_u else (chosen_secs or None),
            accuracy_param=acc_param,
            time_param=time_param,
            behavior=run_behavior,
            controller=self.controller,
            parent=self,
        )
        worker.log_line.connect(self._append_log)
        worker.progress.connect(self._on_progress_updated)
        worker.completed.connect(self._on_task_completed)
        worker.failed.connect(self._on_task_failed)
        self._study_worker = worker
        self._track_worker(worker)

    def _start_homework_worker(
        self,
        selected_tasks: List[dict],
        selected_items_map: Dict[str, List[str]],
        acc_param: Any,
        time_param: Any,
    ) -> None:
        self._persist_settings()
        self._running = True
        self._stopping = False
        self._reset_progress_display()
        self._last_run_scope = "homework"
        self._reset_pause_button()
        self.stop_btn.setText(" 停止任务")
        self.overall_bar.setValue(0)
        self.step_bar.setValue(0)
        self.overall_lbl.setText("总进度: 正在整理老师作业队列...")
        self.step_lbl.setText("当前动作: 准备进入作业任务")
        self.step_time_lbl.setText("--")
        self.global_status_badge.set_state("作业运行中", "info")
        self._update_controls_state()

        self._append_log(
            f"[启动] 模式={HW_MODE_LABELS[self._current_mode]} | 课程={self._current_course_name} | "
            f"作业数={len(selected_tasks)} | 策略={PRESET_META.get(self.behavior.preset, PRESET_META['custom'])['name']}"
        )

        materials = {
            "text": self.hw_custom_text.text().strip(),
            "file_path": self.hw_file_path.text().strip(),
        }
        worker = HomeworkRunWorker(
            sub_mode=self._current_mode,
            username=self.logged_user,
            password=self.logged_pwd,
            session=self.session,
            cid=self.current_cid,
            uid=self.current_uid,
            classid=self.current_classid,
            selected_tasks=selected_tasks,
            selected_items_map=selected_items_map or None,
            cached_items=dict(self.hw_items_cache),
            accuracy_param=acc_param,
            time_param=time_param,
            behavior=HumanBehaviorConfig.from_dict(self.behavior.to_dict()),
            controller=self.controller,
            ai_config=AIAssistantConfig.from_dict({**self.ai_config.to_safe_dict(), "api_key": self.ai_config.api_key}),
            materials=materials,
            parent=self,
        )
        worker.log_line.connect(self._append_log)
        worker.progress.connect(self._on_progress_updated)
        worker.completed.connect(self._on_task_completed)
        worker.failed.connect(self._on_task_failed)
        self._study_worker = worker
        self._track_worker(worker)

    def _on_toggle_pause(self) -> None:
        if not self._running:
            return
        if self.controller.is_paused():
            self.controller.resume()
            self._reset_pause_button()
            self.global_status_badge.set_state("任务运行中", "info")
            self._append_log("[控制] 已恢复任务执行。")
        else:
            self.controller.pause()
            self.skip_btn.setEnabled(False)
            self.pause_btn.setText(" 继续")
            self.pause_btn.setIcon(svg_icon("play", "#B45309", 14))
            self.global_status_badge.set_state("已暂停", "warn")
            self._append_log("[控制] 任务已暂停，当前计时已冻结。")

    def _on_skip_wait(self) -> None:
        if self._running and not self._stopping and not self.controller.is_paused():
            self.controller.skip_current_wait()
            self._append_log("[控制] 手动跳过当前阶段剩余等待。")

    def _on_stop_task(self) -> None:
        if not self._running:
            return
        self._stopping = True
        self.controller.request_stop()
        self.pause_btn.setEnabled(False)
        self.skip_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText(" 正在收尾...")
        self.global_status_badge.set_state("正在停止...", "warn")
        self._append_log("[控制] 已发送停止信号，等待当前请求安全收尾...")

    def _on_progress_updated(self, ev: ProgressEvent) -> None:
        unit_noun = "项" if self._last_run_scope == "homework" else "节"
        if ev.total_count > 0:
            pct = int(round((ev.completed_count / ev.total_count) * 100))
            self.overall_bar.setValue(min(100, max(0, pct)))
            self.overall_lbl.setText(
                f"总进度: {ev.completed_count} / {ev.total_count} {unit_noun} ({pct}%)"
            )
        else:
            self.overall_lbl.setText(f"总进度: {ev.phase_label}")

        self.overall_stats_lbl.setText(
            f"成功 {ev.succeeded} · 跳过 {ev.skipped} · 失败 {ev.failed} · 已用 {format_duration(ev.total_elapsed)}"
        )

        if ev.step_total > 0:
            ratio = min(1.0, max(0.0, ev.step_elapsed / ev.step_total))
            self.step_bar.setValue(int(ratio * 1000))
            self.step_time_lbl.setText(f"{int(ev.step_elapsed)}s / {int(ev.step_total)}s")
        else:
            self.step_bar.setValue(0)
            self.step_time_lbl.setText("--")

        prefix = f"{ev.phase_label}"
        if ev.current_section:
            prefix += f" · {ev.current_section}"
        if ev.detail:
            prefix += f" ({ev.detail})"
        self.step_lbl.setText(prefix)
        self.step_lbl.setToolTip(prefix)

        is_rest = ev.phase in ("resting", "gap")
        target_obj = "RestProgress" if is_rest else "StepProgress"
        if self.step_bar.objectName() != target_obj:
            self.step_bar.setObjectName(target_obj)
            self.step_bar.style().unpolish(self.step_bar)
            self.step_bar.style().polish(self.step_bar)

        self.skip_btn.setEnabled(
            self._running and not self._stopping and not self.controller.is_paused() and ev.step_total > 0
        )

        tone_map = {
            "paused": ("已暂停", "warn"),
            "resting": ("模拟休息中", "warn"),
            "gap": ("切换缓冲中", "info"),
            "studying": ("模拟学习中", "safe"),
            "answering": ("模拟作答中", "safe"),
            "loading": ("整理队列中", "info"),
        }
        if ev.phase in tone_map and self._running and not self._stopping and not self.controller.is_paused():
            text, tone = tone_map[ev.phase]
            self.global_status_badge.set_state(text, tone)

    def _on_task_completed(self, result: Dict[str, Any]) -> None:
        self._running = False
        self._stopping = False
        self.repeat_selected.setChecked(False)
        self.retry_completed_btn.setVisible(False)
        self._study_worker = None
        self._reset_pause_button()
        self.stop_btn.setText(" 停止任务")
        self._update_controls_state()

        total = int(result.get("total", 0))
        skipped = int(result.get("skipped", 0))
        failures = int(result.get("failed", result.get("way2_failed", 0)))
        if result.get("stopped_by_user"):
            status_str = "手动停止"
            badge_tone = "warn"
        elif result.get("stopped_by_quota"):
            status_str = "达到配额安全收尾"
            badge_tone = "info"
        elif result.get("captcha_blocked"):
            status_str = "需手动验证"
            badge_tone = "warn"
            self.step_lbl.setText("已停止后续任务，请前往平台手动验证。")
        elif result.get("plan_errors"):
            status_str = "目录加载异常"
            badge_tone = "warn"
            self.step_lbl.setText(result["plan_errors"][0])
            if not total:
                self.overall_bar.setValue(0)
                self.overall_lbl.setText("无可执行目标")
        elif failures or result.get("errors"):
            status_str = "存在失败"
            badge_tone = "danger"
            self.step_lbl.setText("部分任务未成功，请查看日志核对。")
        elif result.get("partial_failure"):
            status_str = "部分保存失败"
            badge_tone = "warn"
            self.step_lbl.setText("两次保存结果不一致，请在平台核对。")
        elif result.get("draft_only"):
            status_str = "仅生成草稿" if result["draft_only"] == total else "含未提交草稿"
            badge_tone = "info"
            self.step_lbl.setText(f"有 {result['draft_only']} 项仅生成本地草稿，未提交。")
        elif result.get("unsupported_tasks") and total:
            status_str = "有未处理作业"
            badge_tone = "warn"
            self.step_lbl.setText(f"有 {len(result['unsupported_tasks'])} 项未加入任务，请查看日志。")
        elif not total:
            status_str = "无可执行目标"
            badge_tone = "warn"
            self.overall_lbl.setText(status_str)
            self.overall_bar.setValue(0)
            self.step_lbl.setText("请检查勾选范围、开放状态和加载日志。")
        elif skipped == total:
            status_str = "全部跳过"
            badge_tone = "warn"
            reasons = result.get("skip_reasons", {})
            detail = " · ".join(f"{key} {count}" for key, count in reasons.items())
            self.overall_lbl.setText(f"全部跳过（{skipped}）")
            self.overall_bar.setValue(0)
            if reasons.get("已完成") and self._last_run_scope == "course" and self._current_mode != "time":
                done_cnt = int(reasons["已完成"])
                self.step_lbl.setText(
                    f"跳过原因：{detail}（若点开答案空白，请勾选「本次包含已完成小节」或点下方按钮一键补写）"
                )
                self.retry_completed_btn.setText(f"一键补写这 {done_cnt} 个已完成小节（回填答案）")
                self.retry_completed_btn.setVisible(True)
                self._append_log(
                    f"[提示] 这 {done_cnt} 个小节在平台上已标记为「已完成」，本次未做任何写入。"
                    "若点开答案为空白需补写，可点击进度区「一键补写已完成小节」，或勾选「本次包含已完成小节」后直接点击「开始任务」（仍会跳过未开放小节，且仅对本次生效）。"
                )
            elif reasons.get("已完成") and self._last_run_scope == "homework":
                self.step_lbl.setText(
                    f"跳过原因：{detail}（如需重刷，请在「拟人策略」页关闭「刷完成度时自动跳过已完成小节」）"
                )
            else:
                self.step_lbl.setText(f"跳过原因：{detail}" if detail else "未执行任何条目，请查看日志中的跳过原因。")
        else:
            status_str = "已完成"
            badge_tone = "safe"

        self.step_lbl.setToolTip(self.step_lbl.text())
        self.global_status_badge.set_state(status_str, badge_tone)
        is_hw = result.get("kind") == "homework" or self._last_run_scope == "homework"
        mode_map = HW_MODE_LABELS if is_hw else MODE_LABELS

        if self._current_mode == "time":
            ok_cnt = int(result.get("succeed", 0))
            fail_cnt = int(result.get("failed", 0))
            sim_sec = int(result.get("learned_seconds", 0))
            self._append_log(
                f"[总结] {'老师作业' if is_hw else '时长'}任务{status_str} | 成功 {ok_cnt} / 失败 {fail_cnt} / "
                f"跳过 {result.get('skipped', 0)} | 有效学习 {format_duration(sim_sec)}"
            )
        else:
            ok_cnt = int(result.get("way2_succeed", 0))
            fail_cnt = int(result.get("way2_failed", 0))
            sim_sec = int(result.get("simulated_seconds", result.get("learned_seconds", 0)))
            inter_filled = int(result.get("interactions_filled", 0))
            inter_empty = int(result.get("interactions_empty", 0))
            self._append_log(
                f"[总结] {'老师作业' if is_hw else '课程'}任务{status_str} | 方式1成功 {result.get('way1_succeed', 0)} / "
                f"方式2成功 {ok_cnt} / 失败 {fail_cnt} / 跳过 {result.get('skipped', 0)} | "
                f"答题记录已同步 {inter_filled} 项"
                + (f" / 未提取 {inter_empty} 项" if inter_empty > 0 else "")
                + f" | 模拟停留 {format_duration(sim_sec)}"
            )
            if inter_empty > 0:
                self._append_log(
                    f"[提示] 有 {inter_empty} 项未能从课件模板提取到题目答案明细，点开对应题目可能仍显示空白；"
                    "若需补写此前已标记完成的小节，请勾选「本次包含已完成小节」后重试。"
                )
            if int(result.get("way1_failed", 0)) > 0:
                self._append_log(
                    f"[警告] 有 {result['way1_failed']} 项的答题记录写入接口(方式1)未获服务器确认，请在平台点开对应题目核对答案是否显示。"
                )

        if result.get("draft_paths"):
            self._append_log(
                f"[草稿] 本次任务共生成本地留存文件 {len(result['draft_paths'])} 份（位于应用配置目录 task_drafts/）："
            )
            for dp in result["draft_paths"][:8]:
                self._append_log(f"       -> {dp}")
        if result.get("captcha_blocked"):
            self._append_log(
                f"[保护] 以下 {len(result['captcha_blocked'])} 项触发强制人机校验/监考，已自动停止保护，请前往网页端手动完成："
            )
            for cb in result["captcha_blocked"][:8]:
                self._append_log(f"       -> {cb}")

        rec = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "course": self._current_course_name or f"课程 {self.current_cid}",
            "mode_label": mode_map.get(self._current_mode, self._current_mode),
            "preset_label": PRESET_META.get(self.behavior.preset, PRESET_META["custom"])["name"],
            "total": int(result.get("total", 0)),
            "processed": int(result.get("processed", 0)),
            "succeed": ok_cnt,
            "failed": fail_cnt,
            "skipped": int(result.get("skipped", 0)),
            "simulated_seconds": sim_sec,
            "status": status_str,
        }
        try:
            append_history(rec)
            self._refresh_history_page()
        except (OSError, ValueError) as exc:
            self._append_log(f"[警告] 本次运行记录未能写入 ({exc})")

        if self._closing:
            return
        if self.session is not None and result.get("processed", 0):
            self._append_log("[同步] 任务结束，自动刷新最新课程与作业状态...")
            self._on_refresh_courses(silent=True)
        else:
            self._pump_section_queue()
            self._pump_hw_queue()

    def _on_task_failed(self, err: str) -> None:
        self._running = False
        self._stopping = False
        self.repeat_selected.setChecked(False)
        self.retry_completed_btn.setVisible(False)
        self._study_worker = None
        self._reset_pause_button()
        self.stop_btn.setText(" 停止任务")
        self.global_status_badge.set_state("运行异常", "danger")
        self._update_controls_state()
        self._pump_section_queue()
        self._pump_hw_queue()
        self._append_log(f"[错误] 任务执行异常终止: {err}")
        if not self._closing:
            QMessageBox.critical(self, "任务异常", err)

    # =========================================================================
    # 日志与历史记录
    # =========================================================================

    def _append_log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        cursor = self.log_console.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)

        ts_fmt = QTextCharFormat()
        ts_fmt.setForeground(QColor("#64748B"))
        cursor.insertText(f"[{ts}] ", ts_fmt)

        msg_fmt = QTextCharFormat()
        color = "#CBD5E1"
        if "[错误]" in message or ("失败" in message and "失败 0" not in message and "[警告]" not in message):
            color = "#F87171"
        elif any(k in message for k in ("[警告]", "[保护]", "[停止]", "[控制]", "[重试]", "全部跳过", "无可执行目标")):
            color = "#FBBF24"
        elif any(k in message for k in ("[休息]", "[停顿]", "[拟人]")):
            color = "#38BDF8"
        elif any(k in message for k in ("[提交]", "[完成]", "[交卷]", "[总结]", "成功")):
            color = "#34D399"
        elif "[心跳]" in message:
            color = "#C084FC"
        elif any(k in message for k in ("[策略]", "[启动]", "[同步]", "[系统]", "[作业]", "[作业全流程]", "[作业时长]")):
            color = "#60A5FA"
        msg_fmt.setForeground(QColor(color))
        cursor.insertText(f"{message}\n", msg_fmt)

        if self.autoscroll_cb.isChecked():
            self.log_console.setTextCursor(cursor)
            self.log_console.ensureCursorVisible()

    def _export_logs(self) -> None:
        text = self.log_console.toPlainText()
        if not text.strip():
            QMessageBox.information(self, "提示", "当前没有可导出的日志内容。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出运行日志", f"welearn_jiefang_log_{time.strftime('%Y%m%d_%H%M%S')}.txt", "文本文件 (*.txt)"
        )
        if not path:
            return
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", f"无法写入日志文件，请检查文件权限。\n{exc}")
            return
        QMessageBox.information(self, "导出成功", "日志已保存到指定文件。")

    def _refresh_history_page(self) -> None:
        self.history_page.set_records(load_history())

    def _on_clear_history(self) -> None:
        try:
            clear_history()
        except OSError as exc:
            QMessageBox.warning(self, "清空失败", f"无法清空运行记录。\n{exc}")
            return
        self._refresh_history_page()
        self._append_log("[系统] 已清空全部本地运行历史记录。")

    # =========================================================================
    # 窗口关闭保护(确保全部后台线程干净退出，杜绝 QThread 析构崩溃)
    # =========================================================================

    def closeEvent(self, event) -> None:
        if self._running and not self._closing:
            reply = QMessageBox.question(
                self,
                "任务仍在运行",
                "当前有学习任务正在后台执行，确定要停止任务并退出应用吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.controller.request_stop()

        self._closing = True
        self._keepalive_timer.stop()
        self._session_epoch += 1
        self._course_epoch += 1
        self._clear_section_queue()
        self._clear_hw_queue()

        for worker in list(self._active_workers):
            if hasattr(worker, "request_stop"):
                worker.request_stop()
        if any(worker.isRunning() for worker in self._active_workers):
            # 等待不可中断的网络调用正常返回，避免销毁运行中的 QThread。
            event.ignore()
            self.setEnabled(False)
            self.global_status_badge.set_state("正在安全退出", "warn")
            QTimer.singleShot(150, self.close)
            return

        if self.session is not None and hasattr(self.session, "close"):
            self.session.close()
            self.session = None

        self._persist_settings()
        super().closeEvent(event)
