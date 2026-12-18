"""后台异步工作线程封装: 所有网络通信与拟人刷课任务均在独立线程执行，支持随时取消与版本防乱序。"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QThread, Signal

import welearn_accuracy
import welearn_combo
import welearn_common
import welearn_time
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
        session = welearn_common.new_session()
        try:
            welearn_common.login(
                session,
                self.username,
                self.password,
                on_log=self.log_line.emit,
                stop_event=self.stop_event,
            )
            courses = welearn_common.fetch_courses(session, stop_event=self.stop_event)
        except (LoginError, WelearnError) as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, str(e))
            return
        except Exception as e:
            if not self.stop_event.is_set():
                self.failed.emit(self.epoch, f"网络或服务异常: {e}")
            return
        if not self.stop_event.is_set():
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
            welearn_common.request_with_retry(
                self.session,
                "GET",
                "https://welearn.sflep.com/2019/student/course_info.aspx?cid=" + self.cid,
                headers={"Referer": "https://welearn.sflep.com/2019/student/index.aspx"},
                stop_event=self.stop_event,
            )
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

    def request_stop(self) -> None:
        self.controller.request_stop()

    def run(self) -> None:
        self.controller.reset_for_run()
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
