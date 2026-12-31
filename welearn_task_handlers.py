"""扩展老师作业处理引擎: 覆盖独立试卷、主观写作、口语录音、讨论互评、附件上传与外链阅读 6 大类。"""
from __future__ import annotations

import json
import mimetypes
import random
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

import welearn_common
from ai_assistant import (
    AIAssistant,
    AIAssistantConfig,
    build_docx_bytes,
    synthesize_english_wav,
)
from behavior import HumanBehaviorConfig, ProgressEvent, TaskController, settings_path
from welearn_common import WelearnError


def _drafts_dir() -> Path:
    d = settings_path().parent / "task_drafts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_filename(name: str, default: str = "submission") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip())
    cleaned = cleaned.strip(" ._")[:64]
    return cleaned or default


def _save_draft_text(taskid: str, title: str, suffix: str, text: str) -> str:
    fname = f"task_{_safe_filename(taskid, 'x')}_{_safe_filename(title)}_{uuid.uuid4().hex[:12]}{suffix}"
    path = _drafts_dir() / fname
    path.write_text(text, encoding="utf-8")
    return str(path)


def _save_draft_bytes(taskid: str, title: str, suffix: str, data: bytes) -> str:
    fname = f"task_{_safe_filename(taskid, 'x')}_{_safe_filename(title)}_{uuid.uuid4().hex[:12]}{suffix}"
    path = _drafts_dir() / fname
    path.write_bytes(data)
    return str(path)


# =============================================================================
# 通用 HTML 表单、题干、试卷与 AJAX 线索解析器
# =============================================================================

