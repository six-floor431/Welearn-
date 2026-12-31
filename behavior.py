"""拟人化行为引擎: 行为策略配置、正态分布随机采样、安全评估、可暂停/可中断节流控制器与本地偏好持久化。"""
from __future__ import annotations

import json
import math
import tempfile
import os
import random
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class ProgressEvent:
    """工作线程向界面推送的结构化进度快照。"""

    phase: str                  # idle | loading | studying | answering | gap | resting | paused | finishing | done
    phase_label: str            # 人类可读阶段文案
    current_unit: str = ""
    current_section: str = ""
    completed_count: int = 0
    total_count: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    step_elapsed: float = 0.0
    step_total: float = 0.0
    total_elapsed: float = 0.0
    eta_seconds: float = 0.0
    detail: str = ""


PRESET_META: Dict[str, Dict[str, str]] = {
    "steady": {
        "name": "稳健拟人",
        "badge": "推荐默认",
        "desc": "严格逐节串行，模拟真实读题与节间切换停顿，每 5 节自动短休，适合日常常规使用。",
    },
    "immersive": {
        "name": "深度沉浸",
        "badge": "高仿真",
        "desc": "更长的单节驻留与更充分的防疲劳休息，启用单元内微乱序和单次小节配额限制，行为特征最接近真实学习。",
    },
    "efficient": {
        "name": "轻度高效",
        "badge": "适度提速",
        "desc": "保持严格串行与基础拟人间隔，适度缩短作答等待与休息时长，在效率与节流间取得平衡。",
    },
    "custom": {
        "name": "自定义策略",
        "badge": "灵活微调",
        "desc": "按个人习惯自由定制每项延迟、心跳抖动、休息频率与单次任务配额上限。",
    },
}


