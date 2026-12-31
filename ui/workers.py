"""后台异步工作线程封装: 课程/单元/小节/老师作业拉取与拟人化串行任务均在独立线程执行，支持随时取消与版本防乱序。"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QThread, Signal

import welearn_accuracy
import welearn_combo
import welearn_common
import welearn_homework
import welearn_time
from ai_assistant import AIAssistant, AIAssistantConfig
from behavior import HumanBehaviorConfig, TaskController
from welearn_common import LoginError, WelearnError


class _CancelableWorker(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.stop_event = threading.Event()

    def request_stop(self) -> None:
        self.stop_event.set()


class LoginWorker(_CancelableWorker):
    logged_in = Signal(int, object, list)    # (epoch, session, courses)
    log_line = Signal(str)
    failed = Signal(int, str)

    def __init__(self, epoch: int, username: str, password: str, parent=None):
        super().__init__(parent)
        self.epoch = epoch
        self.username = username
        self.password = password

    def run(self) -> None:
        session = None
        try:
            session = welearn_common.new_session()
            welearn_common.login(
                session,
                self.username,
                self.password,
                on_log=self.log_line.emit,
                stop_event=self.stop_event,
            )
            courses = welearn_common.fetch_courses(session, stop_event=self.stop_event)
        except (LoginError, WelearnError) as e:
            if hasattr(session, "close"):
                session.close()
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, str(e))
            return
        except Exception as e:
            if hasattr(session, "close"):
                session.close()
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, f"网络或服务异常: {welearn_common.format_request_error(e)}")
            return
        if self.stop_event.is_set():
            if hasattr(session, "close"):
                session.close()
            return
        self.logged_in.emit(self.epoch, session, courses)


class RefreshCoursesWorker(_CancelableWorker):
    loaded = Signal(int, list)
    failed = Signal(int, str)

    def __init__(self, epoch: int, session: Any, parent=None):
        super().__init__(parent)
        self.epoch = epoch
        self.session = session

    def run(self) -> None:
        try:
            courses = welearn_common.fetch_courses(self.session, stop_event=self.stop_event)
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, f"刷新课程异常: {e}")
            return
        if not self.stop_event.is_set():
            self.loaded.emit(self.epoch, courses)


class UnitsWorker(_CancelableWorker):
    loaded = Signal(int, str, str, str, list)   # (course_epoch, cid, uid, classid, units)
    failed = Signal(int, str)

    def __init__(self, course_epoch: int, session: Any, cid: str, parent=None):
        super().__init__(parent)
        self.course_epoch = course_epoch
        self.session = session
        self.cid = str(cid)

    def run(self) -> None:
        try:
            uid, classid = welearn_common.get_course_ids(
                self.session, self.cid, stop_event=self.stop_event
            )
            units = welearn_common.fetch_units(
                self.session, self.cid, uid, stop_event=self.stop_event
            )
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, f"加载单元失败: {e}")
            return
        if not self.stop_event.is_set():
            self.loaded.emit(self.course_epoch, self.cid, uid, classid, units)


class SectionsWorker(_CancelableWorker):
    loaded = Signal(int, int, list)   # (course_epoch, unit_no_1based, raw_sections)
    failed = Signal(int, int, str)

    def __init__(
        self,
        course_epoch: int,
        session: Any,
        cid: str,
        uid: str,
        classid: str,
        unit_no: int,
        pace_delay: float = 0.0,
        parent=None,
    ):
        super().__init__(parent)
        self.course_epoch = course_epoch
        self.session = session
        self.cid = cid
        self.uid = uid
        self.classid = classid
        self.unit_no = unit_no
        self.pace_delay = pace_delay

    def run(self) -> None:
        if self.pace_delay > 0:
            deadline = time.monotonic() + self.pace_delay
            while time.monotonic() < deadline:
                if self.stop_event.is_set():
                    return
                time.sleep(0.05)
        try:
            raw = welearn_common.fetch_sections(
                self.session,
                self.cid,
                self.uid,
                self.unit_no - 1,
                self.classid,
                stop_event=self.stop_event,
            )
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, self.unit_no, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, self.unit_no, f"加载小节异常: {e}")
            return
        if not self.stop_event.is_set():
            self.loaded.emit(self.course_epoch, self.unit_no, raw)


class TasksListWorker(_CancelableWorker):
    """拉取当前课程下老师发布的全部作业/任务列表。"""

    loaded = Signal(int, list)        # (course_epoch, tasks)
    failed = Signal(int, str)

    def __init__(
        self,
        course_epoch: int,
        session: Any,
        cid: str,
        uid: str,
        classid: str,
        parent=None,
    ):
        super().__init__(parent)
        self.course_epoch = course_epoch
        self.session = session
        self.cid = str(cid)
        self.uid = str(uid)
        self.classid = str(classid)

    def run(self) -> None:
        try:
            tasks = welearn_common.fetch_tasks(
                self.session,
                self.cid,
                self.uid,
                self.classid,
                stop_event=self.stop_event,
            )
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, f"加载老师作业列表异常: {e}")
            return
        if not self.stop_event.is_set():
            self.loaded.emit(self.course_epoch, tasks)


class TaskItemsWorker(_CancelableWorker):
    """串行懒加载单条老师作业内部的练习清单。"""

    loaded = Signal(int, str, list)   # (course_epoch, taskid, items)
    failed = Signal(int, str, str)

    def __init__(
        self,
        course_epoch: int,
        session: Any,
        cid: str,
        task: dict,
        pace_delay: float = 0.0,
        parent=None,
    ):
        super().__init__(parent)
        self.course_epoch = course_epoch
        self.session = session
        self.cid = str(cid)
        self.task = dict(task)
        self.taskid = str(task.get("taskid") or "")
        self.row_key = str(task.get("_row_key") or self.taskid)
        self.pace_delay = pace_delay

    def run(self) -> None:
        if self.pace_delay > 0:
            deadline = time.monotonic() + self.pace_delay
            while time.monotonic() < deadline:
                if self.stop_event.is_set():
                    return
                time.sleep(0.05)
        try:
            items = welearn_common.fetch_task_items(
                self.session,
                self.cid,
                self.taskid,
                task_href=str(self.task.get("href") or ""),
                task_title=str(self.task.get("title") or ""),
                task_category=str(self.task.get("category") or ""),
                entry_url=str(self.task.get("entry_url") or ""),
                stop_event=self.stop_event,
            )
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, self.row_key, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.course_epoch, self.row_key, f"加载作业详情异常: {e}")
            return
        if not self.stop_event.is_set():
            self.loaded.emit(self.course_epoch, self.row_key, items)


class StudyRunWorker(QThread):
    log_line = Signal(str)
    progress = Signal(object)    # ProgressEvent
    completed = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        mode: str,
        username: str,
        password: str,
        session: Any,
        cid: str,
        uid: str,
        classid: str,
        units_meta: List[dict],
        target_units: Any,
        target_sections: Optional[Dict[int, List[int]]],
        accuracy_param: Any,
        time_param: Any,
        behavior: HumanBehaviorConfig,
        controller: TaskController,
        parent=None,
    ):
        super().__init__(parent)
        self.mode = mode
        self.username = username
        self.password = password
        self.session = session
        self.cid = cid
        self.uid = uid
        self.classid = classid
        self.units_meta = list(units_meta)
        self.target_units = target_units
        self.target_sections = target_sections
        self.accuracy_param = accuracy_param
        self.time_param = time_param
        self.behavior = behavior
        self.controller = controller
        # 启动线程前清除上一次任务的状态，保留用户点击启动后立即发出的停止信号。
        self.controller.reset_for_run()

    def request_stop(self) -> None:
        self.controller.request_stop()

    def run(self) -> None:
        self.controller.on_progress = self.progress.emit
        try:
            if self.mode == "accuracy":
                task = welearn_accuracy.AccuracyTask(
                    self.username,
                    self.password,
                    on_log=self.log_line.emit,
                    session=self.session,
                    behavior=self.behavior,
                    controller=self.controller,
                )
                task.cid, task.uid, task.classid = self.cid, self.uid, self.classid
                task.units = self.units_meta
                result = task.run(self.target_units, self.accuracy_param, self.target_sections)
            elif self.mode == "time":
                task = welearn_time.TimeTask(
                    self.username,
                    self.password,
                    on_log=self.log_line.emit,
                    session=self.session,
                    behavior=self.behavior,
                    controller=self.controller,
                )
                task.cid, task.uid, task.classid = self.cid, self.uid, self.classid
                task.units = self.units_meta
                result = task.run(self.target_units, self.time_param, self.target_sections)
            elif self.mode == "combo":
                task = welearn_combo.ComboTask(
                    self.username,
                    self.password,
                    on_log=self.log_line.emit,
                    session=self.session,
                    behavior=self.behavior,
                    controller=self.controller,
                )
                task.cid, task.uid, task.classid = self.cid, self.uid, self.classid
                task.units = self.units_meta
                result = task.run(
                    self.target_units,
                    self.accuracy_param,
                    self.time_param,
                    self.target_sections,
                )
            else:
                raise ValueError(f"不支持的执行模式: {self.mode}")
        except Exception as e:
            self.failed.emit(str(e))
            return
        self.completed.emit(result)


class HomeworkRunWorker(QThread):
    """后台拟人化串行完成老师发布的作业任务。"""

    log_line = Signal(str)
    progress = Signal(object)
    completed = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        sub_mode: str,
        username: str,
        password: str,
        session: Any,
        cid: str,
        uid: str,
        classid: str,
        selected_tasks: List[dict],
        selected_items_map: Optional[Dict[str, List[str]]],
        cached_items: Optional[Dict[str, List[dict]]],
        accuracy_param: Any,
        time_param: Any,
        behavior: HumanBehaviorConfig,
        controller: TaskController,
        ai_config: Optional[AIAssistantConfig] = None,
        materials: Optional[Dict[str, Any]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.sub_mode = sub_mode
        self.username = username
        self.password = password
        self.session = session
        self.cid = cid
        self.uid = uid
        self.classid = classid
        self.selected_tasks = list(selected_tasks)
        self.selected_items_map = dict(selected_items_map) if selected_items_map else None
        self.cached_items = dict(cached_items) if cached_items else None
        self.accuracy_param = accuracy_param
        self.time_param = time_param
        self.behavior = behavior
        self.controller = controller
        # 启动线程前清除上一次任务的状态，保留用户点击启动后立即发出的停止信号。
        self.controller.reset_for_run()
        self.ai_config = ai_config
        self.materials = dict(materials) if materials else None

    def request_stop(self) -> None:
        self.controller.request_stop()

    def run(self) -> None:
        self.controller.on_progress = self.progress.emit
        try:
            task = welearn_homework.HomeworkTask(
                self.username,
                self.password,
                on_log=self.log_line.emit,
                session=self.session,
                behavior=self.behavior,
                controller=self.controller,
                ai_config=self.ai_config,
            )
            task.cid, task.uid, task.classid = self.cid, self.uid, self.classid
            result = task.run(
                self.selected_tasks,
                sub_mode=self.sub_mode,
                accuracy_param=self.accuracy_param,
                time_param=self.time_param,
                selected_items_map=self.selected_items_map,
                cached_items=self.cached_items,
                ai_config=self.ai_config,
                materials=self.materials,
            )
        except Exception as e:
            self.failed.emit(str(e))
            return
        self.completed.emit(result)


class AITestWorker(QThread):
    """后台测试 AI 助答接口连通性。"""

    finished_test = Signal(bool, str)

    def __init__(self, ai_config: AIAssistantConfig, parent=None):
        super().__init__(parent)
        self.ai_config = ai_config

    def run(self) -> None:
        ok, msg = AIAssistant(self.ai_config).test_connection()
        self.finished_test.emit(ok, msg)


class KeepAliveWorker(_CancelableWorker):
    """后台轻量级空闲保活探测线程（遇会话失效时自动触发单飞续期）。"""

    alive = Signal(int, bool)

    def __init__(self, epoch: int, session: Any, parent=None):
        super().__init__(parent)
        self.epoch = epoch
        self.session = session

    def run(self) -> None:
        ok = False
        try:
            ok = welearn_common.keep_session_alive(self.session, stop_event=self.stop_event)
        except Exception:
            ok = False
        if not self.stop_event.is_set():
            self.alive.emit(self.epoch, ok)