def extract_page_prompt(html_text: str) -> Tuple[str, int]:
    """抽取任务页面主体要求文本与最低字数要求。"""
    soup = BeautifulSoup(html_text or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())

    min_words = 120
    patterns = [
        r"(?:at\s+least|no\s+less\s+than|minimum|>=?)\s*(\d{2,4})\s*words?",
        r"(?:不少于|至少|字数要求|词数不少于)\s*(\d{2,4})\s*(?:词|字|words?)?",
        r"(\d{2,4})\s*[-~至到]\s*\d{2,4}\s*(?:words?|词|字)",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            try:
                val = int(m.group(1))
                if 20 <= val <= 2000:
                    min_words = val
                    break
            except ValueError:
                pass
    return text[:3000], min_words


def extract_existing_replies(html_text: str) -> List[str]:
    """抽取讨论页中已有同学发言片段作为上下文。"""
    soup = BeautifulSoup(html_text or "", "html.parser")
    replies: List[str] = []
    selectors = [
        ".reply-content", ".comment-content", ".post-content",
        ".discuss-item", ".topic-reply", "li.reply", ".comment",
    ]
    for sel in selectors:
        for el in soup.select(sel):
            txt = " ".join(el.get_text(" ", strip=True).split())
            if 15 <= len(txt) <= 600 and txt not in replies:
                replies.append(txt)
            if len(replies) >= 6:
                return replies
    return replies


def parse_html_forms(html_text: str, base_url: str) -> List[Dict[str, Any]]:
    """解析页面中所有 <form> 结构（含 ASP.NET 隐藏校验域、文本框、文件域、选择项与提交按钮）。"""
    soup = BeautifulSoup(html_text or "", "html.parser")
    forms: List[Dict[str, Any]] = []
    for form in soup.find_all("form"):
        raw_action = (form.get("action") or "").strip()
        action = urljoin(base_url, raw_action) if raw_action else base_url
        method = (form.get("method") or "POST").strip().upper()
        enctype = (form.get("enctype") or "").strip().lower()

        hidden_fields: Dict[str, str] = {}
        text_fields: List[Dict[str, str]] = []
        file_fields: List[Dict[str, str]] = []
        select_fields: List[Dict[str, Any]] = []
        radio_groups: Dict[str, List[Dict[str, str]]] = {}
        checkbox_groups: Dict[str, List[Dict[str, str]]] = {}
        submit_buttons: List[Dict[str, str]] = []

        for inp in form.find_all("input"):
            itype = (inp.get("type") or "text").strip().lower()
            name = (inp.get("name") or inp.get("id") or "").strip()
            val = inp.get("value")
            val_str = "" if val is None else str(val)

            if itype == "hidden" and name:
                hidden_fields[name] = val_str
            elif itype == "file" and name:
                file_fields.append({"name": name, "accept": str(inp.get("accept") or "")})
            elif itype in ("submit", "image"):
                submit_buttons.append({"name": name, "value": val_str, "label": val_str or name})
            elif itype == "radio" and name:
                label = _find_control_label(inp)
                radio_groups.setdefault(name, []).append({"value": val_str, "label": label or val_str})
            elif itype == "checkbox" and name:
                label = _find_control_label(inp)
                checkbox_groups.setdefault(name, []).append({"value": val_str or "on", "label": label or val_str})
            elif itype in ("text", "number", "email", "url", "search") and name:
                text_fields.append({
                    "name": name,
                    "tag": "input",
                    "type": itype,
                    "placeholder": str(inp.get("placeholder") or ""),
                    "value": val_str,
                })

        for ta in form.find_all("textarea"):
            name = (ta.get("name") or ta.get("id") or "").strip()
            if name:
                text_fields.append({
                    "name": name,
                    "tag": "textarea",
                    "type": "textarea",
                    "placeholder": str(ta.get("placeholder") or ""),
                    "value": ta.get_text() or "",
                })

        for sel in form.find_all("select"):
            name = (sel.get("name") or sel.get("id") or "").strip()
            if not name:
                continue
            opts = []
            for opt in sel.find_all("option"):
                ov = opt.get("value")
                ov_str = (opt.get_text(strip=True) if ov is None else str(ov)).strip()
                olabel = opt.get_text(" ", strip=True)
                if ov_str or olabel:
                    opts.append({"value": ov_str, "label": olabel})
            select_fields.append({"name": name, "options": opts})

        for btn in form.find_all("button"):
            btype = (btn.get("type") or "submit").strip().lower()
            if btype == "submit":
                submit_buttons.append({
                    "name": (btn.get("name") or "").strip(),
                    "value": str(btn.get("value") or ""),
                    "label": btn.get_text(" ", strip=True),
                })

        is_multipart = ("multipart/form-data" in enctype) or bool(file_fields)
        forms.append({
            "action": action,
            "method": method,
            "enctype": enctype,
            "is_multipart": is_multipart,
            "hidden_fields": hidden_fields,
            "text_fields": text_fields,
            "file_fields": file_fields,
            "select_fields": select_fields,
            "radio_groups": radio_groups,
            "checkbox_groups": checkbox_groups,
            "submit_buttons": submit_buttons,
        })
    return forms


def _find_control_label(tag) -> str:
    cid = tag.get("id")
    if cid:
        root = tag.find_parent("form") or tag.parent
        if root is not None:
            lbl = root.find("label", attrs={"for": cid})
            if lbl:
                return " ".join(lbl.get_text(" ", strip=True).split())
    parent_label = tag.find_parent("label")
    if parent_label:
        return " ".join(parent_label.get_text(" ", strip=True).split())
    if tag.next_sibling:
        sib_txt = str(tag.next_sibling).strip()
        if sib_txt and not sib_txt.startswith("<"):
            return " ".join(sib_txt.split())[:180]
    return ""


def _find_question_stem(control_tag) -> str:
    """向上查找最近的题目容器文本，作为题干交给 AI 推理。"""
    cur = control_tag.parent
    for _ in range(5):
        if cur is None or cur.name in ("body", "html", "form"):
            break
        cls = " ".join(cur.get("class") or []).lower()
        cid = str(cur.get("id") or "").lower()
        if (
            cur.name in ("div", "li", "tr", "section", "fieldset", "p")
            and (
                any(k in cls for k in ("question", "item", "topic", "stem", "q-", "subject", "choice", "fill"))
                or any(k in cid for k in ("question", "q_", "item"))
                or len(cur.get_text(" ", strip=True)) >= 20
            )
        ):
            txt = " ".join(cur.get_text(" ", strip=True).split())
            if 6 <= len(txt) <= 1200:
                return txt
        cur = cur.parent
    return ""


def extract_exam_questions(html_text: str) -> List[Dict[str, Any]]:
    """从独立试卷/测验 HTML 页面解析单选、多选、下拉、填空与主观题，兼容 WE Learn Test.aspx/SchoolTest.aspx。"""
    soup = BeautifulSoup(html_text or "", "html.parser")
    questions: List[Dict[str, Any]] = []
    seen_qids: set[str] = set()

    # 1. 单选 / 多选控件按 name 分组
    grouped: Dict[str, List[Any]] = {}
    for inp in soup.find_all("input"):
        itype = (inp.get("type") or "").strip().lower()
        name = (inp.get("name") or "").strip()
        if itype in ("radio", "checkbox") and name:
            grouped.setdefault(f"{itype}:{name}", []).append(inp)

    for key, controls in grouped.items():
        itype, name = key.split(":", 1)
        if name in seen_qids:
            continue
        seen_qids.add(name)
        options = []
        solution: Any = [] if itype == "checkbox" else ""
        for ctrl in controls:
            val = str(ctrl.get("value") or "").strip()
            lbl = _find_control_label(ctrl) or val
            options.append({"value": val, "label": lbl[:240]})
            sol_raw = ""
            for attr_name in ("data-solution", "data-answer", "data-correct", "iscorrect", "correct"):
                if ctrl.has_attr(attr_name):
                    cand = str(ctrl.get(attr_name) or "").strip()
                    if cand.lower() in ("false", "0", "no", "n", "f", "wrong", "incorrect"):
                        continue
                    # 布尔标记(true/1/yes 或无值属性)必须回填控件实际 value，避免把 "true" 当作单选答案提交
                    sol_raw = val if cand.lower() in ("", "true", "1", "yes", "y", "t", attr_name) else cand
                    break
            if sol_raw:
                if itype == "checkbox":
                    if sol_raw not in solution:
                        solution.append(sol_raw)
                else:
                    solution = sol_raw
        stem = _find_question_stem(controls[0]) or name
        questions.append({
            "qid": name,
            "qtype": itype,
            "stem": stem[:800],
            "options": options,
            "solution": solution if solution else None,
        })

    # 2. 下拉选择 <select>
    for sel in soup.find_all("select"):
        name = (sel.get("name") or sel.get("id") or "").strip()
        if not name or name in seen_qids:
            continue
        seen_qids.add(name)
        options = []
        sol = str(sel.get("data-solution") or sel.get("data-answer") or "").strip() or None
        if sol and sol.lower() in ("false", "0", "no"):
            sol = None
        for opt in sel.find_all("option"):
            ov = str(opt.get("value") if opt.get("value") is not None else opt.get_text(strip=True)).strip()
            olbl = opt.get_text(" ", strip=True)
            if ov or olbl:
                options.append({"value": ov, "label": olbl[:180]})
            if sol is None and ov:
                for attr_name in ("data-solution", "data-answer", "data-correct", "correct", "iscorrect"):
                    if opt.has_attr(attr_name):
                        cand = str(opt.get(attr_name) or "").strip().lower()
                        if cand not in ("false", "0", "no", "n", "f"):
                            sol = ov
                            break
        questions.append({
            "qid": name,
            "qtype": "select",
            "stem": (_find_question_stem(sel) or name)[:800],
            "options": options,
            "solution": sol,
        })

    # 3. 填空 <input type="text"> 与主观题 <textarea>
    for inp in soup.find_all("input"):
        itype = (inp.get("type") or "text").strip().lower()
        name = (inp.get("name") or inp.get("id") or "").strip()
        if itype != "text" or not name or name in seen_qids:
            continue
        if name.startswith("__") or any(k in name.lower() for k in ("search", "captcha", "verify", "keyword")):
            continue
        seen_qids.add(name)
        raw_sol = str(inp.get("data-solution") or inp.get("data-answer") or inp.get("answer") or "").strip()
        sol = None if raw_sol.lower() in ("false", "0", "no") else (raw_sol.split("/")[0].strip() or None)
        questions.append({
            "qid": name,
            "qtype": "text",
            "stem": (_find_question_stem(inp) or str(inp.get("placeholder") or name))[:800],
            "options": [],
            "solution": sol,
        })

    for ta in soup.find_all("textarea"):
        name = (ta.get("name") or ta.get("id") or "").strip()
        if not name or name in seen_qids:
            continue
        seen_qids.add(name)
        raw_sol = str(ta.get("data-solution") or ta.get("data-answer") or ta.get("answer") or "").strip()
        sol = None if raw_sol.lower() in ("false", "0", "no") else (raw_sol or None)
        questions.append({
            "qid": name,
            "qtype": "textarea",
            "stem": (_find_question_stem(ta) or str(ta.get("placeholder") or name))[:800],
            "options": [],
            "solution": sol,
        })

    return questions


def extract_ajax_submit_hint(html_text: str, base_url: str) -> Optional[Dict[str, str]]:
    """若页面通过前端 JS AJAX 提交(如 /ajax/Essay.aspx 或 /ajax/task.aspx)，提取目标 URL 与 action。"""
    text = html_text or ""
    m = re.search(
        r"""(?:url\s*:\s*|post\s*\(\s*)['"]([^'"]*(?:ajax|Essay|task|test)[^'"]*\.aspx[^'"]*)['"]""",
        text,
        re.I,
    )
    if not m:
        return None
    raw_url = m.group(1).strip()
    act_m = re.search(r"""['"]?action['"]?\s*[:=]\s*['"]([A-Za-z0-9_]+)['"]""", text[m.start() : m.start() + 500], re.I)
    if act_m:
        action = act_m.group(1)
    else:
        qs_act = re.search(r"""[?&]action=([A-Za-z0-9_]+)""", raw_url, re.I)
        action = qs_act.group(1) if qs_act else "submit"
    return {
        "url": urljoin(base_url, raw_url),
        "action": action,
    }


# =============================================================================
# RFC 7578 Multipart 编码与表单提交器
# =============================================================================

def encode_multipart_form(
    fields: List[Tuple[str, str]],
    files: List[Tuple[str, str, bytes, str]],
) -> Tuple[bytes, str]:
    """构建标准 multipart/form-data 字节流与 Content-Type 头，兼容中文文件名与任意 HTTP 会话。"""
    boundary = f"----WelearnFormBoundary{uuid.uuid4().hex[:16]}"
    crlf = b"\r\n"
    buf = bytearray()

    for name, val in fields:
        buf.extend(f"--{boundary}".encode("ascii") + crlf)
        buf.extend(f'Content-Disposition: form-data; name="{name}"'.encode("utf-8") + crlf + crlf)
        buf.extend(str(val).encode("utf-8") + crlf)

    for field_name, filename, content_bytes, content_type in files:
        safe_ascii = re.sub(r"[^\x20-\x7E]", "_", filename).replace('"', "_") or "upload.bin"
        quoted_utf8 = quote(filename, safe="")
        ctype = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        buf.extend(f"--{boundary}".encode("ascii") + crlf)
        buf.extend(
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{safe_ascii}"; filename*=UTF-8\'\'{quoted_utf8}'
            ).encode("utf-8")
            + crlf
        )
        buf.extend(f"Content-Type: {ctype}".encode("ascii") + crlf + crlf)
        buf.extend(content_bytes + crlf)

    buf.extend(f"--{boundary}--".encode("ascii") + crlf)
    return bytes(buf), f"multipart/form-data; boundary={boundary}"


