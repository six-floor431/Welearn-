"""拟人化学习时长任务引擎: 严格单通道串行学习、抖动心跳增量上报、单节网络容错与阶段休息。"""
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


def _default_log(msg: str) -> None:
    print(msg)


class TimeTask:
    """刷学习时长任务控制器(严格单通道串行 + 抖动心跳 + 单节异常隔离)。"""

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

    def _sample_learning_time(self, target_time) -> int:
        if isinstance(target_time, int):
            return max(1, target_time)
        return max(1, self.behavior.sample_int(int(target_time[0]), int(target_time[1])))

    def _check_quota(self, processed_active: int) -> Optional[str]:
        if self.behavior.max_sections_per_run > 0 and processed_active >= self.behavior.max_sections_per_run:
            return f"已达到单次任务小节上限({self.behavior.max_sections_per_run} 节)，拟人保护自动收尾"
        if self.behavior.max_minutes_per_run > 0:
            elapsed_min = self.controller.elapsed_total() / 60.0
            if elapsed_min >= self.behavior.max_minutes_per_run:
                return f"已达到单次最长运行时长上限({self.behavior.max_minutes_per_run} 分钟)，拟人保护自动收尾"
        return None

    def _collect_chapters(
        self,
        all_units: bool,
        unit_list: Optional[List[int]],
        section_map: Optional[Dict[int, List[int]]],
    ) -> List[Tuple[int, dict]]:
        indices = list(range(0, len(self.units))) if all_units else [u - 1 for u in (unit_list or [])]
        queue: List[Tuple[int, dict]] = []
        for unit in indices:
            if self._stopped():
                break
            response = welearn_common.request_with_retry(
                self.session,
                "GET",
                f"https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves&cid={self.cid}&uid={self.uid}&unitidx={unit}&classid={self.classid}",
                headers={"Referer": "https://welearn.sflep.com/student/course_info.aspx?cid=" + self.cid},
                stop_event=self.stop_event,
                on_log=self.on_log,
            )
            if welearn_common.is_session_expired_response(response):
                raise SessionExpiredError("登录会话已过期，请重新登录")
            if "异常" in response.text or "出错了" in response.text:
                self.on_log(f"[警告] 单元 {unit + 1} 不可用，已跳过")
                continue
            try:
                info_list = response.json()["info"]
            except Exception as e:
                self.on_log(f"[警告] 单元 {unit + 1} 小节数据异常({e})，已跳过")
                continue
            wanted = section_map.get(unit + 1) if section_map else None
            unit_items: List[Tuple[int, dict]] = []
            for no, chapter in enumerate(info_list, start=1):
                if wanted and no not in wanted:
                    continue
                unit_items.append((unit + 1, chapter))
            if self.behavior.order_mode == "shuffle_unit" and len(unit_items) > 1:
                random.shuffle(unit_items)
            queue.extend(unit_items)
        return queue

    def run(self, units, param, sections=None) -> Dict[str, Any]:
        """严格串行逐节模拟学习时长，支持暂停/继续、抖动心跳增量推进与单节异常容错。"""
        all_units, unit_list, section_map = welearn_common.normalize_targets(units, sections)
        self.behavior.validate()

        errors: List[str] = []
        succeed = 0
        skipped = 0
        processed_active = 0
        total_learned_seconds = 0
        stopped_by_quota = False

        self.controller.emit(ProgressEvent(
            phase="loading",
            phase_label="正在整理学习队列...",
            detail="拉取目标章节列表",
        ))
        queue = self._collect_chapters(all_units, unit_list, section_map)
        total_count = len(queue)

        if total_count > 0:
            self.on_log(
                f"[策略] 共规划 {total_count} 个小节(严格单通道串行) | {self.behavior.summary_text()}"
            )

        prev_uno: Optional[int] = None
        for idx, (uno, chapter) in enumerate(queue, start=1):
            if self._stopped():
                self.on_log("[停止] 已收到停止指令，退出时长学习队列")
                break

            loc = str(chapter.get("location", ""))
            base_ev = ProgressEvent(
                phase="studying",
                phase_label="准备学习章节",
                current_unit=f"单元 {uno}",
                current_section=loc,
                completed_count=idx - 1,
                total_count=total_count,
                succeeded=succeed,
                failed=len(errors),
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

            existing_sec = parse_cmi_seconds(chapter.get("learntime", 0))
            if self.behavior.skip_sufficient_time and existing_sec >= self.behavior.min_existing_seconds:
                skipped += 1
                self.on_log(
                    f"[跳过] 已学时长达标({existing_sec}s >= {self.behavior.min_existing_seconds}s): {loc}"
                )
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
                            succeeded=succeed,
                            failed=len(errors),
                            skipped=skipped,
                        ),
                    )
                    if not ok:
                        break
            prev_uno = uno

            learning_time = self._sample_learning_time(param)
            try:
                ok_item, learned = self._study_one_chapter(
                    uno=uno,
                    idx=idx,
                    total_count=total_count,
                    chapter=chapter,
                    learning_time=learning_time,
                    succeed=succeed,
                    failed=len(errors),
                    skipped=skipped,
                    errors=errors,
                )
            except SessionExpiredError as e:
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] {e}，已安全停止后续时长队列")
                break
            total_learned_seconds += learned
            if ok_item:
                succeed += 1
                processed_active += 1
            elif not self._stopped():
                processed_active += 1

            self.controller.emit(ProgressEvent(
                phase="studying",
                phase_label="小节学习完成",
                current_unit=f"单元 {uno}",
                current_section=loc,
                completed_count=idx,
                total_count=total_count,
                succeeded=succeed,
                failed=len(errors),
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
                and processed_active > 0
                and processed_active % self.behavior.rest_every_n == 0
            ):
                rest_sec = self.behavior.sample_int(
                    self.behavior.rest_seconds_min, self.behavior.rest_seconds_max
                )
                if rest_sec > 0:
                    self.on_log(
                        f"[休息] 已连续学习 {processed_active} 节，模拟防疲劳短休 {format_duration(rest_sec)}..."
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
                            succeeded=succeed,
                            failed=len(errors),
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
                        succeeded=succeed,
                        failed=len(errors),
                        skipped=skipped,
                    ),
                )
                if not ok:
                    break

        self.controller.emit(ProgressEvent(
            phase="done",
            phase_label="时长任务已结束",
            completed_count=total_count if not self._stopped() and not stopped_by_quota else succeed + len(errors) + skipped,
            total_count=total_count,
            succeeded=succeed,
            failed=len(errors),
            skipped=skipped,
            total_elapsed=self.controller.elapsed_total(),
        ))

        return {
            "total": total_count,
            "processed": processed_active,
            "succeed": succeed,
            "failed": len(errors),
            "skipped": skipped,
            "errors": list(errors),
            "learned_seconds": total_learned_seconds,
            "stopped_by_quota": stopped_by_quota,
            "stopped_by_user": self._stopped(),
        }

    def _study_one_chapter(
        self,
        uno: int,
        idx: int,
        total_count: int,
        chapter: Dict[str, Any],
        learning_time: int,
        succeed: int,
        failed: int,
        skipped: int,
        errors: List[str],
    ) -> Tuple[bool, int]:
        loc = str(chapter.get("location", ""))
        self.on_log(
            f"[学习] ({idx}/{total_count}) {loc} | 已学 {chapter.get('learntime', 0)} | 本次目标 {learning_time} 秒"
        )

        common_headers = {
            "Referer": f"https://welearn.sflep.com/student/StudyCourse.aspx?cid={self.cid}&classid={self.classid}&sco={chapter['id']}"
        }
        common_data = {"uid": self.uid, "cid": self.cid, "scoid": chapter["id"]}

        try:
            jitter = self.behavior.sample_float(
                self.behavior.request_jitter_min, self.behavior.request_jitter_max
            )
            if jitter > 0:
                ok, _ = self.controller.sleep_interruptible(jitter, allow_skip=False)
                if not ok:
                    return False, 0

            response = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, common_headers)
            if welearn_common.is_session_expired_response(response):
                raise SessionExpiredError("登录会话已过期，请重新登录")

            if "学习数据不正确" in response.text:
                if jitter > 0:
                    ok, _ = self.controller.sleep_interruptible(jitter, allow_skip=False)
                    if not ok:
                        return False, 0
                self._post_ajax({**common_data, "action": "startsco160928"}, common_headers)
                response = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, common_headers)
                if welearn_common.is_session_expired_response(response):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                if "学习数据不正确" in response.text:
                    self.on_log(f"[错误] 章节数据初始化失败: {loc}")
                    errors.append(loc)
                    return False, 0

            try:
                return_json = response.json().get("comment", "")
            except Exception:
                return_json = ""
            crate = ""
            cstatus = "not_attempted"
            progress = "0"
            total_time_raw = "0"
            session_time_raw = "0"
            if isinstance(return_json, str) and "cmi" in return_json:
                try:
                    cmi = json.loads(return_json).get("cmi") or {}
                    if isinstance(cmi, dict):
                        score_obj = cmi.get("score")
                        if isinstance(score_obj, dict):
                            crate = str(score_obj.get("scaled", ""))
                        cstatus = str(cmi.get("completion_status", cstatus))
                        progress = str(cmi.get("progress_measure", progress))
                        total_time_raw = str(cmi.get("total_time", "0"))
                        session_time_raw = str(cmi.get("session_time", "0"))
                except Exception:
                    pass

            base_total_sec = parse_cmi_seconds(total_time_raw)

            if jitter > 0:
                ok, _ = self.controller.sleep_interruptible(jitter, allow_skip=False)
                if not ok:
                    return False, 0

            self._post_ajax(
                {
                    **common_data,
                    "action": "keepsco_with_getticket_with_updatecmitime",
                    "session_time": session_time_raw,
                    "total_time": total_time_raw,
                },
                common_headers,
            )

            next_hb = self.behavior.sample_int(
                self.behavior.heartbeat_min, self.behavior.heartbeat_max
            )
            hb_state = {"next": next_hb, "count": 0}

            def _on_second(sec: int) -> None:
                if sec >= hb_state["next"]:
                    hb_state["count"] += 1
                    ses_val = format_cmi_time(sec, session_time_raw)
                    tot_val = format_cmi_time(base_total_sec + sec, total_time_raw)
                    try:
                        self._post_ajax(
                            {
                                **common_data,
                                "action": "keepsco_with_getticket_with_updatecmitime",
                                "session_time": ses_val,
                                "total_time": tot_val,
                            },
                            common_headers,
                        )
                        self.on_log(
                            f"[心跳] {loc} 已驻留 {sec}/{learning_time} 秒 (第 {hb_state['count']} 次保活)"
                        )
                    except Exception as hb_err:
                        self.on_log(f"[警告] {loc} 心跳波动({hb_err})，将继续学习")
                    hb_state["next"] = sec + self.behavior.sample_int(
                        self.behavior.heartbeat_min, self.behavior.heartbeat_max
                    )

            ok, waited = self.controller.sleep_interruptible(
                learning_time,
                ProgressEvent(
                    phase="studying",
                    phase_label="模拟在线学习中",
                    current_unit=f"单元 {uno}",
                    current_section=loc,
                    completed_count=idx - 1,
                    total_count=total_count,
                    succeeded=succeed,
                    failed=failed,
                    skipped=skipped,
                    detail=f"目标停留 {learning_time} 秒",
                ),
                on_second=_on_second,
            )
            actual_sec = int(round(waited))

            if not ok:
                if self.behavior.save_on_stop and actual_sec >= 5:
                    try:
                        self.session.post(
                            AJAX_URL,
                            data={
                                **common_data,
                                "action": "keepsco_with_getticket_with_updatecmitime",
                                "session_time": format_cmi_time(actual_sec, session_time_raw),
                                "total_time": format_cmi_time(base_total_sec + actual_sec, total_time_raw),
                            },
                            headers=common_headers,
                        )
                        self.session.post(
                            AJAX_URL,
                            data={
                                **common_data,
                                "action": "savescoinfo160928",
                                "crate": crate,
                                "cstatus": cstatus,
                                "status": "unknown",
                                "progress": progress,
                                "trycount": "0",
                            },
                            headers=common_headers,
                        )
                        self.on_log(f"[收尾] 已保存当前已学 {actual_sec} 秒进度: {loc}")
                    except Exception as save_err:
                        self.on_log(f"[警告] 停止时保存进度失败: {save_err}")
                else:
                    self.on_log(f"[停止] 已中断当前小节学习: {loc}")
                return False, actual_sec

            if actual_sec > 0:
                self._post_ajax(
                    {
                        **common_data,
                        "action": "keepsco_with_getticket_with_updatecmitime",
                        "session_time": format_cmi_time(actual_sec, session_time_raw),
                        "total_time": format_cmi_time(base_total_sec + actual_sec, total_time_raw),
                    },
                    common_headers,
                )

            if jitter > 0:
                self.controller.sleep_interruptible(jitter * 0.6, allow_skip=False)

            save_resp = self._post_ajax(
                {
                    **common_data,
                    "action": "savescoinfo160928",
                    "crate": crate,
                    "cstatus": cstatus,
                    "status": "unknown",
                    "progress": progress,
                    "trycount": "0",
                },
                common_headers,
            )
            if welearn_common.is_session_expired_response(save_resp):
                raise SessionExpiredError("登录会话已过期，请重新登录")
            if not welearn_common.response_ret_ok(save_resp, allow_empty=True):
                self.on_log(f"[错误] 章节时长保存失败(服务端拒绝): {loc}")
                errors.append(loc)
                return False, actual_sec
            self.on_log(f"[完成] {loc} | 本次有效记录 {actual_sec} 秒")
            return True, actual_sec
        except SessionExpiredError:
            raise
        except WelearnError as e:
            if self._stopped():
                self.on_log(f"[停止] 已中断当前小节: {loc}")
                return False, 0
            self.on_log(f"[错误] 章节学习失败，已跳过继续下一节: {loc} ({e})")
            errors.append(loc)
            return False, 0
        except Exception as e:
            self.on_log(f"[错误] 章节学习异常，已跳过继续下一节: {loc} ({e})")
            errors.append(loc)
            return False, 0
