"""无头模式下桌面窗口 UI 冒烟与交互逻辑测试(覆盖课程学习、老师作业、项目跳转与新图标)。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.icons import app_icon, app_logo_pixmap
from ui.main_window import MainWindow
from version import PROJECT_REPO_LABEL, PROJECT_URL


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_new_app_icon_and_logo_render_cleanly(qapp):
    pm = app_logo_pixmap(64)
    assert not pm.isNull()
    assert pm.width() == 64 and pm.height() == 64
    ic = app_icon()
    assert not ic.isNull()


def test_main_window_initializes_cleanly_and_switches_pages(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    win = MainWindow()
    try:
        assert "Welearn解放助手" in win.windowTitle()
        assert win.behavior.serial_only is True
        assert "six-floor431/Welearn-" in win.side_repo_btn.text()
        assert PROJECT_URL in win.side_repo_btn.toolTip()
        assert PROJECT_URL in win.top_repo_btn.toolTip()

        # 切换四项侧边栏导航: 0=课程学习, 1=老师作业, 2=拟人策略, 3=运行记录
        win._switch_nav(2)
        assert win.stack.currentIndex() == 1
        win.strategy_page.apply_preset("immersive")
        assert win.behavior.preset == "immersive"
        assert win.behavior.max_sections_per_run == 15

        win._switch_nav(3)
        assert win.stack.currentIndex() == 2

        win._switch_nav(0)
        assert win.stack.currentIndex() == 0
        assert win._work_scope == "course"

        # 模拟渲染单元树并测试选择汇总
        win.units = [
            {"unitname": "Unit 1", "name": "Warm Up", "visible": "true"},
            {"unitname": "Unit 2", "name": "Reading", "visible": "false"},
        ]
        win._render_unit_tree(win.units)
        assert win.unit_tree.topLevelItemCount() == 2

        win._select_all_open_units()
        all_u, units_list, _secs = win._collect_selection()
        assert all_u is False
        assert units_list == [1]

        # 切换三种模式参数区显示正确
        win.mode_seg.set_current("time", emit_signal=True)
        assert win.acc_input.isHidden() is True
        assert win.time_input.isHidden() is False

        win.mode_seg.set_current("combo", emit_signal=True)
        assert win.acc_input.isHidden() is False
        assert win.time_input.isHidden() is False

        # 验证小节级勾选恢复 + 过期 course_epoch 回调被丢弃
        win._course_epoch = 5
        win._restore_selection((False, [1], {1: [2]}))
        win._on_sections_loaded(4, 1, [
            {"location": "Stale", "iscomplete": "未完成", "isvisible": "true", "learntime": 0}
        ])
        assert 1 not in win.sections_cache

        win._on_sections_loaded(5, 1, [
            {"location": "S1", "iscomplete": "未完成", "isvisible": "true", "learntime": 0},
            {"location": "S2", "iscomplete": "未完成", "isvisible": "true", "learntime": 30},
        ])
        all_u, u_list, s_map = win._collect_selection()
        assert all_u is False
        assert u_list == [1]
        assert s_map == {1: [2]}

        # 切换到「老师作业」视图，验证界面明确展示安全红线提示、AI 配置与素材区，以及静默加载失败时的日志和错误行
        win._switch_nav(1)
        assert win._work_scope == "homework"
        assert "开始完成作业" in win.start_btn.text()
        for kw in ("验证码", "滑块", "人脸识别", "防切屏"):
            assert kw in win.hw_unsupported_tip.text()
        assert hasattr(win, "btn_hw_ai")
        assert hasattr(win, "hw_custom_text")
        assert hasattr(win, "hw_file_path")

        win.hw_tree.clear()
        win._on_hw_tasks_failed(5, "登录会话已过期", silent=True)
        assert win.hw_tree.topLevelItemCount() == 1
        assert "加载失败" in win.hw_tree.topLevelItem(0).text(0)
        assert "登录会话已过期" in win.log_console.toPlainText()
        err_tasks, err_items = win._collect_hw_selection()
        assert err_tasks == [] and err_items == {}

        # 测试老师作业树渲染、子条目加载、扩展作业接管提示与未完成筛选
        win._on_hw_tasks_loaded(5, [
            {"taskid": "101", "cid": "55", "title": "Unit 1 课后作业", "kind": "作业", "category": "sco", "category_label": "教材练习", "status": "未完成", "completed": False, "end_time": "2026/12/25 23:59", "href": ""},
            {"taskid": "102", "cid": "55", "title": "Unit 0 预习任务", "kind": "练习", "category": "sco", "category_label": "教材练习", "status": "已完成", "completed": True, "end_time": "2026/12/15 23:59", "href": ""},
            {"taskid": "103", "cid": "55", "title": "期中独立测验", "kind": "测试", "category": "exam", "category_label": "试卷测验", "status": "未完成", "completed": False, "end_time": "2026/12/28 23:59", "href": "/test/Test.aspx?testId=103"},
        ], silent=True)
        assert win.hw_tree.topLevelItemCount() == 3
        assert "(2)" in win._nav_buttons[1].text()

        win._on_hw_items_loaded(5, "103", [])
        hw103_item = win._find_hw_task_item("103")
        assert hw103_item is not None and hw103_item.childCount() == 1
        assert "扩展引擎已接管" in hw103_item.child(0).text(0)

        win._on_hw_items_loaded(5, "101", [
            {"id": "ITEM-1", "cid": "55", "location": "1-1 词汇", "status": "100%", "complete": True},
            {"id": "ITEM-2", "cid": "55", "location": "1-2 阅读", "status": "未完成", "complete": False},
        ])
        win._select_hw_incomplete_only()
        sel_tasks, sel_items = win._collect_hw_selection()
        assert [t["taskid"] for t in sel_tasks] == ["101", "103"]
        assert sel_items == {"101": ["ITEM-2"]}
    finally:
        win.close()


def test_course_combo_stays_enabled_on_units_failure_and_queues_never_stall(qapp, monkeypatch, tmp_path):
    """回归验证: 单元加载失败不锁死切课下拉框；空作业/空单元懒加载不卡死后续排队队列。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    win = MainWindow()
    try:
        win.session = object()
        win.courses = [
            {"cid": "10", "name": "课程A", "per": 20},
            {"cid": "20", "name": "课程B", "per": 50},
        ]
        win._course_epoch = 7
        win._on_units_failed(7, "登录会话已过期", silent=False)
        assert win.course_combo.isEnabled() is True
        assert win.unit_tree.topLevelItemCount() == 1
        assert "加载课程单元失败" in win.unit_tree.topLevelItem(0).text(0)

        # 验证空作业条目(如扩展作业/未知作业)回调后仍能继续泵送 _pump_hw_queue
        win._on_hw_tasks_loaded(7, [
            {"taskid": "E1", "cid": "10", "title": "期中写作", "kind": "写作", "category": "writing", "completed": False},
            {"taskid": "E2", "cid": "10", "title": "未知作业", "kind": "其他", "category": "sco", "completed": False},
            {"taskid": "E3", "cid": "10", "title": "后续作业", "kind": "作业", "category": "sco", "completed": False},
        ], silent=True)
        pumped_hw = []
        monkeypatch.setattr(win, "_pump_hw_queue", lambda: pumped_hw.append(True))
        win._on_hw_items_loaded(7, "E1", [])
        win._on_hw_items_loaded(7, "E2", [])
        assert len(pumped_hw) == 2

        # 验证空单元小节回调后仍能继续泵送 _pump_section_queue
        win.units = [
            {"unitname": "U1", "name": "Empty Unit", "visible": "true"},
            {"unitname": "U2", "name": "Next Unit", "visible": "true"},
        ]
        win._render_unit_tree(win.units)
        pumped_sec = []
        monkeypatch.setattr(win, "_pump_section_queue", lambda: pumped_sec.append(True))
        win._on_sections_loaded(7, 1, [])
        assert len(pumped_sec) == 1
    finally:
        win.close()