def _check_submit_response(resp: Any) -> Tuple[bool, str]:
    status_code = int(getattr(resp, "status_code", 200) or 200)
    text = str(getattr(resp, "text", "") or "")
    if welearn_common.is_session_expired_response(resp):
        raise welearn_common.SessionExpiredError("登录会话已过期，请重新登录")
    anti = welearn_common.detect_anti_cheat_or_captcha(text)
    if anti:
        return False, f"触发强制人机校验/监考({anti})，需前往网页端手动完成"
    if not 200 <= status_code < 300:
        return False, f"服务器返回 HTTP {status_code}"
    data = None
    try:
        data = welearn_common.response_json(resp)
    except (TypeError, ValueError):
        if text.lstrip().startswith(("{", "[")):
            return False, "提交响应格式异常"
    else:
        if not isinstance(data, dict):
            return False, "无法确认提交结果"
        for field, accepted in (("ret", {"0", "true"}), ("code", {"0", "200"}), ("success", {"true", "1"})):
            if field in data and str(data[field]).casefold() not in accepted:
                return False, str(data.get("message") or data.get("mess") or data.get("msg") or f"{field}={data[field]}")
        if not any(k in data for k in ("ret", "code", "success")):
            return False, "服务器未确认提交成功"
    if any(err in text for err in ("提交失败", "参数错误", "无权访问", "已过截止时间", "超过截止时间")):
        for err in ("已过截止时间", "超过截止时间", "无权访问", "参数错误", "提交失败"):
            if err in text:
                return False, err
    if data is None and status_code != 204:
        content = BeautifulSoup(text, "html.parser").get_text(" ", strip=True).casefold()
        if not any(success in content for success in ("提交成功", "已提交", "保存成功", "发布成功", "上传成功", "已交卷", "successfully")):
            return False, "未收到明确的成功确认，请前往平台核对"
    return True, "提交响应正常"


def submit_parsed_form(
    session: Any,
    form: Dict[str, Any],
    field_values: Dict[str, Any],
    files: Optional[List[Tuple[str, str, bytes, str]]] = None,
    referer: str = "",
    stop_event=None,
    on_log: Callable[[str], None] = lambda _m: None,
) -> Tuple[bool, str]:
    """根据解析出的 HTML <form> 结构合并隐藏域、字段值与附件，发起真实提交请求。"""
    if not welearn_common.is_welearn_url(form.get("action", "")):
        return False, "表单地址不属于课程平台，未发送内容或附件"
    pairs: List[Tuple[str, str]] = []
    for k, v in (form.get("hidden_fields") or {}).items():
        if k not in field_values:
            pairs.append((k, str(v)))

    for k, v in field_values.items():
        if isinstance(v, (list, tuple)):
            for item in v:
                pairs.append((k, str(item)))
        else:
            pairs.append((k, str(v)))

    # 附带默认提交按钮（ASP.NET WebForms 很多依赖按钮 name=value 触发服务端 OnClick 事件）
    submits = form.get("submit_buttons") or []
    if submits:
        chosen = submits[0]
        for btn in submits:
            lbl = (btn.get("label") or btn.get("value") or "").lower()
            if any(k in lbl for k in ("提交", "交卷", "发布", "保存", "确认", "完成", "submit", "save", "post")):
                chosen = btn
                break
        if chosen.get("name") and chosen["name"] not in field_values:
            pairs.append((chosen["name"], chosen.get("value") or chosen.get("label") or "提交"))

    headers = {"Referer": referer or form["action"]}
    file_list = list(files or [])
    if file_list or form.get("is_multipart"):
        body_bytes, ctype = encode_multipart_form(pairs, file_list)
        headers["Content-Type"] = ctype
        resp = welearn_common.request_with_retry(
            session,
            "POST",
            form["action"],
            data=body_bytes,
            headers=headers,
            stop_event=stop_event,
            on_log=on_log,
        )
        return _check_submit_response(resp)

    # 非 multipart 表单：无重复键时用 dict，存在多选重复键时用 list[tuple]
    keys = [k for k, _ in pairs]
    post_data: Any = dict(pairs) if len(keys) == len(set(keys)) else pairs
    method = "GET" if form.get("method") == "GET" else "POST"
    if method == "GET":
        resp = welearn_common.request_with_retry(
            session,
            "GET",
            form["action"],
            params=post_data,
            headers=headers,
            stop_event=stop_event,
            on_log=on_log,
        )
    else:
        resp = welearn_common.request_with_retry(
            session,
            "POST",
            form["action"],
            data=post_data,
            headers=headers,
            stop_event=stop_event,
            on_log=on_log,
        )
    return _check_submit_response(resp)


