"""核心通信与数据解析模块: 异常定义、线程安全会话、加密认证、容错请求、课程/单元/小节查询及目标校验。"""
from __future__ import annotations

import base64
import email.utils
import html as html_lib
import json
import random
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, quote, urljoin, urlparse

import tls_client

AJAX_BASE = "https://welearn.sflep.com"
AJAX_SCO_URL = "https://welearn.sflep.com/Ajax/SCO.aspx"
TASK_LIST_URL = "https://welearn.sflep.com/ajax/task.aspx"
TASK_SCO_URL = "https://welearn.sflep.com/student/TaskSco.aspx"
TASK_WRITING_URL = "https://welearn.sflep.com/student/TaskWriting.aspx"
TASK_HOMEWORK_URL = "https://welearn.sflep.com/student/TaskHomework.aspx"
TASK_MATERIAL_URL = "https://welearn.sflep.com/student/TaskMaterial.aspx"
TASK_NORMAL_URL = "https://welearn.sflep.com/student/TaskNormal.aspx"
PUNCH_TASK_URL = "https://welearn.sflep.com/student/PunchTaskSubmit.aspx"
ESSAY_PAGE_URL = "https://welearn.sflep.com/student/Essay.aspx"
ESSAY_AJAX_URL = "https://welearn.sflep.com/ajax/Essay.aspx"
SUBJECT_AJAX_URL = "https://welearn.sflep.com/ajax/subject.aspx"
TEST_URL = "https://welearn.sflep.com/test/Test.aspx"
TEST_VIEW_URL = "https://welearn.sflep.com/test/testview.aspx"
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
_COURSEWARE_CACHE_LOCK = threading.Lock()
_COURSE_BASE_CACHE: Dict[str, str] = {}
_SPA_BOOK_MAP_CACHE: Dict[str, Dict[str, str]] = {}
_MAX_COURSE_BASE_CACHE = 64
_MAX_SPA_BOOK_CACHE = 32


def clear_courseware_caches() -> None:
    """清空内存中的课件基址与 SPA 路由映射缓存。"""
    with _COURSEWARE_CACHE_LOCK:
        _COURSE_BASE_CACHE.clear()
        _SPA_BOOK_MAP_CACHE.clear()


def extract_startsco_timelimitsec(response: Any) -> int:
    """从 startsco160928 / getscoinfo 响应中安全提取服务端要求的 timelimitsec(兼容 timelitsec 拼写)。"""
    try:
        data = response_json(response)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    candidates: List[Dict[str, Any]] = [data]
    for nested_key in ("data", "info", "result"):
        sub = data.get(nested_key)
        if isinstance(sub, dict):
            candidates.append(sub)
    for obj in candidates:
        for key in ("timelitsec", "timelimitsec", "timeLimitSec"):
            val = obj.get(key)
            if val is None or val == "":
                continue
            try:
                sec = int(float(str(val).strip()))
            except (TypeError, ValueError):
                continue
            if sec > 0:
                return sec
    return 0


def extract_sco_accepted_seconds(response: Any) -> Optional[int]:
    """从 keepsco / savesco 响应 JSON 提取服务端实际确认计入的秒数增量(无该字段时返回 None)。"""
    try:
        data = response_json(response)
    except Exception:
        return None
    if not isinstance(data, dict) or "seconds" not in data:
        return None
    val = data.get("seconds")
    if val is None or val == "":
        return None
    try:
        sec = int(round(float(str(val).strip())))
    except (TypeError, ValueError):
        return None
    return max(0, sec)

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


def url_host(url: str) -> str:
    """只接受 HTTP(S) 网站，按实际主机名判断站点。"""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.username is not None:
            return ""
        return parsed.hostname or ""
    except (ValueError, TypeError):
        return ""


def is_welearn_url(url: str) -> bool:
    return url_host(url) == "welearn.sflep.com"


def _upgrade_welearn_https(url: str) -> str:
    if url_host(url) in {"welearn.sflep.com", "sso.sflep.com"} and url.lower().startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


def response_json(response: Any) -> Any:
    try:
        return response.json()
    except (TypeError, ValueError, AttributeError):
        return json.loads(str(getattr(response, "text", "") or "").lstrip("\ufeff"))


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
    if status_code == 401:
        return True
    if status_code in _REDIRECT_STATUS_CODES:
        loc = _get_header_ci(headers, "Location")
        if _is_login_redirect_location(loc):
            return True

    text = str(getattr(response, "text", "") or "")
    stripped = text.lstrip("\ufeff").strip()

    # 1. AJAX JSON 明确的未授权/失效错误码（同时兼容 UTF-8 BOM 及仅提供 .json() 的响应对象）
    if not stripped or stripped.startswith("{"):
        try:
            data = response_json(response)
        except Exception:
            data = None
        if isinstance(data, dict):
            ret = data.get("ret")
            mess = str(data.get("mess") or data.get("msg") or "")
            if str(ret) == "1002":
                return True
            if any(k in mess for k in ("未获得进行此项操作的权限", "未登录", "登录已过期", "会话已过期", "请重新登录")):
                return True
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
    """不能把错误页、缺失返回码或 Python 的 False 当成数字 0。"""
    if resp is None or not 200 <= int(getattr(resp, "status_code", 200) or 0) < 300:
        return False
    try:
        data = response_json(resp)
    except (TypeError, ValueError):
        return (allow_empty and int(getattr(resp, "status_code", 0)) == 204
                and not str(getattr(resp, "text", "") or "").strip())
    if not isinstance(data, dict) or str(data.get("success", "")).casefold() in {"false", "0"}:
        return False
    return str(data.get("ret")) == "0"


def build_ajax_headers(referer: str) -> Dict[str, str]:
    """为 WE Learn AJAX 接口补齐标准同源请求头，减少被服务端/WAF拒收概率。"""
    return {
        "Referer": referer,
        "Origin": AJAX_BASE,
        "X-Requested-With": "XMLHttpRequest",
    }


def describe_server_rejection(resp: Any) -> str:
    """把服务端拒收或异常响应压缩为可读诊断信息(不含 Cookie/密码)。"""
    if resp is None:
        return "无响应"
    status = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = response_json(resp)
        if isinstance(data, dict):
            parts: List[str] = []
            if status and not (200 <= status < 300):
                parts.append(f"HTTP {status}")
            if "ret" in data:
                parts.append(f"ret={data.get('ret')}")
            for k in ("msg", "message", "info", "error", "err"):
                val = data.get(k)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip()[:80])
                    break
            if parts:
                return ", ".join(parts)
    except Exception:
        pass
    raw = re.sub(r"\s+", " ", str(getattr(resp, "text", "") or "")).strip()
    if raw:
        snippet = raw[:80] + ("..." if len(raw) > 80 else "")
        return f"HTTP {status}: {snippet}" if status else snippet
    return f"HTTP {status}" if status else "未知异常"


def extract_comment_state(resp: Any) -> Tuple[dict, str]:
    """解析 getscoinfo_v7 返回的 comment(同时兼容末尾携带 [INTERACTIONINFO] 后缀)，返回 (根字典, 原交互明细文本)。"""
    data = response_json(resp)
    if not isinstance(data, dict) or str(data.get("ret", 0)) != "0":
        raise ValueError("响应 ret 非 0")
    comment = data.get("comment")
    inter_info = ""
    if isinstance(comment, str):
        raw_comment = comment.lstrip("\ufeff")
        if "[INTERACTIONINFO]" in raw_comment:
            json_part, inter_info = raw_comment.split("[INTERACTIONINFO]", 1)
        else:
            json_part = raw_comment
        json_part = json_part.strip()
        if not json_part:
            raise ValueError("comment 为空")
        comment = json.loads(json_part)
    if not isinstance(comment, dict):
        raise ValueError("comment 不是对象")
    return comment, inter_info


def read_sco_state(resp: Any) -> Tuple[dict, dict, dict, str]:
    """读取服务端已保存的完整学习状态: (cmi, adl, cci, interaction_info)。"""
    try:
        root, inter_info = extract_comment_state(resp)
        cmi = root.get("cmi")
        if not isinstance(cmi, dict) or not cmi:
            raise ValueError("cmi 为空")
        adl = root.get("adl") if isinstance(root.get("adl"), dict) else {}
        cci = root.get("cci") if isinstance(root.get("cci"), dict) else {}
        return cmi, adl, cci, inter_info
    except (TypeError, ValueError) as exc:
        raise WelearnError("未能读取原始学习记录，已取消本节保存") from exc


def read_cmi(resp: Any) -> dict:
    """读不到原始学习记录时不能以空成绩或默认进度覆盖已有数据。"""
    cmi, _adl, _cci, _inter = read_sco_state(resp)
    return cmi


class ThreadSafeSession:
    """线程安全 HTTP 会话包装：默认带真实浏览器头、系统代理自适应、安全重定向跟随与单飞自动续期。"""

    def __init__(self, inner: Any, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS):
        self._inner = inner
        self._lock = threading.RLock()
        self._relogin_lock = threading.Lock()
        self._timeout = timeout_seconds
        self._cred_user: str = ""
        self._cred_pwd: str = ""
        self._last_relogin_at: float = 0.0
        self._relogin_count: int = 0
        self._proxy_disabled: bool = False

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
        use_proxy: Optional[str] = None
        if is_tls and "proxy" not in kwargs and not self._proxy_disabled:
            use_proxy = _resolve_system_proxy(url)
            if use_proxy:
                kwargs["proxy"] = use_proxy
        try:
            return fn(url, **kwargs)
        except Exception as exc:
            if use_proxy and _is_proxy_error(exc, use_proxy):
                # 系统代理失效或残留时自动降级直连，避免所有请求卡在死端口
                self._proxy_disabled = True
                retry_kw = dict(kwargs)
                retry_kw.pop("proxy", None)
                return fn(url, **retry_kw)
            raise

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
                if not url_host(next_url):
                    raise WelearnError("重定向地址无效")
                if urlparse(cur_url).netloc.lower() != urlparse(next_url).netloc.lower():
                    if cur_method != "get":
                        raise WelearnError("已停止向其他站点转发提交内容")
                    call_kw["headers"] = {
                        k: v for k, v in (call_kw.get("headers") or {}).items()
                        if k.lower() not in ("authorization", "cookie", "origin", "referer")
                    }
                call_kw.pop("params", None)
                cur_url = next_url
            raise WelearnError("页面重定向次数过多")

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
    if not re.fullmatch(r"[+-]?\d+(?:\s*,\s*[+-]?\d+)?", text):
        raise ValueError("请输入整数或由逗号分隔的两个整数，例如 90 或 80,98")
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


def _resolve_system_proxy(url: str) -> Optional[str]:
    """按目标 URL 读取环境变量或 Windows 系统代理，并尊重 no_proxy/ProxyOverride。"""
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").strip()
    if not host:
        return None
    if host.lower() in ("localhost", "127.0.0.1", "::1"):
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:
        pass
    try:
        proxies = urllib.request.getproxies() or {}
    except Exception:
        return None
    scheme = (parsed.scheme or "https").lower()
    for key in (scheme, "https", "http", "all"):
        cand = str(proxies.get(key) or "").strip()
        if not cand:
            continue
        low = cand.lower()
        if not (low.startswith("http://") or low.startswith("https://") or low.startswith("socks5://") or low.startswith("socks5h://")):
            if "://" not in cand:
                cand = f"http://{cand}"
            else:
                continue
        return cand
    return None


def _is_dns_error(exc: Exception) -> bool:
    low = str(exc or "").lower()
    return any(
        k in low
        for k in (
            "no such host",
            "server misbehaving",
            "temporary failure in name resolution",
            "getaddrinfo failed",
            "name or service not known",
        )
    )


def _is_proxy_error(exc: Exception, proxy_url: str = "") -> bool:
    low = str(exc or "").lower()
    if any(k in low for k in ("proxyconnect", "error connecting to proxy", "socks connect", "bad gateway", "tunnel")):
        return True
    if proxy_url:
        p = urlparse(proxy_url)
        host_port = f"{p.hostname}:{p.port}" if p.hostname and p.port else (p.hostname or "")
        if host_port and host_port.lower() in low and (
            "connection refused" in low or "connectex" in low or "actively refused" in low or "timeout" in low
        ):
            return True
    return False


