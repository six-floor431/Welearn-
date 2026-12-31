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
        assert win.switch_course_btn.isEnabled() is True
        assert win.unit_tree.topLevelItemCount() == 1
        assert "加载课程单元失败" in win.unit_tree.topLevelItem(0).text(0)

        # 验证教材列表兼容 coursename 字段、工具提示、数量徽章与下拉箭头样式
        loaded_cids = []
        monkeypatch.setattr(win, "_load_units", lambda cid, preserve_selection=False, silent=False: loaded_cids.append(cid))
        win._fill_courses([
            {"cid": "10", "name": "课程A", "per": 20},
            {"cid": "20", "coursename": "教材B", "per": 50},
        ], keep_selection=False, silent=True)
        assert win.course_combo.count() == 2
        assert "教材B" in win.course_combo.itemText(1)
        assert win.course_combo.itemData(1, Qt.ItemDataRole.ToolTipRole) == "教材B"
        assert "2" in win.course_count_badge.text()
        assert loaded_cids == ["10"]
        from ui.theme import APP_QSS
        assert "QComboBox::down-arrow" in APP_QSS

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


@pytest.fixture
def course_window(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    win = MainWindow()
    monkeypatch.setattr(win, "_track_worker", lambda _: None)
    win.session = object()
    win.courses = [{"cid": "C", "name": "Course"}]
    win._on_units_loaded(0, "C", "U", "K", [
        {"visible": False}, {"visible": "0"}, {"visible": 1}, {"visible": True}
    ], None, False)
    win.mode_seg.set_current("combo", emit_signal=True)
    try:
        yield win
    finally:
        win._running = False
        win.close()


def test_selection_waits_and_cancel_wins_over_late_callbacks(course_window):
    w = course_window
    w._select_incomplete_only()
    assert not w.start_btn.isEnabled()
    assert w._collect_selection() == (False, [], {})
    w._on_sections_loaded(0, 3, [{"iscomplete": "false"}, {"iscomplete": "completed"},
                                 {"iscomplete": 0}, {"iscomplete": None}, {"isvisible": 0}])
    assert not w.start_btn.isEnabled()
    assert w._find_unit_item(3).child(3).text(1) == "状态未知"
    w._on_sections_failed(0, 4, "offline")
    assert w.start_btn.isEnabled()
    assert w._collect_selection() == (False, [3], {3: [1, 3]})
    w._select_incomplete_only()
    w._clear_tree_selection()
    w._on_sections_loaded(0, 4, [{"iscomplete": False}])
    assert w._collect_selection() == (False, [], {})
    assert w._find_unit_item(4).child(0).checkState(0) == Qt.CheckState.Unchecked


def test_restore_never_broadens_to_entire_unit(course_window):
    w = course_window
    w._restore_selection((False, [3, 4], {3: [2], 4: [9]}))
    assert not w.start_btn.isEnabled()
    w._on_sections_failed(-1, 3, "stale")
    assert w._pending_restore_secs == {3: {2}, 4: {9}}
    assert 3 in w._section_queued_set
    w._on_sections_loaded(0, 3, [{"iscomplete": 0}, {"iscomplete": False}])
    w._on_sections_loaded(0, 4, [{"iscomplete": False}])
    assert w._collect_selection() == (False, [3], {3: [2]})
    w._find_unit_item(3).child(1).setCheckState(0, Qt.CheckState.Unchecked)
    assert w._collect_selection() == (False, [], {})
    w._find_unit_item(3).child(0).setCheckState(0, Qt.CheckState.Checked)
    w._select_all_open_units()
    assert w._collect_selection() == (False, [3, 4], {})


def test_manual_repeat_is_run_scoped_and_all_skipped_is_not_success(course_window):
    w = course_window
    for uno in (3, 4):
        w._find_unit_item(uno).setCheckState(0, Qt.CheckState.Checked)
        w._on_sections_loaded(0, uno, [{"iscomplete": 1}] * 3)
    assert w._estimate_selected_sections() == 0
    w._on_start_task()
    worker = w._study_worker
    assert worker.target_units == [3, 4] and worker.target_sections is None
    assert worker.behavior.skip_completed
    w._on_task_completed({"processed": 0, "total": 6, "skipped": 6, "skip_reasons": {"已完成": 6}})
    assert "全部跳过" in w.overall_lbl.text() and "已完成 6" in w.step_lbl.text()
    assert w.overall_bar.value() == 0
    w.repeat_selected.setChecked(True)
    assert w._estimate_selected_sections() == 6
    w._on_start_task()
    assert w._study_worker.target_units == [3, 4]
    assert not w._study_worker.behavior.skip_completed
    assert w.behavior.skip_completed
    w._study_worker.request_stop()
    w._study_worker.run()
    assert w.controller.is_stopped() and not w._running
    assert not w.repeat_selected.isChecked()


def test_repeat_selected_visible_in_all_units_and_preserved_by_select_all_open(course_window):
    w = course_window
    w.all_units_sw.setChecked(True)
    w._update_plan_summary()
    assert not w.repeat_selected.isHidden()

    w.repeat_selected.setChecked(True)
    w._on_start_task()
    assert w._study_worker.target_units == 0
    assert not w._study_worker.behavior.skip_completed
    w._study_worker.request_stop()
    w._study_worker.run()
    assert not w.repeat_selected.isChecked()

    w.all_units_sw.setChecked(False)
    w.repeat_selected.setChecked(True)
    w._select_all_open_units()
    assert w.repeat_selected.isChecked()
    assert w._collect_selection() == (False, [3, 4], {})

    w._on_task_completed({"processed": 0, "total": 4, "skipped": 4, "skip_reasons": {"已完成": 4}})
    assert "跳过原因：已完成 4" in w.step_lbl.text()
    assert "本次包含已完成小节" in w.step_lbl.text()
    assert not w.retry_completed_btn.isHidden()
    assert "4 个已完成小节" in w.retry_completed_btn.text()

    w.retry_completed_btn.click()
    assert w._study_worker is not None
    assert not w._study_worker.behavior.skip_completed
    assert w.retry_completed_btn.isHidden()
    w._study_worker.request_stop()
    w._study_worker.run()
    assert not w.repeat_selected.isChecked()

    w._last_run_scope = "homework"
    w._on_task_completed({"kind": "homework", "processed": 0, "total": 2, "skipped": 2, "skip_reasons": {"已完成": 2}})
    assert w.retry_completed_btn.isHidden()
    assert "拟人策略" in w.step_lbl.text()


def test_stale_task_list_does_not_change_active_course(course_window):
    w = course_window
    current = w._hw_list_worker
    w._on_hw_tasks_failed(-1, "stale", True)
    assert w._hw_loading_list and w._hw_list_worker is current
    w._on_hw_tasks_loaded(-1, [], True)
    assert w._hw_loading_list and w._hw_list_worker is current
    w._on_hw_tasks_failed(0, "ret=2001", True)
    assert w.start_btn.isEnabled()
    assert "不影响课程目录" in w.log_console.toPlainText()
    w._on_refresh_courses(silent=True)
    assert not w.start_btn.isEnabled() and not w.refresh_btn.isEnabled()
    w._on_refresh_failed(w._session_epoch, "offline", silent=True)
    assert w.start_btn.isEnabled() and w.refresh_btn.isEnabled()



def test_reordered_sections_restore_by_id_and_changed_unit_clears(course_window):
    w = course_window
    w.units[2]["unitid"] = "u3"
    w.units[3]["unitid"] = "u4"
    units = list(w.units)
    w._on_sections_loaded(0, 3, [{"id": "A"}, {"id": "B"}])
    w._find_unit_item(3).child(0).setCheckState(0, Qt.CheckState.Checked)
    w._find_unit_item(4).setCheckState(0, Qt.CheckState.Checked)
    previous = w._collect_selection()
    w._load_units("C", preserve_selection=True)
    units[3] = {"unitid": "different"}
    w._on_units_loaded(1, "C", "U", "K", units, previous, True)
    w._on_sections_loaded(1, 3, [{"id": "B"}, {"id": "A"}])
    assert w._collect_selection() == (False, [3], {3: [2]})
    w._on_start_task()
    assert w._study_worker.units_meta[2]["_expected_sections"] == {2: "A"}


def test_logout_clears_materials_and_credentials(course_window):
    w = course_window
    w.remember_cb.setChecked(False)
    w.user_input.setText("alice")
    w.pwd_input.setText("secret")
    w.show_pwd_btn.setChecked(True)
    w.hw_custom_text.setText("private")
    w.hw_file_path.setText("file.docx")
    w.ai_config.api_key = "test"
    w._on_logout()
    assert not any((w.pwd_input.text(), w.user_input.text(), w.hw_custom_text.text(),
                    w.hw_file_path.text(), w.ai_config.api_key, w.show_pwd_btn.isChecked()))
    assert w.course_combo.count() == 0


def test_stopping_cannot_be_undone_by_background_sync(course_window):
    from behavior import ProgressEvent
    w = course_window
    w._select_all_open_units()
    w._on_start_task()
    w._on_stop_task()
    w._on_hw_tasks_loaded(0, [], silent=True)
    w._on_progress_updated(ProgressEvent(phase="studying", phase_label="学习", step_total=10))
    assert not any(btn.isEnabled() for btn in (w.stop_btn, w.pause_btn, w.skip_btn))
    assert "正在停止" in w.global_status_badge._label.text()


def test_background_connection_check_and_provider_change(qapp, tmp_path, monkeypatch):
    import time
    from ai_assistant import AIAssistant, AIAssistantConfig
    from ui.ai_dialog import AIConfigDialog
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(AIAssistant, "test_connection", lambda _: (time.sleep(.07) or True, "ok"))
    win = MainWindow()
    dlg = AIConfigDialog(AIAssistantConfig(enabled=True, api_key="test"), win)
    try:
        dlg.provider_combo.setCurrentIndex(1)
        assert not dlg.api_key_edit.text()
        dlg.api_key_edit.setText("test")
        dlg._on_test_clicked()
        dlg._on_test_clicked()
        assert len(win._active_workers) == 1
        worker = win._active_workers[0]
        dlg.reject()
        assert worker.parent() is win
        assert worker.wait(1500)
        qapp.processEvents()
        assert not win._active_workers
    finally:
        win.close()


def test_login_worker_init_failure_notifies_window(monkeypatch):
    import welearn_common
    from ui.workers import LoginWorker
    def fail():
        raise OSError("DLL not available")
    monkeypatch.setattr(welearn_common, "new_session", fail)
    worker = LoginWorker(3, "a", "b")
    failed = []
    worker.failed.connect(lambda epoch, msg: failed.append((epoch, msg)))
    worker.run()
    assert failed and failed[0][0] == 3 and "DLL" in failed[0][1]


def test_save_failure_does_not_abort_result_processing(course_window, monkeypatch):
    import ui.main_window
    w = course_window
    def fail(*_):
        raise PermissionError("read-only")
    monkeypatch.setattr(ui.main_window, "save_settings", fail)
    monkeypatch.setattr(ui.main_window, "append_history", fail)
    assert not w._persist_settings()
    w._on_task_completed({"total": 1, "processed": 1, "draft_only": 1})
    assert "仅生成草稿" in w.global_status_badge._label.text()
    assert "记录未能写入" in w.log_console.toPlainText()
    assert w._refreshing_courses



def test_homework_direct_links_without_server_id_do_not_collide(course_window):
    w = course_window
    w._on_hw_tasks_loaded(0, [
        {"taskid": "", "title": label, "category": "sco",
         "href": f"/student/StudyCourse.aspx?sco={label}"}
        for label in ("A", "B")
    ], silent=True)
    w._switch_nav(1)
    w._select_hw_incomplete_only()
    for i, key in enumerate(("local:0", "local:1")):
        w._on_hw_items_loaded(0, key, [{"id": "AB"[i], "complete": False}])
    tasks, selected = w._collect_hw_selection()
    assert [row["title"] for row in tasks] == ["A", "B"]
    assert selected == {"local:0": ["A"], "local:1": ["B"]}
    assert not w._selection_pending()
    w._find_hw_task_item("local:1").child(0).setCheckState(0, Qt.CheckState.Unchecked)
    assert [row["title"] for row in w._collect_hw_selection()[0]] == ["A"]


def test_sync_interactions_toggle_and_empty_answer_hint(course_window):
    w = course_window
    assert w.behavior.sync_interactions is True
    assert w.strategy_page.sync_inter_sw.isChecked() is True
    w.strategy_page.sync_inter_sw.setChecked(False)
    assert w.behavior.sync_interactions is False
    w.strategy_page.sync_inter_sw.setChecked(True)
    assert w.behavior.sync_interactions is True

    w._current_mode = "accuracy"
    w._last_run_scope = "course"
    w._on_task_completed({
        "total": 2,
        "processed": 2,
        "way1_succeed": 2,
        "way2_succeed": 2,
        "way1_failed": 0,
        "way2_failed": 0,
        "interactions_filled": 1,
        "interactions_empty": 1,
        "skipped": 0,
        "simulated_seconds": 10,
    })
    log_text = w.log_console.toPlainText()
    assert "答题记录已同步 1 项 / 未提取 1 项" in log_text
    assert "可能仍显示空白" in log_text


def test_quick_fill_answers_button_sets_100_and_includes_completed(course_window, monkeypatch):
    w = course_window
    w._current_mode = "time"
    w._work_scope = "course"
    w.mode_seg.set_current("time", emit_signal=False)
    w._apply_mode_fields()
    w.acc_input.setText("85,98")
    w.repeat_selected.setChecked(False)
    w._update_controls_state()

    started = []
    monkeypatch.setattr(w, "_on_start_task", lambda: started.append(True))
    assert w.quick_fill_btn.isEnabled() == w.start_btn.isEnabled()
    w.quick_fill_btn.click()

    assert w._current_mode == "accuracy"
    assert w.acc_input.text() == "100"
    assert w.repeat_selected.isChecked() is True
    assert started == [True]
    assert "一键填空答案" in w.log_console.toPlainText()