# =============================================================================
# 6 大类扩展老师作业统一执行器
# =============================================================================

def _resolve_material_for_task(task: dict, materials: Optional[Dict[str, Any]]) -> Tuple[str, str, Dict[str, Any]]:
    """提取用户在界面提供的自定义文本、本地文件路径及可选预设试卷答案。"""
    if not isinstance(materials, dict):
        return "", "", {}
    tid = str(task.get("taskid") or "")
    per_task = (materials.get("by_task") or {}).get(tid) or {}
    text = str(per_task.get("text") or materials.get("text") or "").strip()
    file_path = str(per_task.get("file_path") or materials.get("file_path") or "").strip()
    exam_answers = per_task.get("exam_answers") or materials.get("exam_answers") or {}
    return text, file_path, exam_answers if isinstance(exam_answers, dict) else {}


def _dwell_with_progress(
    controller: TaskController,
    seconds: int,
    task_title: str,
    phase_label: str,
    idx: int,
    total_count: int,
    succeeded: int,
    failed: int,
    skipped: int,
    detail: str = "",
) -> Tuple[bool, int]:
    if seconds <= 0:
        return (not controller.is_stopped()), 0
    ok, waited = controller.sleep_interruptible(
        seconds,
        ProgressEvent(
            phase="answering",
            phase_label=phase_label,
            current_unit=f"作业: {task_title}",
            current_section=detail or phase_label,
            completed_count=idx - 1,
            total_count=total_count,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            detail=detail,
        ),
    )
    return ok, max(1, int(round(waited))) if waited > 0 else 0