@dataclass
class HumanBehaviorConfig:
    """符合人类操作节奏的行为配置。

    核心防风控原则:
    1. 强制严格串行(禁止一次性全并发同时刷多章节)
    2. 单节进入后模拟读题/作答停留, 避免 0 秒瞬间交卷
    3. 节间与跨单元自然切换停顿, 时间采用截断正态分布而非机械固定值
    4. 心跳周期带随机抖动, 且增量推进 session_time / total_time
    5. 连续学习若干小节后模拟疲劳休息
    6. 可设置单次任务最大小节数与最长运行时长配额, 防止单次过量突击
    """

    preset: str = "steady"
    serial_only: bool = True
    order_mode: str = "sequential"          # sequential | shuffle_unit
    # 刷完成度模式单节模拟作答停留时间(秒)
    answer_dwell_min: int = 15
    answer_dwell_max: int = 40
    # 节间切换停顿(秒)
    section_gap_min: int = 5
    section_gap_max: int = 12
    # 跨单元额外翻页停顿(秒)
    unit_gap_min: int = 4
    unit_gap_max: int = 10
    # 阶段性疲劳休息
    rest_enabled: bool = True
    rest_every_n: int = 5
    rest_seconds_min: int = 30
    rest_seconds_max: int = 65
    # 心跳抖动周期(秒)
    heartbeat_min: int = 46
    heartbeat_max: int = 62
    # 单次任务配额上限(0 = 不限制)
    max_sections_per_run: int = 25
    max_minutes_per_run: int = 60
    # 数据与过滤拟人化选项
    sync_session_time: bool = True          # 提交完成度时写入真实模拟作答耗时, 且 raw 与 scaled 同步
    sync_interactions: bool = True          # 交卷时同步拉取课件题目并写入答题记录/交互明细(防止点进去答案空白)
    gaussian_sampling: bool = True          # 随机数采用截断正态分布(向均值聚集)
    skip_completed: bool = True             # 刷完成度时自动跳过已完成章节
    skip_sufficient_time: bool = False      # 刷时长时跳过已学时长已达标的章节
    min_existing_seconds: int = 60          # 已达标阈值(秒)
    save_on_stop: bool = True               # 刷时长中途停止时若已学 >= 5 秒则先保存已学进度
    request_jitter_min: float = 0.6         # 同一小节内连续请求之间的微停顿(秒)
    request_jitter_max: float = 1.8

    @classmethod
    def from_preset(cls, name: str) -> "HumanBehaviorConfig":
        if name == "immersive":
            return cls(
                preset="immersive",
                serial_only=True,
                order_mode="shuffle_unit",
                answer_dwell_min=28,
                answer_dwell_max=70,
                section_gap_min=8,
                section_gap_max=18,
                unit_gap_min=6,
                unit_gap_max=15,
                rest_enabled=True,
                rest_every_n=4,
                rest_seconds_min=45,
                rest_seconds_max=110,
                heartbeat_min=45,
                heartbeat_max=63,
                max_sections_per_run=15,
                max_minutes_per_run=45,
                sync_session_time=True,
                gaussian_sampling=True,
                skip_completed=True,
                skip_sufficient_time=False,
                min_existing_seconds=90,
                save_on_stop=True,
                request_jitter_min=0.9,
                request_jitter_max=2.4,
            )
        if name == "efficient":
            return cls(
                preset="efficient",
                serial_only=True,
                order_mode="sequential",
                answer_dwell_min=6,
                answer_dwell_max=15,
                section_gap_min=2,
                section_gap_max=6,
                unit_gap_min=2,
                unit_gap_max=5,
                rest_enabled=True,
                rest_every_n=8,
                rest_seconds_min=15,
                rest_seconds_max=30,
                heartbeat_min=48,
                heartbeat_max=60,
                max_sections_per_run=40,
                max_minutes_per_run=90,
                sync_session_time=True,
                gaussian_sampling=True,
                skip_completed=True,
                skip_sufficient_time=False,
                min_existing_seconds=60,
                save_on_stop=True,
                request_jitter_min=0.4,
                request_jitter_max=1.1,
            )
        return cls(preset="steady")

    @classmethod
    def zero_delay_for_test(cls) -> "HumanBehaviorConfig":
        """仅用于单元测试的零延迟配置, 保持严格串行但不等待真实墙钟时间。"""
        return cls(
            preset="custom",
            serial_only=True,
            order_mode="sequential",
            answer_dwell_min=0,
            answer_dwell_max=0,
            section_gap_min=0,
            section_gap_max=0,
            unit_gap_min=0,
            unit_gap_max=0,
            rest_enabled=False,
            rest_every_n=5,
            rest_seconds_min=0,
            rest_seconds_max=0,
            heartbeat_min=60,
            heartbeat_max=60,
            max_sections_per_run=0,
            max_minutes_per_run=0,
            sync_session_time=True,
            gaussian_sampling=False,
            skip_completed=True,
            skip_sufficient_time=False,
            min_existing_seconds=0,
            save_on_stop=True,
            request_jitter_min=0.0,
            request_jitter_max=0.0,
        )

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HumanBehaviorConfig":
        preset = data.get("preset", "steady")
        if not isinstance(preset, str) or preset not in PRESET_META:
            preset = "steady"
        base = cls.from_preset(preset)
        base.preset = preset
        for key, val in data.items():
            if key == "preset" or key not in cls.__dataclass_fields__:
                continue
            default = getattr(base, key)
            if isinstance(default, float):
                if type(val) in (int, float) and math.isfinite(val):
                    setattr(base, key, float(val))
            elif type(val) is type(default):
                setattr(base, key, val)
        base.serial_only = True  # 强制禁止一次性并发全刷
        base.validate()
        return base

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def validate(self) -> None:
        self.serial_only = True
        if self.order_mode not in ("sequential", "shuffle_unit"):
            raise ValueError("小节顺序策略无效")
        pairs = [
            ("单节作答停留", self.answer_dwell_min, self.answer_dwell_max, 0, 1800),
            ("节间切换停顿", self.section_gap_min, self.section_gap_max, 0, 600),
            ("跨单元停顿", self.unit_gap_min, self.unit_gap_max, 0, 600),
            ("阶段休息时长", self.rest_seconds_min, self.rest_seconds_max, 0, 1800),
            ("心跳周期", self.heartbeat_min, self.heartbeat_max, 15, 180),
        ]
        for label, lo, hi, bound_lo, bound_hi in pairs:
            if lo < bound_lo or hi > bound_hi:
                raise ValueError(f"{label}超出允许范围 ({bound_lo}~{bound_hi} 秒)")
            if lo > hi:
                raise ValueError(f"{label}最小值不能大于最大值")
        if self.rest_every_n < 1 or self.rest_every_n > 200:
            raise ValueError("阶段休息间隔小节数需在 1~200 之间")
        if self.max_sections_per_run < 0 or self.max_sections_per_run > 500:
            raise ValueError("单次最多小节数需在 0~500 之间")
        if self.max_minutes_per_run < 0 or self.max_minutes_per_run > 600:
            raise ValueError("单次最长运行时长需在 0~600 分钟之间")
        if self.min_existing_seconds < 0 or self.min_existing_seconds > 86400:
            raise ValueError("已学时长达标阈值无效")
        if self.request_jitter_min < 0 or self.request_jitter_max < self.request_jitter_min:
            raise ValueError("请求微抖动区间无效")

    def sample_int(self, lo: int, hi: int, rng: Optional[random.Random] = None) -> int:
        r = rng or random
        if hi <= lo:
            return int(lo)
        if not self.gaussian_sampling:
            return r.randint(int(lo), int(hi))
        # 截断正态分布: 均值居中, 标准差约占区间 1/4, 落在中间概率更高更像人类
        mean = (lo + hi) / 2.0
        sigma = max((hi - lo) / 4.2, 0.5)
        for _ in range(8):
            val = r.gauss(mean, sigma)
            if lo <= val <= hi:
                return int(round(val))
        return int(round(max(lo, min(hi, mean))))

    def sample_float(self, lo: float, hi: float, rng: Optional[random.Random] = None) -> float:
        r = rng or random
        if hi <= lo:
            return float(lo)
        if not self.gaussian_sampling:
            return r.uniform(lo, hi)
        mean = (lo + hi) / 2.0
        sigma = max((hi - lo) / 4.2, 0.05)
        val = r.gauss(mean, sigma)
        return max(lo, min(hi, val))

    def assess_safety(self) -> Tuple[str, str, int]:
        """评估当前行为配置的拟人仿真度。

        返回: (等级标签, 颜色键 safe|info|warn|danger, 0~100 评分)
        """
        score = 30  # 严格串行基础分
        if self.answer_dwell_min >= 12 and self.answer_dwell_max >= 25:
            score += 20
        elif self.answer_dwell_min >= 5:
            score += 12
        elif self.answer_dwell_max > 0:
            score += 5

        if self.section_gap_min >= 4:
            score += 15
        elif self.section_gap_min >= 2:
            score += 9

        if self.rest_enabled and self.rest_seconds_min >= 20 and self.rest_every_n <= 8:
            score += 15
        elif self.rest_enabled and self.rest_seconds_max > 0:
            score += 8

        if self.sync_session_time:
            score += 7
        if self.gaussian_sampling:
            score += 5
        if self.max_sections_per_run > 0 or self.max_minutes_per_run > 0:
            score += 8

        score = max(0, min(100, score))
        if score >= 85:
            return "高仿真 · 稳健安全", "safe", score
        if score >= 65:
            return "拟人节流 · 均衡", "info", score
        if score >= 45:
            return "节奏偏快 · 建议加延迟", "warn", score
        return "机械高速 · 风险偏高", "danger", score

    def summary_text(self) -> str:
        parts = ["严格串行"]
        parts.append(f"作答 {self.answer_dwell_min}~{self.answer_dwell_max}s")
        parts.append(f"节间 {self.section_gap_min}~{self.section_gap_max}s")
        if self.rest_enabled:
            parts.append(f"每{self.rest_every_n}节休 {self.rest_seconds_min}~{self.rest_seconds_max}s")
        if self.max_sections_per_run > 0:
            parts.append(f"上限 {self.max_sections_per_run} 节")
        return " · ".join(parts)

    def estimate_duration(self, section_count: int, mode: str,
                          time_param: Optional[Any] = None) -> Tuple[int, int]:
        """估算给定小节数与模式下的 (最短秒数, 最长秒数)。"""
        if section_count <= 0:
            return 0, 0
        effective = section_count
        if self.max_sections_per_run > 0:
            effective = min(effective, self.max_sections_per_run)

        if mode == "accuracy":
            per_min, per_max = self.answer_dwell_min, self.answer_dwell_max
        else:
            if isinstance(time_param, tuple) and len(time_param) == 2:
                per_min, per_max = int(time_param[0]), int(time_param[1])
            elif isinstance(time_param, int) and time_param > 0:
                per_min, per_max = time_param, time_param
            else:
                per_min, per_max = 30, 60

        gaps = max(0, effective - 1)
        rests = ((effective - 1) // self.rest_every_n) if (self.rest_enabled and self.rest_every_n > 0) else 0

        min_sec = (
            effective * (per_min + 1)
            + gaps * self.section_gap_min
            + rests * self.rest_seconds_min
        )
        max_sec = (
            effective * (per_max + 2)
            + gaps * self.section_gap_max
            + rests * self.rest_seconds_max
        )
        if self.max_minutes_per_run > 0:
            cap = self.max_minutes_per_run * 60
            min_sec = min(min_sec, cap)
            max_sec = min(max_sec, cap)
        return int(min_sec), int(max_sec)


class TaskController:
    """线程安全的任务运行控制器: 支持停止、暂停/继续、手动跳过当前等待、逐秒节流与进度上报。"""

    def __init__(
        self,
        stop_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[ProgressEvent], None]] = None,
        tick_seconds: float = 0.2,
    ):
        self.stop_event = stop_event or threading.Event()
        self.pause_event = pause_event or threading.Event()
        self._skip_wait_event = threading.Event()
        self.on_progress = on_progress
        self.tick_seconds = tick_seconds
        self._paused_at: Optional[float] = None
        self._paused_seconds = 0.0
        self.started_at = time.monotonic()

    def reset_for_run(self) -> None:
        self.stop_event.clear()
        self.pause_event.clear()
        self._skip_wait_event.clear()
        self._paused_at: Optional[float] = None
        self._paused_seconds = 0.0
        self.started_at = time.monotonic()

    def is_stopped(self) -> bool:
        return self.stop_event.is_set()

    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def request_stop(self) -> None:
        self.stop_event.set()
        self.resume()
        self._skip_wait_event.set()

    def pause(self) -> None:
        if not self.stop_event.is_set() and not self.pause_event.is_set():
            self._paused_at = time.monotonic()
            self.pause_event.set()

    def resume(self) -> None:
        if self._paused_at is not None:
            self._paused_seconds += time.monotonic() - self._paused_at
            self._paused_at = None
        self.pause_event.clear()

    def skip_current_wait(self) -> None:
        self._skip_wait_event.set()

    def elapsed_total(self) -> float:
        now = self._paused_at if self._paused_at is not None else time.monotonic()
        return max(0.0, now - self.started_at - self._paused_seconds)

    def emit(self, event: ProgressEvent) -> None:
        if self.on_progress is not None:
            self.on_progress(event)

    def wait_if_paused(self, base_event: Optional[ProgressEvent] = None) -> bool:
        """若处于暂停态则阻塞直到恢复或停止; 返回 False 表示已停止。"""
        if not self.pause_event.is_set():
            return not self.stop_event.is_set()
        if base_event is not None:
            paused_ev = ProgressEvent(**asdict(base_event))
            paused_ev.phase = "paused"
            paused_ev.phase_label = "已暂停，等待继续"
            paused_ev.total_elapsed = self.elapsed_total()
            self.emit(paused_ev)
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(min(0.15, self.tick_seconds))
        return not self.stop_event.is_set()

    def sleep_interruptible(
        self,
        seconds: float,
        base_event: Optional[ProgressEvent] = None,
        allow_skip: bool = True,
        on_second: Optional[Callable[[int], None]] = None,
    ) -> Tuple[bool, float]:
        """可响应停止/暂停/跳过的分段等待。

        返回: (是否自然完成或跳过[True] / 被停止[False], 实际有效等待秒数)
        """
        self._skip_wait_event.clear()
        if seconds <= 0:
            return (not self.stop_event.is_set()), 0.0

        elapsed = 0.0
        last_int_sec = 0
        last_tick = time.monotonic()

        while elapsed < seconds:
            if self.stop_event.is_set():
                return False, elapsed
            if allow_skip and self._skip_wait_event.is_set():
                self._skip_wait_event.clear()
                return True, elapsed

            if self.pause_event.is_set():
                paused = ProgressEvent(**asdict(base_event)) if base_event is not None else None
                if paused is not None:
                    paused.step_elapsed, paused.step_total = elapsed, seconds
                if not self.wait_if_paused(paused):
                    return False, elapsed
                last_tick = time.monotonic()
                continue

            remain = seconds - elapsed
            step = min(self.tick_seconds, remain)
            time.sleep(step)
            if self.pause_event.is_set() or self.stop_event.is_set():
                continue
            now = time.monotonic()
            delta = max(0.0, now - last_tick)
            last_tick = now
            elapsed = min(seconds, elapsed + delta)

            cur_int = int(elapsed)
            if cur_int > last_int_sec:
                for sec in range(last_int_sec + 1, cur_int + 1):
                    if on_second is not None and not self.stop_event.is_set():
                        on_second(sec)
                last_int_sec = cur_int

            if base_event is not None:
                snap = ProgressEvent(**asdict(base_event))
                snap.step_elapsed = elapsed
                snap.step_total = seconds
                snap.total_elapsed = self.elapsed_total()
                self.emit(snap)

        return (not self.stop_event.is_set()), elapsed


