"""老师发布作业任务拟人化串行引擎: 支持课程「任务/作业」页签的自动拉取与拟人化串行完成。"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import welearn_common
import welearn_task_handlers
from ai_assistant import AIAssistantConfig
from behavior import (
    HumanBehaviorConfig,
    ProgressEvent,
    TaskController,
    format_cmi_time,
    format_duration,
    parse_cmi_seconds,
)
from welearn_accuracy import (
    AJAX_URL,
    build_sco_payload,
    handle_auto_commit_if_needed,
    resolve_sco_interactions,
    resubmit_on_swallowed_interactions,
    submit_sco_info_with_fallback,
    verify_sco_interactions_persisted,
)
from welearn_common import SessionExpiredError, WelearnError


def _default_log(msg: str) -> None:
    print(msg)


_response_ret_ok = welearn_common.response_ret_ok


class HomeworkTask:
    """老师发布作业任务(任务页签 TaskSco)严格串行拟人化完成控制器。

    核心原则:
    1. 严格逐项任务、逐道练习串行推进，绝不并发刷写
    2. 进入每条新作业前先模拟访问 TaskSco 页面，还原真实学生点开作业的访问轨迹
    3. 复用同一套 HumanBehaviorConfig(作答停留、保活心跳、节间缓冲、跨作业翻页停顿、阶段防疲劳休息、单次配额)
    4. 支持三种作业模式:
       - accuracy: 拟人读题停留 + 保活心跳 + 写入目标正确率与完成状态
       - combo: 先按目标时长在线学习与心跳保活，再提交目标正确率与完成状态
       - time: 仅对作业练习条目补录在线学习时长
    """

    def __init__(
        self,
        username: str,
        password: str,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        session: Optional[Any] = None,
        behavior: Optional[HumanBehaviorConfig] = None,
        controller: Optional[TaskController] = None,
        ai_config: Optional[AIAssistantConfig] = None,
    ):
        self.username = username
        self.password = password
        self.on_log = on_log or _default_log
        self.controller = controller or TaskController(stop_event=stop_event)
        self.stop_event = self.controller.stop_event
        self.session = session or welearn_common.new_session()
        self.behavior = behavior or HumanBehaviorConfig.from_preset("steady")
        self.ai_config = ai_config or AIAssistantConfig()
        self.cid = ""
        self.uid = ""
        self.classid = ""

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

    def fetch_tasks(self, cid: str, uid: str = "", classid: str = "") -> List[dict]:
        self.cid = str(cid)
        if uid and classid:
            self.uid, self.classid = str(uid), str(classid)
        elif not self.uid or not self.classid:
            self.uid, self.classid = welearn_common.get_course_ids(
                self.session, self.cid, stop_event=self.stop_event
            )
        return welearn_common.fetch_tasks(
            self.session,
            self.cid,
            self.uid,
            self.classid,
            stop_event=self.stop_event,
            on_log=self.on_log,
        )

    def fetch_task_items(self, task: dict) -> List[dict]:
        return welearn_common.fetch_task_items(
            self.session,
            str(task.get("cid") or self.cid),
            str(task.get("taskid") or ""),
            task_href=str(task.get("href") or ""),
            task_title=str(task.get("title") or ""),
            task_category=str(task.get("category") or ""),
            entry_url=str(task.get("entry_url") or ""),
            stop_event=self.stop_event,
            on_log=self.on_log,
        )

    def _post_ajax(self, data: dict, headers: dict):
        if not self.controller.wait_if_paused():
            raise WelearnError("已停止")
        resp = welearn_common.request_with_retry(
            self.session,
            "POST",
            AJAX_URL,
            data=data,
            headers=headers,
            stop_event=self.stop_event,
            on_log=self.on_log,
        )
        if welearn_common.is_session_expired_response(resp):
            raise SessionExpiredError("登录会话已过期，请重新登录")
        return resp

    def _sample_int_param(self, param: Any, default: int) -> int:
        if param is None:
            return default
        if isinstance(param, tuple):
            return self.behavior.sample_int(int(param[0]), int(param[1]))
        return int(param)

    def _check_quota(self, processed_active: int) -> Optional[str]:
        if self.behavior.max_sections_per_run > 0 and processed_active >= self.behavior.max_sections_per_run:
            return f"已达到单次任务条目上限({self.behavior.max_sections_per_run} 项)，拟人保护自动收尾"
        if self.behavior.max_minutes_per_run > 0:
            elapsed_min = self.controller.elapsed_total() / 60.0
            if elapsed_min >= self.behavior.max_minutes_per_run:
                return f"已达到单次最长运行时长上限({self.behavior.max_minutes_per_run} 分钟)，拟人保护自动收尾"
        return None

    def _collect_homework_queue(
        self,
        selected_tasks: List[dict],
        selected_items_map: Optional[Dict[str, List[str]]] = None,
        cached_items: Optional[Dict[str, List[dict]]] = None,
    ) -> Tuple[List[Tuple[dict, dict]], List[str]]:
        """按勾选的作业与子条目规划严格串行执行队列。"""
        queue: List[Tuple[dict, dict]] = []
        unsupported_titles: List[str] = []

        for task in selected_tasks:
            if self._stopped():
                break
            tid = str(task.get("_row_key") or task.get("taskid") or "")
            title = str(task.get("title") or f"作业 #{tid}")

            items: Optional[List[dict]] = None
            if cached_items and tid in cached_items:
                items = list(cached_items[tid])
            elif isinstance(task.get("items"), list):
                items = list(task["items"])

            if items is None:
                try:
                    items = self.fetch_task_items(task)
                except SessionExpiredError:
                    raise
                except WelearnError as e:
                    if self._stopped():
                        break
                    self.on_log(f"[警告] 读取作业「{title}」详情失败({e})，已跳过")
                    unsupported_titles.append(title)
                    continue

            wanted_scos = None
            if selected_items_map and tid in selected_items_map:
                wanted_scos = {str(v) for v in selected_items_map[tid]}
                if not wanted_scos or not items:
                    unsupported_titles.append(title)
                    self.on_log(f"[警告] 作业「{title}」找不到所选条目，请刷新后重选")
                    continue
            if not items:
                cat = str(task.get("category") or "")
                if cat in ("exam", "writing", "oral", "discuss", "attachment", "external"):
                    cat_label = welearn_common.TASK_CATEGORY_LABELS.get(cat, "扩展作业")
                    ext_complete = welearn_common.completion_state(task.get("completed")) is True
                    queue.append((
                        task,
                        {
                            "_extended": True,
                            "category": cat,
                            "id": f"EXT-{tid or title}",
                            "cid": str(task.get("cid") or self.cid),
                            "location": f"[{cat_label}] {title}",
                            "status": str(task.get("status") or ("已完成" if ext_complete else "未完成")),
                            "complete": ext_complete,
                            "iscomplete": "已完成" if ext_complete else "未完成",
                            "learntime": 0,
                        },
                    ))
                    continue
                self.on_log(
                    f"[跳过] 作业「{title}」无可用执行条目，已跳过"
                )
                unsupported_titles.append(title)
                continue

            found = set()
            task_entries: List[Tuple[dict, dict]] = []
            for item in items:
                scoid = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
                if not scoid or scoid in found or (wanted_scos is not None and scoid not in wanted_scos):
                    continue
                found.add(scoid)
                task_entries.append((task, item))
            if not found or (wanted_scos and found != wanted_scos):
                unsupported_titles.append(title)
                self.on_log(f"[警告] 作业「{title}」有无法匹配的条目，请刷新后核对")

            if self.behavior.order_mode == "shuffle_unit" and len(task_entries) > 1:
                random.shuffle(task_entries)
            queue.extend(task_entries)

        return queue, unsupported_titles

    def run(
        self,
        selected_tasks: List[dict],
        sub_mode: str = "accuracy",
        accuracy_param: Any = None,
        time_param: Any = None,
        selected_items_map: Optional[Dict[str, List[str]]] = None,
        cached_items: Optional[Dict[str, List[dict]]] = None,
        ai_config: Optional[AIAssistantConfig] = None,
        materials: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """严格串行完成勾选的老师作业条目(涵盖教材 SCORM 练习 + 6 类扩展作业)。"""
        if sub_mode not in ("accuracy", "time", "combo"):
            raise ValueError(f"不支持的作业执行模式: {sub_mode}")
        self.behavior.validate()

        active_ai_cfg = ai_config or self.ai_config
        if sub_mode in ("accuracy", "combo") and accuracy_param is None:
            accuracy_param = (85, 98)
        if sub_mode in ("time", "combo") and time_param is None:
            time_param = (45, 95)

        way1_succeed = way1_failed = 0
        way2_succeed = way2_failed = 0
        time_succeed = time_failed = 0
        extended_succeed = extended_failed = 0
        interactions_filled = interactions_empty = 0
        skipped = 0
        draft_only = 0
        skip_reasons: Dict[str, int] = {}

        def note_skip(reason: str) -> None:
            nonlocal skipped
            skipped += 1
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

        processed_active = 0
        total_simulated_seconds = 0
        stopped_by_quota = False
        errors: List[str] = []
        draft_paths: List[str] = []
        captcha_blocked: List[str] = []

        self.controller.emit(ProgressEvent(
            phase="loading",
            phase_label="正在整理老师作业队列...",
            detail=f"待展开 {len(selected_tasks)} 项作业任务",
        ))
        queue, unsupported_titles = self._collect_homework_queue(
            selected_tasks,
            selected_items_map=selected_items_map,
            cached_items=cached_items,
        )

        total_count = len(queue)
        if total_count == 0:
            self.on_log(
                "[提示] 当前勾选的作业中暂无可执行的练习条目，可点击右上角「刷新作业」或「网页打开」确认作业状态。"
            )
        else:
            mode_cn = {"accuracy": "作业完成+正确率", "time": "作业时长补录", "combo": "作业全流程(时长+完成)"}[sub_mode]
            self.on_log(
                f"[策略] 老师作业({mode_cn})共规划 {total_count} 道练习条目 | {self.behavior.summary_text()}"
            )

        prev_tid: Optional[str] = None
        visited_task_pages: set[str] = set()

        for idx, (task, item) in enumerate(queue, start=1):
            if self._stopped():
                self.on_log("[停止] 已收到停止指令，安全结束作业队列")
                break

            tid = str(task.get("taskid") or "")
            task_title = str(task.get("title") or f"作业 #{tid}")
            loc = str(item.get("location") or item.get("id") or "")
            scoid = str(item.get("id") or "")
            item_cid = str(item.get("cid") or task.get("cid") or self.cid)

            ok_counter = time_succeed if sub_mode == "time" else way2_succeed
            fail_counter = time_failed if sub_mode == "time" else way2_failed

            base_ev = ProgressEvent(
                phase="studying" if sub_mode in ("time", "combo") else "answering",
                phase_label="准备进入作业条目",
                current_unit=f"作业: {task_title}",
                current_section=loc,
                completed_count=idx - 1,
                total_count=total_count,
                succeeded=ok_counter,
                failed=fail_counter,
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

            if not welearn_common.is_open(item):
                note_skip("未开放")
                self.on_log(f"[跳过] 未开放作业条目: {task_title} / {loc}")
                continue
            is_complete = welearn_common.completion_state(item.get("complete", item.get("iscomplete")))
            if sub_mode in ("accuracy", "combo") and self.behavior.skip_completed and is_complete:
                note_skip("已完成")
                self.on_log(f"[跳过] 已完成作业条目: {task_title} / {loc} ({item.get('status', '')})")
                self.controller.emit(ProgressEvent(
                    phase="answering",
                    phase_label="跳过已完成作业条目",
                    current_unit=f"作业: {task_title}",
                    current_section=loc,
                    completed_count=idx,
                    total_count=total_count,
                    succeeded=ok_counter,
                    failed=fail_counter,
                    skipped=skipped,
                    total_elapsed=self.controller.elapsed_total(),
                ))
                continue

            # 跨作业切换时的自然翻页停顿
            if prev_tid is not None and prev_tid != tid and processed_active > 0:
                unit_wait = self.behavior.sample_int(
                    self.behavior.unit_gap_min, self.behavior.unit_gap_max
                )
                if unit_wait > 0:
                    self.on_log(f"[拟人] 切换至作业「{task_title}」，模拟打开作业列表停顿 {unit_wait} 秒...")
                    ok, _ = self.controller.sleep_interruptible(
                        unit_wait,
                        ProgressEvent(
                            phase="gap",
                            phase_label=f"切换作业「{task_title}」",
                            current_unit=f"作业: {task_title}",
                            current_section=loc,
                            completed_count=idx - 1,
                            total_count=total_count,
                            succeeded=ok_counter,
                            failed=fail_counter,
                            skipped=skipped,
                        ),
                    )
                    if not ok:
                        break
            prev_tid = tid

            # 扩展老师作业分支(独立试卷/主观写作/口语录音/讨论互评/附件上传/外链阅读)
            if item.get("_extended"):
                try:
                    ext_res = welearn_task_handlers.execute_extended_task(
                        session=self.session,
                        task=task,
                        cid=item_cid,
                        uid=self.uid,
                        classid=self.classid,
                        behavior=self.behavior,
                        controller=self.controller,
                        on_log=self.on_log,
                        ai_config=active_ai_cfg,
                        materials=materials,
                        idx=idx,
                        total_count=total_count,
                        succeeded=ok_counter,
                        failed=fail_counter,
                        skipped=skipped,
                    )
                    total_simulated_seconds += int(ext_res.get("elapsed", 0))
                    if ext_res.get("draft_path"):
                        draft_paths.append(str(ext_res["draft_path"]))
                    if ext_res.get("blocked_by_captcha") or str(ext_res.get("message", "")).startswith("触发强制人机校验"):
                        captcha_blocked.append(f"{task_title}: {ext_res.get('message', '')}")
                        note_skip("需要手动验证")
                        break
                    elif ext_res.get("skipped"):
                        note_skip("未执行")
                    elif ext_res.get("draft_only"):
                        draft_only += 1
                        processed_active += 1
                    elif ext_res.get("ok"):
                        extended_succeed += 1
                        if sub_mode == "time":
                            time_succeed += 1
                        else:
                            way1_succeed += 1
                            way2_succeed += 1
                        processed_active += 1
                    else:
                        if self._stopped():
                            self.on_log(f"[停止] 已中断扩展作业处理: {task_title}")
                            break
                        extended_failed += 1
                        if sub_mode == "time":
                            time_failed += 1
                        else:
                            way1_failed += 1
                            way2_failed += 1
                        processed_active += 1
                        errors.append(f"{task_title}: {ext_res.get('message', '执行未完成')}")
                except SessionExpiredError as e:
                    extended_failed += 1
                    if sub_mode == "time":
                        time_failed += 1
                    else:
                        way1_failed += 1
                        way2_failed += 1
                    processed_active += 1
                    errors.append(f"{task_title}: {e}")
                    self.on_log(f"[错误] {e}，已安全停止后续作业队列")
                    break
                except WelearnError as e:
                    if self._stopped():
                        self.on_log(f"[停止] 已中断扩展作业处理: {task_title}")
                        break
                    extended_failed += 1
                    if sub_mode == "time":
                        time_failed += 1
                    else:
                        way1_failed += 1
                        way2_failed += 1
                    processed_active += 1
                    errors.append(f"{task_title}: {e}")
                    self.on_log(f"[错误] 扩展作业处理失败，已跳过继续下一项: {task_title} ({e})")
                except Exception as e:
                    extended_failed += 1
                    if sub_mode == "time":
                        time_failed += 1
                    else:
                        way1_failed += 1
                        way2_failed += 1
                    processed_active += 1
                    errors.append(f"{task_title}: {e}")
                    self.on_log(f"[错误] 扩展作业异常，已跳过继续下一项: {task_title} ({e})")

                ok_counter = time_succeed if sub_mode == "time" else way2_succeed
                fail_counter = time_failed if sub_mode == "time" else way2_failed
                self.controller.emit(ProgressEvent(
                    phase="answering",
                    phase_label="已处理当前扩展作业",
                    current_unit=f"作业: {task_title}",
                    current_section=loc,
                    completed_count=idx,
                    total_count=total_count,
                    succeeded=ok_counter,
                    failed=fail_counter,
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
                gap_sec = self.behavior.sample_int(
                    self.behavior.section_gap_min, self.behavior.section_gap_max
                )
                if gap_sec > 0:
                    ok, _ = self.controller.sleep_interruptible(gap_sec)
                    if not ok:
                        break
                continue

            # 首次进入某个老师作业前，模拟打开一次 TaskSco 详情页以还原浏览器访问链路
            if tid and tid not in visited_task_pages:
                visited_task_pages.add(tid)
                try:
                    welearn_common.request_with_retry(
                        self.session,
                        "GET",
                        welearn_common.TASK_SCO_URL,
                        params={"taskid": tid},
                        headers={"Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={item_cid}"},
                        stop_event=self.stop_event,
                        on_log=self.on_log,
                    )
                except WelearnError:
                    if self._stopped():
                        break
                except Exception:
                    pass

            if tid:
                sco_headers = welearn_common.build_ajax_headers(
                    f"https://welearn.sflep.com/student/StudyCourse.aspx"
                    f"?tid={tid}&cid={item_cid}&classid={self.classid}&sco={scoid}"
                )
            else:
                sco_headers = welearn_common.build_ajax_headers(
                    f"https://welearn.sflep.com/Student/StudyCourse.aspx"
                    f"?cid={item_cid}&classid={self.classid}&sco={scoid}"
                )
            common_data = {"uid": self.uid, "cid": item_cid, "scoid": scoid}

            if sub_mode == "accuracy":
                dwell_seconds = self.behavior.sample_int(
                    self.behavior.answer_dwell_min, self.behavior.answer_dwell_max
                )
                crate = str(self._sample_int_param(accuracy_param, 92))
                self.on_log(
                    f"[作业] ({idx}/{total_count}) {task_title} / {loc} | 拟人作答停留 {dwell_seconds} 秒 | 目标正确率 {crate}%"
                )
            elif sub_mode == "combo":
                dwell_seconds = max(1, self._sample_int_param(time_param, 60))
                crate = str(self._sample_int_param(accuracy_param, 92))
                self.on_log(
                    f"[作业全流程] ({idx}/{total_count}) {task_title} / {loc} | 计划驻留 {dwell_seconds} 秒 | 目标正确率 {crate}%"
                )
            else:
                dwell_seconds = max(1, self._sample_int_param(time_param, 60))
                crate = ""
                self.on_log(
                    f"[作业时长] ({idx}/{total_count}) {task_title} / {loc} | 计划补录 {dwell_seconds} 秒"
                )

            item_skipped_early = False
            w1 = None
            try:
                orig_crate = ""
                orig_cstatus = "not_attempted"
                orig_progress = "0"
                total_time_raw = "0"
                session_time_raw = "0"
                existing_cmi: Optional[dict] = None
                existing_adl: Optional[dict] = None
                existing_cci: Optional[dict] = None
                existing_inter_info = ""
                existing_sec = parse_cmi_seconds(item.get("learntime", 0))
                timelimitsec = 0
                hb_extra: Dict[str, str] = {"endcaltime": "false"}
                need_hb = (sub_mode in ("time", "combo")) or (dwell_seconds >= self.behavior.heartbeat_min)

                def _capture_timelimit(resp: Any) -> None:
                    nonlocal timelimitsec
                    if timelimitsec <= 0:
                        tl_val = welearn_common.extract_startsco_timelimitsec(resp)
                        if tl_val > 0:
                            timelimitsec = tl_val
                            hb_extra["timelimitsec"] = str(timelimitsec)

                def _parse_cmi_from_response(resp: Any) -> None:
                    nonlocal orig_crate, orig_cstatus, orig_progress
                    nonlocal total_time_raw, session_time_raw, existing_sec
                    nonlocal existing_cmi, existing_adl, existing_cci, existing_inter_info
                    existing_cmi, existing_adl, existing_cci, existing_inter_info = (
                        welearn_common.read_sco_state(resp)
                    )
                    score_obj = existing_cmi.get("score")
                    if isinstance(score_obj, dict):
                        orig_crate = str(score_obj.get("scaled", ""))
                    orig_cstatus = str(existing_cmi.get("completion_status") or orig_cstatus)
                    orig_progress = str(existing_cmi.get("progress_measure") or orig_progress)
                    total_time_raw = str(existing_cmi.get("total_time") or existing_sec)
                    session_time_raw = str(existing_cmi.get("session_time") or "0")
                    existing_sec = max(existing_sec, parse_cmi_seconds(total_time_raw))

                if sub_mode == "time":
                    info_resp = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, sco_headers)
                    _capture_timelimit(info_resp)
                    if "学习数据不正确" in (getattr(info_resp, "text", "") or ""):
                        start_resp = self._post_ajax({**common_data, "tid": "-1", "action": "startsco160928"}, sco_headers)
                        _capture_timelimit(start_resp)
                        info_resp = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, sco_headers)
                        _capture_timelimit(info_resp)
                        if "学习数据不正确" in (getattr(info_resp, "text", "") or ""):
                            time_failed += 1
                            processed_active += 1
                            errors.append(f"{task_title}/{loc}: 学习数据初始化失败")
                            self.on_log(f"[错误] 作业条目学习数据初始化失败，已跳过: {loc}")
                            item_skipped_early = True

                    if not item_skipped_early:
                        _parse_cmi_from_response(info_resp)
                        if (
                            self.behavior.skip_sufficient_time
                            and existing_sec >= self.behavior.min_existing_seconds
                        ):
                            note_skip("时长达标")
                            item_skipped_early = True
                            self.on_log(
                                f"[跳过] 作业已有时长已达标({existing_sec}s >= {self.behavior.min_existing_seconds}s): "
                                f"{task_title} / {loc}"
                            )
                        else:
                            self._post_ajax(
                                {
                                    **common_data,
                                    **hb_extra,
                                    "action": "keepsco_with_getticket_with_updatecmitime",
                                    "session_time": session_time_raw,
                                    "total_time": total_time_raw,
                                },
                                sco_headers,
                            )
                else:
                    start_resp = self._post_ajax({**common_data, "tid": "-1", "action": "startsco160928"}, sco_headers)
                    _capture_timelimit(start_resp)
                    if need_hb or self.behavior.sync_interactions:
                        try:
                            info_resp = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, sco_headers)
                            _capture_timelimit(info_resp)
                            if "学习数据不正确" in (getattr(info_resp, "text", "") or ""):
                                start_resp2 = self._post_ajax({**common_data, "tid": "-1", "action": "startsco160928"}, sco_headers)
                                _capture_timelimit(start_resp2)
                                info_resp = self._post_ajax({**common_data, "action": "getscoinfo_v7"}, sco_headers)
                                _capture_timelimit(info_resp)
                            _parse_cmi_from_response(info_resp)
                            if need_hb:
                                self._post_ajax(
                                    {
                                        **common_data,
                                        **hb_extra,
                                        "action": "keepsco_with_getticket_with_updatecmitime",
                                        "session_time": session_time_raw,
                                        "total_time": total_time_raw,
                                    },
                                    sco_headers,
                                )
                        except SessionExpiredError:
                            raise
                        except WelearnError:
                            if self._stopped():
                                break
                        except Exception as hb_init_err:
                            self.on_log(f"[警告] 作业读取已有记录/保活初始化波动({hb_init_err})，继续执行")

                if item_skipped_early:
                    ok_counter = time_succeed if sub_mode == "time" else way2_succeed
                    fail_counter = time_failed if sub_mode == "time" else way2_failed
                    self.controller.emit(ProgressEvent(
                        phase="studying" if sub_mode in ("time", "combo") else "answering",
                        phase_label="已跳过当前作业条目",
                        current_unit=f"作业: {task_title}",
                        current_section=loc,
                        completed_count=idx,
                        total_count=total_count,
                        succeeded=ok_counter,
                        failed=fail_counter,
                        skipped=skipped,
                        total_elapsed=self.controller.elapsed_total(),
                    ))
                    continue

                actual_sec = 0
                if dwell_seconds > 0:
                    next_hb = self.behavior.sample_int(
                        self.behavior.heartbeat_min, self.behavior.heartbeat_max
                    )
                    hb_state = {"next": next_hb, "count": 0}

                    def _on_second(sec: int) -> None:
                        if need_hb and sec >= hb_state["next"]:
                            hb_state["count"] += 1
                            try:
                                hb_resp = self._post_ajax(
                                    {
                                        **common_data,
                                        **hb_extra,
                                        "action": "keepsco_with_getticket_with_updatecmitime",
                                        "session_time": format_cmi_time(sec, session_time_raw),
                                        "total_time": format_cmi_time(existing_sec + sec, total_time_raw),
                                    },
                                    sco_headers,
                                )
                                srv_sec = welearn_common.extract_sco_accepted_seconds(hb_resp)
                                srv_note = f" | 服务端确认 +{srv_sec}s" if srv_sec is not None else ""
                                self.on_log(
                                    f"[心跳] 作业「{loc}」已驻留 {sec}/{dwell_seconds} 秒 (第 {hb_state['count']} 次保活{srv_note})"
                                )
                            except SessionExpiredError:
                                raise
                            except Exception as hb_err:
                                self.on_log(f"[警告] 作业心跳波动({hb_err})，已忽略")
                            hb_state["next"] = sec + self.behavior.sample_int(
                                self.behavior.heartbeat_min, self.behavior.heartbeat_max
                            )

                    phase_name = "studying" if sub_mode in ("time", "combo") else "answering"
                    phase_label = (
                        "模拟完成老师作业中" if sub_mode == "accuracy"
                        else ("模拟作业学习与作答中" if sub_mode == "combo" else "模拟作业在线学习中")
                    )
                    detail_txt = (
                        f"目标正确率 {crate}%" if sub_mode == "accuracy"
                        else (f"停留 {dwell_seconds}s · 正确率 {crate}%" if sub_mode == "combo" else f"目标停留 {dwell_seconds}s")
                    )
                    ok, waited = self.controller.sleep_interruptible(
                        dwell_seconds,
                        ProgressEvent(
                            phase=phase_name,
                            phase_label=phase_label,
                            current_unit=f"作业: {task_title}",
                            current_section=loc,
                            completed_count=idx - 1,
                            total_count=total_count,
                            succeeded=ok_counter,
                            failed=fail_counter,
                            skipped=skipped,
                            detail=detail_txt,
                        ),
                        on_second=_on_second,
                    )
                    actual_sec = max(1, int(round(waited))) if waited > 0 else 0
                    total_simulated_seconds += actual_sec
                    if not ok:
                        if sub_mode == "time" and self.behavior.save_on_stop and actual_sec >= 5:
                            try:
                                # 停止状态下 stop_event 已置位，直接经 session.post 落盘已学进度
                                heartbeat = self.session.post(
                                    AJAX_URL,
                                    data={
                                        **common_data,
                                        **hb_extra,
                                        "action": "keepsco_with_getticket_with_updatecmitime",
                                        "session_time": format_cmi_time(actual_sec, session_time_raw),
                                        "total_time": format_cmi_time(existing_sec + actual_sec, total_time_raw),
                                    },
                                    headers=sco_headers,
                                )
                                saved = self.session.post(
                                    AJAX_URL,
                                    data={
                                        **common_data,
                                        "action": "savescoinfo160928",
                                        "crate": orig_crate,
                                        "cstatus": orig_cstatus,
                                        "status": "unknown",
                                        "progress": orig_progress,
                                        "trycount": "0",
                                        "endcaltime": "false",
                                    },
                                    headers=sco_headers,
                                )
                                if not all(welearn_common.response_ret_ok(r, allow_empty=True) for r in (heartbeat, saved)):
                                    raise WelearnError("服务器未确认停止时保存的结果")
                                self.on_log(f"[保护] 作业「{loc}」停止前已保存 {actual_sec} 秒学习时长")
                            except Exception as save_err:
                                self.on_log(f"[警告] 作业停止保存进度失败: {save_err}")
                        self.on_log(f"[停止] 已中断当前作业条目: {loc}")
                        break

                if sub_mode == "time":
                    if actual_sec > 0:
                        self._post_ajax(
                            {
                                **common_data,
                                **hb_extra,
                                "action": "keepsco_with_getticket_with_updatecmitime",
                                "session_time": format_cmi_time(actual_sec, session_time_raw),
                                "total_time": format_cmi_time(existing_sec + actual_sec, total_time_raw),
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
                    r_save = self._post_ajax(
                        {
                            **common_data,
                            "action": "savescoinfo160928",
                            "crate": orig_crate,
                            "cstatus": orig_cstatus,
                            "status": "unknown",
                            "progress": orig_progress,
                            "trycount": "0",
                            "endcaltime": "false",
                        },
                        sco_headers,
                    )
                    save_ok = _response_ret_ok(r_save, allow_empty=True)
                    if save_ok:
                        time_succeed += 1
                        self.on_log(f"[完成] 作业时长「{loc}」已补录并保存 {actual_sec} 秒")
                    else:
                        time_failed += 1
                        errors.append(f"{task_title}/{loc}: 保存时长返回失败")
                        self.on_log(f"[警告] 作业时长「{loc}」保存接口返回异常，请检查登录状态")
                    processed_active += 1
                else:
                    if sub_mode == "combo":
                        self._post_ajax(
                            {
                                **common_data,
                                **hb_extra,
                                "action": "keepsco_with_getticket_with_updatecmitime",
                                "session_time": format_cmi_time(actual_sec, session_time_raw),
                                "total_time": format_cmi_time(existing_sec + actual_sec, total_time_raw),
                            },
                            sco_headers,
                        )

                    jitter = self.behavior.sample_float(
                        self.behavior.request_jitter_min, self.behavior.request_jitter_max
                    )
                    if jitter > 0:
                        ok, _ = self.controller.sleep_interruptible(jitter * 0.7, allow_skip=False)
                        if not ok:
                            break

                    interactions_json, interaction_info, inter_status, inter_cnt = resolve_sco_interactions(
                        self.session,
                        item_cid,
                        scoid,
                        crate,
                        referer=sco_headers["Referer"],
                        enabled=self.behavior.sync_interactions,
                        existing_cmi=existing_cmi,
                        existing_inter_info=existing_inter_info,
                        stop_event=self.stop_event,
                        on_log=self.on_log,
                    )
                    submit_ts = str(int(time.time() * 1000))
                    payload = build_sco_payload(
                        crate=crate,
                        session_seconds=actual_sec,
                        total_seconds=existing_sec + actual_sec,
                        sync_time=self.behavior.sync_session_time,
                        interactions=interactions_json,
                        interaction_info=interaction_info,
                        existing_cmi=existing_cmi,
                        existing_adl=existing_adl,
                        existing_cci=existing_cci,
                        existing_interaction_info=existing_inter_info,
                        submit_time=submit_ts,
                    )
                    w1, w1_strategy, w1_detail = submit_sco_info_with_fallback(
                        self._post_ajax,
                        common_data,
                        payload,
                        sco_headers,
                        has_interactions=bool(interactions_json),
                        label=f"{task_title} / {loc}",
                        on_log=self.on_log,
                    )
                    persisted_ok: Optional[bool] = None
                    if w1 and inter_status == "fetched":
                        persisted_ok, w1_strategy, payload = resubmit_on_swallowed_interactions(
                            self._post_ajax,
                            common_data,
                            payload,
                            sco_headers,
                            used_strategy=w1_strategy,
                            expected_submit_time=submit_ts,
                            label=f"{task_title} / {loc}",
                            on_log=self.on_log,
                        )
                    way1_succeed += 1 if w1 else 0
                    way1_failed += 0 if w1 else 1
                    if w1:
                        if inter_status in ("fetched", "preserved") and persisted_ok is not False:
                            interactions_filled += 1
                        elif inter_status == "empty" or persisted_ok is False:
                            interactions_empty += 1
                    elif inter_status in ("fetched", "preserved"):
                        detail_msg = f"({w1_detail})" if w1_detail else ""
                        self.on_log(
                            f"[警告] 作业「{task_title} / {loc}」答题记录写入(方式1)未被服务器接收{detail_msg}，点开对应题目可能无答案显示！"
                        )

                    if jitter > 0:
                        ok, _ = self.controller.sleep_interruptible(jitter * 0.5, allow_skip=False)
                        if not ok:
                            break

                    save_params = {
                        "tid": "-1",
                        "progress": "100",
                        "crate": crate,
                        "status": "unknown",
                        "cstatus": "completed",
                        "trycount": "0",
                        "session_time": str(actual_sec),
                        "total_time": str(existing_sec + actual_sec),
                        "endcaltime": "false",
                    }
                    if not w1 and inter_status in ("fetched", "preserved"):
                        w2 = False
                        way2_failed += 1
                        self.on_log(
                            f"[保护] 作业「{task_title} / {loc}」因答题记录未能写入服务器，已跳过完成度标记(避免显示已完成却答案空白)"
                        )
                    else:
                        r2 = self._post_ajax(
                            {
                                **common_data,
                                **save_params,
                                "action": "savescoinfo160928",
                            },
                            sco_headers,
                        )
                        w2 = _response_ret_ok(r2)
                        if w2:
                            triggered, confirm_ok = handle_auto_commit_if_needed(
                                r2, self._post_ajax, common_data, payload, save_params, sco_headers,
                                label=f"{task_title} / {loc}", on_log=self.on_log,
                            )
                            if triggered and not confirm_ok:
                                w2 = False
                        way2_succeed += 1 if w2 else 0
                        way2_failed += 0 if w2 else 1
                        if not w2:
                            self.on_log(
                                f"[警告] 作业「{task_title} / {loc}」完成度提交(方式2)被拒({welearn_common.describe_server_rejection(r2)})"
                            )
                    processed_active += 1
                    if inter_status == "fetched":
                        inter_note = f"答题记录:{inter_cnt}题"
                    elif inter_status == "preserved":
                        inter_note = f"保留原记录:{inter_cnt}题"
                    elif inter_status == "empty":
                        inter_note = "答题记录:未提取到(点开可能空白)"
                    else:
                        inter_note = "答题记录:未同步"
                    self.on_log(
                        f"[交卷] 作业「{task_title} / {loc}」| 正确率 {crate:>3}% | 停留 {actual_sec}s | {inter_note} | "
                        f"方式1:{'成功' if w1 else '失败'} / 方式2:{'成功' if w2 else '失败'}"
                    )
            except SessionExpiredError as e:
                if sub_mode == "time":
                    time_failed += 1
                else:
                    way1_failed += int(w1 is None)
                    way2_failed += 1
                processed_active += 1
                errors.append(f"{task_title}/{loc}: {e}")
                self.on_log(f"[错误] {e}，已安全停止后续作业队列")
                break
            except WelearnError as e:
                if self._stopped():
                    self.on_log(f"[停止] 已中断作业处理: {loc}")
                    break
                if sub_mode == "time":
                    time_failed += 1
                else:
                    way1_failed += int(w1 is None)
                    way2_failed += 1
                processed_active += 1
                errors.append(f"{task_title}/{loc}: {e}")
                self.on_log(f"[错误] 作业条目处理失败，已跳过继续下一项: {loc} ({e})")
            except Exception as e:
                if sub_mode == "time":
                    time_failed += 1
                else:
                    way1_failed += int(w1 is None)
                    way2_failed += 1
                processed_active += 1
                errors.append(f"{task_title}/{loc}: {e}")
                self.on_log(f"[错误] 作业条目异常，已跳过继续下一项: {loc} ({e})")

            ok_counter = time_succeed if sub_mode == "time" else way2_succeed
            fail_counter = time_failed if sub_mode == "time" else way2_failed
            self.controller.emit(ProgressEvent(
                phase="answering" if sub_mode == "accuracy" else "studying",
                phase_label="已完成当前作业条目",
                current_unit=f"作业: {task_title}",
                current_section=loc,
                completed_count=idx,
                total_count=total_count,
                succeeded=ok_counter,
                failed=fail_counter,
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
                        f"[休息] 已连续完成 {processed_active} 项作业练习，防疲劳短休 {format_duration(rest_sec)}..."
                    )
                    ok, _ = self.controller.sleep_interruptible(
                        rest_sec,
                        ProgressEvent(
                            phase="resting",
                            phase_label="阶段防疲劳休息中",
                            current_unit=f"作业: {task_title}",
                            current_section="模拟自然间歇休息",
                            completed_count=idx,
                            total_count=total_count,
                            succeeded=ok_counter,
                            failed=fail_counter,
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
                self.on_log(f"[停顿] 作业条目切换缓冲 {gap_sec} 秒...")
                ok, _ = self.controller.sleep_interruptible(
                    gap_sec,
                    ProgressEvent(
                        phase="gap",
                        phase_label="作业条目切换缓冲中",
                        current_unit=f"作业: {task_title}",
                        current_section="准备下一练习条目",
                        completed_count=idx,
                        total_count=total_count,
                        succeeded=ok_counter,
                        failed=fail_counter,
                        skipped=skipped,
                    ),
                )
                if not ok:
                    break

        if (
            processed_active == 0
            and skipped > 0 and skip_reasons.get("已完成") == skipped
            and not self._stopped()
            and sub_mode in ("accuracy", "combo")
            and self.behavior.skip_completed
        ):
            self.on_log(
                "[提示] 所选作业条目均处于已完成状态已被跳过；如需重刷低分条目，请在「拟人策略」页关闭「刷完成度时自动跳过已完成小节」。"
            )
        elif (
            processed_active == 0
            and skipped > 0 and skip_reasons.get("时长达标") == skipped
            and not self._stopped()
            and sub_mode == "time"
            and self.behavior.skip_sufficient_time
        ):
            self.on_log(
                "[提示] 所选作业条目已有时长均已达到跳过阈值；如需继续补录时长，请在「拟人策略」页调高阈值或关闭「已有时长达标时自动跳过」。"
            )

        ok_final = time_succeed if sub_mode == "time" else way2_succeed
        fail_final = time_failed if sub_mode == "time" else way2_failed
        self.controller.emit(ProgressEvent(
            phase="done",
            phase_label="老师作业任务已结束",
            completed_count=processed_active + skipped,
            total_count=total_count,
            succeeded=ok_final,
            failed=fail_final,
            skipped=skipped,
            total_elapsed=self.controller.elapsed_total(),
        ))

        return {
            "kind": "homework",
            "sub_mode": sub_mode,
            "total": total_count,
            "processed": processed_active,
            "skipped": skipped,
            "skip_reasons": skip_reasons,
            "draft_only": draft_only,
            "succeed": time_succeed if sub_mode == "time" else way2_succeed,
            "failed": time_failed if sub_mode == "time" else way2_failed,
            "way1_succeed": way1_succeed,
            "way1_failed": way1_failed,
            "partial_failure": way1_failed > 0 and way2_succeed > 0,
            "way2_succeed": way2_succeed,
            "way2_failed": way2_failed,
            "extended_succeed": extended_succeed,
            "extended_failed": extended_failed,
            "interactions_filled": interactions_filled,
            "interactions_empty": interactions_empty,
            "draft_paths": draft_paths,
            "captcha_blocked": captcha_blocked,
            "unsupported_tasks": unsupported_titles,
            "errors": errors,
            "simulated_seconds": total_simulated_seconds,
            "learned_seconds": total_simulated_seconds,
            "stopped_by_quota": stopped_by_quota,
            "stopped_by_user": self._stopped(),
        }
