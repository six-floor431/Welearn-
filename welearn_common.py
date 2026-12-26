"""核心通信与数据解析模块: 异常定义、线程安全会话、加密认证、容错请求、课程/单元/小节查询及目标校验。"""
from __future__ import annotations

import base64
import email.utils
import html as html_lib
import random
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, quote, urljoin, urlparse

import tls_client

AJAX_BASE = "https://welearn.sflep.com"
AJAX_SCO_URL = "https://welearn.sflep.com/Ajax/SCO.aspx"
TASK_LIST_URL = "https://welearn.sflep.com/ajax/task.aspx"
TASK_SCO_URL = "https://welearn.sflep.com/student/TaskSco.aspx"
TASK_WRITING_URL = "https://welearn.sflep.com/student/TaskWriting.aspx"
TASK_HOMEWORK_URL = "https://welearn.sflep.com/student/TaskHomework.aspx"
TASK_NORMAL_URL = "https://welearn.sflep.com/student/TaskNormal.aspx"
ESSAY_PAGE_URL = "https://welearn.sflep.com/student/Essay.aspx"
ESSAY_AJAX_URL = "https://welearn.sflep.com/ajax/Essay.aspx"
TEST_URL = "https://welearn.sflep.com/test/Test.aspx"
SCHOOL_TEST_URL = "https://welearn.sflep.com/test/SchoolTest.aspx"
DEFAULT_TIMEOUT_SECONDS = 25
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_BROWSER_HEADERS: Dict[str, str] = {
    "User-Agent": BROWSER_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "sec-ch-ua": '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_AUTO_RELOGIN_COOLDOWN_SEC = 8.0

TASK_CATEGORY_LABELS: Dict[str, str] = {
    "sco": "教材练习",
    "exam": "试卷测验",
    "writing": "主观写作",
    "oral": "口语录音",
    "discuss": "讨论互评",
    "attachment": "附件作业",
    "external": "外链阅读",
}


class LoginError(Exception):
    """账号密码错误或登录流程失败。"""


class WelearnError(Exception):
    """业务流程异常(响应异常、空课程列表、任务被停止等)。"""


class SessionExpiredError(WelearnError):
    """登录会话确实已失效或被平台踢出，需要重新认证。"""


def _noop(_msg: str) -> None:
    pass


def _upgrade_welearn_https(url: str) -> str:
    """防止站内 http://welearn.sflep.com 降级重定向导致 Secure 认证 Cookie 丢失。"""
    if not url:
        return url
    low = url.lower()
    if low.startswith("http://welearn.sflep.com"):
        return "https://" + url[len("http://"):]
    if low.startswith("http://sso.sflep.com"):
        return "https://" + url[len("http://"):]
    return url


def _is_login_redirect_location(loc: Optional[str]) -> bool:
    if not loc:
        return False
    low = str(loc).lower()
    return any(
        k in low
        for k in (
            "/user/prelogin.aspx",
            "prelogin.aspx",
            "sso.sflep.com/idsvr/account/login",
            "sso.sflep.com/idsvr/connect/authorize",
        )
    )


def is_session_expired_response(response: Any) -> bool:
    """精准判定服务端响应是否真正表示「未登录 / 会话已过期」。

    关键原则：WE Learn 正常已登录页面母版自带 `function loginSSO()` 与 `/user/prelogin.aspx` 链接，
    绝不能对完整业务 HTML 页面做宽泛子串误判；仅匹配真正的登录重定向、极短重定向脚本或权限拒绝 JSON。
    """
    if response is None:
        return False

    status_code = int(getattr(response, "status_code", 200) or 200)
    headers = getattr(response, "headers", None)
    if status_code in _REDIRECT_STATUS_CODES:
        loc = _get_header_ci(headers, "Location")
        if _is_login_redirect_location(loc):
            return True

    text = str(getattr(response, "text", "") or "")
    stripped = text.lstrip("\ufeff").strip()

    # 1. AJAX JSON 明确的未授权/失效错误码（同时兼容 UTF-8 BOM 及仅提供 .json() 的响应对象）
    if not stripped or stripped.startswith("{"):
        try:
            data = response.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            ret = data.get("ret")
            mess = str(data.get("mess") or data.get("msg") or "")
            if str(ret) == "1002":
                return True
            if any(k in mess for k in ("未获得进行此项操作的权限", "未登录", "登录已过期", "会话已过期", "请重新登录")):
                return True
        if not stripped or stripped.startswith("{"):
            return False

    # 2. WE Learn 真实会话过期只返回 ~140~320 字节的裸 <script> 跳转片段，不含完整页面骨架
    if len(stripped) > 1600:
        return False

    low = stripped.lower()
    if any(marker in low for marker in ("<body", "<table", "<form", "action=gettasklist", "courseunits")):
        return False

    # 典型格式: <script type='text/javascript'>if(this==top) location.href='/user/prelogin.aspx?...'; else top.loginSSO();</script>
    if "prelogin.aspx" in low and ("location.href" in low or "window.location" in low or "top.location" in low):
        return True
    if "if(this==top)" in low and "loginsso" in low:
        return True
    if re.fullmatch(
        r"<script[^>]*>\s*(?:top\.|window\.)?loginsso\s*\(\s*\)\s*;?\s*</script>",
        stripped,
        re.I | re.S,
    ):
        return True
    if "alert('登录失败" in stripped or 'alert("登录失败' in stripped:
        return True
    return False


def response_ret_ok(resp: Any, allow_empty: bool = False) -> bool:
    """统一判断 /Ajax/SCO.aspx 等接口是否返回 ret=0，兼容 JSON 与文本格式。"""
    if resp is None:
        return False
    text = str(getattr(resp, "text", "") or "").strip()
    if not text:
        try:
            data = resp.json()
            if isinstance(data, dict) and "ret" in data:
                return data.get("ret") in (0, "0")
        except Exception:
            pass
        return allow_empty
    try:
        data = resp.json()
        if isinstance(data, dict) and "ret" in data:
            return data.get("ret") in (0, "0")
    except Exception:
        pass
    if '"ret":0' in text or '"ret": 0' in text:
        return True
    if '"ret"' in text:
        return False
    return allow_empty


class ThreadSafeSession:
    """线程安全 HTTP 会话包装：默认带真实浏览器头、安全重定向跟随与单飞自动续期。"""

    def __init__(self, inner: Any, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS):
        self._inner = inner
        self._lock = threading.RLock()
        self._relogin_lock = threading.Lock()
        self._timeout = timeout_seconds
        self._cred_user: str = ""
        self._cred_pwd: str = ""
        self._last_relogin_at: float = 0.0
        self._relogin_count: int = 0

    def bind_credentials(self, user: str, pwd: str) -> None:
        with self._lock:
            self._cred_user = str(user or "")
            self._cred_pwd = str(pwd or "")

    def clear_credentials(self) -> None:
        with self._lock:
            self._cred_user = ""
            self._cred_pwd = ""

    def can_auto_relogin(self) -> bool:
        return bool(self._cred_user and self._cred_pwd)

    def try_auto_relogin(
        self,
        *,
        on_log: Callable[[str], None] = _noop,
        stop_event: Optional[threading.Event] = None,
    ) -> bool:
        """加锁单飞自动续期：短时间内多个请求同时失效时仅重登一次，避免重复撞登录接口。"""
        if not self.can_auto_relogin():
            return False
        if stop_event is not None and stop_event.is_set():
            return False

        entered_at = time.monotonic()
        with self._relogin_lock:
            if stop_event is not None and stop_event.is_set():
                return False
            # 若刚在等待锁期间已被其他线程续期成功，直接复用新会话
            if self._last_relogin_at > entered_at:
                return True
            if self._last_relogin_at > 0 and (time.monotonic() - self._last_relogin_at) < _AUTO_RELOGIN_COOLDOWN_SEC:
                return False
            user, pwd = self._cred_user, self._cred_pwd
            if not user or not pwd:
                return False
            on_log("[会话] 检测到登录态失效，正在自动重新认证续期...")
            try:
                login(self, user, pwd, on_log=on_log, stop_event=stop_event)
                self._last_relogin_at = time.monotonic()
                self._relogin_count += 1
                on_log("[会话] 自动续期成功，继续执行当前操作。")
                return True
            except Exception as e:
                on_log(f"[警告] 自动续期失败({e})，请重新登录。")
                return False

    def close(self) -> None:
        self.clear_credentials()
        with self._lock:
            close_fn = getattr(self._inner, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def _raw_call(self, method_name: str, url: str, **kwargs):
        fn = getattr(self._inner, method_name)
        is_tls = isinstance(self._inner, tls_client.Session)
        if is_tls and "timeout_seconds" not in kwargs and "timeout" not in kwargs:
            kwargs["timeout_seconds"] = self._timeout
        try:
            return fn(url, **kwargs)
        except TypeError:
            kwargs.pop("timeout_seconds", None)
            return fn(url, **kwargs)

    def _call(self, method_name: str, url: str, **kwargs):
        with self._lock:
            # 默认安全跟随非登录页重定向，避免 301/302 空壳导致页面解析失败，且遇到登录页立即止步
            explicit_redirect = "allow_redirects" in kwargs
            want_follow = bool(kwargs.get("allow_redirects")) if explicit_redirect else True

            if not want_follow:
                return self._raw_call(method_name, url, **kwargs)

            call_kw = dict(kwargs)
            call_kw["allow_redirects"] = False
            cur_method = method_name.lower()
            cur_url = _upgrade_welearn_https(url)

            for _hop in range(10):
                resp = self._raw_call(cur_method, cur_url, **call_kw)
                status = int(getattr(resp, "status_code", 200) or 200)
                if status not in _REDIRECT_STATUS_CODES:
                    return resp
                loc = _get_header_ci(getattr(resp, "headers", None), "Location")
                if not loc:
                    return resp
                # 一旦服务端重定向到登录页，立即停止跟随，防止冲毁当前 Cookie 并交由上层精准续期
                if _is_login_redirect_location(loc):
                    return resp
                next_url = _upgrade_welearn_https(urljoin(cur_url, str(loc)))
                if status == 303 or (status in (301, 302) and cur_method == "post"):
                    cur_method = "get"
                    call_kw.pop("data", None)
                    call_kw.pop("json", None)
                    call_kw.pop("files", None)
                    hdrs = dict(call_kw.get("headers") or {})
                    for h in list(hdrs.keys()):
                        if h.lower() in ("content-type", "content-length"):
                            hdrs.pop(h, None)
                    call_kw["headers"] = hdrs
                call_kw.pop("params", None)
                cur_url = next_url
            return resp

    def get(self, url: str, **kwargs):
        return self._call("get", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self._call("post", url, **kwargs)

    def __getattr__(self, item: str):
        return getattr(self._inner, item)


def new_session() -> ThreadSafeSession:
    raw = tls_client.Session(client_identifier="chrome_120", debug=False)
    raw.headers.update(DEFAULT_BROWSER_HEADERS)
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
    auto_relogin: bool = True,
    **kwargs,
):
    """带指数退避、停止响应与会话失效单飞自动续期的健壮网络请求封装。"""
    last_exc: Optional[Exception] = None
    fn = session.get if method.upper() == "GET" else session.post
    relogged_once = False
    is_welearn = "welearn.sflep.com" in str(url).lower()

    for attempt in range(1, max(1, retries) + 1):
        if stop_event is not None and stop_event.is_set():
            raise WelearnError("已停止")
        try:
            resp = fn(url, **kwargs)
            if (
                auto_relogin
                and not relogged_once
                and is_welearn
                and "prelogin.aspx" not in str(url).lower()
                and is_session_expired_response(resp)
                and hasattr(session, "try_auto_relogin")
                and session.try_auto_relogin(on_log=on_log, stop_event=stop_event)
            ):
                relogged_once = True
                resp = fn(url, **kwargs)
            return resp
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
    """在指定会话上完成全 HTTPS 登录认证并绑定自动续期凭据; 密码错误抛 LoginError。"""
    if stop_event is not None and stop_event.is_set():
        raise WelearnError("已停止")
    try:
        response = request_with_retry(
            session,
            "GET",
            "https://welearn.sflep.com/user/prelogin.aspx?loginret=https://welearn.sflep.com/user/loginredirect.aspx",
            stop_event=stop_event,
            on_log=on_log,
            allow_redirects=False,
            auto_relogin=False,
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

        # 默认由预登录参数构造 rturl；若 sso 授权入口可访问则优先提取服务端下发的真实 ReturnUrl 并拿 sso Cookie
        rturl = (
            f"/connect/authorize/callback?client_id=welearn_web"
            f"&redirect_uri=https%3A%2F%2Fwelearn.sflep.com%2Fsignin-sflep"
            f"&response_type=code&scope=openid%20profile%20email%20phone%20address"
            f"&code_challenge={code_challenge}&code_challenge_method=S256"
            f"&state={state}&x-client-SKU=ID_NET472&x-client-ver=6.32.1.0"
        )
        if isinstance(session, ThreadSafeSession):
            try:
                auth_resp = session.get(rurl, allow_redirects=False)
                auth_loc = _get_header_ci(getattr(auth_resp, "headers", None), "Location")
                if auth_loc:
                    qs_auth = parse_qs(urlparse(str(auth_loc)).query)
                    ret_list = qs_auth.get("ReturnUrl") or qs_auth.get("returnUrl") or []
                    if ret_list and ret_list[0].strip():
                        cand = ret_list[0].strip()
                        if cand.startswith("/idsvr/"):
                            cand = cand[len("/idsvr"):]
                        if "code_challenge=" in cand and "state=" in cand:
                            rturl = cand
            except Exception:
                pass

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
                headers={
                    "Origin": "https://sso.sflep.com",
                    "Referer": "https://sso.sflep.com/idsvr/transfer.html",
                    "X-Requested-With": "XMLHttpRequest",
                },
                stop_event=stop_event,
                on_log=on_log,
                allow_redirects=False,
                auto_relogin=False,
            )
            try:
                rt_json = response.json()
            except Exception as e:
                raise LoginError(f"登录接口返回非 JSON 数据(HTTP {getattr(response, 'status_code', '?')}): {e}")

            code = rt_json.get("code", -1)
            if code == -1:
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
                next_url = _upgrade_welearn_https(next_url)
                resp = request_with_retry(
                    session,
                    "GET",
                    next_url,
                    stop_event=stop_event,
                    on_log=on_log,
                    allow_redirects=False,
                    auto_relogin=False,
                )
                if resp.status_code in _REDIRECT_STATUS_CODES:
                    loc = _get_header_ci(resp.headers, "Location")
                    if not loc:
                        break
                    next_url = _upgrade_welearn_https(urljoin(next_url, str(loc)))
                else:
                    break

            if hasattr(session, "bind_credentials"):
                session.bind_credentials(user, pwd)
            on_log("登录成功，已获取学习会话")
            return
    except (LoginError, WelearnError):
        raise
    except Exception as e:
        raise LoginError(f"登录请求异常: {e}")


def keep_session_alive(session, stop_event: Optional[threading.Event] = None) -> bool:
    """轻量保活探针：周期性刷新 WE Learn 会话滑窗，失效时触发单飞自动续期。"""
    resp = request_with_retry(
        session,
        "GET",
        "https://welearn.sflep.com/ajax/authCourse.aspx?action=gmc",
        params={"nocache": f"{time.time():.6f}"},
        headers={
            "Referer": "https://welearn.sflep.com/student/index.aspx",
            "X-Requested-With": "XMLHttpRequest",
        },
        stop_event=stop_event,
        retries=2,
        auto_relogin=True,
    )
    if is_session_expired_response(resp):
        return False
    try:
        data = resp.json()
        return isinstance(data, dict) and ("clist" in data or data.get("ret") in (0, "0"))
    except Exception:
        return False


def fetch_courses(
    session,
    stop_event: Optional[threading.Event] = None,
    on_log: Callable[[str], None] = _noop,
) -> List[dict]:
    response = request_with_retry(
        session,
        "GET",
        "https://welearn.sflep.com/ajax/authCourse.aspx?action=gmc",
        headers={
            "Referer": "https://welearn.sflep.com/student/index.aspx",
            "X-Requested-With": "XMLHttpRequest",
        },
        stop_event=stop_event,
        on_log=on_log,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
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
        headers={"Referer": "https://welearn.sflep.com/student/index.aspx"},
        stop_event=stop_event,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
    text = response.text or ""

    uid = ""
    classid = ""
    uid_m = re.search(r'"uid"\s*:\s*"?([^",}\s]+)"?', text)
    class_m = re.search(r'"classid"\s*:\s*"?([^",}\s]+)"?', text)
    if uid_m:
        uid = uid_m.group(1).strip()
    if class_m:
        classid = class_m.group(1).strip()

    # 兜底 1: 从 LoadTask / StudyStat 脚本参数提取
    if not uid or not classid:
        task_m = re.search(
            r"action=gettasklist[^'\"\s]*?classid=([^&'\"\s]+)[^'\"\s]*?uid=([^&'\"\s]+)",
            text,
            re.I,
        )
        if task_m:
            classid = classid or task_m.group(1).strip()
            uid = uid or task_m.group(2).strip()
        else:
            task_m2 = re.search(
                r"action=gettasklist[^'\"\s]*?uid=([^&'\"\s]+)[^'\"\s]*?classid=([^&'\"\s]+)",
                text,
                re.I,
            )
            if task_m2:
                uid = uid or task_m2.group(1).strip()
                classid = classid or task_m2.group(2).strip()

    # 兜底 2: JS 变量赋值或 URL 查询串写法 (var uid = 123 / uid=123&classid=456 / hidden input)
    if not uid:
        for pat in (
            r"\buid\s*[:=]\s*['\"]?(\d+)['\"]?",
            r"id=['\"](?:hid_?)?uid['\"][^>]*value=['\"](\d+)['\"]",
        ):
            m = re.search(pat, text, re.I)
            if m:
                uid = m.group(1).strip()
                break
    if not classid:
        for pat in (
            r"\bclassid\s*[:=]\s*['\"]?([A-Za-z0-9_-]+)['\"]?",
            r"id=['\"](?:hid_?)?classid['\"][^>]*value=['\"]([A-Za-z0-9_-]+)['\"]",
        ):
            m = re.search(pat, text, re.I)
            if m:
                cand = m.group(1).strip()
                if cand.lower() not in ("null", "undefined", "classid", "true", "false"):
                    classid = cand
                    break

    if not uid or not classid:
        raise WelearnError("解析课程信息失败，请重新登录或刷新课程")
    return uid, classid


def fetch_units(session, cid: str, uid: str, stop_event: Optional[threading.Event] = None) -> List[dict]:
    response = request_with_retry(
        session,
        "GET",
        "https://welearn.sflep.com/ajax/StudyStat.aspx",
        params={"action": "courseunits", "cid": cid, "uid": uid},
        headers={
            "Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={cid}",
            "X-Requested-With": "XMLHttpRequest",
        },
        stop_event=stop_event,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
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
        headers={
            "Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={cid}",
            "X-Requested-With": "XMLHttpRequest",
        },
        stop_event=stop_event,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
    if "异常" in response.text or "出错了" in response.text:
        raise WelearnError("单元不存在或已到达末尾")
    try:
        return response.json()["info"]
    except Exception as e:
        raise WelearnError(f"解析单元小节列表失败: {e}")


def parse_percent(text: Any) -> Optional[float]:
    """将 '100%' / '85.5%' 解析为浮点数；'未完成'/空值 返回 None。"""
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", str(text or ""))
    return float(m.group(1)) if m else None


def parse_score_value(text: Any) -> Optional[float]:
    """解析 '100%' / '88 分' / '88分' / '92.5' 等成绩状态文本为数值；非成绩文本返回 None。"""
    s = str(text or "").strip()
    if not s:
        return None
    pct = parse_percent(s)
    if pct is not None:
        return pct
    m = re.search(r"(\d+(?:\.\d+)?)\s*分", s)
    if m:
        return float(m.group(1))
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    return None


def extract_task_id(row: Dict[str, Any]) -> str:
    """从任务列表条目中稳健提取数字任务 ID(兼容 TaskID/TaskId/TaskHref/TaskAction 及多参函数调用)。"""
    for key in ("TaskID", "TaskId", "taskid", "ID", "id"):
        val = row.get(key)
        if val is not None:
            s = str(val).strip()
            if s.isdigit() and int(s) > 0:
                return s
    action_text = f"{row.get('TaskHref') or ''} {row.get('TaskAction') or ''}"
    m = re.search(r"(?:taskid=|TaskSco\.aspx\?[^'\"\s]*taskid=)(\d+)", action_text, re.I)
    if m:
        return m.group(1)
    # 兼容 StartTaskScoReminder(123); / StartTaskSco(123, 456) / openTask('123')
    m = re.search(r"\(\s*['\"]?(\d+)['\"]?\s*(?:,|\))", action_text)
    if m:
        return m.group(1)
    return ""


def _extract_direct_sco(href: str) -> Optional[str]:
    """若任务链接直接指向单节 StudyCourse.aspx?...sco=xxx，则提取 sco ID。"""
    if not href:
        return None
    m = re.search(r"[?&]sco=([^&'\"\s]+)", href, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"StartSCO\(['\"]([^'\"]+)['\"]", href, re.I)
    if m:
        return m.group(1).strip()
    return None


def classify_task(
    href: str = "",
    kind: str = "",
    title: str = "",
    raw: Optional[Dict[str, Any]] = None,
) -> str:
    """将老师发布的任务精准分类为 7 大类: sco|exam|writing|oral|discuss|attachment|external。"""
    h = (href or "").strip()
    hl = h.lower()
    k = (kind or "").strip().lower()
    t = (title or "").strip().lower()
    combined = f"{hl} {k} {t}"

    # 1. 显式页面/函数路由优先判定(最可靠)
    if any(p in hl for p in ("tasksco.aspx", "starttasksco", "studycourse.aspx", "startsco(")):
        return "sco"
    if any(p in hl for p in ("schooltest.aspx", "test/test.aspx", "schooltestid=", "testid=", "starttest", "startschooltest", "starttasktest")):
        return "exam"
    if any(p in hl for p in ("taskwriting.aspx", "essay.aspx", "starttaskwriting", "startwriting", "startessay")):
        return "writing"
    if any(p in hl for p in ("taskhomework.aspx", "starttaskhomework", "starthomework")):
        return "attachment"
    if any(p in hl for p in ("tasknormal.aspx", "starttasknormal")):
        if any(w in combined for w in ("讨论", "话题", "互评", "回帖", "发帖", "论坛", "bbs", "forum", "discuss")):
            return "discuss"
        if any(w in combined for w in ("口语", "录音", "朗读", "跟读", "配音", "语音", "oral", "speaking", "record")):
            return "oral"
        if any(w in combined for w in ("附件", "上传", "文档", "报告", "ppt", "pdf", "word")):
            return "attachment"
        return "external"
    if hl.startswith(("http://", "https://")) and "welearn.sflep.com" not in hl:
        return "external"

    # 2. 按任务类型名与标题语义细分
    if any(w in combined for w in ("考试", "测验", "试卷", "期中", "期末", "单元测试", "随堂测试", "小测", "quiz", "exam")):
        return "exam"
    if any(w in combined for w in ("写作", "作文", "翻译", "essay", "writing", "composition", "translation")):
        return "writing"
    if any(w in combined for w in ("口语", "录音", "朗读", "跟读", "配音", "语音", "speaking", "oral", "read aloud")):
        return "oral"
    if any(w in combined for w in ("讨论", "话题", "互评", "发帖", "回帖", "论坛", "discuss", "forum", "bbs", "peer")):
        return "discuss"
    if any(w in combined for w in ("附件", "上传", "提交文件", "实验报告", "文档提交", "attachment", "upload")):
        return "attachment"
    if any(w in combined for w in ("外链", "外部链接", "问卷", "视频观看", "资料阅读", "通知", "公告", "external", "survey")):
        return "external"
    return "sco"


def resolve_task_entry_url(category: str, taskid: str, href: str = "", cid: str = "") -> str:
    """根据任务类型与 TaskHref 还原实际可访问的绝对入口 URL。"""
    h = (href or "").strip()
    tid = str(taskid or "").strip()
    cid_str = str(cid or "").strip()

    # 若 href 本身已是完整 URL 或相对 .aspx 路径
    if re.match(r"^https?://", h, re.I):
        return h
    url_m = re.search(r"(['\"])((?:https?://|/)[^'\"]+)\1", h, re.I)
    if url_m:
        return urljoin(AJAX_BASE + "/", url_m.group(2))
    if ".aspx" in h.lower() and "(" not in h:
        return urljoin(AJAX_BASE + "/student/", h)

    if category == "exam":
        if "schooltest" in h.lower():
            return f"{SCHOOL_TEST_URL}?schooltestid={tid}" if tid else SCHOOL_TEST_URL
        return f"{TEST_URL}?testId={tid}" if tid else TEST_URL
    if category == "writing":
        if "essay" in h.lower():
            return f"{ESSAY_PAGE_URL}?taskid={tid}" if tid else ESSAY_PAGE_URL
        return f"{TASK_WRITING_URL}?taskid={tid}" if tid else TASK_WRITING_URL
    if category == "attachment":
        return f"{TASK_HOMEWORK_URL}?taskid={tid}" if tid else TASK_HOMEWORK_URL
    if category in ("discuss", "external", "oral"):
        if "tasksco" in h.lower() or "starttasksco" in h.lower():
            return f"{TASK_SCO_URL}?taskid={tid}" if tid else TASK_SCO_URL
        if tid:
            return f"{TASK_NORMAL_URL}?taskid={tid}&cid={cid_str}" if cid_str else f"{TASK_NORMAL_URL}?taskid={tid}"
        return TASK_NORMAL_URL
    return f"{TASK_SCO_URL}?taskid={tid}" if tid else TASK_SCO_URL


def detect_anti_cheat_or_captcha(html_text: str) -> Optional[str]:
    """检测强制人机校验与监考场景（图形验证码、滑块校验、人脸识别、防切屏监考）。"""
    text = html_text or ""
    low = text.lower()
    checks = [
        (("checknocaptcha", "nc_wrapper", "aliyun_captcha", "geetest", "滑块验证", "滑动验证"), "滑块人机验证"),
        (("faceverify", "face_verify", "facerecognition", "人脸识别", "人脸核验", "开启摄像头监考"), "人脸识别监考"),
        (("防切屏", "切屏次数", "离开考试页面超过", "anti_cheat", "proctor"), "防切屏监考限制"),
        (("validatecode.aspx", "verifycode.aspx", "图形验证码", "请输入验证码"), "图形验证码校验"),
    ]
    for keywords, reason in checks:
        if any(k in low for k in keywords):
            return reason
    return None


def _normalize_task_row(row: Dict[str, Any], cid: str) -> Optional[dict]:
    """将平台任务行标准化为统一结构，便于界面展示与多类型串行引擎处理。"""
    taskid = extract_task_id(row)
    title = str(
        row.get("TaskName")
        or row.get("Title")
        or row.get("Name")
        or row.get("title")
        or ""
    ).strip()
    if not taskid and not title:
        return None
    href = str(row.get("TaskHref") or row.get("TaskAction") or "").strip()
    kind = str(row.get("TaskTypeName") or row.get("TaskType") or "作业任务").strip() or "作业任务"
    status = str(row.get("Status") or row.get("State") or "").strip()
    score = parse_score_value(status)
    completed = (
        any(k in status for k in ("已完成", "已提交", "已批改"))
        or (score is not None)
    ) and ("未完成" not in status)
    start_time = str(row.get("StartDateStr") or row.get("StartTime") or "").strip()
    end_time = str(row.get("EndDateStr") or row.get("EndTime") or "").strip()
    direct_sco = _extract_direct_sco(href)
    category = classify_task(href=href, kind=kind, title=title, raw=row)
    entry_url = resolve_task_entry_url(category, taskid, href=href, cid=str(cid))

    return {
        "taskid": taskid,
        "cid": str(cid),
        "title": title or f"作业任务 #{taskid}",
        "kind": kind,
        "category": category,
        "category_label": TASK_CATEGORY_LABELS.get(category, "作业任务"),
        "entry_url": entry_url,
        "status": status or ("已完成" if completed else "未完成"),
        "score": score,
        "completed": completed,
        "start_time": start_time,
        "end_time": end_time,
        "href": href,
        "direct_sco": direct_sco,
        "raw": row,
    }


def fetch_tasks(
    session,
    cid: str,
    uid: str,
    classid: str,
    page_size: int = 20,
    max_pages: int = 20,
    stop_event: Optional[threading.Event] = None,
    on_log: Callable[[str], None] = _noop,
) -> List[dict]:
    """只读分页拉取指定课程中老师发布的全部作业/任务列表(与平台「任务」页签同源)。"""
    cid_str = str(cid)
    headers = {
        "Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={cid_str}",
        "X-Requested-With": "XMLHttpRequest",
    }
    tasks: List[dict] = []
    seen_ids: set[str] = set()
    seen_pages: set[str] = set()
    offset = 0

    for page_index in range(max_pages):
        if stop_event is not None and stop_event.is_set():
            raise WelearnError("已停止")
        response = request_with_retry(
            session,
            "GET",
            TASK_LIST_URL,
            params={
                "action": "gettasklist",
                "cid": cid_str,
                "classid": str(classid),
                "uid": str(uid),
                "s": page_size,
                "pi": page_index,
                "nocache": f"{time.time():.6f}",
            },
            headers=headers,
            stop_event=stop_event,
            on_log=on_log,
        )
        raw_text = getattr(response, "text", "") or ""
        if is_session_expired_response(response):
            raise SessionExpiredError("登录会话已过期，请重新登录")
        if raw_text and raw_text in seen_pages:
            # 兼容服务端 1-based 分页：若 pi=1 与 pi=0 相同且尚未拉满总数，继续探测 pi=2
            if page_index == 1 and offset > 0:
                continue
            break
        seen_pages.add(raw_text)

        try:
            data = response.json()
        except Exception as e:
            raise WelearnError(f"作业任务列表返回异常(可能未登录或课程不可用): {e}")

        ret = data.get("ret", 0)
        if ret not in (0, "0"):
            mess = data.get("mess") or data.get("msg") or ""
            suffix = f" {mess}" if mess else ""
            raise WelearnError(f"作业任务列表返回错误(ret={ret}{suffix})")

        rows = data.get("list")
        if rows is None:
            rows = data.get("info") or []
        if not isinstance(rows, list):
            raise WelearnError("作业任务列表数据结构异常")

        added_this_page = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = _normalize_task_row(row, cid_str)
            if not item:
                continue
            dedup_key = item["taskid"] or f"title:{item['title']}:{item['end_time']}"
            if dedup_key in seen_ids:
                continue
            seen_ids.add(dedup_key)
            tasks.append(item)
            added_this_page += 1

        offset += added_this_page
        total = data.get("count")
        try:
            total_int = int(total) if total is not None else len(rows)
        except (TypeError, ValueError):
            total_int = len(rows)

        if not rows or offset >= total_int or len(rows) < page_size:
            break
        if added_this_page == 0 and page_index > 1:
            break

    return tasks


def _strip_html(fragment: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", fragment or "")
    cleaned = html_lib.unescape(cleaned)
    return " ".join(cleaned.split()).strip()


def parse_task_items_html(html_text: str, default_cid: str = "") -> List[dict]:
    """从 TaskSco.aspx 页面 HTML 解析该作业任务下的全部练习条目。

    第二列通常是百分比正确率(如 '100%' / '85%')或 '未完成'，
    同时兼容带额外参数 StartSCO('scoid', 'cid') 与 StudyCourse.aspx?sco=... 链接格式。
    """
    m = re.search(r"<tbody[^>]*>(.*?)</tbody>", html_text or "", re.S | re.I)
    body = m.group(1) if m else (html_text or "")

    items: List[dict] = []
    seen_scos: set[str] = set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S | re.I):
        scoid = ""
        item_cid = str(default_cid)

        sco_call = re.search(r"StartSCO\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*['\"]?(\d+)['\"]?)?", row, re.I)
        if sco_call:
            scoid = sco_call.group(1).strip()
            if sco_call.group(2):
                item_cid = sco_call.group(2).strip()
        else:
            href_m = re.search(r"StudyCourse\.aspx\?([^'\"\s>]+)", row, re.I)
            if href_m:
                qs = parse_qs(html_lib.unescape(href_m.group(1)))
                sco_vals = qs.get("sco") or qs.get("scoid") or []
                if sco_vals:
                    scoid = sco_vals[0].strip()
                cid_vals = qs.get("cid") or []
                if cid_vals and cid_vals[0].strip():
                    item_cid = cid_vals[0].strip()

        if not scoid or scoid in seen_scos:
            continue
        seen_scos.add(scoid)

        # 提取练习标题(优先 <a> 内部文本，剥离嵌套标签并反转义 HTML 实体)
        a_match = re.search(r"<a[^>]*>(.*?)</a>", row, re.S | re.I)
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
        location = _strip_html(a_match.group(1)) if a_match else (_strip_html(cells[0]) if cells else scoid)

        raw_status = ""
        for cell in cells[1:]:
            sp = re.search(r"<span[^>]*>(.*?)</span>", cell, re.S | re.I)
            candidate = _strip_html(sp.group(1)) if sp else _strip_html(cell)
            if candidate:
                raw_status = candidate
                break

        score = parse_score_value(raw_status)
        complete = (
            any(k in raw_status for k in ("已完成", "已提交", "已批改"))
            or (score is not None)
        ) and ("未完成" not in raw_status)
        items.append({
            "id": scoid,
            "cid": item_cid,
            "location": location or scoid,
            "status": raw_status or ("已完成" if complete else "未完成"),
            "score": score,
            "complete": complete,
            "iscomplete": "已完成" if complete else "未完成",
            "isvisible": "true",
            "learntime": 0,
        })
    return items


def parse_sco_questions_html(html_text: str) -> List[dict]:
    """从课件模板 HTML 解析题目及参考答案（支持经典 et-* 控件与新版 data-solution 控件）。"""
    text = html_text or ""
    questions: List[dict] = []

    # 1. 经典课件填空 <et-blank ...>答案</et-blank>
    for m in re.finditer(r"<et-blank([^>]*)>(.*?)</et-blank>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        if "noinput" in attrs.lower():
            continue
        ans = _strip_html(body)
        if ans:
            questions.append({"type": "blank", "answer": ans, "scored": "notscored" not in attrs.lower()})

    # 2. 经典课件判断 <et-tof key="t|f">
    for m in re.finditer(r"<et-tof[^>]*\bkey=[\"']([tf])[\"']", text, re.S | re.I):
        questions.append({"type": "tof", "answer": m.group(1).lower(), "scored": True})

    # 3. 经典课件单选/多选/下拉 <et-choice key="..."> / <et-select key="...">
    for m in re.finditer(r"<et-(?:choice|select)[^>]*\bkey=[\"']([^\"']+)[\"']", text, re.S | re.I):
        questions.append({"type": "choice", "answer": html_lib.unescape(m.group(1)).strip(), "scored": True})

    # 4. 新版 AI 增强课件 data-solution 填空/选择
    if not questions:
        for m in re.finditer(r"<input[^>]*\bdata-solution=[\"']([^\"']+)[\"']", text, re.S | re.I):
            ans = html_lib.unescape(m.group(1)).split("/")[0].strip()
            if ans:
                questions.append({"type": "blank", "answer": ans, "scored": True})
        for m in re.finditer(r"<li[^>]*\bdata-solution(?:=[\"']([^\"']*)[\"'])?[^>]*>(.*?)</li>", text, re.S | re.I):
            ans = _strip_html(m.group(2)) or (m.group(1) or "").strip()
            if ans:
                questions.append({"type": "choice", "answer": ans, "scored": True})

    return questions


def _js_escape_interaction(s: str) -> str:
    return quote(str(s or ""), safe="@*_+-./")


def generate_sco_interactions(questions: List[dict], crate: Any) -> Tuple[List[dict], str]:
    """按目标正确率生成 SCORM cmi.interactions 与 [INTERACTIONINFO] 明细，使答题记录真实完整。"""
    if not questions:
        return [], ""
    try:
        target_rate = max(0, min(100, int(float(str(crate).strip()))))
    except Exception:
        target_rate = 90

    scored_indices = [i for i, q in enumerate(questions) if q.get("scored", True)]
    correct_set: set[int] = set()
    if scored_indices:
        want_ok = int(round(len(scored_indices) * target_rate / 100.0))
        want_ok = max(0, min(len(scored_indices), want_ok))
        picked = list(scored_indices)
        random.shuffle(picked)
        correct_set = set(picked[:want_ok])

    interactions_json: List[dict] = []
    info_parts: List[str] = []
    for idx, q in enumerate(questions):
        qtype = q.get("type", "blank")
        ans = str(q.get("answer") or "")
        scored = bool(q.get("scored", True))
        is_ok = (idx in correct_set) if scored else True

        if qtype == "tof":
            learner = ans if is_ok else ("f" if ans == "t" else "t")
        elif qtype == "choice":
            learner = ans if is_ok else ("B" if ans.upper() == "A" else "A")
        else:
            learner = ans if is_ok else f"answer_{idx + 1}"

        result = "neutral" if not scored else ("correct" if is_ok else "wrong")
        obj: Dict[str, Any] = {
            "id": f"interaction_{idx}",
            "type": qtype,
            "student_response": learner,
            "result": result,
            "weighting": "1",
        }
        if is_ok or not scored:
            obj["correct_responses"] = [{"pattern": ans}]
        interactions_json.append(obj)
        info_parts.append(f"{idx}[]false[]false[]{_js_escape_interaction(learner)}[]{result}")

    return interactions_json, "$$".join(info_parts)


def fetch_sco_interactions(
    session,
    cid: str,
    scoid: str,
    crate: Any,
    referer: Optional[str] = None,
    stop_event: Optional[threading.Event] = None,
) -> Tuple[List[dict], str]:
    """尝试通过 scoAddr 拉取课件模板并构造真实答题交互明细；任何异常静默降级为空。"""
    try:
        ref = referer or f"https://welearn.sflep.com/Student/StudyCourse.aspx?cid={cid}&sco={scoid}"
        resp = session.post(
            AJAX_SCO_URL,
            data={"action": "scoAddr", "cid": str(cid), "scoid": str(scoid)},
            headers={"Referer": ref},
        )
        data = resp.json()
        if data.get("ret") not in (0, "0") or not data.get("addr"):
            return [], ""
        addr_part = str(data["addr"]).split("|")[0].strip()
        sco_url = addr_part if addr_part.startswith("http") else ("https:" + addr_part)
        m = re.search(r"#/(\d+)/([\d\-]+)", sco_url)
        if not m:
            return [], ""
        unit_no, file_slug = m.group(1), m.group(2)
        base_path = sco_url.split("#", 1)[0].rsplit("/", 1)[0]
        template_url = f"{base_path}/data/{unit_no}/{file_slug}.html"
        if stop_event is not None and stop_event.is_set():
            return [], ""
        tpl_resp = session.get(template_url, headers={"Referer": ref}, allow_redirects=True)
        if getattr(tpl_resp, "status_code", 200) != 200:
            return [], ""
        html_text = getattr(tpl_resp, "text", "") or ""
        questions = parse_sco_questions_html(html_text)
        if not questions:
            return [], ""
        return generate_sco_interactions(questions, crate)
    except Exception:
        return [], ""


def fetch_task_items(
    session,
    cid: str,
    taskid: str,
    task_href: str = "",
    task_title: str = "",
    task_category: str = "",
    entry_url: str = "",
    stop_event: Optional[threading.Event] = None,
    on_log: Callable[[str], None] = _noop,
) -> List[dict]:
    """只读拉取某条老师布置作业内部的可练习条目列表。

    - 若任务指向 TaskSco.aspx 或直接指向 StudyCourse.aspx，解析全部 SCORM 练习子条目；
    - 若任务属于独立试卷/主观写作/口语录音/讨论互评/附件上传/外链阅读，亦会尝试检测页面内是否内嵌 SCORM 练习，
      未内嵌时返回空列表交由扩展任务处理器接管。
    """
    cid_str = str(cid)
    tid_str = str(taskid).strip()
    cat = task_category or classify_task(href=task_href, title=task_title)

    # 若任务本身直接指向某个单节 StudyCourse 链接且没有 taskid，直接封装返回
    direct_sco = _extract_direct_sco(task_href)
    if direct_sco and not tid_str:
        return [{
            "id": direct_sco,
            "cid": cid_str,
            "location": task_title or direct_sco,
            "status": "未完成",
            "score": None,
            "complete": False,
            "iscomplete": "未完成",
            "isvisible": "true",
            "learntime": 0,
        }]

    if not tid_str:
        return []

    # 非 SCORM 扩展任务若无 TaskSco 特征，不强行 GET TaskSco.aspx（避免对试卷/写作页发错端点），
    # 而是直接探查其真实入口页是否暗含 StartSCO 练习；外链任务直接交扩展引擎处理。
    if cat in ("exam", "writing", "oral", "discuss", "attachment", "external"):
        target_url = entry_url or resolve_task_entry_url(cat, tid_str, href=task_href, cid=cid_str)
        if cat == "external" and "welearn.sflep.com" not in target_url.lower():
            return []
        try:
            response = request_with_retry(
                session,
                "GET",
                target_url,
                headers={"Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={cid_str}"},
                stop_event=stop_event,
                on_log=on_log,
            )
            if is_session_expired_response(response):
                raise SessionExpiredError("登录会话已过期，请重新登录")
            raw_html = getattr(response, "text", "") or ""
            embedded = parse_task_items_html(raw_html, default_cid=cid_str)
            if embedded:
                return embedded
        except WelearnError:
            raise
        except Exception:
            pass
        return []

    response = request_with_retry(
        session,
        "GET",
        TASK_SCO_URL,
        params={"taskid": tid_str},
        headers={"Referer": f"https://welearn.sflep.com/student/course_info.aspx?cid={cid_str}"},
        stop_event=stop_event,
        on_log=on_log,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
    status_code = getattr(response, "status_code", 200)
    if status_code != 200:
        raise WelearnError(f"作业详情页打开失败(HTTP {status_code})")
    raw_html = getattr(response, "text", "") or ""

    items = parse_task_items_html(raw_html, default_cid=cid_str)
    if not items and direct_sco:
        return [{
            "id": direct_sco,
            "cid": cid_str,
            "location": task_title or direct_sco,
            "status": "未完成",
            "score": None,
            "complete": False,
            "iscomplete": "未完成",
            "isvisible": "true",
            "learntime": 0,
        }]
    return items