def format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec} 秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins} 分 {rem:02d} 秒"
    hours, rem_m = divmod(mins, 60)
    return f"{hours} 小时 {rem_m:02d} 分"


def format_cmi_time(seconds: int, template: str = "") -> str:
    """兼容原有 cmi 时间格式: 若接口返回 HH:MM:SS 则输出 HH:MM:SS, 否则输出整秒字符串。"""
    sec = max(0, int(seconds))
    if template and ":" in str(template):
        hours, rem = divmod(sec, 3600)
        mins, s = divmod(rem, 60)
        return f"{hours:02d}:{mins:02d}:{s:02d}"
    return str(sec)


def parse_cmi_seconds(value: Any) -> int:
    """解析章节 learntime / total_time 字段为整数秒, 支持整数、数字字符串及 HH:MM:SS。"""
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return 0
        return max(0, int(value))
    text = str(value).strip()
    if not text:
        return 0
    if ":" in text:
        parts = text.split(":")
        try:
            nums = [int(float(p)) for p in parts]
        except (ValueError, OverflowError):
            return 0
        if len(nums) == 3:
            return max(0, nums[0] * 3600 + nums[1] * 60 + nums[2])
        if len(nums) == 2:
            return max(0, nums[0] * 60 + nums[1])
        return 0
    try:
        return max(0, int(float(text)))
    except (ValueError, OverflowError):
        return 0


