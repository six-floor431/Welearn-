"""拟人化完成度与正确率任务引擎: 严格串行逐节执行，支持真实作答停留、保活心跳、单节容错与配额保护。"""
from __future__ import annotations

import json
import random
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import welearn_common
from behavior import (
    HumanBehaviorConfig,
    ProgressEvent,
    TaskController,
    format_cmi_time,
    format_duration,
    parse_cmi_seconds,
)
from welearn_common import LoginError, SessionExpiredError, WelearnError

AJAX_URL = "https://welearn.sflep.com/Ajax/SCO.aspx"


def build_sco_payload(
    crate: str,
    session_seconds: int = 0,
    total_seconds: int = 0,
    sync_time: bool = True,
    interactions: Optional[List[dict]] = None,
    interaction_info: str = "",
) -> str:
    """构造完成度提交报文; 开启拟人同步时填入真实停留秒数、raw 分数及可选的真实答题交互明细。"""
    raw_score = str(crate) if sync_time else "100"
    ses_str = str(max(0, int(session_seconds))) if sync_time else "0"
    tot_str = str(max(0, int(total_seconds))) if sync_time else "0"
    payload = {
        "cmi": {
            "completion_status": "completed",
            "interactions": list(interactions) if interactions else [],
            "launch_data": "",
            "progress_measure": "1",
            "score": {"scaled": str(crate), "raw": raw_score},
            "session_time": ses_str,
            "success_status": "unknown",
            "total_time": tot_str,
            "mode": "normal",
        },
        "adl": {"data": []},
        "cci": {
            "data": [],
            "service": {
                "dictionary": {"headword": "", "short_cuts": ""},
                "new_words": [],
                "notes": [],
                "writing_marking": [],
                "record": {"files": []},
                "play": {"offline_media_id": "9999"},
            },
            "retry_count": "0",
            "submit_time": "",
        },
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "[INTERACTIONINFO]" + (interaction_info or "")


def _default_log(msg: str) -> None:
    print(msg)


class AccuracyTask:
    """刷完成度正确率任务控制器(严格串行 + 拟人节流 + 单节异常隔离)。"""

    def __init__(
        self,
        username: str,
        password: str,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        session: Optional[Any] = None,
        behavior: Optional[HumanBehaviorConfig] = None,
        controller: Optional[TaskController] = None,
    ):
        self.username = username
        self.password = password
        self.on_log = on_log or _default_log
        self.controller = controller or TaskController(stop_event=stop_event)
        self.stop_event = self.controller.stop_event
        self.session = session or welearn_common.new_session()
        self.behavior = behavior or HumanBehaviorConfig.from_preset("steady")
        self.cid = ""
        self.uid = ""
        self.classid = ""
        self.units: List[Any] = []

    def _stopped(self) -> bool:
        return self.controller.is_stopped()

    def login(self) -> None:
        welearn_common.login(
            self.session,
            self.username,
            self.password,
            on_log=self.on_log,
            stop_event=self.stop_event,
        )

    def fetch_courses(self) -> List[dict]:
        return welearn_common.fetch_courses(self.session, stop_event=self.stop_event)

    def fetch_units(self, cid) -> List[dict]:
        self.cid = str(cid)
        self.uid, self.classid = welearn_common.get_course_ids(
            self.session, self.cid, stop_event=self.stop_event
        )
        self.units = welearn_common.fetch_units(
            self.session, self.cid, self.uid, stop_event=self.stop_event
        )
        return self.units

    def fetch_sections(self, unit_index: int) -> List[dict]:
        """只读获取指定单元(1-based)的小节列表。"""
        return welearn_common.fetch_sections(
            self.session, self.cid, self.uid, unit_index - 1, self.classid, stop_event=self.stop_event
        )

    def _sample_accuracy(self, param) -> str:
        if isinstance(param, tuple):
            return str(self.behavior.sample_int(param[0], param[1]))
        return str(param)

    def _post_ajax(self, data: dict, headers: dict):
        return welearn_common.request_with_retry(
            self.session,
            "POST",
            AJAX_URL,
            data=data,
            headers=headers,
            stop_event=self.stop_event,
            on_log=self.on_log,
        )

    def _collect_plan(
        self,
        all_units: bool,
        unit_list: Optional[List[int]],
        section_map: Optional[Dict[int, List[int]]],
    ) -> Tuple[List[Tuple[int, int, dict]], int]:
        """按目标预拉取待处理队列(严格串行规划)。"""
        info_headers = {
            "Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={self.cid}",
        }
        queue: List[Tuple[int, int, dict]] = []
        sections_found = 0

        def pull_unit(unit_idx: int, uno: int) -> bool:
            nonlocal sections_found
            response = welearn_common.request_with_retry(
                self.session,
                "GET",
                f"https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves&cid={self.cid}&uid={self.uid}&unitidx={unit_idx}&classid={self.classid}",
                headers=info_headers,
                stop_event=self.stop_event,
                on_log=self.on_log,
            )
            if welearn_common.is_session_expired_response(response):
                raise SessionExpiredError("登录会话已过期，请重新登录")
            if "异常" in response.text or "出错了" in response.text:
                return False

            try:
                info_list = response.json()["info"]
            except Exception as e:
                self.on_log(f"[警告] 单元 {uno} 数据解析异常({e})，已跳过")
                return False

            wanted = section_map.get(uno) if section_map else None
            unit_items: List[Tuple[int, int, dict]] = []
            for no, course in enumerate(info_list, start=1):
                if self._stopped():
                    break
                if wanted and no not in wanted:
                    continue
                if wanted:
                    sections_found += 1
                unit_items.append((uno, no, course))

            if self.behavior.order_mode == "shuffle_unit" and len(unit_items) > 1:
                random.shuffle(unit_items)
            queue.extend(unit_items)
            return True

        if all_units:
            unit = 0
            while not self._stopped():
                if not pull_unit(unit, unit + 1):
                    break
                unit += 1
        else:
            for uno in unit_list or []:
                if self._stopped():
                    break
                if not pull_unit(uno - 1, uno):
                    self.on_log(f"[警告] 单元 {uno} 不可用，已自动跳过")

        return queue, sections_found

    def _check_quota(self, processed_active: int) -> Optional[str]:
        if self.behavior.max_sections_per_run > 0 and processed_active >= self.behavior.max_sections_per_run:
            return f"已达到单次任务小节上限({self.behavior.max_sections_per_run} 节)，拟人保护自动收尾"
        if self.behavior.max_minutes_per_run > 0:
            elapsed_min = self.controller.elapsed_total() / 60.0
            if elapsed_min >= self.behavior.max_minutes_per_run:
                return f"已达到单次最长运行时长上限({self.behavior.max_minutes_per_run} 分钟)，拟人保护自动收尾"
        return None

    def run(self, units, param, sections=None) -> Dict[str, Any]:
        """严格串行执行完成度与正确率任务，内置拟人停留、保活心跳、单节容错与阶段休息。"""
        all_units, unit_list, section_map = welearn_common.normalize_targets(units, sections)
        self.behavior.validate()

        way1_succeed, way2_succeed = 0, 0
        way1_failed, way2_failed = 0, 0
        skipped = 0
        processed_active = 0
        stopped_by_quota = False
        total_simulated_seconds = 0
        errors: List[str] = []

        self.controller.emit(ProgressEvent(
            phase="loading",
            phase_label="正在整理学习队列...",
            detail="拉取目标单元小节列表",
        ))
        queue, sections_found = self._collect_plan(all_units, unit_list, section_map)

        if section_map and sections_found == 0:
            self.on_log("[警告] 未找到任何指定小节(编号超出所选单元的小节范围)")

        total_count = len(queue)
        if total_count > 0:
            self.on_log(f"[策略] 共规划 {total_count} 个小节 | {self.behavior.summary_text()}")

        prev_uno: Optional[int] = None
        for idx, (uno, _sec_no, course) in enumerate(queue, start=1):
            if self._stopped():
                self.on_log("[停止] 已收到停止指令，安全结束当前队列")
                break

            loc = str(course.get("location", ""))
            base_ev = ProgressEvent(
                phase="answering",
                phase_label="准备进入章节",
                current_unit=f"单元 {uno}",
                current_section=loc,
                completed_count=idx - 1,
                total_count=total_count,
                succeeded=way2_succeed,
                failed=way2_failed,
                skipped=skipped,
                total_elapsed=self.controller.elapsed_total(),
            )
            if not self.controller.wait_if_paused(base_ev):
                break

            quota_msg = self._check_quota(processed_active)
            if quota_msg:
                self.on_log(f"[保护] {quota_msg}")
                stopped_by_quota = True
                break

            is_visible = str(course.get("isvisible", "true")).lower() != "false"
            is_incomplete = "未" in str(course.get("iscomplete", "未"))

            if not is_visible:
                skipped += 1
                self.on_log(f"[跳过] 未开放小节: {loc}")
                self.controller.emit(ProgressEvent(
                    phase="answering",
                    phase_label="跳过未开放小节",
                    current_unit=f"单元 {uno}",
                    current_section=loc,
                    completed_count=idx,
                    total_count=total_count,
                    succeeded=way2_succeed,
                    failed=way2_failed,
                    skipped=skipped,
                    total_elapsed=self.controller.elapsed_total(),
                ))
                continue

            if self.behavior.skip_completed and not is_incomplete:
                skipped += 1
                self.on_log(f"[跳过] 已完成小节: {loc}")
                self.controller.emit(ProgressEvent(
                    phase="answering",
                    phase_label="跳过已完成小节",
                    current_unit=f"单元 {uno}",
                    current_section=loc,
                    completed_count=idx,
                    total_count=total_count,
                    succeeded=way2_succeed,
                    failed=way2_failed,
                    skipped=skipped,
                    total_elapsed=self.controller.elapsed_total(),
                ))
                continue

            # 跨单元额外翻页停顿
            if prev_uno is not None and prev_uno != uno and processed_active > 0:
                unit_wait = self.behavior.sample_int(
                    self.behavior.unit_gap_min, self.behavior.unit_gap_max
                )
                if unit_wait > 0:
                    self.on_log(f"[拟人] 切换至单元 {uno}，模拟翻页停留 {unit_wait} 秒...")
                    ok, _ = self.controller.sleep_interruptible(
                        unit_wait,
                        ProgressEvent(
                            phase="gap",
                            phase_label=f"切换单元 {uno} 中",
                            current_unit=f"单元 {uno}",
                            current_section=loc,
                            completed_count=idx - 1,
                            total_count=total_count,
                            succeeded=way2_succeed,
                            failed=way2_failed,
                            skipped=skipped,
                        ),
                    )
                    if not ok:
                        break
            prev_uno = uno

            crate = self._sample_accuracy(param)
            dwell_seconds = self.behavior.sample_int(
                self.behavior.answer_dwell_min, self.behavior.answer_dwell_max
            )
            sco_headers = {
                "Referer": f"https://welearn.sflep.com/student/StudyCourse.aspx?cid={self.cid}&classid={self.classid}&sco={course['id']}"
            }
            self.on_log(
                f"[进入] {loc} | 拟人作答停留 {dwell_seconds} 秒 | 目标正确率 {crate}%"
            )

            try:
                # 1. 打开学习章节
                start_resp = self._post_ajax(
                    {
                        "action": "startsco160928",
                        "cid": self.cid,
                        "scoid": course["id"],
                        "uid": self.uid,
                    },
                    sco_headers,
                )
                if welearn_common.is_session_expired_response(start_resp):
                    raise SessionExpiredError("登录会话已过期，请重新登录")

                # 2. 模拟真实读题与作答耗时(长停留先初始化票据并附带保活心跳)
                existing_sec = parse_cmi_seconds(course.get("learntime", 0))
                total_time_raw = str(existing_sec)
                session_time_raw = "0"
                need_hb = dwell_seconds >= self.behavior.heartbeat_min
                if need_hb:
                    try:
                        info_resp = self._post_ajax(
                            {
                                "action": "getscoinfo_v7",
                                "cid": self.cid,
                                "scoid": course["id"],
                                "uid": self.uid,
                            },
                            sco_headers,
                        )
                        comment = info_resp.json().get("comment", "")
                        if "cmi" in comment:
                            cmi = json.loads(comment)["cmi"]
                            total_time_raw = str(cmi.get("total_time", existing_sec))
                            session_time_raw = str(cmi.get("session_time", "0"))
                            existing_sec = max(existing_sec, parse_cmi_seconds(total_time_raw))
                        self._post_ajax(
                            {
                                "action": "keepsco_with_getticket_with_updatecmitime",
                                "cid": self.cid,
                                "scoid": course["id"],
                                "uid": self.uid,
                                "session_time": session_time_raw,
                                "total_time": total_time_raw,
                            },
                            sco_headers,
                        )
                    except WelearnError:
                        if self._stopped():
                            break
                    except Exception as hb_init_err:
                        self.on_log(f"[警告] 保活初始化波动({hb_init_err})，继续正常作答")

                actual_dwell = 0
                if dwell_seconds > 0:
                    next_hb = self.behavior.sample_int(
                        self.behavior.heartbeat_min, self.behavior.heartbeat_max
                    )
                    hb_state = {"next": next_hb}

                    def _on_dwell_sec(sec: int) -> None:
                        if need_hb and sec >= hb_state["next"]:
                            try:
                                self._post_ajax(
                                    {
                                        "action": "keepsco_with_getticket_with_updatecmitime",
                                        "cid": self.cid,
                                        "scoid": course["id"],
                                        "uid": self.uid,
                                        "session_time": format_cmi_time(sec, session_time_raw),
                                        "total_time": format_cmi_time(existing_sec + sec, total_time_raw),
                                    },
                                    sco_headers,
                                )
                            except Exception as hb_err:
                                self.on_log(f"[警告] 保活心跳波动({hb_err})，已忽略")
                            hb_state["next"] = sec + self.behavior.sample_int(
                                self.behavior.heartbeat_min, self.behavior.heartbeat_max
                            )

                    ok, waited = self.controller.sleep_interruptible(
                        dwell_seconds,
                        ProgressEvent(
                            phase="answering",
                            phase_label="模拟读题与作答中",
                            current_unit=f"单元 {uno}",
                            current_section=loc,
                            completed_count=idx - 1,
                            total_count=total_count,
                            succeeded=way2_succeed,
                            failed=way2_failed,
                            skipped=skipped,
                            detail=f"目标正确率 {crate}%",
                        ),
                        on_second=_on_dwell_sec,
                    )
                    actual_dwell = max(1, int(round(waited))) if waited > 0 else 0
                    if not ok:
                        self.on_log(f"[停止] 已中断当前小节作答: {loc}")
                        break

                total_simulated_seconds += actual_dwell

                # 3. 提交作答数据与完成状态
                jitter = self.behavior.sample_float(
                    self.behavior.request_jitter_min, self.behavior.request_jitter_max
                )
                if jitter > 0:
                    ok, _ = self.controller.sleep_interruptible(jitter, allow_skip=False)
                    if not ok:
                        break

                data = build_sco_payload(
                    crate=crate,
                    session_seconds=actual_dwell,
                    total_seconds=existing_sec + actual_dwell,
                    sync_time=self.behavior.sync_session_time,
                )
                response = self._post_ajax(
                    {
                        "action": "setscoinfo",
                        "cid": self.cid,
                        "scoid": course["id"],
                        "uid": self.uid,
                        "data": data,
                        "isend": "False",
                    },
                    sco_headers,
                )
                if welearn_common.is_session_expired_response(response):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                way1_ok = welearn_common.response_ret_ok(response)
                if way1_ok:
                    way1_succeed += 1
                else:
                    way1_failed += 1

                if jitter > 0:
                    ok, _ = self.controller.sleep_interruptible(jitter * 0.6, allow_skip=False)
                    if not ok:
                        break

                response = self._post_ajax(
                    {
                        "action": "savescoinfo160928",
                        "cid": self.cid,
                        "scoid": course["id"],
                        "uid": self.uid,
                        "progress": "100",
                        "crate": crate,
                        "status": "unknown",
                        "cstatus": "completed",
                        "trycount": "0",
                    },
                    sco_headers,
                )
                if welearn_common.is_session_expired_response(response):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                way2_ok = welearn_common.response_ret_ok(response)
                if way2_ok:
                    way2_succeed += 1
                else:
                    way2_failed += 1

                processed_active += 1
                self.on_log(
                    f"[提交] {loc} | 正确率 {crate:>3}% | 停留 {actual_dwell}s | "
                    f"方式1:{'成功' if way1_ok else '失败'} / 方式2:{'成功' if way2_ok else '失败'}"
                )
            except SessionExpiredError as e:
                way1_failed += 1
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] {e}，已安全停止后续队列")
                break
            except WelearnError as e:
                if self._stopped():
                    self.on_log(f"[停止] 已中断小节处理: {loc}")
                    break
                way1_failed += 1
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] 小节处理失败，已跳过继续下一节: {loc} ({e})")
            except Exception as e:
                way1_failed += 1
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] 小节异常，已跳过继续下一节: {loc} ({e})")

            self.controller.emit(ProgressEvent(
                phase="answering",
                phase_label="已完成当前小节",
                current_unit=f"单元 {uno}",
                current_section=loc,
                completed_count=idx,
                total_count=total_count,
                succeeded=way2_succeed,
                failed=way2_failed,
                skipped=skipped,
                total_elapsed=self.controller.elapsed_total(),
            ))

            if idx >= total_count or self._stopped():
                continue

            quota_after = self._check_quota(processed_active)
            if quota_after:
                self.on_log(f"[保护] {quota_after}")
                stopped_by_quota = True
                break

            if (
                self.behavior.rest_enabled
                and self.behavior.rest_every_n > 0
                and processed_active % self.behavior.rest_every_n == 0
            ):
                rest_sec = self.behavior.sample_int(
                    self.behavior.rest_seconds_min, self.behavior.rest_seconds_max
                )
                if rest_sec > 0:
                    self.on_log(
                        f"[休息] 已连续完成 {processed_active} 节，模拟疲劳短休 {format_duration(rest_sec)}..."
                    )
                    ok, _ = self.controller.sleep_interruptible(
                        rest_sec,
                        ProgressEvent(
                            phase="resting",
                            phase_label="阶段防疲劳休息中",
                            current_unit=f"单元 {uno}",
                            current_section="模拟自然间歇休息",
                            completed_count=idx,
                            total_count=total_count,
                            succeeded=way2_succeed,
                            failed=way2_failed,
                            skipped=skipped,
                        ),
                    )
                    if not ok:
                        break
                    continue

            gap_sec = self.behavior.sample_int(
                self.behavior.section_gap_min, self.behavior.section_gap_max
            )
            if gap_sec > 0:
                self.on_log(f"[停顿] 节间切换缓冲 {gap_sec} 秒...")
                ok, _ = self.controller.sleep_interruptible(
                    gap_sec,
                    ProgressEvent(
                        phase="gap",
                        phase_label="节间切换缓冲中",
                        current_unit=f"单元 {uno}",
                        current_section="准备下一小节",
                        completed_count=idx,
                        total_count=total_count,
                        succeeded=way2_succeed,
                        failed=way2_failed,
                        skipped=skipped,
                    ),
                )
                if not ok:
                    break

        self.controller.emit(ProgressEvent(
            phase="done",
            phase_label="任务已结束",
            completed_count=total_count if not self._stopped() and not stopped_by_quota else processed_active + skipped,
            total_count=total_count,
            succeeded=way2_succeed,
            failed=way2_failed,
            skipped=skipped,
            total_elapsed=self.controller.elapsed_total(),
        ))

        return {
            "total": total_count,
            "processed": processed_active,
            "skipped": skipped,
            "way1_succeed": way1_succeed,
            "way1_failed": way1_failed,
            "way2_succeed": way2_succeed,
            "way2_failed": way2_failed,
            "errors": errors,
            "simulated_seconds": total_simulated_seconds,
            "stopped_by_quota": stopped_by_quota,
            "stopped_by_user": self._stopped(),
        }