def format_request_error(exc: Exception, url: str = "") -> str:
    """将底层 tls_client / Go 网络异常转换为简明准确的中文诊断文案。"""
    raw = str(exc or "").strip()
    low = raw.lower()
    host = url_host(url) or ""
    if not host:
        m = re.search(r'https?://([^/\s":?]+)', raw, re.IGNORECASE)
        if m:
            host = m.group(1)
    host_label = host or "平台服务器"

    if _is_dns_error(exc):
        return f"无法解析域名 {host_label}（DNS 解析失败，请检查网络连接、DNS 或代理/VPN 设置；未进入账号密码校验）"
    if _is_proxy_error(exc):
        return "代理服务器连接失败，请检查系统代理或 VPN 设置（未进入账号密码校验）"
    if any(k in low for k in ("i/o timeout", "deadline exceeded", "timed out", "context deadline", "timeout")):
        return f"连接 {host_label} 超时，请检查网络状况后重试"
    if "connection refused" in low or "actively refused" in low or "connectex:" in low:
        return f"无法连接到 {host_label}（连接被拒绝，请检查网络、防火墙或代理设置）"
    if any(k in low for k in ("connection reset", "broken pipe", "wsarecv", "wsasend", "forcibly closed", "unexpected eof", ": eof")):
        return f"与 {host_label} 的连接被中断，请检查网络稳定性后重试"
    if any(k in low for k in ("x509:", "certificate", "tls:", "handshake failure")):
        return f"与 {host_label} 的 HTTPS 安全连接校验失败，请检查系统时间或代理证书"

    cleaned = re.sub(r'^failed to do request:\s*(?:Get|Post|Put|Delete|Head)\s+"[^"]+":\s*', "", raw, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r'https?://\S{48,}', lambda mm: mm.group(0).split("?", 1)[0], cleaned)
    if len(cleaned) > 140:
        cleaned = cleaned[:137] + "..."
    return cleaned or "网络连接异常"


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
    if method.upper() not in ("GET", "POST"):
        raise ValueError("仅支持 GET 或 POST")
    fn = session.get if method.upper() == "GET" else session.post
    max_attempts = max(1, retries)
    if method.upper() == "POST":
        # 断线后不能判断服务器是否收到了提交，避免重复写入。
        max_attempts = 1
    relogged_once = False
    is_welearn = is_welearn_url(url)

    attempt = 0
    while attempt < max_attempts:
        attempt += 1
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
                if stop_event is not None and stop_event.is_set():
                    raise WelearnError("已停止")
                resp = fn(url, **kwargs)
            status = int(getattr(resp, "status_code", 200) or 0)
            if not 200 <= status < 400 and not is_session_expired_response(resp):
                raise WelearnError(f"服务器返回 HTTP {status}")
            return resp
        except (LoginError, WelearnError):
            raise
        except Exception as e:
            last_exc = e
            if _is_dns_error(e):
                # DNS 解析失败通常短时间不会自愈，快速重试 1 次即给出准确提示
                max_attempts = min(max_attempts, 2)
            if attempt >= max_attempts:
                break
            delay = min(backoff * attempt, 0.5) if _is_dns_error(e) else backoff * attempt
            brief = format_request_error(e, url)
            on_log(f"[重试] 网络请求波动({brief})，{delay:.1f} 秒后进行第 {attempt + 1}/{max_attempts} 次重试...")
            if not _sleep_cancelable(delay, stop_event):
                raise WelearnError("已停止")
    brief = format_request_error(last_exc, url) if last_exc is not None else "未知网络错误"
    if method.upper() == "POST":
        raise WelearnError(f"提交结果未确认，请核对记录后再试: {brief}")
    raise WelearnError(f"网络请求失败(共尝试 {max_attempts} 次): {brief}")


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
            server_msg = str(rt_json.get("msg") or "").strip()
            if code == -1:
                if server_msg and any(k in server_msg for k in ("密码", "账号", "用户名", "验证码", "锁定", "禁用")):
                    raise LoginError(server_msg)
                clock_offset_ms = _compute_server_clock_offset_ms(response.headers) or clock_offset_ms
                if attempt >= max_attempts:
                    msg = server_msg or "认证参数校验未通过"
                    raise LoginError(f"登录校验失败: {msg}")
                if not _sleep_cancelable(0.35, stop_event):
                    raise WelearnError("已停止")
                continue

            if code == 1:
                raise LoginError(server_msg or "账号或密码错误，请检查账号和密码后重试。")

            if code != 0:
                msg = server_msg or f"状态码 {code}"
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
        raise LoginError(f"登录请求异常: {format_request_error(e)}")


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
    if not isinstance(clist, list):
        raise WelearnError("课程列表格式异常")
    courses: List[dict] = []
    for row in clist:
        if not isinstance(row, dict):
            continue
        cid_val = str(row.get("cid") or row.get("id") or "").strip()
        if not cid_val:
            continue
        item = dict(row)
        item["cid"] = cid_val
        if not str(item.get("name") or "").strip():
            fallback_name = str(item.get("coursename") or item.get("title") or "").strip()
            item["name"] = fallback_name or f"教材 {cid_val}"
        courses.append(item)
    if not courses:
        raise WelearnError("未查询到任何课程，可能登录状态失效或账号下暂无课程")
    return courses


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

    # 脚本模板可能先声明 null / undefined / JS 变量名(如 reData)，随后才写入当前课程的实际标识。
    def _extract_field(page_text: str, key: str) -> Tuple[str, str]:
        decoded = html_lib.unescape(page_text or "")
        bad_tokens = {
            "null", "undefined", "true", "false", key.casefold(), "var", "let", "const",
            "redata", "data", "res", "result", "info", "obj", "params", "item", "val",
            "str", "none", "nan", "this", "window", "document", "classid", "uid",
        }
        patterns = (
            rf"""["']{key}["']\s*:\s*['"]([\w-]+)['"]""",
            rf"""["']{key}["']\s*:\s*(\d+)\b""",
            rf"""[?&]{key}=([\w-]+)""",
            rf"""id=['"](?:hid_?)?{key}['"][^>]*value=['"]([\w-]+)['"]""",
            rf"""\b{key}\s*[:=]\s*['"]([\w-]+)['"]""",
            rf"""\b{key}\s*[:=]\s*(\d+)\b""",
        )
        numeric_hit = ""
        alnum_hit = ""
        zero_hit = ""
        for pattern in patterns:
            for match in re.finditer(pattern, decoded, re.I):
                candidate = match.group(1).strip()
                if not candidate or candidate.casefold() in bad_tokens:
                    continue
                if candidate == "0":
                    zero_hit = candidate
                    continue
                if not any(ch.isdigit() for ch in candidate):
                    continue
                if candidate.isdigit():
                    numeric_hit = candidate
                    break
                if not alnum_hit:
                    alnum_hit = candidate
            if numeric_hit:
                break
        if numeric_hit:
            return numeric_hit, "numeric"
        if alnum_hit:
            return alnum_hit, "alnum"
        return zero_hit, "zero" if zero_hit else "empty"

    uid, _uid_kind = _extract_field(text, "uid")
    classid, classid_kind = _extract_field(text, "classid")

    # 部分课程只在 2019 版课程页暴露真实数字 classid，主页面为空或 0 时回退探查一次。
    if uid and classid_kind in ("empty", "zero"):
        try:
            alt_resp = request_with_retry(
                session,
                "GET",
                f"https://welearn.sflep.com/2019/student/course_info.aspx?cid={cid}",
                headers={"Referer": "https://welearn.sflep.com/student/index.aspx"},
                stop_event=stop_event,
                retries=1,
            )
            if alt_resp is not None and not is_session_expired_response(alt_resp) and getattr(alt_resp, "status_code", 0) == 200:
                alt_classid, alt_kind = _extract_field(getattr(alt_resp, "text", "") or "", "classid")
                if alt_kind in ("numeric", "alnum"):
                    classid = alt_classid
        except SessionExpiredError:
            raise
        except Exception:
            pass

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
    return _catalog_rows(response, "课程单元")


def _catalog_rows(response, label: str) -> List[dict]:
    try:
        data = response_json(response)
        if not isinstance(data, dict) or str(data.get("ret", 0)) != "0":
            raise ValueError("服务器未返回有效目录")
        rows = data["info"]
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("返回的目录格式不正确")
        return rows
    except (KeyError, TypeError, ValueError) as e:
        raise WelearnError(f"解析{label}列表失败: {e}") from e


def completion_state(value: Any) -> Optional[bool]:
    """只认明确的完成标记。空值、未知枚举不能用作跳过依据。"""
    if value is None:
        return None
    text = _strip_html(str(value)).casefold().strip()
    if text in {"false", "0", "0.0", "no", "n", "否", "incomplete", "not completed",
                "not attempted", "not_attempted", "in progress", "in_progress", "进行中", "未"}:
        return False
    if text.startswith(("未完成", "未开始", "未学习", "学习中", "未通过", "尚未完成")):
        return False
    if text in {"true", "1", "1.0", "yes", "y", "是", "完成", "complete", "completed", "passed"}:
        return True
    if text.startswith(("已完成", "已通过")):
        return True
    if re.fullmatch(r"\d+(?:\.\d+)?\s*[%％]", text):
        percent = float(text[:-1])
        if percent <= 100:
            return percent == 100
    return None


def is_open(row: dict) -> bool:
    """统一解析目录和小节的开放标记，缺省沿用公开目录的默认值。"""
    value = row.get("isvisible", row.get("visible", True))
    return str(value).strip().casefold() in {"true", "1", "1.0", "yes", "y", "是", "已开放", "开放"}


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
    on_log: Callable[[str], None] = _noop,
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
        on_log=on_log,
    )
    if is_session_expired_response(response):
        raise SessionExpiredError("登录会话已过期，请重新登录")
    return _catalog_rows(response, "单元小节")


