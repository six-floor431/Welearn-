"""现代商业桌面应用设计系统 QSS(Fluent + Slate 工作台风格)。"""

APP_QSS = """
/* ===== 全局基础 ===== */
* {
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    outline: none;
}

QMainWindow, QWidget#RootCanvas {
    background-color: #F3F6FA;
    color: #0F172A;
}

/* ===== 左侧深色导航栏 ===== */
QFrame#Sidebar {
    background-color: #0F172A;
    border: none;
}

QLabel#BrandTitle {
    color: #F8FAFC;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.3px;
}

QLabel#BrandSubtitle {
    color: #94A3B8;
    font-size: 11px;
}

QPushButton#NavBtn {
    text-align: left;
    padding: 10px 14px;
    border-radius: 9px;
    border: none;
    background-color: transparent;
    color: #CBD5E1;
    font-size: 13.5px;
    font-weight: 500;
}

QPushButton#NavBtn:hover {
    background-color: #1E293B;
    color: #FFFFFF;
}

QPushButton#NavBtn[active="true"] {
    background-color: #2563EB;
    color: #FFFFFF;
    font-weight: 600;
}

QFrame#SidebarCard {
    background-color: #172338;
    border: 1px solid #26354D;
    border-radius: 10px;
}

QPushButton#SidebarLinkBtn {
    text-align: left;
    padding: 8px 10px;
    border-radius: 9px;
    border: 1px solid #26354D;
    background-color: #131E31;
    color: #93C5FD;
    font-size: 11px;
    font-weight: 600;
}

QPushButton#SidebarLinkBtn:hover {
    background-color: #1E2E4A;
    border-color: #3B82F6;
    color: #DBEAFE;
}

QPushButton#TopLinkBtn {
    background-color: #F8FAFC;
    color: #334155;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#TopLinkBtn:hover {
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #93C5FD;
}

QLabel#SidebarMuted {
    color: #94A3B8;
    font-size: 11.5px;
}

QLabel#SidebarValue {
    color: #F1F5F9;
    font-size: 12.5px;
    font-weight: 600;
}

/* ===== 顶栏 ===== */
QFrame#TopBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E2E8F0;
}

QLabel#PageTitle {
    color: #0F172A;
    font-size: 17px;
    font-weight: 700;
}

QLabel#PageDesc {
    color: #64748B;
    font-size: 12px;
}

/* ===== 通用卡片 ===== */
QFrame#Card {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
}

QFrame#SubCard {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
}

QFrame#NoticeCard {
    background-color: #FFFBEB;
    border: 1px solid #FDE68A;
    border-radius: 8px;
}

QLabel#NoticeTitle {
    color: #92400E;
    font-size: 11.5px;
    font-weight: 700;
}

QLabel#NoticeText {
    color: #78350F;
    font-size: 11px;
}

QFrame#DarkConsoleCard {
    background-color: #0B1220;
    border: 1px solid #1E293B;
    border-radius: 12px;
}

QLabel#CardTitle {
    color: #0F172A;
    font-size: 14px;
    font-weight: 700;
}

QLabel#DarkCardTitle {
    color: #E2E8F0;
    font-size: 13.5px;
    font-weight: 600;
}

QLabel#FieldLabel {
    color: #475569;
    font-size: 12px;
    font-weight: 600;
}

QLabel#HintLabel {
    color: #64748B;
    font-size: 12px;
}

QLabel#SectionDividerTitle {
    color: #1E293B;
    font-size: 13px;
    font-weight: 700;
}

/* ===== 输入控件 ===== */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 5px 10px;
    min-height: 20px;
    font-size: 13px;
}

QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #94A3B8;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1.5px solid #2563EB;
    background-color: #FFFFFF;
}

QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 6px;
}

QComboBox {
    padding-right: 28px;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    border-left: 1px solid #E2E8F0;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}

QComboBox::drop-down:hover {
    background-color: #F1F5F9;
}

QComboBox::down-arrow {
    width: 0;
    height: 0;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 6px solid #475569;
}

QComboBox::down-arrow:disabled {
    border-top-color: #94A3B8;
}

QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    selection-background-color: #EFF6FF;
    selection-color: #1D4ED8;
    padding: 4px;
}

/* ===== 按钮体系 ===== */
QPushButton {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 600;
    min-height: 22px;
}

QPushButton:hover:enabled {
    background-color: #F8FAFC;
    border-color: #94A3B8;
}

QPushButton:pressed:enabled {
    background-color: #EEF2F6;
}

QPushButton:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border-color: #E2E8F0;
}

QPushButton#PrimaryBtn {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #2563EB;
}
QPushButton#PrimaryBtn:hover:enabled {
    background-color: #1D4ED8;
    border-color: #1D4ED8;
}
QPushButton#PrimaryBtn:disabled {
    background-color: #93C5FD;
    border-color: #93C5FD;
    color: #EFF6FF;
}

QPushButton#RunBtn {
    background-color: #059669;
    color: #FFFFFF;
    border: 1px solid #059669;
    padding: 8px 6px;
    font-size: 13.5px;
}
QPushButton#RunBtn:hover:enabled {
    background-color: #047857;
    border-color: #047857;
}
QPushButton#RunBtn:disabled {
    background-color: #A7F3D0;
    border-color: #A7F3D0;
    color: #ECFDF5;
}

QPushButton#WarnBtn {
    background-color: #FFFBEB;
    color: #B45309;
    border: 1px solid #F59E0B;
    padding: 8px 14px;
}
QPushButton#WarnBtn:hover:enabled {
    background-color: #FEF3C7;
}

QPushButton#DangerBtn {
    background-color: #FEF2F2;
    color: #DC2626;
    border: 1px solid #FCA5A5;
    padding: 8px 14px;
}
QPushButton#DangerBtn:disabled, QPushButton#WarnBtn:disabled {
    background-color: #F1F5F9;
    color: #64748B;
    border-color: #E2E8F0;
}
QPushButton#DangerBtn:hover:enabled {
    background-color: #FEE2E2;
    border-color: #EF4444;
}

QPushButton#GhostBtn {
    background-color: transparent;
    border: 1px solid transparent;
    color: #475569;
    padding: 4px 10px;
    font-size: 12px;
}
QPushButton#GhostBtn:hover:enabled {
    background-color: #EFF6FF;
    color: #1D4ED8;
}

QPushButton#ChipBtn {
    background-color: #F1F5F9;
    color: #334155;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
    padding: 2px 10px;
    min-height: 18px;
    font-size: 11.5px;
    font-weight: 600;
}
QPushButton#ChipBtn:hover:enabled {
    background-color: #DBEAFE;
    color: #1D4ED8;
    border-color: #93C5FD;
}

QPushButton#DarkGhostBtn {
    background-color: transparent;
    color: #94A3B8;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 3px 10px;
    min-height: 18px;
    font-size: 11.5px;
}
QPushButton#DarkGhostBtn:hover:enabled {
    background-color: #1E293B;
    color: #F8FAFC;
    border-color: #475569;
}

/* ===== 分段选择器 ===== */
QFrame#SegmentedBox {
    background-color: #EEF2F7;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
}

QPushButton#SegBtn {
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #475569;
    font-size: 12.5px;
    font-weight: 600;
    padding: 6px 12px;
}

QPushButton#SegBtn:hover:enabled {
    color: #0F172A;
}

QPushButton#SegBtn[active="true"] {
    background-color: #FFFFFF;
    color: #1D4ED8;
    border: 1px solid #DBEAFE;
}

/* ===== 树形课程选择器 ===== */
QTreeWidget {
    color: #1E293B;
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    padding: 4px;
    font-size: 13px;
    alternate-background-color: #FAFBFD;
}

QTreeWidget::item {
    padding: 5px 4px;
    border-radius: 6px;
}

QTreeWidget::item:hover {
    background-color: #F1F5F9;
}

QTreeWidget:disabled { color: #64748B; }
QTreeWidget::item:selected {
    background-color: #EFF6FF;
    color: #1E3A8A;
}

QTreeWidget::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
}

QTreeWidget::indicator:unchecked {
    background-color: #FFFFFF;
    border: 1.5px solid #94A3B8;
}

QTreeWidget::indicator:unchecked:hover {
    border-color: #2563EB;
}

QTreeWidget::indicator:checked {
    background-color: #2563EB;
    border: 1.5px solid #2563EB;
}

QTreeWidget::indicator:disabled {
    background-color: #F1F5F9;
    border: 1.5px solid #CBD5E1;
}

QHeaderView::section {
    background-color: #F8FAFC;
    color: #475569;
    font-size: 12px;
    font-weight: 600;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #E2E8F0;
}

/* ===== 进度条 ===== */
QProgressBar {
    background-color: #E2E8F0;
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    background-color: #2563EB;
    border-radius: 5px;
}

QProgressBar#StepProgress::chunk {
    background-color: #10B981;
    border-radius: 5px;
}

QProgressBar#RestProgress::chunk {
    background-color: #F59E0B;
    border-radius: 5px;
}

/* ===== 日志终端 ===== */
QPlainTextEdit#LogConsole {
    background-color: #0B1220;
    color: #CBD5E1;
    border: none;
    border-radius: 0px 0px 11px 11px;
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
    padding: 8px 12px;
    selection-background-color: #1D4ED8;
}

/* ===== 预设策略卡片 ===== */
QFrame#PresetCard {
    background-color: #FFFFFF;
    border: 1.5px solid #E2E8F0;
    border-radius: 12px;
}

QFrame#PresetCard:hover {
    border-color: #93C5FD;
    background-color: #FAFCFF;
}

QFrame#PresetCard[selected="true"] {
    border: 2px solid #2563EB;
    background-color: #EFF6FF;
}

/* ===== 表格 ===== */
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    gridline-color: #F1F5F9;
    font-size: 12.5px;
}

QTableWidget::item {
    padding: 6px 8px;
}

QTableWidget::item:selected {
    background-color: #EFF6FF;
    color: #1E3A8A;
}

/* ===== 滚动条美化 ===== */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #CBD5E1;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #94A3B8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #CBD5E1;
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

QScrollArea {
    border: none;
    background: transparent;
}

QCheckBox {
    spacing: 7px;
    color: #334155;
    font-size: 13px;
}

QSplitter::handle {
    background-color: transparent;
    width: 8px;
}
"""