def _config_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "WelearnJiefangHelper"
    else:
        base = Path.home() / ".welearn_jiefang_helper"
    return base


def settings_path() -> Path:
    return _config_dir() / "settings.json"


def history_path() -> Path:
    return _config_dir() / "history.json"


@dataclass
class AppSettings:
    """本地持久化的非敏感偏好配置(绝不明文保存密码)。"""

    remember_username: bool = True
    last_username: str = ""
    last_mode: str = "accuracy"           # accuracy | time | combo
    last_accuracy_param: str = "85,98"
    last_time_param: str = "45,95"
    behavior: HumanBehaviorConfig = field(default_factory=lambda: HumanBehaviorConfig.from_preset("steady"))
    ai_assistant: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        safe_ai = {k: v for k, v in (self.ai_assistant or {}).items() if k != "api_key"}
        return {
            "remember_username": self.remember_username,
            "last_username": self.last_username if self.remember_username else "",
            "last_mode": self.last_mode,
            "last_accuracy_param": self.last_accuracy_param,
            "last_time_param": self.last_time_param,
            "behavior": self.behavior.to_dict(),
            "ai_assistant": safe_ai,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AppSettings":
        beh_raw = data.get("behavior") or {}
        try:
            beh = HumanBehaviorConfig.from_dict(beh_raw)
        except Exception:
            beh = HumanBehaviorConfig.from_preset("steady")
        mode = data.get("last_mode", "accuracy")
        if mode not in ("accuracy", "time", "combo"):
            mode = "accuracy"
        ai_raw = data.get("ai_assistant")
        safe_ai = {k: v for k, v in ai_raw.items() if k != "api_key"} if isinstance(ai_raw, dict) else {}
        return cls(
            remember_username=data.get("remember_username", True) is True,
            last_username=str(data.get("last_username") or "") if data.get("remember_username", True) is True else "",
            last_mode=mode,
            last_accuracy_param=str(data.get("last_accuracy_param", "85,98")),
            last_time_param=str(data.get("last_time_param", "45,95")),
            behavior=beh,
            ai_assistant=safe_ai,
        )


def load_settings(path: Optional[Path] = None) -> AppSettings:
    p = path or settings_path()
    if not p.exists():
        return AppSettings()
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            return AppSettings.from_dict(raw)
    except Exception:
        pass
    return AppSettings()


def _write_json(path: Path, content: Any) -> None:
    """同目录写入临时文件，写完后再替换，不先截断原文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as fp:
            tmp_path = Path(fp.name)
            fp.write(encoded)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def save_settings(settings: AppSettings, path: Optional[Path] = None) -> None:
    _write_json(path or settings_path(), settings.to_dict())


def _history_records(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError("历史记录格式错误")
    result = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        for key in ("processed", "total", "succeed", "failed", "skipped", "simulated_seconds"):
            if key in row:
                try:
                    row[key] = max(0, int(row[key]))
                except (TypeError, ValueError, OverflowError):
                    row[key] = 0
        result.append(row)
        if len(result) == 200:
            break
    return result


def load_history(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    try:
        return _history_records(path or history_path())
    except (OSError, ValueError):
        return []


def append_history(record: Dict[str, Any], path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = path or history_path()
    try:
        items = _history_records(p)
    except ValueError:
        # 保留无法解析的原件供恢复，不能因新任务结束而直接覆盖。
        import shutil
        shutil.copy2(p, p.with_name(f"{p.stem}.invalid-{time.time_ns()}.json"))
        items = []
    items = [record, *items[:199]]
    _write_json(p, items)
    return items


def clear_history(path: Optional[Path] = None) -> None:
    p = path or history_path()
    if p.exists():
        p.unlink()
