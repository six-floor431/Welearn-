import json

import pytest

from behavior import HumanBehaviorConfig
from tests.fakes import FakeResponse, FakeSession
import welearn_accuracy


def make_task(fake, chapters, behavior=None):
    beh = behavior or HumanBehaviorConfig.zero_delay_for_test()
    task = welearn_accuracy.AccuracyTask("u", "p", on_log=lambda m: None, behavior=beh)
    task.session = fake
    task.cid, task.uid, task.classid = "C1", "U1", "K1"
    task.units = [{"unitname": "U1", "name": "Unit One", "visible": "true"}]

    def scoleaves(url, data):
        if "unitidx=0" in url:
            return FakeResponse(json_data={"info": chapters})
        return FakeResponse(text="出错了")

    fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = scoleaves
    return task


class TestUnitIteration:
    def test_reuses_provided_session(self):
        session = object()
        task = welearn_accuracy.AccuracyTask("u", "p", session=session)
        assert task.session is session

    def test_all_units_stops_at_catalog_end(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')

        task = make_task(fake, chapters=[])

        def scoleaves(url, data):
            if "unitidx=1" in url:
                return FakeResponse(text="出错了")
            return FakeResponse(json_data={"info": [
                {"id": 1, "location": "L1", "isvisible": "true", "iscomplete": "未完成"}]})

        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = scoleaves
        result = task.run(0, 100)
        urls = [r[1] for r in fake.requests]
        assert not any("unitidx=1" in u for u in urls)
        assert result["way1_succeed"] == 1


class TestRunAndHumanBehavior:
    def test_counters_and_posts(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        chapters = [
            {"id": 1, "location": "L1", "isvisible": "true", "iscomplete": "未完成"},
            {"id": 2, "location": "L2", "isvisible": "false", "iscomplete": "completed"},
            {"id": 3, "location": "L3", "isvisible": "true", "iscomplete": "completed"},
        ]
        task = make_task(fake, chapters)
        result = task.run(0, 100)
        assert result["way1_succeed"] == 1
        assert result["way2_succeed"] == 1
        assert result["way1_failed"] == 0
        assert result["way2_failed"] == 0
        assert result["skipped"] == 2
        sco_posts = [r for r in fake.requests if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"]
        actions = [r[2]["action"] for r in sco_posts]
        assert actions == [
            "startsco160928",
            "getscoinfo_v7",
            "scoAddr",
            "scoAddr",
            "setscoinfo",
            "savescoinfo160928",
        ]
        assert sco_posts[3][2].get("type") == "app"

    def test_failure_counters_and_synced_raw_score(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":1}')
        chapters = [{"id": 1, "location": "L1", "isvisible": "true", "iscomplete": "未完成"}]
        task = make_task(fake, chapters)
        result = task.run(1, (70, 92))
        assert result["way1_failed"] == 1
        assert result["way2_failed"] == 1
        set_post = [r for r in fake.requests if r[2] and r[2].get("action") == "setscoinfo"][0]
        raw_payload = set_post[2]["data"].replace("[INTERACTIONINFO]", "")
        cmi = json.loads(raw_payload)["cmi"]
        crate = int(cmi["score"]["scaled"])
        assert 70 <= crate <= 92
        assert cmi["score"]["raw"] == str(crate)

    def test_max_sections_quota_stops_early(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        chapters = [
            {"id": i, "location": f"L{i}", "isvisible": "true", "iscomplete": "未完成"}
            for i in range(1, 7)
        ]
        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.max_sections_per_run = 2
        task = make_task(fake, chapters, behavior=beh)
        result = task.run(1, 95)
        assert result["processed"] == 2
        assert result["way2_succeed"] == 2
        assert result["stopped_by_quota"] is True

    def test_stops_mid_unit(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        chapters = [{"id": i, "location": f"L{i}", "isvisible": "true", "iscomplete": "未完成"}
                    for i in range(1, 6)]
        task = make_task(fake, chapters)
        task.stop_event.set()
        result = task.run(0, 100)
        sco_posts = [r for r in fake.requests if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"]
        assert len(sco_posts) == 0
        assert result["way1_succeed"] == 0

    def test_single_section_network_error_does_not_abort_remaining(self, monkeypatch):
        """单小节网络异常时记录失败并继续完成后续小节，避免整趟任务中断。"""
        monkeypatch.setattr(welearn_accuracy.welearn_common, "_sleep_cancelable", lambda _s, _e: True)
        fake = FakeSession()

        def flaky_sco(_url, data):
            if data and data.get("scoid") == 1:
                raise ConnectionError("network drop on section 1")
            return FakeResponse(text='{"ret":0}')

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = flaky_sco
        chapters = [
            {"id": 1, "location": "L1-broken", "isvisible": "true", "iscomplete": "未完成"},
            {"id": 2, "location": "L2-good", "isvisible": "true", "iscomplete": "未完成"},
        ]
        task = make_task(fake, chapters)
        result = task.run(1, 95)
        assert result["way2_failed"] == 1
        assert result["way2_succeed"] == 1
        assert len(result["errors"]) == 1


class TestSectionFilter:
    def test_section_index_brushes_only_that_section(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        chapters = [
            {"id": 1, "location": "L1", "isvisible": "true", "iscomplete": "未完成"},
            {"id": 2, "location": "L2", "isvisible": "true", "iscomplete": "未完成"},
            {"id": 3, "location": "L3", "isvisible": "true", "iscomplete": "未完成"},
        ]
        task = make_task(fake, chapters)
        result = task.run(1, 100, sections=2)
        assert result["way1_succeed"] == 1
        sco_posts = [r for r in fake.requests if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"]
        assert [r[2]["action"] for r in sco_posts] == [
            "startsco160928",
            "getscoinfo_v7",
            "scoAddr",
            "scoAddr",
            "setscoinfo",
            "savescoinfo160928",
        ]
        assert sco_posts[3][2].get("type") == "app"
        assert all(str(r[2]["scoid"]) == "2" for r in sco_posts)

    def test_section_over_range_logs_hint(self):
        logs = []
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        beh = HumanBehaviorConfig.zero_delay_for_test()
        task = welearn_accuracy.AccuracyTask("u", "p", on_log=logs.append, behavior=beh)
        task.session = fake
        task.cid, task.uid, task.classid = "C1", "U1", "K1"
        task.units = [{"unitname": "U1", "name": "Unit One"}]
        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = \
            FakeResponse(json_data={"info": [{"id": 1, "location": "L1",
                                              "isvisible": "true", "iscomplete": "未完成"}]})
        result = task.run(1, 100, sections=9)
        assert result["way1_succeed"] == 0
        assert any("未找到任何指定小节" in m for m in logs)

    def test_section_with_all_units_rejected(self):
        task = welearn_accuracy.AccuracyTask("u", "p", on_log=lambda m: None)
        with pytest.raises(ValueError):
            task.run(0, 100, sections=1)


class TestMultiSelect:
    def test_multiple_units_all_processed(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')

        def scoleaves(url, data):
            if "unitidx=0" in url or "unitidx=2" in url:
                return FakeResponse(json_data={"info": [
                    {"id": 1, "location": "L", "isvisible": "true", "iscomplete": "未完成"}]})
            return FakeResponse(text="出错了")

        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = scoleaves
        beh = HumanBehaviorConfig.zero_delay_for_test()
        task = welearn_accuracy.AccuracyTask("u", "p", on_log=lambda m: None, behavior=beh)
        task.session = fake
        task.cid, task.uid, task.classid = "C1", "U1", "K1"
        task.units = [{}] * 3
        result = task.run([1, 3], 100)
        urls = [r[1] for r in fake.requests if "scoLeaves" in r[1]]
        assert any("unitidx=0" in u for u in urls) and any("unitidx=2" in u for u in urls)
        assert result["way1_succeed"] == 2
        assert not any("unitidx=1" in u for u in urls)


class TestInteractionRecordSync:
    def test_accuracy_fetches_and_writes_full_interactions_and_info(self):
        """修复点开答案空白: 普通课程完成度模式也必须拉取课件题目并写入 cmi.interactions 与 [INTERACTIONINFO]。"""
        fake = FakeSession()
        tpl_html = (
            '<et-blank id="b1">freedom</et-blank>'
            '<et-tof key="true"></et-tof>'
            '<et-choice><et-option key="A">one</et-option><et-option key="B" correct="true">two</et-option></et-choice>'
        )

        def sco_handler(_url, data):
            act = data.get("action")
            if act == "getscoinfo_v7":
                return FakeResponse(json_data={
                    "ret": 0,
                    "comment": json.dumps({
                        "cmi": {"completion_status": "incomplete", "suspend_data": "keep-me", "total_time": "12", "session_time": "0"}
                    }),
                })
            if act == "scoAddr":
                return FakeResponse(json_data={"ret": 0, "addr": "//course.sflep.com/book/index.html#/2/2-1a|extra"})
            return FakeResponse(text='{"ret":0}')

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = sco_handler
        fake.routes["https://course.sflep.com/book/data/2/2-1a.html"] = FakeResponse(status_code=200, text=tpl_html)

        chapters = [{"id": 501, "location": "2-1a", "isvisible": "true", "iscomplete": "未完成"}]
        result = make_task(fake, chapters).run(1, 100)
        assert result["way1_succeed"] == 1
        assert result["interactions_filled"] == 1
        assert result["interactions_empty"] == 0

        set_post = [r[2] for r in fake.requests if r[2] and r[2].get("action") == "setscoinfo"][0]
        json_part, inter_info = set_post["data"].split("[INTERACTIONINFO]", 1)
        payload = json.loads(json_part)
        cmi = payload["cmi"]
        assert cmi["suspend_data"] == "keep-me"
        assert cmi["success_status"] == "passed"
        assert payload["cci"]["submit_time"] != ""
        assert len(cmi["interactions"]) == 3
        assert [x["type"] for x in cmi["interactions"]] == ["fill-in", "true-false", "choice"]
        assert cmi["interactions"][0]["student_response"] == "freedom"
        assert cmi["interactions"][0]["learner_response"] == "freedom"
        assert cmi["interactions"][0]["correct_responses"] == [{"pattern": "freedom"}]
        assert "freedom" in inter_info and "B" in inter_info

    def test_accuracy_preserves_existing_interactions_when_template_unavailable(self):
        """当课件模板不可解析时，不得用空数组覆盖清空服务端原有的作答记录与 suspend_data。"""
        fake = FakeSession()
        existing_inter = [{"id": "old_0", "type": "fill-in", "student_response": "saved", "result": "correct"}]
        old_comment = json.dumps({
            "cmi": {
                "completion_status": "incomplete",
                "suspend_data": "prev-state",
                "interactions": existing_inter,
                "total_time": "20",
                "session_time": "5",
            }
        }) + "[INTERACTIONINFO]0[]false[]false[]saved[]correct"

        def sco_handler(_url, data):
            if data.get("action") == "getscoinfo_v7":
                return FakeResponse(json_data={"ret": 0, "comment": old_comment})
            if data.get("action") == "scoAddr":
                return FakeResponse(json_data={"ret": 1, "addr": ""})
            return FakeResponse(text='{"ret":0}')

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = sco_handler
        result = make_task(fake, [{"id": 502, "location": "2-2", "isvisible": "true", "iscomplete": "未完成"}]).run(1, 90)
        assert result["interactions_filled"] == 1
        assert result["interactions_empty"] == 0

        set_post = [r[2] for r in fake.requests if r[2] and r[2].get("action") == "setscoinfo"][0]
        json_part, inter_info = set_post["data"].split("[INTERACTIONINFO]", 1)
        cmi = json.loads(json_part)["cmi"]
        assert cmi["interactions"] == existing_inter
        assert cmi["suspend_data"] == "prev-state"
        assert inter_info == "0[]false[]false[]saved[]correct"

    def test_accuracy_reports_empty_interactions_honestly(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        logs = []
        beh = HumanBehaviorConfig.zero_delay_for_test()
        task = welearn_accuracy.AccuracyTask("u", "p", on_log=logs.append, behavior=beh)
        task.session = fake
        task.cid, task.uid, task.classid = "C1", "U1", "K1"
        task.units = [{"unitname": "U1", "name": "Unit One", "visible": "true"}]
        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
            json_data={"info": [{"id": 503, "location": "EmptyTpl", "isvisible": "true", "iscomplete": "未完成"}]}
        )
        res = task.run(1, 90)
        assert res["interactions_empty"] == 1
        assert res["interactions_filled"] == 0
        assert any("可能空白" in m for m in logs)

    def test_disabled_sync_interactions_skips_sco_addr(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(text='{"ret":0}')
        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.sync_interactions = False
        result = make_task(fake, [{"id": 504, "location": "L", "isvisible": "true", "iscomplete": "未完成"}], behavior=beh).run(1, 90)
        assert result["way1_succeed"] == 1
        actions = [r[2]["action"] for r in fake.requests if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"]
        assert actions == ["startsco160928", "setscoinfo", "savescoinfo160928"]

    def test_way1_failure_with_fetched_interactions_logs_warning_and_does_not_count_filled(self):
        fake = FakeSession()
        logs = []

        def sco_handler(_url, data):
            act = data.get("action")
            if act == "scoAddr":
                return FakeResponse(json_data={"ret": 0, "addr": "//course.sflep.com/book/index.html#/1/1-1"})
            if act == "setscoinfo":
                return FakeResponse(text='{"ret":1}')
            return FakeResponse(text='{"ret":0}')

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = sco_handler
        fake.routes["https://course.sflep.com/book/data/1/1-1.html"] = FakeResponse(
            status_code=200, text="<et-blank>freedom</et-blank>"
        )
        beh = HumanBehaviorConfig.zero_delay_for_test()
        task = welearn_accuracy.AccuracyTask("u", "p", on_log=logs.append, behavior=beh)
        task.session = fake
        task.cid, task.uid, task.classid = "C1", "U1", "K1"
        task.units = [{"unitname": "U1", "name": "Unit One", "visible": "true"}]
        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
            json_data={"info": [{"id": 505, "location": "1-1", "isvisible": "true", "iscomplete": "未完成"}]}
        )
        res = task.run(1, 100)
        assert res["way1_failed"] == 1
        assert res["way2_succeed"] == 0
        assert res["way2_failed"] == 1
        assert res["interactions_filled"] == 0
        assert any("答题记录写入(方式1)未被服务器接收" in m for m in logs)
        assert any("已跳过完成度标记" in m for m in logs)
