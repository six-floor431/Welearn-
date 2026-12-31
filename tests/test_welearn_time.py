import json
import threading
import time

import pytest

from behavior import HumanBehaviorConfig, TaskController
from tests.fakes import FakeResponse, FakeSession
import welearn_time


def make_task(fake, chapters, behavior=None, controller=None):
    beh = behavior or HumanBehaviorConfig.zero_delay_for_test()
    ctrl = controller or TaskController(tick_seconds=0.02)
    task = welearn_time.TimeTask(
        "u", "p", on_log=lambda m: None, behavior=beh, controller=ctrl
    )
    task.session = fake
    task.cid, task.uid, task.classid = "C1", "U1", "K1"
    task.units = [{"unitname": "U1", "name": "Unit One"}]
    fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = \
        FakeResponse(json_data={"info": chapters})
    return task


def ok_ajax_response():
    cmi = {"score": {"scaled": ""}, "completion_status": "unknown",
           "progress_measure": "0", "total_time": "0", "session_time": "0"}
    return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi})})


class TestSerialExecutionAndBehavior:
    def test_reuses_provided_session(self):
        session = object()
        task = welearn_time.TimeTask("u", "p", session=session)
        assert task.session is session

    def test_strictly_serial_no_concurrent_overlap(self):
        """验证彻底杜绝一次性同步并发全刷: 第1小节 savesco 必须早于第2小节 getscoinfo_v7。"""
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = lambda url, data: (
            ok_ajax_response() if data["action"] == "getscoinfo_v7" else FakeResponse(json_data={"ret": 0})
        )
        chapters = [
            {"id": 101, "location": "A", "learntime": 0, "isvisible": "true"},
            {"id": 102, "location": "B", "learntime": 0, "isvisible": "true"},
        ]
        task = make_task(fake, chapters)
        result = task.run(0, 1)
        assert result["total"] == 2
        assert result["succeed"] == 2
        assert result["failed"] == 0

        events = [
            (r[2]["scoid"], r[2]["action"])
            for r in fake.requests
            if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"
        ]
        save_first = events.index((101, "savescoinfo160928"))
        start_second = events.index((102, "getscoinfo_v7"))
        assert save_first < start_second

    def test_skip_sufficient_time_sections(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = lambda url, data: (
            ok_ajax_response() if data["action"] == "getscoinfo_v7" else FakeResponse(json_data={"ret": 0})
        )
        chapters = [
            {"id": 1, "location": "DoneTime", "learntime": 180, "isvisible": "true"},
            {"id": 2, "location": "NeedTime", "learntime": 15, "isvisible": "true"},
        ]
        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.skip_sufficient_time = True
        beh.min_existing_seconds = 120
        task = make_task(fake, chapters, behavior=beh)
        result = task.run(1, 1)
        assert result["skipped"] == 1
        assert result["succeed"] == 1
        saved = [r[2]["scoid"] for r in fake.requests if r[2] and r[2].get("action") == "savescoinfo160928"]
        assert saved == [2]

    def test_bad_sco_recorded_as_error(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text="学习数据不正确")
        chapters = [{"id": 1, "location": "BadChapter", "learntime": 0, "isvisible": "true"}]
        task = make_task(fake, chapters)
        result = task.run(1, 1)
        assert result["failed"] == 1
        assert result["errors"] == ["BadChapter"]

    def test_stop_interrupts_quickly(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = lambda url, data: (
            ok_ajax_response() if data["action"] == "getscoinfo_v7" else FakeResponse(json_data={"ret": 0})
        )
        chapters = [{"id": 1, "location": "A", "learntime": 0, "isvisible": "true"},
                    {"id": 2, "location": "B", "learntime": 0, "isvisible": "true"}]
        task = make_task(fake, chapters)
        threading.Timer(0.2, task.controller.request_stop).start()
        start = time.time()
        result = task.run(0, 30)
        elapsed = time.time() - start
        assert elapsed < 3.0
        assert result["stopped_by_user"] is True

    def test_section_with_all_units_rejected(self):
        task = welearn_time.TimeTask("u", "p", on_log=lambda m: None)
        with pytest.raises(ValueError):
            task.run(0, 30, sections=1)

    def test_missing_cmi_subkeys_do_not_crash(self):
        """cmi 字段不完整（缺 score/progress_measure/session_time）时不得触发 KeyError。"""
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = lambda url, data: (
            FakeResponse(json_data={"comment": {"cmi": {"completion_status": "incomplete"}}})
            if data["action"] == "getscoinfo_v7" else FakeResponse(json_data={"ret": 0})
        )
        chapters = [{"id": 201, "location": "PartialCmi", "learntime": 0, "isvisible": "true"}]
        task = make_task(fake, chapters)
        result = task.run(1, 1)
        assert result["succeed"] == 1
        assert result["failed"] == 0

    def test_savesco_rejection_counts_as_failure_not_success(self):
        """savescoinfo160928 返回非 0 ret 时必须记为失败而非虚假成功。"""
        fake = FakeSession()

        def handler(_url, data):
            if data and data.get("action") == "savescoinfo160928":
                return FakeResponse(json_data={"ret": 1, "mess": "保存被拒"})
            return ok_ajax_response()

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = handler
        chapters = [{"id": 202, "location": "RejectedSave", "learntime": 0, "isvisible": "true"}]
        task = make_task(fake, chapters)
        result = task.run(1, 1)
        assert fake.requests[-1][2]["action"] == "savescoinfo160928"
        assert result["succeed"] == 0
        assert result["failed"] == 1

    def test_session_expired_breaks_loop_early(self):
        """接口返回 ret=1002（会话失效且无法续期）时立即止损，不再空耗后续章节。"""
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(
            json_data={"ret": 1002, "mess": "未获得进行此项操作的权限"}
        )
        chapters = [
            {"id": 301, "location": "Ch1", "learntime": 0, "isvisible": "true"},
            {"id": 302, "location": "Ch2", "learntime": 0, "isvisible": "true"},
        ]
        task = make_task(fake, chapters)
        result = task.run(0, 1)
        assert result["failed"] == 1
        assert result["succeed"] == 0
        sco_ids = [r[2]["scoid"] for r in fake.requests if r[2] and "scoid" in r[2]]
        assert 302 not in sco_ids
