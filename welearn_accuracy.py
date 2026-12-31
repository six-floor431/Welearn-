"""拟人化完成度与正确率任务引擎: 严格串行逐节执行，支持真实作答停留、保活心跳、单节容错与配额保护。"""
from __future__ import annotations

import json
import threading
import time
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
    existing_cmi: Optional[dict] = None,
    existing_adl: Optional[dict] = None,
    existing_cci: Optional[dict] = None,
    existing_interaction_info: str = "",
    submit_time: Optional[str] = None,
) -> str:
    """构造完成度提交报文; 同步写入真实停留秒数、raw 分数、答题交互明细，并无损保留服务端已有记录。"""
    prev_cmi = dict(existing_cmi) if isinstance(existing_cmi, dict) else {}
    prev_interactions = prev_cmi.get("interactions")
    if not isinstance(prev_interactions, list):
        prev_interactions = []

    if interactions:
        final_interactions = list(interactions)
        final_inter_info = interaction_info or ""
    elif prev_interactions:
        final_interactions = list(prev_interactions)
        final_inter_info = existing_interaction_info or interaction_info or ""
    else:
        final_interactions = []
        final_inter_info = interaction_info or existing_interaction_info or ""

    raw_score = str(crate) if sync_time else "100"
    ses_str = str(max(0, int(session_seconds))) if sync_time else "0"
    tot_str = str(max(0, int(total_seconds))) if sync_time else "0"

    try:
        numeric_score = float(str(crate).strip())
    except Exception:
        numeric_score = None
    success_status = str(prev_cmi.get("success_status") or "unknown")
    if final_interactions and numeric_score is not None:
        success_status = "passed" if numeric_score >= 60 else "failed"

    cmi_obj: Dict[str, Any] = dict(prev_cmi)
    cmi_obj.update({
        "completion_status": "completed",
        "interactions": final_interactions,
        "launch_data": str(prev_cmi.get("launch_data") or ""),
        "location": str(prev_cmi.get("location") or ""),
        "exit": str(prev_cmi.get("exit") or ""),
        "progress_measure": "1",
        "score": {"scaled": str(crate), "raw": raw_score},
        "session_time": ses_str,
        "success_status": success_status,
        "total_time": tot_str,
        "mode": str(prev_cmi.get("mode") or "normal"),
    })

    adl_obj: Dict[str, Any] = dict(existing_adl) if isinstance(existing_adl, dict) else {}
    if not isinstance(adl_obj.get("data"), list):
        adl_obj["data"] = []

    cci_default_service = {
        "dictionary": {"headword": "", "short_cuts": ""},
        "new_words": [],
        "notes": [],
        "writing_marking": [],
        "record": {"files": []},
        "play": {"offline_media_id": "9999"},
    }
    cci_obj: Dict[str, Any] = dict(existing_cci) if isinstance(existing_cci, dict) else {}
    if not isinstance(cci_obj.get("data"), list):
        cci_obj["data"] = []
    if not isinstance(cci_obj.get("service"), dict):
        cci_obj["service"] = cci_default_service
    if "retry_count" not in cci_obj:
        cci_obj["retry_count"] = "0"
    cci_obj["submit_time"] = (
        submit_time
        if submit_time is not None
        else str(int(time.time() * 1000))
    )

    payload = {
        "cmi": cmi_obj,
        "adl": adl_obj,
        "cci": cci_obj,
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "[INTERACTIONINFO]" + final_inter_info


def resolve_sco_interactions(
    session: Any,
    cid: str,
    scoid: Any,
    crate: Any,
    referer: str,
    *,
    enabled: bool,
    existing_cmi: Optional[dict] = None,
    existing_inter_info: str = "",
    stop_event: Optional[threading.Event] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[dict], str, str, int]:
    """统一拉取并合并答题交互明细，返回 (interactions, interaction_info, status, count)。

    status 取值: fetched | preserved | empty | disabled
    """
    prev_list = existing_cmi.get("interactions") if isinstance(existing_cmi, dict) else None
    prev_count = len(prev_list) if isinstance(prev_list, list) else 0

    if not enabled:
        if prev_count > 0:
            return list(prev_list), existing_inter_info, "preserved", prev_count
        return [], existing_inter_info, "disabled", 0

    interactions_json, interaction_info = welearn_common.fetch_sco_interactions(
        session,
        str(cid),
        str(scoid),
        crate,
        referer=referer,
        stop_event=stop_event,
        on_log=on_log,
    )
    if interactions_json:
        return interactions_json, interaction_info, "fetched", len(interactions_json)
    if prev_count > 0:
        return list(prev_list), existing_inter_info, "preserved", prev_count
    return [], existing_inter_info, "empty", 0


def _scorm2004_interactions_payload(payload: str) -> str:
    """移除 SCORM 1.2 镜像字段 student_response，仅保留官方 SCORM 2004 字段并保留 [INTERACTIONINFO] 后缀。"""
    parts = payload.split("[INTERACTIONINFO]", 1)
    root = json.loads(parts[0])
    cmi = root.get("cmi")
    if isinstance(cmi, dict) and isinstance(cmi.get("interactions"), list):
        cleaned: List[dict] = []
        for idx, item in enumerate(cmi["interactions"]):
            if not isinstance(item, dict):
                continue
            row = dict(item)
            learner = str(row.get("learner_response") or row.get("student_response") or "")
            row.pop("student_response", None)
            row["learner_response"] = learner
            row.setdefault("id", f"interaction_{idx}")
            row.setdefault("type", "fill-in")
            row.setdefault("result", "correct")
            row.setdefault("weighting", "1")
            cleaned.append(row)
        cmi["interactions"] = cleaned
    suffix = f"[INTERACTIONINFO]{parts[1]}" if len(parts) > 1 else ""
    return json.dumps(root, separators=(",", ":"), ensure_ascii=False) + suffix


def _compact_interactions_payload(payload: str) -> str:
    """去除冗余响应镜像字段与 [INTERACTIONINFO] 后缀以兼容体积受限或 schema 严格的服务端。"""
    json_part = payload.split("[INTERACTIONINFO]", 1)[0]
    root = json.loads(json_part)
    cmi = root.get("cmi")
    if isinstance(cmi, dict) and isinstance(cmi.get("interactions"), list):
        slim: List[dict] = []
        for idx, item in enumerate(cmi["interactions"]):
            if not isinstance(item, dict):
                continue
            learner = str(item.get("learner_response") or item.get("student_response") or "")
            slim.append({
                "id": str(item.get("id") or f"interaction_{idx}"),
                "type": str(item.get("type") or "fill-in"),
                "learner_response": learner,
                "result": str(item.get("result") or "correct"),
                "weighting": str(item.get("weighting") or "1"),
            })
        cmi["interactions"] = slim
    return json.dumps(root, separators=(",", ":"), ensure_ascii=False)


def submit_sco_info_with_fallback(
    post_ajax: Callable[[dict, dict], Any],
    common_data: Dict[str, Any],
    payload: str,
    sco_headers: Dict[str, str],
    *,
    has_interactions: bool = False,
    label: str = "",
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str, str]:
    """提交 setscoinfo 并在服务端拒收时按兼容策略逐级重试（绝不清空答题记录伪造成功）。

    返回 (ok, strategy, detail):
      strategy 取值: full | no_suffix | isend_true | compact | failed
    """
    log = on_log or _noop_log
    req_headers = welearn_common.build_ajax_headers(sco_headers.get("Referer", "")) if sco_headers.get("Referer") else dict(sco_headers)

    # 仅在明确包含交互记录时才尝试降级变体，避免对普通空记录请求产生多余重试流量
    base_params = {"tid": "-1", **common_data} if "tid" not in common_data else dict(common_data)
    attempts: List[Tuple[str, str, str]] = [("full", payload, "false")]
    if has_interactions:
        try:
            s2004_data = _scorm2004_interactions_payload(payload)
            if s2004_data != payload:
                attempts.append(("scorm2004_only", s2004_data, "false"))
        except Exception:
            pass
        no_suffix = payload.split("[INTERACTIONINFO]", 1)[0]
        if "[INTERACTIONINFO]" in payload and payload.split("[INTERACTIONINFO]", 1)[1]:
            attempts.append(("no_suffix", no_suffix, "false"))
        attempts.append(("isend_true", payload, "true"))
        try:
            compact_data = _compact_interactions_payload(payload)
            if compact_data != no_suffix:
                attempts.append(("compact", compact_data, "false"))
        except Exception:
            pass

    last_detail = ""
    for i, (strategy, body_data, isend_val) in enumerate(attempts):
        resp = post_ajax(
            {
                **base_params,
                "action": "setscoinfo",
                "data": body_data,
                "isend": isend_val,
            },
            req_headers,
        )
        if welearn_common.response_ret_ok(resp):
            if i > 0:
                log(f"[兼容] {label or common_data.get('scoid', '')} 已通过策略 {strategy} 被服务器接收")
            return True, strategy, ""
        last_detail = welearn_common.describe_server_rejection(resp)
        if i == 0 and len(attempts) > 1:
            log(f"[重试] {label or common_data.get('scoid', '')} 完整写入被拒({last_detail})，尝试兼容格式...")

    return False, "failed", last_detail


def verify_sco_interactions_persisted(
    post_ajax: Callable[[dict, dict], Any],
    common_data: Dict[str, Any],
    sco_headers: Dict[str, str],
    *,
    expected_submit_time: str = "",
    label: str = "",
    on_log: Optional[Callable[[str], None]] = None,
) -> Optional[bool]:
    """写后轻量回读确认服务端是否真正保留了 cmi.interactions。

    若传入 expected_submit_time 且回读仍是旧快照/未刷新缓存，返回 None 避免误报；
    只有确认读到本次提交快照且 cmi.interactions 为空时才返回 False 并告警。
    """
    log = on_log or _noop_log
    req_headers = welearn_common.build_ajax_headers(sco_headers.get("Referer", "")) if sco_headers.get("Referer") else dict(sco_headers)
    try:
        resp = post_ajax({**common_data, "action": "getscoinfo_v7"}, req_headers)
        if not welearn_common.response_ret_ok(resp):
            return None
        data = welearn_common.response_json(resp)
        if not isinstance(data, dict) or not data.get("comment"):
            return None
        cmi, _adl, cci, _inter = welearn_common.read_sco_state(resp)
        if expected_submit_time and str(cci.get("submit_time") or "") != expected_submit_time:
            return None
        saved = cmi.get("interactions")
        if isinstance(saved, list) and len(saved) > 0:
            return True
        log(f"[警告] {label or common_data.get('scoid', '')} 方式1返回成功，但回读发现服务器未保留答题记录(点开可能空白)！")
        return False
    except SessionExpiredError:
        raise
    except Exception:
        return None


def resubmit_on_swallowed_interactions(
    post_ajax: Callable[[dict, dict], Any],
    common_data: Dict[str, Any],
    payload: str,
    sco_headers: Dict[str, str],
    *,
    used_strategy: str = "full",
    expected_submit_time: str = "",
    label: str = "",
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[Optional[bool], str, str]:
    """回读发现服务端虽返回 ret=0 却吞空 cmi.interactions 时，自动降级为纯 SCORM 2004/无后缀重试并复核。

    返回 (persisted_ok, final_strategy, final_payload)。
    """
    log = on_log or _noop_log
    req_headers = welearn_common.build_ajax_headers(sco_headers.get("Referer", "")) if sco_headers.get("Referer") else dict(sco_headers)
    base_params = {"tid": "-1", **common_data} if "tid" not in common_data else dict(common_data)

    persisted = verify_sco_interactions_persisted(
        post_ajax,
        common_data,
        sco_headers,
        expected_submit_time=expected_submit_time,
        label=label,
        on_log=log,
    )
    if persisted is not False:
        return persisted, used_strategy, payload

    fallback_variants: List[Tuple[str, str]] = []
    if used_strategy == "full":
        try:
            s2004 = _scorm2004_interactions_payload(payload)
            if s2004 != payload:
                fallback_variants.append(("scorm2004_only", s2004))
        except Exception:
            pass
    if "[INTERACTIONINFO]" in payload and used_strategy not in ("no_suffix", "compact"):
        no_suffix = payload.split("[INTERACTIONINFO]", 1)[0]
        if no_suffix != payload:
            fallback_variants.append(("no_suffix", no_suffix))

    for strat_name, variant_data in fallback_variants:
        log(f"[兼容] {label or common_data.get('scoid', '')} 回读发现答案记录被清空，改用 {strat_name} 格式自动补写...")
        resp = post_ajax(
            {
                **base_params,
                "action": "setscoinfo",
                "data": variant_data,
                "isend": "false",
            },
            req_headers,
        )
        if not welearn_common.response_ret_ok(resp):
            continue
        recheck = verify_sco_interactions_persisted(
            post_ajax,
            common_data,
            sco_headers,
            expected_submit_time=expected_submit_time,
            label=label,
            on_log=log,
        )
        if recheck is True:
            log(f"[兼容] {label or common_data.get('scoid', '')} 已通过 {strat_name} 成功保留答题记录")
            return True, strat_name, variant_data
        persisted = recheck

    return persisted, used_strategy, payload


def handle_auto_commit_if_needed(
    save_resp: Any,
    post_ajax: Callable[[dict, dict], Any],
    common_data: Dict[str, Any],
    payload: str,
    save_params: Dict[str, Any],
    sco_headers: Dict[str, str],
    *,
    label: str = "",
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, bool]:
    """若 savescoinfo160928 返回 isAutoCommit='true'，执行二段提交(isend='true' + savescoinfo160928)。

    返回 (triggered, ok)。
    """
    log = on_log or _noop_log
    try:
        j = welearn_common.response_json(save_resp)
        auto_flag = isinstance(j, dict) and str(j.get("isAutoCommit", "")).strip().lower() == "true"
    except Exception:
        auto_flag = False
    if not auto_flag:
        return False, True

    req_headers = welearn_common.build_ajax_headers(sco_headers.get("Referer", "")) if sco_headers.get("Referer") else dict(sco_headers)
    base_params = {"tid": "-1", **common_data} if "tid" not in common_data else dict(common_data)
    log(f"[兼容] {label or common_data.get('scoid', '')} 服务端要求二段提交(isAutoCommit=true)，正在补发确认...")
    try:
        post_ajax(
            {**base_params, "action": "setscoinfo", "data": payload, "isend": "true"},
            req_headers,
        )
        r_confirm = post_ajax(
            {**base_params, **save_params, "action": "savescoinfo160928"},
            req_headers,
        )
        ok = welearn_common.response_ret_ok(r_confirm)
        if not ok:
            log(f"[警告] {label or common_data.get('scoid', '')} 二段提交未获确认({welearn_common.describe_server_rejection(r_confirm)})")
        return True, ok
    except SessionExpiredError:
        raise
    except Exception as exc:
        log(f"[警告] {label or common_data.get('scoid', '')} 二段提交异常({exc})")
        return True, False


def _noop_log(_msg: str) -> None:
    pass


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
        targets = welearn_common.normalize_targets(units, sections)
        self.behavior.validate()

        way1_succeed, way2_succeed = 0, 0
        way1_failed, way2_failed = 0, 0
        interactions_filled, interactions_empty = 0, 0
        skipped = 0
        skip_reasons: Dict[str, int] = {}
        processed_active = 0
        stopped_by_quota = False
        total_simulated_seconds = 0
        errors: List[str] = []

        self.controller.emit(ProgressEvent(
            phase="loading",
            phase_label="正在整理学习队列...",
            detail="拉取目标单元小节列表",
        ))
        plan_errors: List[str] = []
        queue = welearn_common.plan_sections(
            self.session, self.cid, self.uid, self.classid, self.units, targets,
            shuffle=self.behavior.order_mode == "shuffle_unit",
            stop_event=self.stop_event, on_log=self.on_log, errors=plan_errors,
        )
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

            is_visible = welearn_common.is_open(course)
            is_complete = welearn_common.completion_state(course.get("iscomplete"))

            if not is_visible:
                skip_reasons["未开放"] = skip_reasons.get("未开放", 0) + 1
                skipped += 1
                self.on_log(f"[跳过] 单元 {uno} · 未开放小节: {loc}")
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

            if self.behavior.skip_completed and is_complete is True:
                skip_reasons["已完成"] = skip_reasons.get("已完成", 0) + 1
                skipped += 1
                self.on_log(f"[跳过] 单元 {uno} · 已完成小节: {loc}")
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
            sco_headers = welearn_common.build_ajax_headers(
                f"https://welearn.sflep.com/student/StudyCourse.aspx?cid={self.cid}&classid={self.classid}&sco={course['id']}"
            )
            common_data = {
                "cid": self.cid,
                "scoid": course["id"],
                "uid": self.uid,
            }
            self.on_log(
                f"[进入] {loc} | 拟人作答停留 {dwell_seconds} 秒 | 目标正确率 {crate}%"
            )

            way1_ok = None
            try:
                # 1. 打开学习章节
                start_resp = self._post_ajax(
                    {
                        "action": "startsco160928",
                        "cid": self.cid,
                        "scoid": course["id"],
                        "uid": self.uid,
                        "tid": "-1",
                    },
                    sco_headers,
                )
                timelimitsec = welearn_common.extract_startsco_timelimitsec(start_resp)
                hb_extra: Dict[str, str] = {"endcaltime": "false"}
                if timelimitsec > 0:
                    hb_extra["timelimitsec"] = str(timelimitsec)

                # 2. 模拟真实读题与作答耗时(读取已有 cmi 防止覆盖原答题记录，长停留附带保活心跳)
                existing_sec = parse_cmi_seconds(course.get("learntime", 0))
                total_time_raw = str(existing_sec)
                session_time_raw = "0"
                existing_cmi: Optional[dict] = None
                existing_adl: Optional[dict] = None
                existing_cci: Optional[dict] = None
                existing_inter_info = ""
                need_hb = dwell_seconds >= self.behavior.heartbeat_min
                if need_hb or self.behavior.sync_interactions:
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
                        existing_cmi, existing_adl, existing_cci, existing_inter_info = (
                            welearn_common.read_sco_state(info_resp)
                        )
                        if timelimitsec <= 0:
                            tl_info = welearn_common.extract_startsco_timelimitsec(info_resp)
                            if tl_info > 0:
                                timelimitsec = tl_info
                                hb_extra["timelimitsec"] = str(timelimitsec)
                        total_time_raw = str(existing_cmi.get("total_time") or existing_sec)
                        session_time_raw = str(existing_cmi.get("session_time") or "0")
                        existing_sec = max(existing_sec, parse_cmi_seconds(total_time_raw))
                        if need_hb:
                            self._post_ajax(
                                {
                                    "action": "keepsco_with_getticket_with_updatecmitime",
                                    "cid": self.cid,
                                    "scoid": course["id"],
                                    "uid": self.uid,
                                    "session_time": session_time_raw,
                                    "total_time": total_time_raw,
                                    **hb_extra,
                                },
                                sco_headers,
                            )
                    except SessionExpiredError:
                        raise
                    except WelearnError:
                        if self._stopped():
                            break
                    except Exception as hb_init_err:
                        self.on_log(f"[警告] 读取已有记录/保活初始化波动({hb_init_err})，继续正常作答")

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
                                        **hb_extra,
                                    },
                                    sco_headers,
                                )
                            except SessionExpiredError:
                                raise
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

                interactions_json, interaction_info, inter_status, inter_cnt = resolve_sco_interactions(
                    self.session,
                    self.cid,
                    course["id"],
                    crate,
                    referer=sco_headers["Referer"],
                    enabled=self.behavior.sync_interactions,
                    existing_cmi=existing_cmi,
                    existing_inter_info=existing_inter_info,
                    stop_event=self.stop_event,
                    on_log=self.on_log,
                )
                submit_ts = str(int(time.time() * 1000))
                data = build_sco_payload(
                    crate=crate,
                    session_seconds=actual_dwell,
                    total_seconds=existing_sec + actual_dwell,
                    sync_time=self.behavior.sync_session_time,
                    interactions=interactions_json,
                    interaction_info=interaction_info,
                    existing_cmi=existing_cmi,
                    existing_adl=existing_adl,
                    existing_cci=existing_cci,
                    existing_interaction_info=existing_inter_info,
                    submit_time=submit_ts,
                )
                way1_ok, way1_strategy, way1_detail = submit_sco_info_with_fallback(
                    self._post_ajax,
                    common_data,
                    data,
                    sco_headers,
                    has_interactions=bool(interactions_json),
                    label=loc,
                    on_log=self.on_log,
                )
                persisted_ok: Optional[bool] = None
                if way1_ok and inter_status == "fetched":
                    persisted_ok, way1_strategy, data = resubmit_on_swallowed_interactions(
                        self._post_ajax,
                        common_data,
                        data,
                        sco_headers,
                        used_strategy=way1_strategy,
                        expected_submit_time=submit_ts,
                        label=loc,
                        on_log=self.on_log,
                    )
                if way1_ok:
                    way1_succeed += 1
                    if inter_status in ("fetched", "preserved") and persisted_ok is not False:
                        interactions_filled += 1
                    elif inter_status == "empty" or persisted_ok is False:
                        interactions_empty += 1
                else:
                    way1_failed += 1
                    if inter_status in ("fetched", "preserved"):
                        detail_msg = f"({way1_detail})" if way1_detail else ""
                        self.on_log(
                            f"[警告] {loc} 答题记录写入(方式1)未被服务器接收{detail_msg}，点开对应题目可能无答案显示！"
                        )

                if jitter > 0:
                    ok, _ = self.controller.sleep_interruptible(jitter * 0.6, allow_skip=False)
                    if not ok:
                        break

                save_params = {
                    "tid": "-1",
                    "progress": "100",
                    "crate": crate,
                    "status": "unknown",
                    "cstatus": "completed",
                    "trycount": "0",
                    "session_time": str(actual_dwell),
                    "total_time": str(existing_sec + actual_dwell),
                    "endcaltime": "false",
                }
                if not way1_ok and inter_status in ("fetched", "preserved"):
                    # 明确有答题记录但 setscoinfo 被服务端拒收时，绝不继续标成“已完成”，避免出现点开全空白的假完成
                    way2_ok = False
                    way2_failed += 1
                    self.on_log(
                        f"[保护] {loc} 因答题记录未能写入服务器，已跳过完成度标记(避免显示已完成却答案空白)"
                    )
                else:
                    response = self._post_ajax(
                        {
                            **common_data,
                            **save_params,
                            "action": "savescoinfo160928",
                        },
                        sco_headers,
                    )
                    way2_ok = welearn_common.response_ret_ok(response)
                    if way2_ok:
                        triggered, confirm_ok = handle_auto_commit_if_needed(
                            response, self._post_ajax, common_data, data, save_params, sco_headers,
                            label=loc, on_log=self.on_log,
                        )
                        if triggered and not confirm_ok:
                            way2_ok = False
                    if way2_ok:
                        way2_succeed += 1
                    else:
                        way2_failed += 1
                        w2_detail = welearn_common.describe_server_rejection(response)
                        self.on_log(f"[警告] {loc} 完成度提交(方式2)被拒({w2_detail})")

                if inter_status == "fetched":
                    inter_note = f"答题记录:{inter_cnt}题"
                elif inter_status == "preserved":
                    inter_note = f"保留原记录:{inter_cnt}题"
                elif inter_status == "empty":
                    inter_note = "答题记录:未提取到(点开可能空白)"
                else:
                    inter_note = "答题记录:未同步"

                processed_active += 1
                self.on_log(
                    f"[提交] {loc} | 正确率 {crate:>3}% | 停留 {actual_dwell}s | {inter_note} | "
                    f"方式1:{'成功' if way1_ok else '失败'} / 方式2:{'成功' if way2_ok else '失败'}"
                )
            except SessionExpiredError as e:
                way1_failed += int(way1_ok is None)
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] {e}，已安全停止后续队列")
                break
            except WelearnError as e:
                if self._stopped():
                    self.on_log(f"[停止] 已中断小节处理: {loc}")
                    break
                way1_failed += int(way1_ok is None)
                way2_failed += 1
                processed_active += 1
                errors.append(f"{loc}: {e}")
                self.on_log(f"[错误] 小节处理失败，已跳过继续下一节: {loc} ({e})")
            except Exception as e:
                way1_failed += int(way1_ok is None)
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
            completed_count=processed_active + skipped,
            total_count=total_count,
            succeeded=way2_succeed,
            failed=way2_failed,
            skipped=skipped,
            total_elapsed=self.controller.elapsed_total(),
        ))

        return {
            "total": total_count,
            "plan_errors": plan_errors,
            "processed": processed_active,
            "skipped": skipped,
            "skip_reasons": skip_reasons,
            "way1_succeed": way1_succeed,
            "way1_failed": way1_failed,
            "partial_failure": way1_failed > 0 and way2_succeed > 0,
            "way2_succeed": way2_succeed,
            "way2_failed": way2_failed,
            "interactions_filled": interactions_filled,
            "interactions_empty": interactions_empty,
            "errors": errors,
            "simulated_seconds": total_simulated_seconds,
            "stopped_by_quota": stopped_by_quota,
            "stopped_by_user": self._stopped(),
        }
