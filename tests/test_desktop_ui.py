"""无头模式下桌面窗口 UI 冒烟与交互逻辑测试。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_initializes_cleanly_and_switches_pages(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    win = MainWindow()
    try:
        assert "Welearn解放助手" in win.windowTitle()
        assert win.behavior.serial_only is True

        # 切换三页导航
        win._switch_page(1)
        assert win.stack.currentIndex() == 1
        win.strategy_page.apply_preset("immersive")
        assert win.behavior.preset == "immersive"
        assert win.behavior.max_sections_per_run == 15

        win._switch_page(2)
        assert win.stack.currentIndex() == 2

        win._switch_page(0)
        assert win.stack.currentIndex() == 0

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
        # 模拟过期 epoch=4 的回调必须被忽略
        win._on_sections_loaded(4, 1, [
            {"location": "Stale", "iscomplete": "未完成", "isvisible": "true", "learntime": 0}
        ])
        assert 1 not in win.sections_cache

        # 模拟当前 epoch=5 回调到达，自动精确恢复第 2 小节勾选
        win._on_sections_loaded(5, 1, [
            {"location": "S1", "iscomplete": "未完成", "isvisible": "true", "learntime": 0},
            {"location": "S2", "iscomplete": "未完成", "isvisible": "true", "learntime": 30},
        ])
        all_u, u_list, s_map = win._collect_selection()
        assert all_u is False
        assert u_list == [1]
        assert s_map == {1: [2]}
    finally:
        win.close()
