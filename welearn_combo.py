"""拟人全流程任务引擎: 先按真实节奏在线学习并上报心跳时长，再自然提交对应正确率与完成状态。"""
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
from welearn_accuracy import AJAX_URL, build_sco_payload
from welearn_common import SessionExpiredError, WelearnError


def _default_log(msg: str) -> None:
    print(msg)


class ComboTask:
    """拟人全流程(学习时长 + 完成度正确率一体化)串行控制器，内置单节异常容错。"""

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
        return welearn_common.fetch_sections(
            self.session, self.cid, self.uid, unit_index - 1, self.classid, stop_event=self.stop_event
        )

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

    def _sample(self, param) -> int:
        if isinstance(param, tuple):
            return self.behavior.sample_int(int(param[0]), int(param[1]))
        return int(param)

    def _check_quota(self, processed_active: int) -> Optional[str]:
        if self.behavior.max_sections_per_run > 0 and processed_active >= self.behavior.max_sections_per_run:
            return f"已达到单次任务小节上限({self.behavior.max_sections_per_run} 节)，拟人保护自动收尾"
        if self.behavior.max_minutes_per_run > 0:
            elapsed_min = self.controller.elapsed_total() / 60.0
            if elapsed_min >= self.behavior.max_minutes_per_run:
                return f"已达到单次最长运行时长上限({self.behavior.max_minutes_per_run} 分钟)，拟人保护自动收尾"
        return None

    def run(self, units, accuracy_param, time_param, sections=None) -> Dict[str, Any]:
        """先按 time_param 拟人停留学习与保活心跳，再提交 accuracy_param 完成度与正确率。"""
        all_units, unit_list, section_map = welearn_common.normalize_targets(units, sections)
        self.behavior.validate()

        info_headers = {
            "Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={self.cid}",
        }
        indices = list(range(0, len(self.units))) if all_units else [u - 1 for u in (unit_list or [])]
        queue: List[Tuple[int, dict]] = []
        for unit_idx in indices:
            if self._stopped():
                break
            resp = welearn_common.request_with_retry(
                self.session,
                "GET",
                f"https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves&cid={self.cid}&uid={self.uid}&unitidx={unit_idx}&classid={self.classid}",
                headers=info_headers,
                stop_event=self.stop_event,
                on_log=self.on_log,
            )
            if welearn_common.is_session_expired_response(resp):
                raise SessionExpiredError("登录会话已过期，请重新登录")
            if "异常" in resp.text or "出错了" in resp.text:
                self.on_log(f"[警告] 单元 {unit_idx + 1} 不可用，已跳过")
                continue
            try:
                info_list = resp.json()["info"]
            except Exception as e:
                self.on_log(f"[警告] 单元 {unit_idx + 1} 小节数据异常({e})，已跳过")
                continue
            wanted = section_map.get(unit_idx + 1) if section_map else None
            unit_items: List[Tuple[int, dict]] = []
            for no, ch in enumerate(info_list, start=1):
                if wanted and no not in wanted:
                    continue
                unit_items.append((unit_idx + 1, ch))
            if self.behavior.order_mode == "shuffle_unit" and len(unit_items) > 1:
                random.shuffle(unit_items)
            queue.extend(unit_items)

        total_count = len(queue)
        way1_succeed = way1_failed = 0
        way2_succeed = way2_failed = 0
        skipped = 0
        processed_active = 0
        total_learned_seconds = 0
        stopped_by_quota = False
        errors: List[str] = []

        if total_count > 0:
            self.on_log(
                f"[策略] 拟人全流程共规划 {total_count} 节(先学习保活再交卷) | {self.behavior.summary_text()}"
            )

        prev_uno: Optional[int] = None
        for idx, (uno, chapter) in enumerate(queue, start=1):
            if self._stopped():
                break

            loc = str(chapter.get("location", ""))
            base_ev = ProgressEvent(
                phase="studying",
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

            if str(chapter.get("isvisible", "true")).lower() == "false":
                skipped += 1
                self.on_log(f"[跳过] 未开放小节: {loc}")
                continue

            is_incomplete = "未" in str(chapter.get("iscomplete", "未"))
            if self.behavior.skip_completed and not is_incomplete:
                skipped += 1
                self.on_log(f"[跳过] 已完成小节: {loc}")
                continue

            if prev_uno is not None and prev_uno != uno and processed_active > 0:
                unit_wait = self.behavior.sample_int(
                    self.behavior.unit_gap_min, self.behavior.unit_gap_max
                )
                if unit_wait > 0:
                    self.on_log(f"[拟人] 切换至单元 {uno}，翻页停留 {unit_wait} 秒...")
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

            crate = str(self._sample(accuracy_param))
            study_sec = max(1, self._sample(time_param))
            sco_headers = {
                "Referer": f"https://welearn.sflep.com/student/StudyCourse.aspx?cid={self.cid}&classid={self.classid}&sco={chapter['id']}"
            }
            common_data = {"uid": self.uid, "cid": self.cid, "scoid": chapter["id"]}

            self.on_log(
                f"[全流程] ({idx}/{total_count}) {loc} | 计划驻留 {study_sec} 秒 | 目标正确率 {crate}%"
            )

            try:
                start_resp = self._post_ajax({**common_data, "action": "startsco160928"}, sco_headers)
                if welearn_common.is_session_expired_response(start_resp):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                info_resp = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, sco_headers)
                if welearn_common.is_session_expired_response(info_resp):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                total_time_raw = "0"
                session_time_raw = "0"
                try:
                    comment = info_resp.json().get("comment", "")
                    if "cmi" in comment:
                        cmi = json.loads(comment)["cmi"]
                        total_time_raw = str(cmi.get("total_time", "0"))
                        session_time_raw = str(cmi.get("session_time", "0"))
                except Exception:
                    pass

                base_total_sec = max(
                    parse_cmi_seconds(total_time_raw),
                    parse_cmi_seconds(chapter.get("learntime", 0)),
                )

                self._post_ajax(
                    {
                        **common_data,
                        "action": "keepsco_with_getticket_with_updatecmitime",
                        "session_time": session_time_raw,
                        "total_time": total_time_raw,
                    },
                    sco_headers,
                )

                next_hb = self.behavior.sample_int(
                    self.behavior.heartbeat_min, self.behavior.heartbeat_max
                )
                hb_state = {"next": next_hb, "count": 0}

                def _on_second(sec: int) -> None:
                    if sec >= hb_state["next"]:
                        hb_state["count"] += 1
                        try:
                            self._post_ajax(
                                {
                                    **common_data,
                                    "action": "keepsco_with_getticket_with_updatecmitime",
                                    "session_time": format_cmi_time(sec, session_time_raw),
                                    "total_time": format_cmi_time(base_total_sec + sec, total_time_raw),
                                },
                                sco_headers,
                            )
                            self.on_log(
                                f"[心跳] {loc} 已驻留 {sec}/{study_sec} 秒 (第 {hb_state['count']} 次保活)"
                            )
                        except Exception as hb_err:
                            self.on_log(f"[警告] {loc} 心跳波动({hb_err})，继续学习")
                        hb_state["next"] = sec + self.behavior.sample_int(
                            self.behavior.heartbeat_min, self.behavior.heartbeat_max
                        )

                ok, waited = self.controller.sleep_interruptible(
                    study_sec,
                    ProgressEvent(
                        phase="studying",
                        phase_label="模拟在线学习与作答中",
                        current_unit=f"单元 {uno}",
                        current_section=loc,
                        completed_count=idx - 1,
                        total_count=total_count,
                        succeeded=way2_succeed,
                        failed=way2_failed,
                        skipped=skipped,
                        detail=f"目标停留 {study_sec}s · 正确率 {crate}%",
                    ),
                    on_second=_on_second,
                )
                actual_sec = max(1, int(round(waited))) if waited > 0 else 0
                total_learned_seconds += actual_sec
                if not ok:
                    self.on_log(f"[停止] 已中断全流程小节: {loc}")
                    break

                self._post_ajax(
                    {
                        **common_data,
                        "action": "keepsco_with_getticket_with_updatecmitime",
                        "session_time": format_cmi_time(actual_sec, session_time_raw),
                        "total_time": format_cmi_time(base_total_sec + actual_sec, total_time_raw),
                    },
                    sco_headers,
                )

                jitter = self.behavior.sample_float(
                    self.behavior.request_jitter_min, self.behavior.request_jitter_max
                )
                if jitter > 0:
                    ok, _ = self.controller.sleep_interruptible(jitter * 0.6, allow_skip=False)
                    if not ok:
                        break

                payload = build_sco_payload(
                    crate=crate,
                    session_seconds=actual_sec,
                    total_seconds=base_total_sec + actual_sec,
                    sync_time=self.behavior.sync_session_time,
                )
                r1 = self._post_ajax(
                    {
                        **common_data,
                        "action": "setscoinfo",
                        "data": payload,
                        "isend": "False",
                    },
                    sco_headers,
                )
                if welearn_common.is_session_expired_response(r1):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                w1 = welearn_common.response_ret_ok(r1)
                way1_succeed += 1 if w1 else 0
                way1_failed += 0 if w1 else 1

                r2 = self._post_ajax(
                    {
                        **common_data,
                        "action": "savescoinfo160928",
                        "progress": "100",
                        "crate": crate,
                        "status": "unknown",
                        "cstatus": "completed",
                        "trycount": "0",
                    },
                    sco_headers,
                )
                if welearn_common.is_session_expired_response(r2):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                w2 = welearn_common.response_ret_ok(r2)
                way2_succeed += 1 if w2 else 0
                way2_failed += 0 if w2 else 1
                processed_active += 1

                self.on_log(
                    f"[交卷] {loc} | 时长 {actual_sec}s | 正确率 {crate:>3}% | "
                    f"方式1:{'成功' if w1 else '失败'} / 方式2:{'成功' if w2 else '失败'}"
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
                    self.on_log(f"[停止] 已中断全流程小节: {loc}")
                    break
                way1_failed += 1
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] 全流程小节失败，已跳过继续下一节: {loc} ({e})")
            except Exception as e:
                way1_failed += 1
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] 全流程小节异常，已跳过继续下一节: {loc} ({e})")

            self.controller.emit(ProgressEvent(
                phase="studying",
                phase_label="小节全流程完成",
                current_unit=f"单元 {uno}",
                current_section=loc,
                completed_count=idx,
                total_count=total_count,
                succeeded=way2_succeed,
                failed=way2_failed,
                skipped=skipped,
                total_elapsed=self.controller.elapsed_total(),
            ))

            if self._stopped() or idx >= total_count:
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
                        f"[休息] 已连续完成 {processed_active} 节，防疲劳短休 {format_duration(rest_sec)}..."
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
            phase_label="全流程任务已结束",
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
            "learned_seconds": total_learned_seconds,
            "stopped_by_quota": stopped_by_quota,
            "stopped_by_user": self._stopped(),
        }