def plan_sections(session, cid, uid, classid, catalog, targets, *, shuffle, stop_event, on_log,
                  errors: List[str]) -> List[Tuple[int, int, dict]]:
    """三种课程模式共用同一目录顺序，单元和小节都保留原始的 1 起始序号。"""
    all_units, unit_list, section_map = targets
    numbers = range(1, len(catalog) + 1) if all_units else unit_list
    queue = []
    for uno in numbers:
        if stop_event is not None and stop_event.is_set():
            break
        if catalog and (uno > len(catalog) or not is_open(catalog[uno - 1])):
            on_log(f"[跳过] 单元 {uno} 未开放或已移出目录")
            continue
        try:
            rows = fetch_sections(session, cid, uid, uno - 1, classid, stop_event, on_log)
        except SessionExpiredError:
            raise
        except WelearnError as exc:
            if stop_event is not None and stop_event.is_set():
                break
            errors.append(f"单元 {uno} 加载失败，未加入队列 ({exc})")
            on_log(f"[警告] {errors[-1]}")
            continue
        wanted = (section_map or {}).get(uno)
        expected = catalog[uno - 1].get("_expected_sections", {}) if catalog else {}
        if wanted and any(no in expected and (no > len(rows) or str(rows[no - 1].get("id")) != expected[no])
                          for no in wanted):
            errors.append(f"单元 {uno} 小节顺序已变化，已取消本单元操作，请刷新后重新选择")
            on_log(f"[警告] {errors[-1]}")
            continue
        entries = [(uno, no, row) for no, row in enumerate(rows, 1)
                   if wanted is None or no in wanted]
        if wanted and not entries:
            errors.append(f"单元 {uno} 未找到任何指定小节，请刷新目录后重新选择")
            on_log(f"[警告] {errors[-1]}")
        elif wanted and len(entries) < len(wanted):
            errors.append(f"单元 {uno} 有部分指定小节已不在目录中")
            on_log(f"[警告] {errors[-1]}")
        elif not entries:
            on_log(f"[提示] 单元 {uno} 暂无小节")
        valid = []
        for entry in entries:
            if not str(entry[2].get("id") or "").strip() and is_open(entry[2]):
                errors.append(f"单元 {uno} 第 {entry[1]} 节缺少标识，无法处理")
                on_log(f"[警告] {errors[-1]}")
            else:
                valid.append(entry)
        entries = valid
        if shuffle:
            random.shuffle(entries)
        queue.extend(entries)
    return queue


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
    if any(p in hl for p in ("tasksco.aspx", "starttasksco", "starttaskscoreminder", "studycourse.aspx", "startsco(")):
        return "sco"
    if any(p in hl for p in (
        "schooltest.aspx", "test/test.aspx", "testview.aspx", "wetest.sflep.com",
        "schooltestid=", "testid=", "starttest", "startschooltest",
        "starttasktest", "starttaskclasstest", "viewtaskclasstest",
    )):
        return "exam"
    if any(p in hl for p in ("taskwriting.aspx", "essay.aspx", "starttaskwriting", "startwriting", "startessay")):
        return "writing"
    if any(p in hl for p in ("taskhomework.aspx", "starttaskhomework", "starttaskexercisehomework", "starthomework", "starttaskoffline")):
        return "attachment"
    if any(p in hl for p in ("punchtasksubmit.aspx", "starttaskpunchhomework", "taskmaterial.aspx", "starttaskmaterialreminder")):
        return "external"
    if any(p in hl for p in ("tasknormal.aspx", "starttasknormal")):
        if any(w in combined for w in ("讨论", "话题", "互评", "回帖", "发帖", "论坛", "bbs", "forum", "discuss")):
            return "discuss"
        if any(w in combined for w in ("口语", "录音", "朗读", "跟读", "配音", "语音", "oral", "speaking", "record")):
            return "oral"
        if any(w in combined for w in ("附件", "上传", "文档", "报告", "ppt", "pdf", "word")):
            return "attachment"
        return "external"
    if hl.startswith(("http://", "https://")) and not is_welearn_url(hl):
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
        return _upgrade_welearn_https(h)
    url_m = re.search(r"(['\"])((?:https?://|/)[^'\"]+)\1", h, re.I)
    if url_m:
        return urljoin(AJAX_BASE + "/", url_m.group(2))
    if ".aspx" in h.lower() and "(" not in h:
        return urljoin(AJAX_BASE + "/student/", h)

    if category == "exam":
        hl = h.lower()
        if "viewtaskclasstest" in hl or "testview.aspx" in hl:
            return f"{TEST_VIEW_URL}?taskid={tid}" if tid else TEST_VIEW_URL
        if "schooltest" in hl:
            return f"{SCHOOL_TEST_URL}?schooltestid={tid}" if tid else SCHOOL_TEST_URL
        if "starttaskclasstest" in hl:
            return f"{TEST_URL}?taskid={tid}" if tid else TEST_URL
        return f"{TEST_URL}?testId={tid}" if tid else TEST_URL
    if category == "writing":
        if "essay" in h.lower():
            return f"{ESSAY_PAGE_URL}?taskid={tid}" if tid else ESSAY_PAGE_URL
        return f"{TASK_WRITING_URL}?taskid={tid}" if tid else TASK_WRITING_URL
    if category == "attachment":
        return f"{TASK_HOMEWORK_URL}?taskid={tid}" if tid else TASK_HOMEWORK_URL
    if category in ("discuss", "external", "oral"):
        hl = h.lower()
        if "punchtasksubmit" in hl or "starttaskpunchhomework" in hl:
            if tid:
                return f"{PUNCH_TASK_URL}?taskid={tid}&cid={cid_str}" if cid_str else f"{PUNCH_TASK_URL}?taskid={tid}"
            return PUNCH_TASK_URL
        if "taskmaterial" in hl or "starttaskmaterialreminder" in hl:
            return f"{TASK_MATERIAL_URL}?taskid={tid}" if tid else TASK_MATERIAL_URL
        if "tasksco" in hl or "starttasksco" in hl:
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
    if not taskid and not title and not (row.get("TaskHref") or row.get("TaskAction")):
        return None
    href = html_lib.unescape(
        str(row.get("TaskHref") or row.get("TaskAction") or row.get("TaskMethod") or row.get("method") or row.get("Method") or "").strip()
    )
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
    cid_str = str(cid).strip()
    uid_str = str(uid).strip()
    classid_str = str(classid).strip()
    if not classid_str or classid_str.casefold() in {"0", "null", "undefined", "redata", "data", "none", "nan"}:
        on_log(f"[作业] 当前课程未绑定有效班级(classid={classid_str or '0'})，暂无老师作业。")
        return []
    headers = {
        "Referer": f"https://welearn.sflep.com/2019/student/course_info.aspx?cid={cid_str}",
        "X-Requested-With": "XMLHttpRequest",
    }
    tasks: List[dict] = []
    seen_ids: set[str] = set()
    seen_pages: set[str] = set()
    offset = 0

    # 兼容可能从 1 开始的分页，只在第 0 页明确返回参数错误时换页重试一次。
    first_page = 0
    for page_index in range(max_pages + 1):
        if page_index >= first_page + max_pages:
            break
        if stop_event is not None and stop_event.is_set():
            raise WelearnError("已停止")
        response = request_with_retry(
            session,
            "GET",
            TASK_LIST_URL,
            params={
                "action": "gettasklist",
                "cid": cid_str,
                "classid": classid_str,
                "uid": uid_str,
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
        try:
            data = response.json()
        except Exception as e:
            raise WelearnError(f"作业任务列表返回异常(可能未登录或课程不可用): {e}")

        if not isinstance(data, dict):
            raise WelearnError("作业任务列表数据结构异常")
        ret = data.get("ret", 0)
        if str(ret) == "2001" and page_index == 0:
            first_page = 1
            continue
        if str(ret) != "0":
            mess = data.get("mess") or data.get("msg") or ""
            suffix = f" {mess}" if mess else ""
            diag = f" [cid={cid_str}, uid={uid_str}, classid={classid_str}]" if str(ret) == "2001" else ""
            raise WelearnError(f"作业任务列表返回错误(ret={ret}{suffix}){diag}")

        seen_pages.add(raw_text)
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
            dedup_key = item["taskid"] or f"title:{item['title']}:{item['end_time']}:{item['href']}"
            if dedup_key in seen_ids:
                continue
            seen_ids.add(dedup_key)
            tasks.append(item)
            added_this_page += 1

        offset += added_this_page
        total = data.get("count")
        try:
            total_int = int(total)
        except (TypeError, ValueError):
            total_int = None

        if not rows or (offset >= total_int if total_int is not None else len(rows) < page_size):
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
    bodies = re.findall(r"<tbody[^>]*>(.*?)</tbody>", html_text or "", re.S | re.I)
    body = "\n".join(bodies) if bodies else (html_text or "")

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


def _extract_attr(attrs: str, *names: str) -> str:
    for name in names:
        m = re.search(rf"""\b{re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", attrs or "", re.I)
        if m:
            raw = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
            val = html_lib.unescape(raw).strip()
            if val:
                return val
    return ""


def _normalize_tof_answer(raw: str) -> str:
    low = (raw or "").strip().lower()
    if low in ("t", "true", "1", "yes", "y", "right", "correct"):
        return "t"
    if low in ("f", "false", "0", "no", "n", "wrong", "incorrect"):
        return "f"
    return ""


def _extract_json_questions(obj: Any, out: List[dict], depth: int = 0) -> None:
    if depth > 6 or len(out) >= 200:
        return
    if isinstance(obj, list):
        for item in obj:
            _extract_json_questions(item, out, depth + 1)
    elif isinstance(obj, dict):
        qtype_raw = str(obj.get("type") or obj.get("qtype") or obj.get("questionType") or "").lower()
        has_q_shape = bool(qtype_raw) or any(
            k in obj for k in ("stem", "title", "prompt", "question", "options", "choices", "qid")
        )
        ans_raw = None
        for key in ("correctAnswer", "correct_answer", "answer", "solution", "rightAnswer"):
            if key in obj and obj[key] not in (None, "", []):
                ans_raw = obj[key]
                break
        if ans_raw is None and has_q_shape and obj.get("key") not in (None, "", []):
            ans_raw = obj["key"]

        # 收集选项数组，同时支持仅在选项对象内标记 isCorrect/correct 的选择题 JSON
        opt_values: List[str] = []
        opt_corrects: List[str] = []
        for opt_key in ("options", "choices", "items"):
            opt_list = obj.get(opt_key)
            if not isinstance(opt_list, list):
                continue
            for opt in opt_list:
                if not isinstance(opt, dict):
                    continue
                oval = str(opt.get("key") or opt.get("value") or opt.get("id") or opt.get("label") or opt.get("text") or "").strip()
                if oval and oval not in opt_values:
                    opt_values.append(oval)
                is_opt_ok = False
                for flag_key in ("correct", "isCorrect", "is_correct", "right", "isRight"):
                    fv = opt.get(flag_key)
                    if fv is True or (isinstance(fv, (int, float)) and fv == 1) or (
                        isinstance(fv, str) and fv.strip().lower() in ("true", "1", "yes", "y", "t")
                    ):
                        is_opt_ok = True
                        break
                if is_opt_ok and oval:
                    opt_corrects.append(oval)
            if opt_corrects:
                break

        if ans_raw is None and opt_corrects:
            ans_raw = opt_corrects
            if not qtype_raw:
                qtype_raw = "choice"

        if ans_raw is not None:
            if isinstance(ans_raw, list):
                ans_text = ",".join(str(x).strip() for x in ans_raw if str(x).strip())
            else:
                ans_text = str(ans_raw).strip()
            if ans_text and len(ans_text) <= 200:
                tof_norm = _normalize_tof_answer(ans_text) if any(k in qtype_raw for k in ("tof", "true", "bool", "judge")) else ""
                q_id = str(obj.get("id") or obj.get("qid") or "").strip()
                if tof_norm:
                    q_obj: Dict[str, Any] = {"type": "true-false", "answer": tof_norm, "scored": True}
                elif any(k in qtype_raw for k in ("choice", "single", "multi", "select", "radio", "dropdown")):
                    q_obj = {"type": "choice", "answer": ans_text, "scored": True}
                    if opt_values:
                        q_obj["options"] = opt_values
                else:
                    q_obj = {"type": "fill-in", "answer": ans_text, "scored": True}
                if q_id:
                    q_obj["id"] = q_id
                out.append(q_obj)
                return
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _extract_json_questions(val, out, depth + 1)


def _extract_xml_questions(xml_text: str, out: List[dict]) -> None:
    """安全解析老式/外教社 Flash/H5 转换教材的 XML 题库，兼容属性与子标签答案。"""
    falsy = {"false", "0", "no", "n", "f", "wrong", "incorrect"}
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff").strip())
    except ET.ParseError:
        return

    def _local_tag(tag: str) -> str:
        return tag.split("}", 1)[-1].lower() if isinstance(tag, str) else ""

    def _walk(node: ET.Element, depth: int = 0) -> None:
        if depth > 8 or len(out) >= 200:
            return
        tag = _local_tag(node.tag)
        if tag in ("question", "item", "blank", "choice", "tof", "exercise", "problem", "q"):
            ans = ""
            for attr_name in ("answer", "correctanswer", "correct_answer", "solution", "key", "right"):
                for k, v in node.attrib.items():
                    if k.lower() == attr_name and v and v.strip().lower() not in falsy:
                        ans = v.strip()
                        break
                if ans:
                    break
            opt_values: List[str] = []
            opt_corrects: List[str] = []
            if not ans:
                for child in node:
                    ctag = _local_tag(child.tag)
                    ctext = (child.text or "").strip()
                    if ctag in ("answer", "solution", "key", "correctanswer") and ctext and ctext.lower() not in falsy:
                        ans = ctext
                        break
                    if ctag in ("option", "choice", "opt", "li"):
                        oval = (
                            child.attrib.get("key")
                            or child.attrib.get("value")
                            or child.attrib.get("id")
                            or ctext
                        ).strip()
                        if oval and oval not in opt_values:
                            opt_values.append(oval)
                        for fk in ("correct", "iscorrect", "right"):
                            for ak, av in child.attrib.items():
                                if ak.lower() == fk and av.strip().lower() not in ("", *falsy):
                                    if oval:
                                        opt_corrects.append(oval)
                if not ans and opt_corrects:
                    ans = ",".join(opt_corrects)
            if ans and len(ans) <= 200:
                qtype_raw = (node.attrib.get("type") or tag).lower()
                q_id = (node.attrib.get("id") or node.attrib.get("qid") or "").strip()
                if qtype_raw in ("tof", "true-false", "true_false", "bool", "judge"):
                    tof = _normalize_tof_answer(ans)
                    if tof:
                        q_obj: Dict[str, Any] = {"type": "true-false", "answer": tof, "scored": True}
                    else:
                        q_obj = {"type": "fill-in", "answer": ans, "scored": True}
                elif qtype_raw in ("choice", "single", "multi", "select", "dropdown") or opt_values:
                    q_obj = {"type": "choice", "answer": ans, "scored": True}
                    if opt_values:
                        q_obj["options"] = opt_values
                else:
                    q_obj = {"type": "fill-in", "answer": ans, "scored": True}
                if q_id:
                    q_obj["id"] = q_id
                out.append(q_obj)
                return
        for child in node:
            _walk(child, depth + 1)

    _walk(root)


def _has_bare_bool_attr(attrs: str, name: str) -> bool:
    """判断 HTML 属性片段中是否出现不带等号的布尔属性(如 <et-option correct>)。"""
    return bool(re.search(rf"""(?:^|\s){re.escape(name)}(?=\s|/?>|$)""", attrs or "", re.I))


def _is_truthy_correct_attr(attrs: str, *names: str) -> bool:
    """严格判定选项属性是否标记为正确答案，排除 correct="false" / data-solution="0" 等反向标记。"""
    falsy = {"false", "0", "no", "n", "f", "wrong", "incorrect"}
    for name in names:
        m = re.search(rf"""\b{re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", attrs or "", re.I)
        if m:
            raw = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
            val = html_lib.unescape(raw).strip().lower()
            if val and val not in falsy:
                return True
        elif _has_bare_bool_attr(attrs, name):
            return True
    return False


def _extract_inline_script_json_questions(html_text: str, out: List[dict]) -> None:
    """安全提取内嵌 <script> 中赋值的 JSON 题库数组/对象(不执行任何 JS)。"""
    decoder = json.JSONDecoder()
    for sm in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html_text or "", re.S | re.I):
        attrs, body = sm.group(1), sm.group(2).strip()
        if not body:
            continue
        if re.search(r"""type\s*=\s*["']application/json["']""", attrs, re.I):
            try:
                _extract_json_questions(json.loads(body), out)
            except Exception:
                pass
            continue
        # 仅探测常见题库变量赋值，避免扫描无关脚本导致误匹配
        for am in re.finditer(
            r"""(?:var|let|const|window\.)\s*(?:__DATA__|__INITIAL_STATE__|DATA|exerciseData|questionData|questions|answerList|answers|pageData|quizData|scoData|courseData|contentData|unitData|lessonData|activityData|initData|taskData)\s*=\s*([\[{])""",
            body,
            re.I,
        ):
            try:
                obj, _end = decoder.raw_decode(body[am.start(1):])
                _extract_json_questions(obj, out)
            except Exception:
                continue


def _strip_mobile_only_branches(html_text: str) -> str:
    """剔除响应式课件里的移动端重复节点与听力原文脚本，避免题目重复计入与下标错位。"""
    cleaned = re.sub(r"<et-mobile-only\b[^>]*>.*?</et-mobile-only>", "", html_text or "", flags=re.S | re.I)
    return re.sub(r"<et-script\b[^>]*>.*?</et-script>", "", cleaned, flags=re.S | re.I)


def extract_writing_sample_essay(html_text: str) -> str:
    """提取课件写作题自带的参考范文(.samplePageBox .samplecon / .samplecon)。"""
    text = html_text or ""
    m = re.search(
        r"""class\s*=\s*['"][^'"]*\bsamplePageBox\b[^'"]*['"][^>]*>.*?class\s*=\s*['"][^'"]*\bsamplecon\b[^'"]*['"][^>]*>(.*?)</div>""",
        text,
        re.S | re.I,
    )
    if not m:
        m = re.search(
            r"""class\s*=\s*['"][^'"]*\bsamplecon\b[^'"]*['"][^>]*>(.*?)</div>""",
            text,
            re.S | re.I,
        )
    if not m:
        return ""
    body = re.sub(r"<\s*br\s*/?\s*>", "\n", m.group(1), flags=re.I)
    body = re.sub(r"</\s*(?:p|div|li)\s*>", "\n", body, flags=re.I)
    body = re.sub(r"<[^>]+>", "", body)
    body = html_lib.unescape(body)
    paras = [" ".join(line.split()) for line in body.splitlines()]
    paras = [p for p in paras if p]
    return "\n\n".join(paras).strip()


def _is_open_placeholder_answer(ans: str) -> bool:
    s = (ans or "").strip()
    if not s:
        return True
    return bool(re.fullmatch(r"\(?\s*(?:answers?\s+(?:may|will)\s+vary\.?|open\.?|students?'?\s+own\s+answers?\.?)\s*\)?", s, re.I))


def _extract_et_item_uuid_ranges(text: str) -> List[Tuple[int, int, str]]:
    """提取 <et-item uuid="..."> 的字符范围，用于还原官方 u{uuid}_{index} 交互编号。"""
    matches = list(re.finditer(r"<et-item\b([^>]*)>", text, re.I))
    ranges: List[Tuple[int, int, str]] = []
    for i, m in enumerate(matches):
        uid = _extract_attr(m.group(1), "uuid", "id")
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        if uid:
            ranges.append((start, end, uid))
    return ranges


def _find_uuid_for_pos(pos: int, ranges: List[Tuple[int, int, str]]) -> str:
    for start, end, uid in ranges:
        if start <= pos < end:
            return uid
    return ""


_ET_SLOT_TAGS_RE = re.compile(
    r"<(/?)(et-(?:multi-blank|tick-blank|blank|choice|select|tof|recorder|follow-me|talk|score-table|crossword|tick-list|matching|sort|mindmap|writing|translate|checking|camera|media|multi-noinput))\b([^>]*)>",
    re.I,
)


def _compute_et_item_slot_indices(text: str, uuid_ranges: List[Tuple[int, int, str]]) -> Dict[int, str]:
    """按官方 sco_main.js 的 DOM 顺序为 <et-item uuid="..."> 内全部作答/媒体槽位计算真实 u{uuid}_{index}。"""
    slot_map: Dict[int, str] = {}
    for start, end, uid in uuid_ranges:
        seg = text[start:end]
        idx = 0
        depth_multi_blank = 0
        depth_tick_blank = 0
        depth_media = 0
        for m in _ET_SLOT_TAGS_RE.finditer(seg):
            is_close = m.group(1) == "/"
            tag = m.group(2).lower()
            attrs = m.group(3) or ""
            is_self_close = attrs.rstrip().endswith("/")
            if is_close:
                if tag == "et-multi-blank" and depth_multi_blank > 0:
                    depth_multi_blank -= 1
                elif tag == "et-tick-blank" and depth_tick_blank > 0:
                    depth_tick_blank -= 1
                elif tag == "et-media" and depth_media > 0:
                    depth_media -= 1
                continue
            # 排除嵌套子标签（对应官方 :not(et-multi-blank et-blank, et-tick-blank et-blank, et-media et-recorder/camera)）
            if tag == "et-blank" and (depth_multi_blank > 0 or depth_tick_blank > 0):
                continue
            if tag in ("et-recorder", "et-camera") and depth_media > 0:
                continue
            if tag in ("et-crossword", "et-mindmap") and re.search(r"\bstatic\b", attrs, re.I):
                continue

            explicit_idx = _extract_attr(attrs, "et-index")
            use_idx = int(explicit_idx) if explicit_idx.isdigit() else idx
            slot_map[start + m.start()] = f"u{uid}_{use_idx}"
            idx += 1

            if not is_self_close:
                if tag == "et-multi-blank":
                    depth_multi_blank += 1
                elif tag == "et-tick-blank":
                    depth_tick_blank += 1
                elif tag == "et-media":
                    depth_media += 1
    return slot_map


def parse_sco_questions_html(html_text: str) -> List[dict]:
    """从课件模板 HTML/JSON/XML 按文档真实题序解析题目及参考答案（支持经典 et-* 控件、et-item uuid、data-controltype、data-solution/data-answer、XML 与内嵌 JSON）。"""
    text = _strip_mobile_only_branches(html_text or "")
    ordered: List[Tuple[int, dict, bool]] = []
    seen_spans: set[Tuple[int, int]] = set()
    uuid_ranges = _extract_et_item_uuid_ranges(text)
    et_slot_map = _compute_et_item_slot_indices(text, uuid_ranges) if uuid_ranges else {}

    stripped = text.lstrip("\ufeff").strip()
    if stripped.startswith(("{", "[")):
        try:
            jq: List[dict] = []
            _extract_json_questions(json.loads(stripped), jq)
            if jq:
                return jq
        except Exception:
            pass
    if stripped.startswith("<?xml") or re.match(r"^<(?:questions|exercise|quiz|course|items|data|lesson|sco)\b", stripped, re.I):
        xq: List[dict] = []
        _extract_xml_questions(stripped, xq)
        if xq:
            return xq

    def _overlaps(pos: int, end: int) -> bool:
        for s_pos, s_end in seen_spans:
            if pos < s_end and end > s_pos:
                return True
        return False

    def _add(pos: int, end: int, q: dict, assign_uuid: bool = False) -> None:
        if not _overlaps(pos, end):
            seen_spans.add((pos, end))
            ordered.append((pos, dict(q), bool(assign_uuid)))

    # 0. 多空组合 <et-multi-blank>（先占位，防止内部 <et-blank> 被重复提取）
    for m in re.finditer(r"<et-multi-blank\b([^>]*)>(.*?)</et-multi-blank>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        if "noinput" in attrs.lower():
            continue
        vals = [
            _strip_html(b)
            for b in re.findall(r"<et-blank\b[^>]*>(.*?)</et-blank>", body, re.S | re.I)
        ]
        vals = [v for v in vals if v and not _is_open_placeholder_answer(v)]
        if vals:
            q_id = _extract_attr(attrs, "id", "qid", "name")
            q_mb: Dict[str, Any] = {
                "type": "fill-in",
                "answer": ",".join(vals),
                "scored": "notscored" not in attrs.lower(),
            }
            if q_id:
                q_mb["id"] = q_id
            _add(m.start(), m.end(), q_mb, assign_uuid=True)

    # 0b. 配对与排序 <et-matching key="..."> / <et-sort key="...">
    for m in re.finditer(r"<et-(matching|sort)\b([^>]*)>", text, re.S | re.I):
        tag_kind, attrs = m.group(1).lower(), m.group(2)
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        if ans and not _is_open_placeholder_answer(ans):
            q_id = _extract_attr(attrs, "id", "qid", "name")
            q_ms: Dict[str, Any] = {
                "type": "matching" if tag_kind == "matching" else "sequencing",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }
            if q_id:
                q_ms["id"] = q_id
            _add(m.start(), m.end(), q_ms, assign_uuid=True)

    # 0c. 勾选列表与勾选填空 <et-tick-list> / <et-tick-blank>
    for m in re.finditer(r"<et-tick-blank\b([^>]*)>(.*?)</et-tick-blank>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        ans = _strip_html(body) or _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        if ans and not _is_open_placeholder_answer(ans):
            _add(m.start(), m.end(), {
                "type": "fill-in",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)
    for m in re.finditer(r"<et-tick-list\b([^>]*)>", text, re.S | re.I):
        attrs = m.group(1)
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        if ans and not _is_open_placeholder_answer(ans):
            _add(m.start(), m.end(), {
                "type": "choice",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)

    # 1. 经典课件填空 <et-blank ...>答案</et-blank> 或属性 key/answer/data-answer/data-solution
    for m in re.finditer(r"<et-blank([^>]*)>(.*?)</et-blank>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        if "noinput" in attrs.lower():
            continue
        ans = (
            _extract_attr(attrs, "key")
            or _strip_html(body)
            or _extract_attr(attrs, "answer", "data-answer", "data-solution")
        )
        if ans and not _is_open_placeholder_answer(ans):
            q_id = _extract_attr(attrs, "id", "qid", "name")
            q: Dict[str, Any] = {
                "type": "fill-in",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }
            if q_id:
                q["id"] = q_id
            _add(m.start(), m.end(), q, assign_uuid=True)
    # 自闭合 <et-blank ... />
    for m in re.finditer(r"<et-blank([^>]*)/>", text, re.S | re.I):
        attrs = m.group(1)
        if "noinput" in attrs.lower():
            continue
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        if ans and not _is_open_placeholder_answer(ans):
            _add(m.start(), m.end(), {
                "type": "fill-in",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)

    # 2. 经典课件判断 <et-tof key="t|f|true|false"> / answer / data-answer / 子选项
    matched_tof_starts: set[int] = set()
    for m in re.finditer(r"<et-tof([^>]*)>(.*?)</et-tof>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        raw_ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution", "data-correct-answer")
        if not raw_ans and body:
            for opt_m in re.finditer(r"<(?:et-option|option|li)([^>]*)>(.*?)</(?:et-option|option|li)>", body, re.S | re.I):
                oattrs, obody = opt_m.group(1), opt_m.group(2)
                if _is_truthy_correct_attr(oattrs, "correct", "iscorrect", "data-correct", "data-right"):
                    raw_ans = _extract_attr(oattrs, "key", "value", "data-value") or _strip_html(obody)
                    break
        ans = _normalize_tof_answer(raw_ans)
        if ans:
            matched_tof_starts.add(m.start())
            _add(m.start(), m.end(), {
                "type": "true-false",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)
    for m in re.finditer(r"<et-tof([^>]*)>", text, re.S | re.I):
        if m.start() in matched_tof_starts:
            continue
        attrs = m.group(1)
        raw_ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution", "data-correct-answer")
        ans = _normalize_tof_answer(raw_ans)
        if ans:
            _add(m.start(), m.end(), {
                "type": "true-false",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)

    # 3. 经典课件单选/多选/下拉 <et-choice> / <et-select> / <et-dropdown>
    matched_choice_starts: set[int] = set()
    for m in re.finditer(r"<et-(choice|select|dropdown)([^>]*)>(.*?)</et-\1>", text, re.S | re.I):
        attrs, body = m.group(2), m.group(3)
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        has_join = bool(re.search(r"\bjoin\s*=", attrs, re.I))
        opt_values: List[str] = []
        correct_vals: List[str] = []
        if body:
            for opt_m in re.finditer(r"<(?:et-option|option|li)([^>]*)>(.*?)</(?:et-option|option|li)>", body, re.S | re.I):
                oattrs, obody = opt_m.group(1), opt_m.group(2)
                oval = _extract_attr(oattrs, "key", "value", "data-value") or _strip_html(obody)
                if oval and oval not in opt_values:
                    opt_values.append(oval)
                if _is_truthy_correct_attr(oattrs, "correct", "iscorrect", "data-correct", "data-right", "data-solution", "data-answer"):
                    if oval:
                        correct_vals.append(oval)
            if has_join and not opt_values:
                span_vals = [_strip_html(sb) for sb in re.findall(r"<span\b[^>]*>(.*?)</span>", body, re.S | re.I)]
                opt_values = [sv for sv in span_vals if sv]
                if ans and ans.isdigit():
                    idx_1 = int(ans) - 1
                    if 0 <= idx_1 < len(opt_values):
                        ans = opt_values[idx_1]
        if not ans and correct_vals:
            ans = ",".join(correct_vals)
        if ans:
            matched_choice_starts.add(m.start())
            q_choice: Dict[str, Any] = {
                "type": "choice",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }
            if opt_values:
                q_choice["options"] = opt_values
            _add(m.start(), m.end(), q_choice, assign_uuid=True)
    # 兼容未闭合或自闭合的 <et-choice key="..."> / <et-select key="...">
    for m in re.finditer(r"<et-(?:choice|select|dropdown)([^>]*)>", text, re.S | re.I):
        if m.start() in matched_choice_starts:
            continue
        attrs = m.group(1)
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution")
        if ans:
            _add(m.start(), m.end(), {
                "type": "choice",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)

    # 4. 经典课件 <et-input> / <et-text> / <et-fill> / <et-gap> / <et-match> / <et-drag> / <et-order>
    for m in re.finditer(r"<et-(?:input|text|fill|gap|match|drag|order)([^>]*)>", text, re.S | re.I):
        attrs = m.group(1)
        if "noinput" in attrs.lower():
            continue
        ans = _extract_attr(attrs, "key", "answer", "data-answer", "data-solution", "data-correct-answer", "data-key")
        if ans and ans.lower() not in ("false", "0", "no") and not _is_open_placeholder_answer(ans):
            _add(m.start(), m.end(), {
                "type": "fill-in",
                "answer": ans,
                "scored": "notscored" not in attrs.lower(),
            }, assign_uuid=True)

    # 4b. pagecontrol / 综合教程类 data-controltype 分组（支持 filling / fillinglong / choosebox / choice，保留真实 data-id）
    def _find_matching_div_end(src: str, start_idx: int, limit_idx: int) -> int:
        depth = 0
        for tag_m in re.finditer(r"<(/?)div\b[^>]*>", src[start_idx:limit_idx], re.I):
            if tag_m.group(1) == "/":
                depth -= 1
                if depth <= 0:
                    return start_idx + tag_m.end()
            else:
                depth += 1
        return limit_idx

    _ans_attr_names = (
        "data-solution",
        "data-answer",
        "data-correct-answer",
        "data-right-answer",
        "data-ans",
        "data-answers",
    )
    dc_matches = list(re.finditer(r"<div\b[^>]*\bdata-controltype\s*=\s*['\"](filling|fillinglong|choice|choosebox)['\"][^>]*>", text, re.I))
    for i, dm in enumerate(dc_matches):
        ctrl_type = dm.group(1).lower()
        open_tag = dm.group(0)
        qid = _extract_attr(open_tag, "data-id", "id")
        raw_limit = dc_matches[i + 1].start() if i + 1 < len(dc_matches) else min(len(text), dm.start() + 6000)
        seg_end = _find_matching_div_end(text, dm.start(), raw_limit)
        seg = text[dm.start():seg_end]
        if ctrl_type == "choosebox":
            cb_items: List[Tuple[int, int, str, str]] = []
            for cm in re.finditer(r"<(?:input|textarea|span|div)\b([^>]*)>", seg, re.S | re.I):
                cattrs = cm.group(1)
                raw_c = _extract_attr(cattrs, *_ans_attr_names)
                if raw_c and raw_c.lower() not in ("false", "0", "no", "f") and not _is_open_placeholder_answer(raw_c):
                    c_id = _extract_attr(cattrs, "data-id", "id", "name")
                    cb_items.append((dm.start() + cm.start(), dm.start() + cm.end(), c_id, raw_c))
            if cb_items:
                has_distinct_ids = any(bool(ci) for _, _, ci, _ in cb_items) and (len({ci for _, _, ci, _ in cb_items if ci}) > 1 or not qid)
                if has_distinct_ids:
                    for c_pos, c_end, c_id, c_ans in cb_items:
                        q_cb: Dict[str, Any] = {"type": "fill-in", "answer": c_ans, "scored": True}
                        if c_id:
                            q_cb["id"] = c_id
                        _add(c_pos, c_end, q_cb)
                else:
                    merged_ans = ",".join(c_ans for _, _, _, c_ans in cb_items)
                    q_cb_m: Dict[str, Any] = {"type": "fill-in", "answer": merged_ans, "scored": True}
                    if qid:
                        q_cb_m["id"] = qid
                    _add(dm.start(), seg_end, q_cb_m)
            else:
                res_m = re.search(r"""data-itemtype\s*=\s*['"]result['"][^>]*>(.*?)</div>""", seg, re.S | re.I)
                if res_m:
                    sol_cb = _strip_html(res_m.group(1))
                    if sol_cb and sol_cb.lower() not in ("false", "0", "no", "f") and not _is_open_placeholder_answer(sol_cb):
                        q_cb_r: Dict[str, Any] = {"type": "fill-in", "answer": sol_cb, "scored": True}
                        if qid:
                            q_cb_r["id"] = qid
                        _add(dm.start(), seg_end, q_cb_r)
        elif ctrl_type in ("filling", "fillinglong"):
            sol = ""
            child_qid = ""
            # 优先读取 input/textarea[data-itemtype="input"] 上的答案属性
            for im in re.finditer(r"<(?:input|textarea)\b([^>]*)>", seg, re.S | re.I):
                iattrs = im.group(1)
                if "data-itemtype" in iattrs.lower() and "input" not in iattrs.lower():
                    continue
                if not child_qid:
                    child_qid = _extract_attr(iattrs, "data-id", "id", "name")
                cand_sol = _extract_attr(iattrs, *_ans_attr_names)
                if cand_sol and cand_sol.lower() not in ("false", "0", "no", "f"):
                    sol = cand_sol
                    child_qid = _extract_attr(iattrs, "data-id", "id", "name") or child_qid
                    break
            if not sol:
                sol = _extract_attr(seg, *_ans_attr_names)
            if not sol:
                res_m = re.search(r"""data-itemtype\s*=\s*['"]result['"][^>]*>(.*?)</div>""", seg, re.S | re.I)
                if res_m:
                    sol = _strip_html(res_m.group(1))
            if sol and sol.lower() not in ("false", "0", "no", "f") and not _is_open_placeholder_answer(sol):
                q_dc: Dict[str, Any] = {"type": "fill-in", "answer": sol, "scored": True}
                eff_qid = qid or child_qid
                if eff_qid:
                    q_dc["id"] = eff_qid
                _add(dm.start(), seg_end, q_dc)
        else:
            ul_m = re.search(r"""<ul\b[^>]*data-itemtype\s*=\s*['"]options['"][^>]*>(.*?)</ul>""", seg, re.S | re.I)
            opt_html = ul_m.group(1) if ul_m else ""
            if not opt_html:
                # 兜底：无 data-itemtype="options" 时仅读取当前控制块内第一个 <ul>
                ul_fb = re.search(r"<ul\b[^>]*>(.*?)</ul>", seg, re.S | re.I)
                opt_html = ul_fb.group(1) if ul_fb else ""
            if not opt_html:
                continue
            opt_vals: List[str] = []
            correct_vals_dc: List[str] = []
            for li_m in re.finditer(r"<li([^>]*)>(.*?)</li>", opt_html, re.S | re.I):
                lattrs, lbody = li_m.group(1), li_m.group(2)
                ltext = _strip_html(lbody)
                if ltext and ltext not in opt_vals:
                    opt_vals.append(ltext)
                if re.search(r"\b(?:data-solution|data-right-answer|data-ans|data-answers)\b", lattrs, re.I):
                    raw_s = _extract_attr(lattrs, "data-solution", "data-right-answer", "data-ans", "data-answers")
                    if raw_s.lower() not in ("false", "0", "no", "f") and ltext:
                        correct_vals_dc.append(ltext)
                elif _is_truthy_correct_attr(lattrs, "data-correct", "data-right", "iscorrect", "correct"):
                    if ltext:
                        correct_vals_dc.append(ltext)
            if not correct_vals_dc:
                res_m = re.search(r"""data-itemtype\s*=\s*['"]result['"][^>]*>(.*?)</div>""", seg, re.S | re.I)
                if res_m:
                    res_txt = _strip_html(res_m.group(1))
                    key_m = re.search(r"\bKey\s*[:：]\s*([A-H](?:\s*[,，;/]\s*[A-H])*)", res_txt, re.I)
                    if key_m:
                        for ch in re.findall(r"[A-H]", key_m.group(1).upper()):
                            k_idx = ord(ch) - 65
                            if 0 <= k_idx < len(opt_vals):
                                correct_vals_dc.append(opt_vals[k_idx])
            if correct_vals_dc:
                q_dch: Dict[str, Any] = {"type": "choice", "answer": ",".join(correct_vals_dc), "scored": True}
                if qid:
                    q_dch["id"] = qid
                if opt_vals:
                    q_dch["options"] = opt_vals
                _add(dm.start(), seg_end, q_dch)

    # 4c. writing 题型内置范文(.samplePageBox .samplecon)提取
    writing_matches = list(re.finditer(r"<div\b[^>]*\bdata-controltype\s*=\s*['\"]writing['\"][^>]*>", text, re.I))
    if writing_matches:
        for i, wm in enumerate(writing_matches):
            w_id = _extract_attr(wm.group(0), "data-id", "id")
            raw_limit = writing_matches[i + 1].start() if i + 1 < len(writing_matches) else min(len(text), wm.start() + 8000)
            w_end = _find_matching_div_end(text, wm.start(), raw_limit)
            sample = extract_writing_sample_essay(text[wm.start():w_end])
            if not sample and len(writing_matches) == 1:
                sample = extract_writing_sample_essay(text)
            if sample and len(sample) >= 20 and not _is_open_placeholder_answer(sample):
                q_wr: Dict[str, Any] = {"type": "fill-in", "answer": sample[:2000], "scored": True}
                if w_id:
                    q_wr["id"] = w_id
                _add(wm.start(), w_end, q_wr)

    # 5. 新版 AI 增强课件 data-solution / data-answer / data-correct-answer / data-right-answer / data-ans 填空、简答、选择
    for m in re.finditer(r"<(?:input|textarea)([^>]*)>", text, re.S | re.I):
        attrs = m.group(1)
        raw = _extract_attr(attrs, *_ans_attr_names, "data-key")
        if raw and raw.lower() not in ("false", "0", "no", "f") and not _is_open_placeholder_answer(raw):
            ans = raw.split("/")[0].strip() if " / " not in raw and "/" in raw and len(raw) < 60 else raw.strip()
            if ans:
                q_inp: Dict[str, Any] = {"type": "fill-in", "answer": ans, "scored": True}
                inp_id = _extract_attr(attrs, "data-id", "id", "name")
                if inp_id:
                    q_inp["id"] = inp_id
                _add(m.start(), m.end(), q_inp)
    for m in re.finditer(r"<li([^>]*)>(.*?)</li>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        has_sol_attr = re.search(r"\b(?:data-solution|data-answer|data-correct-answer|data-right-answer|data-ans|data-answers)\b", attrs, re.I)
        if has_sol_attr:
            raw = _extract_attr(attrs, *_ans_attr_names)
            if raw.lower() in ("false", "0", "no", "f"):
                continue
            ans = _strip_html(body) or raw
            if ans:
                _add(m.start(), m.end(), {"type": "choice", "answer": ans, "scored": True})
        elif _is_truthy_correct_attr(attrs, "data-correct", "data-right", "iscorrect", "correct"):
            ans = _extract_attr(attrs, "key", "value", "data-value") or _strip_html(body)
            if ans:
                _add(m.start(), m.end(), {"type": "choice", "answer": ans, "scored": True})
    # 5b. 通用容器标签带明确答案属性
    if not ordered:
        for m in re.finditer(r"<(?:div|span|p|section)([^>]*)>", text, re.S | re.I):
            attrs = m.group(1)
            raw = _extract_attr(attrs, *_ans_attr_names)
            if raw and raw.lower() not in ("false", "0", "no", "f", "true", "1", "yes") and not _is_open_placeholder_answer(raw):
                _add(m.start(), m.end(), {"type": "fill-in", "answer": raw, "scored": True})

    # 6. 页面内嵌 JSON 题库脚本兜底
    if not ordered:
        jq = []
        _extract_inline_script_json_questions(text, jq)
        return jq

    ordered.sort(key=lambda item: item[0])
    # 优先使用真实 DOM 槽位索引 u{uuid}_{slot_idx}（含媒体/录音/noinput 占位），缺失时退回按文档顺序计数
    uuid_counters: Dict[str, int] = {}
    result: List[dict] = []
    for pos, q, assign_uuid in ordered:
        if assign_uuid and not q.get("id"):
            slot_id = et_slot_map.get(pos)
            if slot_id:
                q["id"] = slot_id
            else:
                uid = _find_uuid_for_pos(pos, uuid_ranges)
                if uid:
                    idx = uuid_counters.get(uid, 0)
                    uuid_counters[uid] = idx + 1
                    q["id"] = f"u{uid}_{idx}"
        result.append(q)
    return result


def _pick_wrong_choice(ans: str, options: Optional[List[str]] = None) -> str:
    ans_clean = (ans or "").strip()
    if options:
        ans_set = {x.strip().upper() for x in ans_clean.split(",") if x.strip()}
        for opt in options:
            if opt.strip() and opt.strip().upper() not in ans_set:
                return opt.strip()
    if ans_clean.isdigit():
        return "2" if ans_clean == "1" else "1"
    if len(ans_clean) == 1 and ans_clean.islower():
        return "b" if ans_clean == "a" else "a"
    return "B" if ans_clean.upper() == "A" else "A"


def _first_fill_variant(ans: str) -> str:
    """填空若含 ' | ' 或 ' / ' 多答案备选，作答文本取首项，避免原样填入斜杠分隔符。"""
    s = (ans or "").strip()
    if "|" in s:
        first = s.split("|", 1)[0].strip()
        if first:
            return first
    if " / " in s:
        first = s.split(" / ", 1)[0].strip()
        if first:
            return first
    return s


def _js_escape_interaction(s: str) -> str:
    """精确复刻 JavaScript escape()，兼容 WE Learn 前端 unescape() 回显中文/日文/特殊符号。"""
    out: List[str] = []
    for ch in str(s or ""):
        code = ord(ch)
        if (
            (48 <= code <= 57)
            or (65 <= code <= 90)
            or (97 <= code <= 122)
            or ch in "@*-_+./"
        ):
            out.append(ch)
        elif code < 256:
            out.append(f"%{code:02X}")
        else:
            out.append(f"%u{code:04X}")
    return "".join(out)


def generate_sco_interactions(
    questions: List[dict],
    crate: Any,
    scoid: str = "",
) -> Tuple[List[dict], str]:
    """按目标正确率生成 SCORM cmi.interactions 与 [INTERACTIONINFO] 明细，兼顾 SCORM 1.2/2004 与 WE Learn 回显。"""
    if not questions:
        return [], ""
    try:
        target_rate = max(0, min(100, int(float(str(crate).strip()))))
    except Exception:
        target_rate = 90

    scoid_stem = re.sub(r"^ITEM-", "", str(scoid or "").strip(), flags=re.I)
    scoid_stem = re.sub(r"[^\w-]", "", scoid_stem)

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
        raw_qtype = str(q.get("type", "fill-in")).lower()
        if raw_qtype in ("blank", "fill-in", "fill_in", "text"):
            qtype = "fill-in"
        elif raw_qtype in ("tof", "true-false", "true_false", "bool"):
            qtype = "true-false"
        elif raw_qtype in ("matching", "sequencing"):
            qtype = raw_qtype
        else:
            qtype = "choice"
        ans = str(q.get("answer") or "")
        scored = bool(q.get("scored", True))
        is_ok = (idx in correct_set) if scored else True

        if qtype == "true-false":
            learner = ans if is_ok else ("f" if ans == "t" else "t")
        elif qtype == "choice":
            learner = ans if is_ok else _pick_wrong_choice(ans, q.get("options"))
        elif qtype in ("matching", "sequencing"):
            if is_ok:
                learner = ans
            else:
                parts = [p.strip() for p in ans.split(",") if p.strip()]
                learner = ",".join(reversed(parts)) if len(parts) > 1 else ans
        else:
            learner = _first_fill_variant(ans) if is_ok else f"answer_{idx + 1}"

        result = "neutral" if not scored else ("correct" if is_ok else "wrong")
        default_id = f"u{scoid_stem}_{idx}" if scoid_stem else f"interaction_{idx}"
        obj: Dict[str, Any] = {
            "id": str(q.get("id") or default_id),
            "type": qtype,
            "student_response": learner,
            "learner_response": learner,
            "result": result,
            "weighting": "1",
            "correct_responses": [{"pattern": ans}],
        }
        interactions_json.append(obj)
        info_parts.append(f"{idx}[]false[]false[]{_js_escape_interaction(learner)}[]{result}")

    return interactions_json, "$$".join(info_parts)


def _encode_courseware_url(url: str) -> str:
    """安全编码课件 URL 路径中的空格与非 ASCII 字符，保留已有 %XX 避免双重编码。"""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return url
        safe_path = quote(parsed.path, safe="/%:@!$&'()*+,;=-._~")
        safe_query = quote(parsed.query, safe="/%:@!$&'()*+,;=-._~?=")
        safe_frag = quote(parsed.fragment, safe="/%:@!$&'()*+,;=-._~?=")
        out = f"{parsed.scheme}://{parsed.netloc}{safe_path}"
        if parsed.query:
            out += f"?{safe_query}"
        if parsed.fragment:
            out += f"#{safe_frag}"
        return out
    except Exception:
        return url


def _extract_sco_addr_url(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    raw_addr = ""
    for k in ("addr", "url", "scoAddr", "scoUrl", "courseUrl", "path"):
        if data.get(k):
            raw_addr = data.get(k)
            break
    if not raw_addr:
        for nested in ("data", "info", "result"):
            sub = data.get(nested)
            if isinstance(sub, dict):
                for k in ("addr", "url", "scoAddr", "scoUrl", "courseUrl", "path"):
                    if sub.get(k):
                        raw_addr = sub.get(k)
                        break
            if raw_addr:
                break
    if not raw_addr:
        return ""
    cleaned = html_lib.unescape(str(raw_addr)).replace("\\/", "/")
    addr_part = cleaned.split("|")[0].strip()
    if not addr_part:
        return ""
    if addr_part.startswith("//"):
        return _encode_courseware_url("https:" + addr_part)
    if addr_part.startswith("/"):
        return _encode_courseware_url(urljoin(AJAX_BASE + "/", addr_part))
    if not addr_part.lower().startswith(("http://", "https://")):
        return _encode_courseware_url("https://" + addr_part.lstrip("/"))
    return _encode_courseware_url(_upgrade_welearn_https(addr_part))


def _is_trusted_course_host(url: str) -> bool:
    host = url_host(url).lower()
    return bool(host) and (host == "sflep.com" or host.endswith(".sflep.com"))


def _extract_entry_resource_urls(entry_html: str, base_url: str, max_urls: int = 6) -> List[str]:
    """从入口 HTML/ASPX 中安全提取可能指向题目模板的 iframe / data / json / xml 链接(限同源或 sflep.com)。"""
    results: List[str] = []
    base_host = url_host(base_url).lower()

    def _add_rel(raw_ref: str) -> None:
        if len(results) >= max_urls:
            return
        ref = html_lib.unescape(raw_ref or "").replace("\\/", "/").strip()
        if not ref or ref.lower().startswith(("javascript:", "mailto:", "data:", "#")):
            return
        full = _upgrade_welearn_https(urljoin(base_url, ref))
        host = url_host(full).lower()
        if not host or (host != base_host and not _is_trusted_course_host(full)):
            return
        if full not in results:
            results.append(full)

    text = entry_html or ""
    # 1. iframe src（StudyCourse.aspx 常见内嵌课件地址）
    for m in re.finditer(r"""<iframe\b[^>]*\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))""", text, re.I):
        _add_rel(m.group(1) or m.group(2) or m.group(3) or "")
    # 2. JS 配置中的 scoUrl / courseUrl / dataUrl / contentUrl
    for m in re.finditer(
        r"""(?:scoUrl|sco_url|courseUrl|course_url|contentUrl|dataUrl|quizUrl|data-url)\s*[:=]\s*["']([^"']+)["']""",
        text,
        re.I,
    ):
        _add_rel(m.group(1))
    # 3. 引用的题库 json / xml 文件
    for m in re.finditer(
        r"""["']([^"'<>\s]+?(?:data|question|quiz|answer|exercise|content|sco|unit|lesson)[^"'<>\s]*\.(?:json|xml|html?))["']""",
        text,
        re.I,
    ):
        _add_rel(m.group(1))
    return results


def _extract_course_base_dir(sco_url: str) -> str:
    """从课件 URL 提取课程静态资源根目录（例如 https://centercourseware.sflep.com/<dir>）。"""
    if not sco_url:
        return ""
    base_no_hash = sco_url.split("#", 1)[0].split("?", 1)[0].strip()
    if not base_no_hash or not _is_trusted_course_host(base_no_hash):
        return ""
    m_sub = re.match(
        r"^(https?://[^/]+(?:/[^/]+)+?)/(?:data|content|pages|assets|html|res|unit_\d+)/",
        base_no_hash,
        re.I,
    )
    if m_sub:
        return m_sub.group(1).rstrip("/")
    parsed = urlparse(base_no_hash)
    if not parsed.path or parsed.path == "/":
        return ""
    parent = parsed.path.rsplit("/", 1)[0].rstrip("/")
    if not parent:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}{parent}"


def _remember_course_base(cid: str, sco_url: str) -> str:
    base_dir = _extract_course_base_dir(sco_url)
    cid_key = str(cid or "").strip()
    if base_dir and cid_key:
        with _COURSEWARE_CACHE_LOCK:
            if cid_key not in _COURSE_BASE_CACHE and len(_COURSE_BASE_CACHE) >= _MAX_COURSE_BASE_CACHE:
                oldest = next(iter(_COURSE_BASE_CACHE))
                _COURSE_BASE_CACHE.pop(oldest, None)
            _COURSE_BASE_CACHE[cid_key] = base_dir
    return base_dir


def _get_course_base(cid: str) -> str:
    with _COURSEWARE_CACHE_LOCK:
        return _COURSE_BASE_CACHE.get(str(cid or "").strip(), "")


def _extract_js_object_literal(text: str, start_idx: int) -> Optional[str]:
    """从 start_idx 之后的首个 '{' 起，按引号与转义状态配平括号截取 JS 对象字面量。"""
    j = text.find("{", start_idx)
    if j < 0:
        return None
    depth = 0
    k = j
    in_str = False
    quote_ch = ""
    esc = False
    n = len(text)
    while k < n:
        c = text[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote_ch:
                in_str = False
        else:
            if c == "/" and k + 1 < n and text[k + 1] == "/":
                nl = text.find("\n", k + 2)
                k = n if nl < 0 else nl + 1
                continue
            if c == "/" and k + 1 < n and text[k + 1] == "*":
                end_c = text.find("*/", k + 2)
                if end_c < 0:
                    return None
                k = end_c + 2
                continue
            if c in "\"'":
                in_str = True
                quote_ch = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[j:k + 1]
        k += 1
    return None


def _parse_js_object_literal(src: str) -> Any:
    """纯 Python 安全递归下降解析 JS 对象字面量（绝不使用 eval/exec）。"""
    n = len(src)
    pos = 0
    esc_map = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "\\": "\\", '"': '"', "'": "'", "/": "/"}

    def skip() -> None:
        nonlocal pos
        while pos < n:
            ch = src[pos]
            if ch in " \t\r\n\ufeff":
                pos += 1
            elif ch == "/" and pos + 1 < n and src[pos + 1] == "/":
                nl = src.find("\n", pos + 2)
                pos = n if nl < 0 else nl + 1
            elif ch == "/" and pos + 1 < n and src[pos + 1] == "*":
                end_c = src.find("*/", pos + 2)
                if end_c < 0:
                    raise ValueError("unterminated comment")
                pos = end_c + 2
            else:
                break

    def parse_string() -> str:
        nonlocal pos
        q = src[pos]
        pos += 1
        chars: List[str] = []
        while pos < n:
            ch = src[pos]
            pos += 1
            if ch == q:
                return "".join(chars)
            if ch == "\\":
                if pos >= n:
                    raise ValueError("unterminated escape")
                nxt = src[pos]
                pos += 1
                if nxt == "u" and pos + 4 <= n:
                    chars.append(chr(int(src[pos:pos + 4], 16)))
                    pos += 4
                elif nxt == "x" and pos + 2 <= n:
                    chars.append(chr(int(src[pos:pos + 2], 16)))
                    pos += 2
                else:
                    chars.append(esc_map.get(nxt, nxt))
            else:
                chars.append(ch)
        raise ValueError("unterminated string")

    def parse_key() -> str:
        nonlocal pos
        skip()
        if pos < n and src[pos] in "\"'":
            return parse_string()
        j = pos
        while pos < n and (src[pos].isalnum() or src[pos] in "_$"):
            pos += 1
        if j == pos:
            raise ValueError(f"bad key at {pos}")
        return src[j:pos]

    def parse_value(depth: int) -> Any:
        nonlocal pos
        if depth > 24:
            raise ValueError("nesting too deep")
        skip()
        if pos >= n:
            raise ValueError("unexpected end")
        ch = src[pos]
        if ch == "{":
            pos += 1
            out_d: Dict[str, Any] = {}
            while True:
                skip()
                if pos < n and src[pos] == "}":
                    pos += 1
                    return out_d
                key = parse_key()
                skip()
                if pos >= n or src[pos] != ":":
                    raise ValueError(f"expected ':' at {pos}")
                pos += 1
                out_d[key] = parse_value(depth + 1)
                skip()
                if pos < n and src[pos] == ",":
                    pos += 1
        if ch == "[":
            pos += 1
            out_l: List[Any] = []
            while True:
                skip()
                if pos < n and src[pos] == "]":
                    pos += 1
                    return out_l
                out_l.append(parse_value(depth + 1))
                skip()
                if pos < n and src[pos] == ",":
                    pos += 1
        if ch in "\"'":
            return parse_string()
        if ch == "!" and pos + 1 < n and src[pos + 1] in "01":
            pos += 2
            return src[pos - 1] == "0"
        if src.startswith("true", pos):
            pos += 4
            return True
        if src.startswith("false", pos):
            pos += 5
            return False
        if src.startswith("null", pos):
            pos += 4
            return None
        if ch == "-" or ch.isdigit():
            j = pos
            pos += 1
            while pos < n and (src[pos].isdigit() or src[pos] in ".eE+-"):
                pos += 1
            txt = src[j:pos]
            return float(txt) if any(x in txt for x in ".eE") else int(txt)
        raise ValueError(f"unexpected {ch!r} at {pos}")

    return parse_value(0)


def parse_spa_book_sco_routes(js_text: str) -> Dict[str, str]:
    """从 Angular SPA 课件 main.js 的 bookInfo 常量安全提取 {sco_id: '/{unit}/{seg}'} 精确映射。"""
    if not js_text:
        return {}
    marker = js_text.find('.constant("bookInfo"')
    if marker < 0:
        marker = js_text.find(".constant('bookInfo'")
    if marker < 0:
        m_fb = re.search(r"""\.constant\s*\(\s*["']bookInfo["']""", js_text)
        if not m_fb:
            return {}
        marker = m_fb.start()
    raw_obj = _extract_js_object_literal(js_text, marker)
    if not raw_obj:
        return {}
    try:
        book = _parse_js_object_literal(raw_obj)
    except Exception:
        return {}
    if not isinstance(book, dict):
        return {}

    route_map: Dict[str, str] = {}

    def _walk(node: Any, unit: int, route: str) -> None:
        if not isinstance(node, dict):
            return
        kids = node.get("items")
        if isinstance(kids, list):
            for idx, child in enumerate(kids, 1):
                if not isinstance(child, dict):
                    continue
                title = str(child.get("title") or "").strip()
                um = re.match(r"^\s*Unit\s*(\d+)", title, re.I)
                if um:
                    _walk(child, int(um.group(1)), "")
                else:
                    _walk(child, unit, f"{route}-{idx}")
            return
        sid = str(node.get("id") or "").strip()
        if not sid or unit <= 0:
            return
        seg = re.sub(r"^-+", "", route).replace("--", "-")
        if not seg:
            return
        full_route = f"/{unit}/{seg}"
        route_map[sid] = full_route
        route_map[sid.upper()] = full_route
        if sid.upper().startswith("ITEM-"):
            bare = sid[5:]
            route_map[bare] = full_route
            route_map[bare.upper()] = full_route
        else:
            route_map[f"ITEM-{sid}"] = full_route
            route_map[f"ITEM-{sid}".upper()] = full_route

    for idx, top in enumerate(book.get("items") or [], 1):
        if not isinstance(top, dict):
            continue
        title = str(top.get("title") or "").strip()
        um = re.match(r"^\s*Unit\s*(\d+)", title, re.I)
        _walk(top, int(um.group(1)) if um else idx, "")
    return route_map


def _get_spa_route_candidates(
    session,
    scoid: str,
    base_dir: str,
    ref: str,
    stop_event: Optional[threading.Event],
    log: Callable[[str], None],
) -> List[str]:
    if not base_dir or not _is_trusted_course_host(base_dir):
        return []
    with _COURSEWARE_CACHE_LOCK:
        cached_map = _SPA_BOOK_MAP_CACHE.get(base_dir)
    if cached_map is None:
        main_js_url = f"{base_dir}/res/script/main.js"
        parsed_map: Dict[str, str] = {}
        try:
            js_resp = request_with_retry(
                session,
                "GET",
                main_js_url,
                headers={"Referer": ref},
                retries=1,
                backoff=0.3,
                stop_event=stop_event,
                on_log=log,
                auto_relogin=False,
            )
            if int(getattr(js_resp, "status_code", 0) or 0) == 200:
                js_body = str(getattr(js_resp, "text", "") or "")
                parsed_map = parse_spa_book_sco_routes(js_body)
        except Exception:
            parsed_map = {}
        with _COURSEWARE_CACHE_LOCK:
            if base_dir not in _SPA_BOOK_MAP_CACHE and len(_SPA_BOOK_MAP_CACHE) >= _MAX_SPA_BOOK_CACHE:
                oldest = next(iter(_SPA_BOOK_MAP_CACHE))
                _SPA_BOOK_MAP_CACHE.pop(oldest, None)
            _SPA_BOOK_MAP_CACHE[base_dir] = parsed_map
        cached_map = parsed_map

    sid_raw = str(scoid or "").strip()
    sid_bare = sid_raw[5:] if sid_raw.upper().startswith("ITEM-") else sid_raw
    route = (
        cached_map.get(sid_raw)
        or cached_map.get(sid_raw.upper())
        or cached_map.get(sid_bare)
        or cached_map.get(sid_bare.upper())
        or ""
    )
    if not route:
        return []
    return [
        f"{base_dir}/data{route}.html",
        f"{base_dir}/data{route}/index.html",
        f"{base_dir}/content{route}.html",
    ]


def _extract_legacy_unit_num(scoid: str) -> int:
    m = re.match(r"^m-\d+-(\d+)(?:-|$)", str(scoid or "").strip(), re.I)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except ValueError:
        return 0


def _extract_legacy_scoid_questions(html_text: str, scoid: str) -> List[dict]:
    """从旧版 unit_NN/mainK.html 或合页 main.html 提取与目标 scoid 精确匹配的题目，避免串写其他小节答案。"""
    text = html_text or ""
    target = str(scoid or "").strip()
    if not target or "data-controltype" not in text.lower():
        return []
    # 1. 优先隔离合页中的 [data-controltype="page"][data-id="<sco>"] 区块（不限属性顺序）
    page_hits = list(re.finditer(r"<div\b[^>]*\bdata-controltype\s*=\s*['\"]page['\"][^>]*>", text, re.I))
    if page_hits:
        for i, pm in enumerate(page_hits):
            pid = _extract_attr(pm.group(0), "data-id", "data-scoid", "id")
            if pid.lower() != target.lower():
                continue
            p_end = page_hits[i + 1].start() if i + 1 < len(page_hits) else len(text)
            seg_qs = parse_sco_questions_html(text[pm.start():p_end])
            if seg_qs:
                return seg_qs
    # 2. 收集页面内声明的 data-scoid 区块（排除导航 <li>，避免误截目录）
    block_hits = list(re.finditer(r"""<(?:div|section|article|main)\b[^>]*\bdata-scoid\s*=\s*['"]([^'"]+)['"][^>]*>""", text, re.I))
    if block_hits:
        for i, bm in enumerate(block_hits):
            if bm.group(1).strip().lower() != target.lower():
                continue
            b_end = block_hits[i + 1].start() if i + 1 < len(block_hits) else len(text)
            seg_qs = parse_sco_questions_html(text[bm.start():b_end])
            if seg_qs:
                return seg_qs
        return []
    # 3. 若页面仅出现目标 scoid（无其他练习页 scoid 混用），安全解析整页
    all_scos = {s.strip().lower() for s in re.findall(r"""\bdata-scoid\s*=\s*['"]([^'"]+)['"]""", text, re.I) if s.strip()}
    if target.lower() in all_scos and len(all_scos) == 1:
        return parse_sco_questions_html(text)
    return []


def _probe_legacy_unit_pages(
    session,
    scoid: str,
    base_dir: str,
    ref: str,
    stop_event: Optional[threading.Event],
    log: Callable[[str], None],
) -> List[dict]:
    unit = _extract_legacy_unit_num(scoid)
    if unit <= 0 or not base_dir or not _is_trusted_course_host(base_dir):
        return []
    for k in range(1, 16):
        if stop_event is not None and stop_event.is_set():
            return []
        page_url = f"{base_dir}/unit_{unit:02d}/main{k}.html"
        try:
            resp = request_with_retry(
                session,
                "GET",
                page_url,
                headers={"Referer": ref},
                retries=1,
                backoff=0.3,
                stop_event=stop_event,
                on_log=log,
                auto_relogin=False,
            )
        except Exception:
            continue
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            continue
        qs = _extract_legacy_scoid_questions(str(getattr(resp, "text", "") or ""), scoid)
        if qs:
            return qs
    return []


def _candidate_sco_template_urls(sco_url: str) -> List[str]:
    candidates: List[str] = []

    def _push(url: str) -> None:
        enc = _encode_courseware_url(url)
        if enc and enc not in candidates:
            candidates.append(enc)

    base_no_hash = sco_url.split("#", 1)[0].split("?", 1)[0]
    base_dir = base_no_hash.rsplit("/", 1)[0] if "/" in base_no_hash else base_no_hash

    m = re.search(r"#/([^/?#]+)/([^?#]+)", sco_url)
    if m:
        unit_seg = m.group(1).strip("/")
        raw_slug = m.group(2).strip("/")
        file_slug = re.sub(r"\.(?:html?|json|xml)$", "", raw_slug, flags=re.I)
        if file_slug:
            for cand in (
                f"{base_dir}/data/{unit_seg}/{file_slug}.html",
                f"{base_dir}/data/{unit_seg}/{file_slug}/index.html",
                f"{base_dir}/content/{unit_seg}/{file_slug}.html",
                f"{base_dir}/pages/{unit_seg}/{file_slug}.html",
                f"{base_dir}/assets/{unit_seg}/{file_slug}.html",
                f"{base_dir}/html/{unit_seg}/{file_slug}.html",
                f"{base_dir}/data/{file_slug}.html",
                f"{base_dir}/data/{file_slug}/index.html",
                f"{base_dir}/data/{unit_seg}/{file_slug}.json",
                f"{base_dir}/data/{unit_seg}/{file_slug}_data.json",
                f"{base_dir}/content/{unit_seg}/{file_slug}.json",
                f"{base_dir}/data/{unit_seg}/{file_slug}.xml",
                f"{base_dir}/content/{unit_seg}/{file_slug}.xml",
                f"{base_dir}/{unit_seg}/{file_slug}.html",
                f"{base_dir}/{unit_seg}/{file_slug}.json",
            ):
                _push(cand)
    else:
        m_single = re.search(r"#/([^/?#]+)/?$", sco_url)
        if m_single:
            slug = re.sub(r"\.(?:html?|json|xml)$", "", m_single.group(1).strip("/"), flags=re.I)
            if slug:
                for cand in (
                    f"{base_dir}/data/{slug}.html",
                    f"{base_dir}/data/{slug}/index.html",
                    f"{base_dir}/data/{slug}.json",
                    f"{base_dir}/data/{slug}.xml",
                    f"{base_dir}/content/{slug}.html",
                    f"{base_dir}/content/{slug}.json",
                    f"{base_dir}/pages/{slug}.html",
                ):
                    _push(cand)

    if base_no_hash.lower().endswith((".html", ".htm", ".json", ".xml")):
        _push(base_no_hash)
    return candidates


def fetch_sco_interactions(
    session,
    cid: str,
    scoid: str,
    crate: Any,
    referer: Optional[str] = None,
    stop_event: Optional[threading.Event] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[dict], str]:
    """通过 scoAddr（及 StudyCourse 入口页兜底）拉取多教材课件模板并构造真实答题交互明细。

    会话真正过期时向上抛出 SessionExpiredError；其他解析失败通过可选日志说明原因并安全降级为空。
    """
    log = on_log or _noop
    try:
        ref = referer or f"https://welearn.sflep.com/student/StudyCourse.aspx?cid={cid}&sco={scoid}"
        resp = request_with_retry(
            session,
            "POST",
            AJAX_SCO_URL,
            data={"action": "scoAddr", "cid": str(cid), "scoid": str(scoid)},
            headers=build_ajax_headers(ref),
            stop_event=stop_event,
            on_log=log,
        )
        if is_session_expired_response(resp):
            raise SessionExpiredError("登录会话已过期，请重新登录")
        data = response_json(resp)
        sco_url = ""
        if isinstance(data, dict) and str(data.get("ret", "")) in ("0", ""):
            sco_url = _extract_sco_addr_url(data)
            if sco_url:
                _remember_course_base(cid, sco_url)
        else:
            log(f"[调试] scoAddr 返回非成功状态(scoid={scoid}): {describe_server_rejection(resp)}")

        candidates: List[str] = _candidate_sco_template_urls(sco_url) if sco_url else []
        app_fallback_tried = False

        def _parse_template_for_scoid(raw_text: str, target_scoid: str) -> List[dict]:
            if target_scoid and ("data-controltype" in raw_text.lower() or "data-scoid" in raw_text.lower()):
                scoped = _extract_legacy_scoid_questions(raw_text, target_scoid)
                if scoped:
                    return scoped
                # 若页面明确包含其他 data-scoid / page 区块但不含目标 scoid，拒绝整页误解析避免串写答案
                all_ids = {
                    s.strip().lower()
                    for s in re.findall(r"""\bdata-scoid\s*=\s*['"]([^'"]+)['"]""", raw_text, re.I)
                    if s.strip()
                }
                if all_ids and target_scoid.strip().lower() not in all_ids:
                    return []
            return parse_sco_questions_html(raw_text)

        def _is_oss_missing(resp_obj: Any) -> bool:
            code = int(getattr(resp_obj, "status_code", 0) or 0)
            if code == 404:
                return True
            body = str(getattr(resp_obj, "text", "") or "")
            return len(body) < 1000 and ("NoSuchKey" in body or "<Error>" in body)

        def _probe_candidates(cand_list: List[str]) -> Tuple[Optional[Tuple[List[dict], str]], bool]:
            """探测候选模板路径；返回 ((interactions, info) 或 None, 是否确认存在平台资源缺失)。"""
            saw_missing = False
            visited_local: set[str] = set()
            followup_local: List[str] = []
            for template_url in cand_list:
                if stop_event is not None and stop_event.is_set():
                    return None, False
                if template_url in visited_local or not url_host(template_url):
                    continue
                visited_local.add(template_url)
                try:
                    tpl_resp = request_with_retry(
                        session,
                        "GET",
                        template_url,
                        headers={"Referer": ref},
                        retries=2,
                        backoff=0.4,
                        stop_event=stop_event,
                        on_log=log,
                        auto_relogin=False,
                    )
                except WelearnError as exc:
                    if "HTTP 404" in str(exc):
                        saw_missing = True
                    continue
                if _is_oss_missing(tpl_resp):
                    saw_missing = True
                    continue
                if int(getattr(tpl_resp, "status_code", 0) or 0) != 200:
                    continue
                body_text = str(getattr(tpl_resp, "text", "") or "")
                questions = _parse_template_for_scoid(body_text, str(scoid))
                if questions:
                    log(f"[答题] 已从课件提取 {len(questions)} 道题目参考答案(scoid={scoid})")
                    return generate_sco_interactions(questions, crate, scoid=str(scoid)), False
                if len(followup_local) < 6 and "<" in body_text:
                    for sub_url in _extract_entry_resource_urls(body_text, template_url, max_urls=6):
                        if sub_url not in visited_local and sub_url not in cand_list and sub_url not in followup_local:
                            followup_local.append(sub_url)
            for sub_url in followup_local[:6]:
                if stop_event is not None and stop_event.is_set():
                    return None, False
                if sub_url in visited_local or not url_host(sub_url):
                    continue
                visited_local.add(sub_url)
                try:
                    sub_resp = request_with_retry(
                        session,
                        "GET",
                        sub_url,
                        headers={"Referer": ref},
                        retries=1,
                        backoff=0.3,
                        stop_event=stop_event,
                        on_log=log,
                        auto_relogin=False,
                    )
                except WelearnError as exc:
                    if "HTTP 404" in str(exc):
                        saw_missing = True
                    continue
                if _is_oss_missing(sub_resp):
                    saw_missing = True
                    continue
                if int(getattr(sub_resp, "status_code", 0) or 0) != 200:
                    continue
                questions = _parse_template_for_scoid(str(getattr(sub_resp, "text", "") or ""), str(scoid))
                if questions:
                    log(f"[答题] 已从子课件提取 {len(questions)} 道题目参考答案(scoid={scoid})")
                    return generate_sco_interactions(questions, crate, scoid=str(scoid)), False
            return None, saw_missing

        # 多教材兜底: scoAddr 无地址或未匹配模板时，尝试从 StudyCourse.aspx 入口页提取 iframe/配置链接
        if not candidates and is_welearn_url(ref):
            try:
                entry_resp = request_with_retry(
                    session,
                    "GET",
                    ref,
                    headers={"Referer": AJAX_BASE + "/student/course_info.aspx?cid=" + str(cid)},
                    retries=1,
                    backoff=0.3,
                    stop_event=stop_event,
                    on_log=log,
                    auto_relogin=False,
                )
                if is_session_expired_response(entry_resp):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                if int(getattr(entry_resp, "status_code", 0) or 0) == 200:
                    entry_html = str(getattr(entry_resp, "text", "") or "")
                    q_inline = _parse_template_for_scoid(entry_html, str(scoid))
                    if q_inline:
                        return generate_sco_interactions(q_inline, crate, scoid=str(scoid))
                    for ref_url in _extract_entry_resource_urls(entry_html, ref):
                        for cand in _candidate_sco_template_urls(ref_url):
                            if cand not in candidates:
                                candidates.append(cand)
                        if ref_url not in candidates:
                            candidates.append(ref_url)
            except SessionExpiredError:
                raise
            except Exception:
                pass

        need_app_fallback = not candidates
        if candidates:
            hit, saw_missing = _probe_candidates(candidates)
            if hit is not None:
                return hit
            need_app_fallback = saw_missing

        # 两段式回退：web 地址缺失或返回 404 / OSS NoSuchKey 时补查 type=app 哈希包地址
        if need_app_fallback and not app_fallback_tried:
            app_fallback_tried = True
            try:
                app_resp = request_with_retry(
                    session,
                    "POST",
                    AJAX_SCO_URL,
                    data={"action": "scoAddr", "cid": str(cid), "scoid": str(scoid), "type": "app"},
                    headers=build_ajax_headers(ref),
                    stop_event=stop_event,
                    on_log=log,
                )
                if is_session_expired_response(app_resp):
                    raise SessionExpiredError("登录会话已过期，请重新登录")
                app_data = response_json(app_resp)
                if isinstance(app_data, dict) and str(app_data.get("ret", "")) in ("0", ""):
                    app_url = _extract_sco_addr_url(app_data)
                    if app_url:
                        _remember_course_base(cid, app_url)
                    app_cands = _candidate_sco_template_urls(app_url) if app_url else []
                    if app_cands:
                        log(f"[兼容] 检测到 web 课件包不可用，自动回退 app 包探测(scoid={scoid})")
                        hit2, _ = _probe_candidates(app_cands)
                        if hit2 is not None:
                            return hit2
            except SessionExpiredError:
                raise
            except Exception:
                pass

        # SPA main.js bookInfo 精确映射回退（ITEM-<uuid> -> data/{unit}/{seg}.html）
        base_dir = _extract_course_base_dir(sco_url) or _get_course_base(cid)
        if base_dir:
            spa_cands = _get_spa_route_candidates(session, scoid, base_dir, ref, stop_event, log)
            if spa_cands:
                log(f"[兼容] 启用 SPA main.js 路由映射回退探测(scoid={scoid})")
                hit_spa, _ = _probe_candidates(spa_cands)
                if hit_spa is not None:
                    return hit_spa
            # 旧版 unit_NN/mainK.html 精确 data-scoid 扫描回退（m-<course>-<unit>-<sec>）
            if _extract_legacy_unit_num(scoid) > 0:
                legacy_qs = _probe_legacy_unit_pages(session, scoid, base_dir, ref, stop_event, log)
                if legacy_qs:
                    log(f"[兼容] 启用旧版 unit main 页 data-scoid 扫描命中 {len(legacy_qs)} 题(scoid={scoid})")
                    return generate_sco_interactions(legacy_qs, crate, scoid=str(scoid))

        if not candidates:
            log(f"[警告] 未能从 scoAddr 定位题目模板(scoid={scoid}, url={sco_url or '无'})，本次无法写入答题记录")
            return [], ""
        log(f"[警告] 已探测 {len(candidates)} 个课件模板路径，未提取到可自动写入题目(scoid={scoid}, url={sco_url or '无'})")
        return [], ""
    except SessionExpiredError:
        raise
    except Exception as e:
        log(f"[调试] 拉取课件题目明细失败(scoid={scoid}): {e}")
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
        if not is_welearn_url(target_url):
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