def execute_extended_task(
    *,
    session: Any,
    task: dict,
    cid: str,
    uid: str,
    classid: str,
    behavior: HumanBehaviorConfig,
    controller: TaskController,
    on_log: Callable[[str], None],
    ai_config: Optional[AIAssistantConfig] = None,
    materials: Optional[Dict[str, Any]] = None,
    idx: int = 1,
    total_count: int = 1,
    succeeded: int = 0,
    failed: int = 0,
    skipped: int = 0,
) -> Dict[str, Any]:
    """统一执行 6 类非 SCORM 老师作业(exam/writing/oral/discuss/attachment/external)。

    返回: {"ok": bool, "skipped": bool, "blocked_by_captcha": bool, "elapsed": int,
           "message": str, "draft_path": str}
    """
    tid = str(task.get("taskid") or "")
    title = str(task.get("title") or f"作业 #{tid}")
    category = str(task.get("category") or welearn_common.classify_task(
        href=str(task.get("href") or ""),
        kind=str(task.get("kind") or ""),
        title=title,
    ))
    cat_label = welearn_common.TASK_CATEGORY_LABELS.get(category, "扩展作业")
    entry_url = str(
        task.get("entry_url")
        or welearn_common.resolve_task_entry_url(category, tid, href=str(task.get("href") or ""), cid=cid)
    )
    course_ref = f"https://welearn.sflep.com/student/course_info.aspx?cid={cid}"
    ai_cfg = ai_config or AIAssistantConfig()
    ai = AIAssistant(ai_cfg)
    custom_text, custom_file, preset_answers = _resolve_material_for_task(task, materials)

    on_log(f"[{cat_label}] ({idx}/{total_count}) 正在打开任务页: {title}")

    # 1. 拉取真实任务页面（外链站点不发站内 Referer 防泄密，站内带 course_info Referer）
    is_internal = welearn_common.is_welearn_url(entry_url)
    if not welearn_common.url_host(entry_url) or (not is_internal and category != "external"):
        raise WelearnError("任务地址与平台不符，请通过网页核对")
    if custom_file and category in ("oral", "attachment"):
        if not Path(custom_file).is_file() or not Path(custom_file).stat().st_size:
            raise WelearnError("指定文件不存在或为空，未替换为自动生成的材料")
        if category == "oral" and Path(custom_file).suffix.lower() not in {
            ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".wma", ".opus", ".amr"
        }:
            raise WelearnError("口语任务绑定的文件不是音频，请重新选择")
    req_headers = {"Referer": course_ref} if is_internal else {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    resp = welearn_common.request_with_retry(
        session,
        "GET",
        entry_url,
        headers=req_headers,
        stop_event=controller.stop_event,
        on_log=on_log,
    )
    html_text = str(getattr(resp, "text", "") or "")
    status_code = int(getattr(resp, "status_code", 200) or 200)
    if is_internal and welearn_common.is_session_expired_response(resp):
        raise welearn_common.SessionExpiredError("登录会话已过期，请重新登录")
    if status_code >= 400:
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": 0,
                "message": f"任务页面打开失败(HTTP {status_code})", "draft_path": ""}

    # 强制人机校验与监考红线检测（第 7 条绝不绕过）
    anti_reason = welearn_common.detect_anti_cheat_or_captcha(html_text)
    if anti_reason:
        msg = f"检测到{anti_reason}，遵循安全边界自动中止，请前往网页端手动完成"
        on_log(f"[保护] {title}: {msg}")
        return {"ok": False, "skipped": True, "blocked_by_captcha": True, "elapsed": 0,
                "message": msg, "draft_path": ""}

    forms = parse_html_forms(html_text, entry_url)
    prompt_text, min_words = extract_page_prompt(html_text)
    base_dwell = behavior.sample_int(behavior.answer_dwell_min, behavior.answer_dwell_max)

    # =========================================================================
    # 分支 1: 独立考试 / 随堂测验 / 校级试卷 (exam)
    # =========================================================================
    if category == "exam":
        questions = extract_exam_questions(html_text)
        if not questions:
            if any(k in html_text for k in ("查看解析", "测试结果", "已提交", "您的得分")):
                on_log(f"[跳过] 试卷「{title}」已处于已交卷/成绩查看状态")
                return {"ok": True, "skipped": True, "blocked_by_captcha": False, "elapsed": 0,
                        "message": "试卷已完成", "draft_path": ""}
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": 0,
                    "message": "未在试卷页解析到标准作答控件（可能为前端异步动态加载试卷，建议点「浏览器打开」作答）", "draft_path": ""}

        on_log(f"[试卷] 「{title}」共解析到 {len(questions)} 道题目，开始生成答案...")
        answers: Dict[str, Any] = dict(preset_answers)
        unsolved = [q for q in questions if q["qid"] not in answers]
        if unsolved:
            solved_map = ai.solve_exam_questions(unsolved, page_context=prompt_text)
            answers.update(solved_map)

        draft_doc = {
            "taskid": tid,
            "title": title,
            "entry_url": entry_url,
            "question_count": len(questions),
            "answered_count": len(answers),
            "questions": questions,
            "answers": answers,
        }
        draft_path = _save_draft_text(tid, title, "_exam_answers.json", json.dumps(draft_doc, ensure_ascii=False, indent=2))

        if not answers:
            msg = f"未配置 AI 助答且页面无内嵌标答，已导出题目清单至 {draft_path}（请先在「AI 助答配置」填入 Key 后重试，避免交白卷）"
            on_log(f"[提示] {title}: {msg}")
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": 0,
                    "message": msg, "draft_path": draft_path}

        # 按题量做拟人作答停留（不超过策略允许上限）
        exam_dwell = min(max(base_dwell, len(questions) * 2), max(base_dwell * 2, 180)) if base_dwell > 0 else 0
        ok_wait, elapsed = _dwell_with_progress(
            controller, exam_dwell, title, "模拟试卷逐题作答中", idx, total_count, succeeded, failed, skipped,
            detail=f"已解 {len(answers)}/{len(questions)} 题",
        )
        if not ok_wait:
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "用户已停止", "draft_path": draft_path}

        if not ai_cfg.auto_submit_exam:
            msg = f"已按配置仅保存答题草稿({len(answers)}/{len(questions)} 题)至 {draft_path}，未自动交卷"
            on_log(f"[草稿] {title}: {msg}")
            return {"ok": True, "draft_only": True, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": msg, "draft_path": draft_path}

        target_form = _pick_best_form(forms, prefer_controls=True)
        if target_form is None:
            msg = f"答案已生成并保存至 {draft_path}，但页面未暴露标准交卷表单，请到网页端核对提交"
            on_log(f"[提示] {title}: {msg}")
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": msg, "draft_path": draft_path}

        ok_sub, sub_msg = submit_parsed_form(
            session, target_form, answers, referer=entry_url, stop_event=controller.stop_event, on_log=on_log
        )
        if ok_sub:
            on_log(f"[交卷] 试卷「{title}」已提交 {len(answers)}/{len(questions)} 题 | 停留 {elapsed}s | 草稿已留存: {draft_path}")
        else:
            on_log(f"[警告] 试卷「{title}」提交未通过({sub_msg}) | 答题草稿已留存: {draft_path}")
        return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": sub_msg, "draft_path": draft_path}

    # =========================================================================
    # 分支 2: 主观写作 / 作文 / 翻译 (writing)
    # =========================================================================
    if category == "writing":
        writing_sid = _extract_writing_sid(html_text) if is_internal else ""
        api_prompt, api_title = ("", "")
        if writing_sid:
            api_prompt, api_title = _fetch_writing_subject(
                session, writing_sid, entry_url, controller.stop_event, on_log
            )
        effective_prompt = api_prompt or prompt_text
        effective_title = api_title or title
        sample_essay = welearn_common.extract_writing_sample_essay(html_text) if not custom_text else ""
        if custom_text:
            essay_text, src_tag = custom_text, "user"
        elif sample_essay and len(sample_essay.split()) >= max(20, min_words // 2):
            essay_text, src_tag = sample_essay, "sample"
        else:
            essay_text, src_tag = ai.generate_writing(effective_title, effective_prompt, min_words=min_words)
        src_cn = {"user": "自定义正文", "sample": "课件内置范文", "ai": "AI 按题干生成", "fallback": "结构化离线英文模板"}[src_tag]
        draft_path = _save_draft_text(tid, title, "_writing.txt", essay_text)
        on_log(f"[写作] 「{title}」已准备提交正文({src_cn}，约 {len(essay_text.split())} 词) | 草稿: {draft_path}")

        ok_wait, elapsed = _dwell_with_progress(
            controller, base_dwell, title, "模拟主观写作与润色中", idx, total_count, succeeded, failed, skipped,
            detail=f"{src_cn} · 停留 {base_dwell}s",
        )
        if not ok_wait:
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "用户已停止", "draft_path": draft_path}

        # 优先使用平台原生 /ajax/Essay.aspx?srcType=ajax&action=setask&sid=...&tid=... 接口
        if writing_sid and is_internal:
            ts_ms = int(time.time() * 1000)
            submit_url = (
                f"{welearn_common.ESSAY_AJAX_URL}?srcType=ajax&action=setask"
                f"&sid={quote(writing_sid)}&tid={quote(tid)}&nocache={ts_ms}"
            )
            resp_essay = welearn_common.request_with_retry(
                session,
                "POST",
                submit_url,
                data={
                    "action": "setask",
                    "sid": writing_sid,
                    "tid": tid,
                    "title": effective_title,
                    "content": essay_text,
                    "seconds": str(max(30, elapsed)),
                    "nocache": str(ts_ms),
                },
                headers=welearn_common.build_ajax_headers(entry_url),
                stop_event=controller.stop_event,
                on_log=on_log,
            )
            ok_sub, sub_msg = _check_submit_response(resp_essay)
            on_log(f"[{'完成' if ok_sub else '警告'}] 写作「{title}」Essay API(setask) 提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        target_form = _pick_best_form(forms, prefer_textarea=True)
        if target_form is not None:
            field_values: Dict[str, Any] = {}
            ta_fields = [f for f in target_form["text_fields"] if f["tag"] == "textarea"]
            if ta_fields:
                field_values[ta_fields[0]["name"]] = essay_text
            elif target_form["text_fields"]:
                field_values[target_form["text_fields"][0]["name"]] = essay_text
            # 如有标题栏顺手补全
            for tf in target_form["text_fields"]:
                if tf["name"] not in field_values and any(k in tf["name"].lower() for k in ("title", "subject", "headline")):
                    field_values[tf["name"]] = title
            ok_sub, sub_msg = submit_parsed_form(
                session, target_form, field_values, referer=entry_url, stop_event=controller.stop_event, on_log=on_log
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 写作「{title}」表单提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        # 无 <form> 时尝试页面内解析出的 AJAX 写作接口（如 /ajax/Essay.aspx）
        ajax_hint = extract_ajax_submit_hint(html_text, entry_url)
        if ajax_hint:
            if not welearn_common.is_welearn_url(ajax_hint["url"]):
                raise WelearnError("提交地址不属于课程平台，正文已保存在本地")
            resp_ajax = welearn_common.request_with_retry(
                session,
                "POST",
                ajax_hint["url"],
                data={
                    "action": ajax_hint["action"],
                    "taskid": tid,
                    "cid": cid,
                    "uid": uid,
                    "classid": classid,
                    "content": essay_text,
                    "title": title,
                },
                headers={"Referer": entry_url, "X-Requested-With": "XMLHttpRequest"},
                stop_event=controller.stop_event,
                on_log=on_log,
            )
            ok_sub, sub_msg = _check_submit_response(resp_ajax)
            on_log(f"[{'完成' if ok_sub else '警告'}] 写作「{title}」AJAX 提交({ajax_hint['url']}): {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        msg = f"页面未提供标准写作提交表单，正文已保存至 {draft_path}，可一键复制后在网页端粘贴提交"
        on_log(f"[提示] {title}: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": draft_path}

    # =========================================================================
    # 分支 3: 口语录音 / 语音跟读评测 (oral)
    # =========================================================================
    if category == "oral":
        audio_bytes: bytes
        audio_name: str
        audio_dur: float
        script_text = custom_text
        if custom_file:
            audio_bytes = Path(custom_file).read_bytes()
            audio_name = Path(custom_file).name
            audio_dur = max(4.0, float(base_dwell))
            draft_path = custom_file
            on_log(f"[口语] 「{title}」使用指定本地音频文件: {audio_name} ({len(audio_bytes)} 字节)")
        elif ai_cfg.auto_generate_assets:
            if not script_text:
                script_text, script_src = ai.generate_oral_script(title, prompt_text)
            else:
                script_src = "user"
            audio_bytes, audio_dur, engine_desc = synthesize_english_wav(script_text)
            if "兜底" in engine_desc:
                raise WelearnError("语音合成失败，未上传无语音的占位音频，请绑定有效录音")
            audio_name = f"{_safe_filename(title, 'oral')}.wav"
            draft_path = _save_draft_bytes(tid, title, "_oral.wav", audio_bytes)
            on_log(
                f"[口语] 「{title}」已通过 {engine_desc} 生成英文朗读音频({audio_dur:.1f}s, 来源:{script_src}) -> {draft_path}"
            )
        else:
            msg = "未选择本地音频文件且已关闭自动合成语音，跳过此口语任务"
            on_log(f"[跳过] {title}: {msg}")
            return {"ok": False, "skipped": True, "blocked_by_captcha": False, "elapsed": 0,
                    "message": msg, "draft_path": ""}

        oral_dwell = max(base_dwell, int(round(audio_dur))) if base_dwell > 0 else 0
        ok_wait, elapsed = _dwell_with_progress(
            controller, oral_dwell, title, "模拟口语朗读与录音中", idx, total_count, succeeded, failed, skipped,
            detail=f"音频 {audio_dur:.1f}s",
        )
        if not ok_wait:
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "用户已停止", "draft_path": draft_path}

        target_form = _pick_best_form(forms, prefer_file=True)
        if target_form and target_form["file_fields"]:
            file_field = target_form["file_fields"][0]["name"]
            extra_fields: Dict[str, Any] = {}
            if script_text and target_form["text_fields"]:
                extra_fields[target_form["text_fields"][0]["name"]] = script_text
            ctype = mimetypes.guess_type(audio_name)[0] or "audio/wav"
            ok_sub, sub_msg = submit_parsed_form(
                session,
                target_form,
                extra_fields,
                files=[(file_field, audio_name, audio_bytes, ctype)],
                referer=entry_url,
                stop_event=controller.stop_event,
                on_log=on_log,
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 口语「{title}」音频上传提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        msg = f"该口语页未提供文件上传表单（可能仅支持网页麦克风实时录播），英文朗读音频已合成保存至 {draft_path}"
        on_log(f"[提示] {title}: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": draft_path}

    # =========================================================================
    # 分支 4: 讨论区发帖 / 话题回帖 / 同伴互评 (discuss)
    # =========================================================================
    if category == "discuss":
        existing_replies = extract_existing_replies(html_text)
        if custom_text:
            reply_text, src_tag = custom_text, "user"
        else:
            reply_text, src_tag = ai.generate_discussion_reply(title, prompt_text, existing_replies)
        draft_path = _save_draft_text(tid, title, "_discuss.txt", reply_text)
        on_log(f"[讨论] 「{title}」已准备发帖/互评内容(来源:{src_tag}) | 草稿: {draft_path}")

        ok_wait, elapsed = _dwell_with_progress(
            controller, base_dwell, title, "模拟浏览讨论帖与编辑回复中", idx, total_count, succeeded, failed, skipped,
            detail=f"停留 {base_dwell}s",
        )
        if not ok_wait:
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "用户已停止", "draft_path": draft_path}

        target_form = _pick_best_form(forms, prefer_textarea=True)
        if target_form is not None:
            field_values = {}
            ta_fields = [f for f in target_form["text_fields"] if f["tag"] == "textarea"]
            if ta_fields:
                field_values[ta_fields[0]["name"]] = reply_text
            elif target_form["text_fields"]:
                field_values[target_form["text_fields"][0]["name"]] = reply_text
            for tf in target_form["text_fields"]:
                low_name = tf["name"].lower()
                if tf["name"] in field_values:
                    continue
                if any(k in low_name for k in ("title", "subject")):
                    field_values[tf["name"]] = f"Re: {title}"
                elif tf["type"] == "number" or any(k in low_name for k in ("score", "grade", "point", "rate")):
                    field_values[tf["name"]] = str(random.randint(88, 96))
            # 若存在互评打分下拉/单选，跳过空占位项并选合理高分项
            for sel in target_form["select_fields"]:
                valid_opts = [
                    o for o in sel["options"]
                    if str(o.get("value") or "").strip() not in ("", "-1", "0")
                    and "请选择" not in str(o.get("label") or "")
                ]
                if valid_opts:
                    field_values[sel["name"]] = valid_opts[-1]["value"]
                elif sel["options"]:
                    field_values[sel["name"]] = sel["options"][-1]["value"]
            for rname, ropts in target_form["radio_groups"].items():
                if ropts:
                    field_values[rname] = ropts[-1]["value"]

            ok_sub, sub_msg = submit_parsed_form(
                session, target_form, field_values, referer=entry_url, stop_event=controller.stop_event, on_log=on_log
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 讨论「{title}」发帖/互评提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        msg = f"未检测到标准发帖表单，回复草稿已保存至 {draft_path}，可一键复制后在网页端发布"
        on_log(f"[提示] {title}: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": draft_path}

    # =========================================================================
    # 分支 5: 附件上传类作业 (attachment — TaskHomework.aspx)
    # =========================================================================
    if category == "attachment":
        upload_bytes: bytes
        upload_name: str
        note_text = custom_text
        if custom_file:
            upload_bytes = Path(custom_file).read_bytes()
            upload_name = Path(custom_file).name
            draft_path = custom_file
            on_log(f"[附件] 「{title}」使用指定本地附件: {upload_name} ({len(upload_bytes)} 字节)")
        elif ai_cfg.auto_generate_assets:
            if not note_text:
                note_text, src_tag = ai.generate_writing(title, prompt_text, min_words=min_words)
            else:
                src_tag = "user"
            upload_bytes = build_docx_bytes(title, note_text)
            upload_name = f"{_safe_filename(title, 'homework')}.docx"
            draft_path = _save_draft_bytes(tid, title, ".docx", upload_bytes)
            on_log(f"[附件] 「{title}」已自动生成规范 Word 附件(来源:{src_tag}) -> {draft_path}")
        else:
            msg = "未选择本地上传附件且已关闭自动生成 Word 附件，跳过此作业"
            on_log(f"[跳过] {title}: {msg}")
            return {"ok": False, "skipped": True, "blocked_by_captcha": False, "elapsed": 0,
                    "message": msg, "draft_path": ""}

        ok_wait, elapsed = _dwell_with_progress(
            controller, base_dwell, title, "模拟核对与上传附件作业中", idx, total_count, succeeded, failed, skipped,
            detail=f"文件 {upload_name}",
        )
        if not ok_wait:
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "用户已停止", "draft_path": draft_path}

        target_form = _pick_best_form(forms, prefer_file=True)
        if target_form and target_form["file_fields"]:
            file_field = target_form["file_fields"][0]["name"]
            extra_fields = {}
            ta_fields = [f for f in target_form["text_fields"] if f["tag"] == "textarea"]
            if ta_fields:
                extra_fields[ta_fields[0]["name"]] = note_text or f"Completed assignment: {title}"
            ctype = mimetypes.guess_type(upload_name)[0] or "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ok_sub, sub_msg = submit_parsed_form(
                session,
                target_form,
                extra_fields,
                files=[(file_field, upload_name, upload_bytes, ctype)],
                referer=entry_url,
                stop_event=controller.stop_event,
                on_log=on_log,
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 附件「{title}」上传提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        # 部分作业页仅支持正文提交不要求附件
        if not custom_file and note_text and target_form and target_form["text_fields"]:
            tf = target_form["text_fields"][0]["name"]
            ok_sub, sub_msg = submit_parsed_form(
                session, target_form, {tf: note_text or title}, referer=entry_url,
                stop_event=controller.stop_event, on_log=on_log,
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 作业「{title}」正文表单提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": draft_path}

        msg = f"作业页未暴露标准文件上传表单，附件已保存至 {draft_path}，可前往网页端直接上传"
        on_log(f"[提示] {title}: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": draft_path}

    # =========================================================================
    # 分支 6: 外链与站内普通阅读/视频/通知任务 (external)
    # =========================================================================
    ok_wait, elapsed = _dwell_with_progress(
        controller, base_dwell, title, "模拟浏览阅读外链任务中", idx, total_count, succeeded, failed, skipped,
        detail=f"停留 {base_dwell}s",
    )
    if not ok_wait:
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": "用户已停止", "draft_path": ""}

    if is_internal and "punchtasksubmit.aspx" in entry_url.lower():
        periods = _parse_punch_periods(html_text)
        now_dt = datetime.now()
        due_period = None
        for p in periods:
            if p["status"] != "0" or not p["punch_id"]:
                continue
            b_dt = _parse_punch_dt(p["begin"])
            e_dt = _parse_punch_dt(p["end"])
            if b_dt and e_dt and b_dt <= now_dt <= e_dt:
                due_period = p
                break
        if not due_period:
            on_log(f"[跳过] 打卡任务「{title}」当前没有处于打卡窗口内的待打卡周期")
            return {"ok": True, "skipped": True, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "当前没有待打卡周期", "draft_path": ""}
        viewstate = _hidden_input_value(html_text, "__VIEWSTATE")
        if not viewstate:
            msg = "打卡页面缺少 __VIEWSTATE，请前往网页端手动提交"
            on_log(f"[警告] {title}: {msg}")
            return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": msg, "draft_path": ""}
        punch_form = {
            "__VIEWSTATE": viewstate,
            "__VIEWSTATEGENERATOR": _hidden_input_value(html_text, "__VIEWSTATEGENERATOR") or "7AFD0A8B",
            "ctl00$baseMaterContent$taAnswer": custom_text or "已完成本次学习任务。",
            "ctl00$baseMaterContent$hdFName": "",
            "ctl00$baseMaterContent$uploadvalue": "",
            "ctl00$baseMaterContent$hdSessionID": _hidden_input_value(html_text, "ctl00$baseMaterContent$hdSessionID"),
            "ctl00$baseMaterContent$hdAuth": _hidden_input_value(html_text, "ctl00$baseMaterContent$hdAuth"),
            "ctl00$baseMaterContent$hiddenPunchID": due_period["punch_id"],
            "ctl00$baseMaterContent$hiddenSeconds": str(max(30, elapsed)),
            "ctl00$baseMaterContent$btnSubmit": "提 交",
        }
        resp_punch = welearn_common.request_with_retry(
            session,
            "POST",
            entry_url,
            data=punch_form,
            headers={"Referer": course_ref, "Content-Type": "application/x-www-form-urlencoded"},
            stop_event=controller.stop_event,
            on_log=on_log,
        )
        p_html = str(getattr(resp_punch, "text", "") or "")
        if re.search(r"已完成本次打卡任务|已打卡|success", p_html, re.I):
            on_log(f"[完成] 打卡任务「{title}」已提交并确认(punchId={due_period['punch_id']})")
            return {"ok": True, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": "打卡完成", "draft_path": ""}
        msg = "服务端未确认打卡成功，请到网页端核对"
        on_log(f"[警告] 打卡任务「{title}」: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": ""}

    if is_internal:
        # 站内普通任务若存在确认完成/已读表单，自动提交
        target_form = _pick_best_form(forms)
        if target_form is not None and (target_form["submit_buttons"] or target_form["hidden_fields"]):
            extra_fields = {}
            if custom_text and target_form["text_fields"]:
                extra_fields[target_form["text_fields"][0]["name"]] = custom_text
            ok_sub, sub_msg = submit_parsed_form(
                session, target_form, extra_fields, referer=entry_url,
                stop_event=controller.stop_event, on_log=on_log,
            )
            on_log(f"[{'完成' if ok_sub else '警告'}] 站内任务「{title}」确认提交: {sub_msg}")
            return {"ok": ok_sub, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                    "message": sub_msg, "draft_path": ""}
        on_log(f"[完成] 站内阅读/通知任务「{title}」已完成访问与 {elapsed} 秒拟人停留")
        return {"ok": True, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": f"已访问并停留 {elapsed} 秒", "draft_path": ""}

    # 第三方外链检测是否需要额外第三方账号登录
    low_html = html_text.lower()
    if BeautifulSoup(low_html, "html.parser").select_one("input[type=password]") or any(
        k in low_html for k in ("请先登录", "账号登录")
    ):
        msg = "第三方外链需要独立登录，已完成访问记录，请点击「浏览器打开」手动登录完成"
        on_log(f"[提示] 外链「{title}」: {msg}")
        return {"ok": False, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
                "message": msg, "draft_path": ""}

    on_log(f"[完成] 外链任务「{title}」已访问并拟人停留 {elapsed} 秒")
    return {"ok": True, "skipped": False, "blocked_by_captcha": False, "elapsed": elapsed,
            "message": f"外链已访问并停留 {elapsed} 秒", "draft_path": ""}


def _extract_writing_sid(html_text: str) -> str:
    """从 TaskWriting.aspx 提取作文题目 ID(sid)，兼容 li_elist_ 与 var SID 两种写法。"""
    text = html_text or ""
    for pat in (r"\bli_elist_(\d+)\b", r"""\bvar\s+SID\s*=\s*['"](\d+)['"]"""):
        m = re.search(pat, text, re.I)
        if m:
            return m.group(1)
    return ""


def _fetch_writing_subject(session, sid: str, referer: str, stop_event, on_log) -> Tuple[str, str]:
    """调用 /ajax/subject.aspx?srcType=ajax&gss={sid} 读取真实作文题目与标题。"""
    if not sid:
        return "", ""
    try:
        ts_ms = int(time.time() * 1000)
        url = f"{welearn_common.SUBJECT_AJAX_URL}?srcType=ajax&gss={quote(str(sid))}&nocache={ts_ms}"
        resp = welearn_common.request_with_retry(
            session,
            "GET",
            url,
            headers=welearn_common.build_ajax_headers(referer),
            stop_event=stop_event,
            on_log=on_log,
        )
        data = welearn_common.response_json(resp)
        if not isinstance(data, dict) or str(data.get("ret", "")) != "0" or not data.get("subject"):
            return "", ""
        subj = data["subject"]
        if isinstance(subj, str):
            return subj.strip(), ""
        if isinstance(subj, dict):
            parts: List[str] = []
            title_out = ""
            for k in ("exTitle", "Title", "title", "Content", "content", "Requirement", "requirement", "Question", "question", "Instruction", "instruction", "Hints", "hints", "Tips", "tips", "brief"):
                v = subj.get(k)
                if v:
                    vs = str(v).strip()
                    if not title_out and k.lower() in ("extitle", "title"):
                        title_out = vs[:120]
                    parts.append(f"{k}: {vs}")
            return "\n".join(parts).strip(), title_out
    except welearn_common.SessionExpiredError:
        raise
    except Exception:
        return "", ""
    return "", ""


def _parse_punch_periods(html_text: str) -> List[Dict[str, str]]:
    """解析 PunchTaskSubmit.aspx 的打卡周期列表。"""
    text = html_text or ""
    punch_ids = re.findall(r"""\bid\s*=\s*['"]punchId(\d+)['"]""", text, re.I)
    periods: List[Dict[str, str]] = []
    for idx, m in enumerate(
        re.finditer(r"ChangePunchNo\(\s*this\s*,\s*\d+\s*,\s*(\d)\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)", text, re.I)
    ):
        pid = punch_ids[idx] if idx < len(punch_ids) else ""
        periods.append({
            "punch_id": pid,
            "status": m.group(1),
            "begin": m.group(2),
            "end": m.group(3),
            "task_end": m.group(4),
        })
    return periods


def _parse_punch_dt(raw: str) -> Optional[datetime]:
    s = (raw or "").strip().replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _hidden_input_value(html_text: str, field_id: str) -> str:
    m = re.search(
        rf"""<input\b[^>]*\b(?:id|name)\s*=\s*['"]{re.escape(field_id)}['"][^>]*\bvalue\s*=\s*['"]([^'"]*)['"]""",
        html_text or "",
        re.I,
    )
    return m.group(1) if m else ""


def _pick_best_form(
    forms: List[Dict[str, Any]],
    *,
    prefer_file: bool = False,
    prefer_textarea: bool = False,
    prefer_controls: bool = False,
) -> Optional[Dict[str, Any]]:
    if not forms:
        return None

    def _score(f: Dict[str, Any]) -> int:
        s = 0
        if f.get("method") == "POST":
            s += 2
        if prefer_file and f.get("file_fields"):
            s += 10
        if prefer_textarea and any(t.get("tag") == "textarea" for t in f.get("text_fields") or []):
            s += 8
        if prefer_controls:
            s += len(f.get("radio_groups") or {}) * 3 + len(f.get("checkbox_groups") or {}) * 3
            s += len(f.get("select_fields") or {}) * 2 + len(f.get("text_fields") or {})
        if f.get("submit_buttons"):
            s += 2
        return s

    return max(forms, key=_score)
