"""核心通信与数据解析模块: 异常定义、线程安全会话、加密认证、容错请求、课程/单元/小节查询及目标校验。"""
from __future__ import annotations

import base64
import email.utils
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import urljoin, urlparse

import tls_client

AJAX_BASE = "https://welearn.sflep.com"
DEFAULT_TIMEOUT_SECONDS = 20


class LoginError(Exception):
    """账号密码错误或登录流程失败。"""


class WelearnError(Exception):
    """业务流程异常(响应异常、空课程列表、任务被停止等)。"""


class ThreadSafeSession:
    """为底层会话对象提供线程安全访问保护与默认超时，防止并发读写竞态。"""

    def __init__(self, inner: Any, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS):
        self._inner = inner
        self._lock = threading.RLock()
        self._timeout = timeout_seconds

    def _call(self, method_name: str, url: str, **kwargs):
        with self._lock:
            fn = getattr(self._inner, method_name)
            try:
                if "timeout_seconds" not in kwargs and isinstance(self._inner, tls_client.Session):
                    kwargs["timeout_seconds"] = self._timeout
                return fn(url, **kwargs)
            except TypeError:
                kwargs.pop("timeout_seconds", None)
                return fn(url, **kwargs)

    def get(self, url: str, **kwargs):
        return self._call("get", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self._call("post", url, **kwargs)

    def __getattr__(self, item: str):
        return getattr(self._inner, item)


def new_session() -> ThreadSafeSession:
    raw = tls_client.Session(client_identifier="chrome_120", debug=False)
    return ThreadSafeSession(raw)


def to_hex_byte_array(byte_array) -> str:
    return "".join([f"{byte:02x}" for byte in byte_array])


def generate_cipher_text(password: str, now_ms: Optional[int] = None) -> Tuple[str, int]:
    """按平台登录认证规范生成加密密码与校验时间戳。"""
    t0 = int(round(now_ms if now_ms is not None else time.time() * 1000))
    pwd_bytes = password.encode("utf-8")
    v = (t0 >> 16) & 0xFF
    for byte in pwd_bytes:
        v ^= byte
    remainder = v % 100
    t1 = (t0 // 100) * 100 + remainder
    p1 = to_hex_byte_array(pwd_bytes)
    raw = f"{t1}*{p1}".encode("utf-8")
    encoded = base64.b64encode(raw).decode("utf-8")
    return encoded, t1


def parse_numeric_param(
    text: str,
    min_value: Optional[int] = None,
    max_value: Optional[int] = None,
) -> Union[int, Tuple[int, int]]:
    """解析 '30' -> 30; '10,30' -> (10, 30); 非法输入抛 ValueError。"""
    text = (text or "").strip().replace("，", ",")
    if not text:
        raise ValueError("参数不能为空(可填单个数值如 90，或区间如 80,98)")
    if "," in text:
        parts = text.split(",")
        if len(parts) != 2:
            raise ValueError(f"格式异常: {text!r}(区间格式应为 最小值,最大值)")
        lo, hi = int(parts[0].strip()), int(parts[1].strip())
        if lo > hi:
            raise ValueError(f"格式异常: {text!r}(下限不能大于上限)")
        if min_value is not None and lo < min_value:
            raise ValueError(f"数值不能小于 {min_value}")
        if max_value is not None and hi > max_value:
            raise ValueError(f"数值不能大于 {max_value}")
        return lo, hi
    val = int(text)
    if min_value is not None and val < min_value:
        raise ValueError(f"数值不能小于 {min_value}")
    if max_value is not None and val > max_value:
        raise ValueError(f"数值不能大于 {max_value}")
    return val


def _noop(_msg: str) -> None:
    pass


def _sleep_cancelable(seconds: float, stop_event: Optional[threading.Event]) -> bool:
    if seconds <= 0:
        return not (stop_event and stop_event.is_set())
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return not (stop_event and stop_event.is_set())


def request_with_retry(
    session: Any,
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff: float = 1.0,
    stop_event: Optional[threading.Event] = None,
    on_log: Callable[[str], None] = _noop,
    **kwargs,
):
    """带指数退避与停止响应的健壮网络请求封装，避免单次校园网抖动导致任务中断。"""
    last_exc: Optional[Exception] = None
    fn = session.get if method.upper() == "GET" else session.post
    for attempt in range(1, max(1, retries) + 1):
        if stop_event is not None and stop_event.is_set():
            raise WelearnError("已停止")
        try:
            return fn(url, **kwargs)
        except (LoginError, WelearnError):
            raise
        except Exception as e:
            last_exc = e
            if attempt >= retries:
                break
            delay = backoff * attempt
            on_log(f"[重试] 网络请求波动({e})，{delay:.1f} 秒后进行第 {attempt + 1}/{retries} 次重试...")
            if not _sleep_cancelable(delay, stop_event):
                raise WelearnError("已停止")
    raise WelearnError(f"网络请求失败(已重试 {retries} 次): {last_exc}")


def _extract_raw_query_params(url: str) -> Dict[str, str]:
    """按原始 URL 编码形式提取 query 参数，既不依赖固定下标也不破坏原编码。"""
    query = urlparse(url).query
    result: Dict[str, str] = {}
    for pair in query.split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            result[k] = v
    return result


def _get_header_ci(headers: Any, name: str) -> Optional[str]:
    if not headers:
        return None
    val = headers.get(name)
    if val is not None:
        return val
    target = name.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return v
    return None


def _compute_server_clock_offset_ms(headers: Any) -> int:
    """根据 HTTP Date 响应头估算服务器与本机时钟偏差(毫秒)，兼容时钟不准的机器。"""
    date_hdr = _get_header_ci(headers, "Date")
    if not date_hdr:
        return 0
    try:
        srv_ts = email.utils.parsedate_to_datetime(str(date_hdr)).timestamp()
        diff_ms = int(round((srv_ts - time.time()) * 1000))
        # 仅当偏差大于 3 秒时介入校准，避免小抖动引入误差
        return diff_ms if abs(diff_ms) > 3000 else 0
    except Exception:
        return 0


def login(
    session,
    user: str,
    pwd: str,
    on_log: Callable[[str], None] = _noop,
    stop_event: Optional[threading.Event] = None,
) -> None:
    """在指定会话上完成登录认证; 密码错误抛 LoginError，任务停止抛 WelearnError。"""
    if stop_event is not None and stop_event.is_set():
        raise WelearnError("已停止")
    try:
        response = request_with_retry(
            session,
            "GET",
            "https://welearn.sflep.com/user/prelogin.aspx?loginret=http://welearn.sflep.com/user/loginredirect.aspx",
            stop_event=stop_event,
            on_log=on_log,
            allow_redirects=False,
        )
        rurl = _get_header_ci(response.headers, "Location")
        if not rurl:
            raise LoginError("预登录重定向地址缺失，请检查网络或稍后重试")

        clock_offset_ms = _compute_server_clock_offset_ms(response.headers)
        params = _extract_raw_query_params(rurl)
        code_challenge = params.get("code_challenge")
        state = params.get("state")
        if not code_challenge or not state:
            raise LoginError("预登录参数解析失败，平台登录协议可能已变更")

        rturl = (
            f"/connect/authorize/callback?client_id=welearn_web"
            f"&redirect_uri=https%3A%2F%2Fwelearn.sflep.com%2Fsignin-sflep"
            f"&response_type=code&scope=openid%20profile%20email%20phone%20address"
            f"&code_challenge={code_challenge}&code_challenge_method=S256"
            f"&state={state}&x-client-SKU=ID_NET472&x-client-ver=6.32.1.0"
        )
        on_log("正在验证账号并建立学习会话...")

        max_attempts = 5
        for attempt in range(1, max_attempts + 1):
            if stop_event is not None and stop_event.is_set():
                raise WelearnError("已停止")
            now_ms = int(round(time.time() * 1000)) + clock_offset_ms
            enpwd = generate_cipher_text(pwd, now_ms=now_ms)
            form_data = {
                "rturl": rturl,
                "account": user,
                "pwd": str(enpwd[0]),
                "ts": str(enpwd[1]),
            }
            response = request_with_retry(
                session,
                "POST",
                "https://sso.sflep.com/idsvr/account/login",
                data=form_data,
                stop_event=stop_event,
                on_log=on_log,
            )
            try:
                rt_json = response.json()
            except Exception as e:
                raise LoginError(f"登录接口返回非 JSON 数据(HTTP {getattr(response, 'status_code', '?')}): {e}")

            code = rt_json.get("code", -1)
            if code == -1:
                # 极少数跨边界时钟偏差重试并再次校准 Date 头
                clock_offset_ms = _compute_server_clock_offset_ms(response.headers) or clock_offset_ms
                if attempt >= max_attempts:
                    msg = rt_json.get("msg") or "认证参数校验未通过"
                    raise LoginError(f"登录校验失败: {msg}")
                if not _sleep_cancelable(0.35, stop_event):
                    raise WelearnError("已停止")
                continue

            if code == 1:
                raise LoginError("账号或密码错误!")

            if code != 0:
                msg = rt_json.get("msg") or f"状态码 {code}"
                raise LoginError(f"登录失败: {msg}")

            data_path = rt_json.get("data")
            if not data_path:
                raise LoginError("登录返回回调地址为空")

            next_url = urljoin("https://sso.sflep.com/idsvr/", str(data_path).lstrip("/"))
            if str(data_path).startswith("/"):
                next_url = "https://sso.sflep.com/idsvr" + str(data_path)
            elif str(data_path).startswith("http"):
                next_url = str(data_path)

            for _hop in range(15):
                if stop_event is not None and stop_event.is_set():
                    raise WelearnError("已停止")
                resp = request_with_retry(
                    session,
                    "GET",
                    next_url,
                    stop_event=stop_event,
                    on_log=on_log,
                    allow_redirects=False,
                )
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = _get_header_ci(resp.headers, "Location")
                    if not loc:
                        break
                    next_url = urljoin(next_url, loc)
                else:
                    break

            on_log("登录成功，已获取学习会话")
            return
    except (LoginError, WelearnError):
        raise
    except Exception as e:
        raise LoginError(f"登录请求异常: {e}")


def fetch_courses(session, stop_event: Optional[threading.Event] = None) -> List[dict]:
    response = request_with_retry(
        session,
        "GET",
        "https://welearn.sflep.com/ajax/authCourse.aspx?action=gmc",
        headers={"Referer": "https://welearn.sflep.com/2019/student/index.aspx"},
        stop_event=stop_event,
    )
    try:
        clist = response.json().get("clist", [])
    except Exception as e:
        raise WelearnError(f"解析课程列表失败(登录会话可能已失效): {e}")
    if not clist:
        raise WelearnError("未查询到任何课程，可能登录状态失效或账号下暂无课程")
    return clist


def get_course_ids(session, cid: str, stop_event: Optional[threading.Event] = None) -> Tuple[str, str]:
    response = request_with_retry(
        session,
        "GET",
        f"https://welearn.sflep.com/student/course_info.aspx?cid={cid}",
        stop_event=stop_event,
    )
    uid_m = re.search(r'"uid":(.*?),', response.text)
    class_m = re.search(r'"classid":"(.*?)"', response.text)
    if not uid_m or not class_m:
        raise WelearnError("解析课程信息失败，请重新登录或刷新课程")
    return uid_m.group(1), class_m.group(1)


def fetch_units(session, cid: str, uid: str, stop_event: Optional[threading.Event] = None) -> List[dict]:
    response = request_with_retry(
        session,
        "GET",
        "https://welearn.sflep.com/ajax/StudyStat.aspx",
        params={"action": "courseunits", "cid": cid, "uid": uid},
        headers={"Referer": "https://welearn.sflep.com/2019/student/course_info.aspx"},
        stop_event=stop_event,
    )
    try:
        return response.json()["info"]
    except Exception as e:
        raise WelearnError(f"解析课程单元列表失败: {e}")


def normalize_targets(units, sections=None) -> Tuple[bool, Optional[List[int]], Optional[Dict[int, List[int]]]]:
    """解析任务目标为 (是否全部单元, 单元编号列表, {单元编号: [小节编号]})。"""
    if isinstance(units, str):
        raise ValueError("单元编号格式错误(不支持字符串)")
    all_units = units in (0, None)
    if all_units:
        unit_list = None
    elif isinstance(units, int):
        if units < 1:
            raise ValueError("单元编号从 1 开始")
        unit_list = [units]
    else:
        try:
            unit_list = sorted({int(u) for u in units})
        except (TypeError, ValueError):
            raise ValueError("单元编号格式错误")
        if not unit_list:
            raise ValueError("未选择任何单元(请勾选单元或勾选全部单元)")
        if unit_list[0] < 1:
            raise ValueError("单元编号从 1 开始")

    if isinstance(sections, str):
        raise ValueError("小节编号格式错误(不支持字符串)")
    if sections in (None, {}, 0):
        return all_units, unit_list, None
    if all_units:
        raise ValueError("指定小节时请选择具体单元(不能与全部单元同用)")

    if isinstance(sections, dict):
        section_map: Dict[int, List[int]] = {}
        for u, secs in sections.items():
            if isinstance(secs, str):
                raise ValueError("小节编号格式错误(不支持字符串)")
            try:
                uno, sec_list = int(u), [int(s) for s in secs]
            except (TypeError, ValueError):
                raise ValueError("小节编号格式错误")
            sec_list = sorted(set(sec_list))
            if sec_list and sec_list[0] < 1:
                raise ValueError("小节编号从 1 开始")
            if sec_list:
                section_map[uno] = sec_list
    else:
        try:
            sec = int(sections)
        except (TypeError, ValueError):
            raise ValueError("小节编号格式错误")
        if sec < 1:
            raise ValueError("小节编号从 1 开始")
        section_map = {u: [sec] for u in unit_list or []}

    if not section_map:
        return all_units, unit_list, None
    for uno in section_map:
        if uno not in (unit_list or []):
            raise ValueError(f"单元 {uno} 未在选择的单元内，不能为其指定小节")
    return all_units, unit_list, section_map


def fetch_sections(
    session,
    cid: str,
    uid: str,
    unitidx: int,
    classid: str,
    stop_event: Optional[threading.Event] = None,
) -> List[dict]:
    """只读拉取指定单元(0-based)的小节列表。"""
    response = request_with_retry(
        session,
        "GET",
        f"https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves&cid={cid}&uid={uid}&unitidx={unitidx}&classid={classid}",
        headers={"Referer": f"https://welearn.sflep.com/2019/student/course_info.aspx?cid={cid}"},
        stop_event=stop_event,
    )
    if "异常" in response.text or "出错了" in response.text:
        raise WelearnError("单元不存在或已到达末尾")
    try:
        return response.json()["info"]
    except Exception as e:
        raise WelearnError(f"解析单元小节列表失败: {e}")
