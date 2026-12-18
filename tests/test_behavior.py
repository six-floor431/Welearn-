import random
import threading
import time

import pytest

from behavior import (
    AppSettings,
    HumanBehaviorConfig,
    TaskController,
    append_history,
    clear_history,
    format_cmi_time,
    format_duration,
    load_history,
    load_settings,
    parse_cmi_seconds,
    save_settings,
)


class TestHumanBehaviorConfig:
    def test_presets_always_enforce_serial_only(self):
        for preset in ("steady", "immersive", "efficient"):
            cfg = HumanBehaviorConfig.from_preset(preset)
            cfg.validate()
            assert cfg.serial_only is True
            assert cfg.answer_dwell_min >= 5
            assert cfg.section_gap_min >= 2

    def test_from_dict_forces_serial_only_even_if_false_passed(self):
        cfg = HumanBehaviorConfig.from_dict({"serial_only": False, "answer_dwell_min": 10, "answer_dwell_max": 20})
        assert cfg.serial_only is True

    def test_invalid_bounds_rejected(self):
        cfg = HumanBehaviorConfig(answer_dwell_min=50, answer_dwell_max=10)
        with pytest.raises(ValueError, match="最小值不能大于最大值"):
            cfg.validate()

    def test_safety_assessment_scores_higher_for_immersive_than_zero_delay(self):
        immersive = HumanBehaviorConfig.from_preset("immersive")
        zero = HumanBehaviorConfig.zero_delay_for_test()
        _, tone_imm, score_imm = immersive.assess_safety()
        _, tone_zero, score_zero = zero.assess_safety()
        assert score_imm > score_zero
        assert tone_imm == "safe"
        assert tone_zero in ("warn", "danger")

    def test_gaussian_sampling_stays_within_bounds(self):
        cfg = HumanBehaviorConfig(gaussian_sampling=True)
        rng = random.Random(42)
        samples = [cfg.sample_int(75, 98, rng=rng) for _ in range(200)]
        assert all(75 <= v <= 98 for v in samples)
        assert len(set(samples)) > 5

    def test_estimate_duration_respects_section_quota(self):
        cfg = HumanBehaviorConfig.from_preset("steady")
        cfg.max_sections_per_run = 5
        lo_5, hi_5 = cfg.estimate_duration(5, "accuracy")
        lo_50, hi_50 = cfg.estimate_duration(50, "accuracy")
        assert (lo_5, hi_5) == (lo_50, hi_50)


class TestTaskController:
    def test_skip_current_wait_exits_early(self):
        ctrl = TaskController(tick_seconds=0.02)
        threading.Timer(0.08, ctrl.skip_current_wait).start()
        t0 = time.monotonic()
        ok, waited = ctrl.sleep_interruptible(5.0, allow_skip=True)
        elapsed = time.monotonic() - t0
        assert ok is True
        assert elapsed < 1.0
        assert waited < 1.0

    def test_stop_interrupts_wait(self):
        ctrl = TaskController(tick_seconds=0.02)
        threading.Timer(0.08, ctrl.request_stop).start()
        ok, _ = ctrl.sleep_interruptible(5.0)
        assert ok is False
        assert ctrl.is_stopped() is True

    def test_pause_and_resume(self):
        ctrl = TaskController(tick_seconds=0.02)
        ctrl.pause()
        threading.Timer(0.12, ctrl.resume).start()
        t0 = time.monotonic()
        ok, waited = ctrl.sleep_interruptible(0.06)
        elapsed = time.monotonic() - t0
        assert ok is True
        assert elapsed >= 0.14
        assert waited >= 0.05


class TestTimeHelpersAndPersistence:
    def test_parse_and_format_cmi_time(self):
        assert parse_cmi_seconds(125) == 125
        assert parse_cmi_seconds("00:02:05") == 125
        assert parse_cmi_seconds("01:01:01") == 3661
        assert parse_cmi_seconds("") == 0
        assert format_cmi_time(125, "00:00:00") == "00:02:05"
        assert format_cmi_time(125, "0") == "125"
        assert "2 分 05 秒" == format_duration(125)

    def test_settings_and_history_roundtrip(self, tmp_path):
        sp = tmp_path / "settings.json"
        hp = tmp_path / "history.json"
        s = AppSettings(
            remember_username=True,
            last_username="alice",
            last_mode="combo",
            behavior=HumanBehaviorConfig.from_preset("immersive"),
        )
        save_settings(s, path=sp)
        loaded = load_settings(path=sp)
        assert loaded.last_username == "alice"
        assert loaded.last_mode == "combo"
        assert loaded.behavior.preset == "immersive"
        assert loaded.behavior.max_sections_per_run == 15

        append_history({"course": "英语1", "succeed": 3}, path=hp)
        assert len(load_history(path=hp)) == 1
        clear_history(path=hp)
        assert load_history(path=hp) == []
