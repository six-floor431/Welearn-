"""老师发布作业协议解析与拟人化串行执行引擎单元测试。"""
import json

import pytest

from behavior import HumanBehaviorConfig, TaskController
from tests.fakes import FakeResponse, FakeSession
import welearn_common
import welearn_homework


SAMPLE_TASK_HTML = """
<table>
  <tbody>
    <tr>
      <td><a href="javascript:void(0)" onclick="StartSCO('ITEM-AAA-111')">Unit 2 Reading Homework</a></td>
      <td><span class="status">未完成</span></td>
    </tr>
    <tr>
      <td><a href="javascript:void(0)" onclick="StartSCO('ITEM-BBB-222', '5501')"><span>Unit 2 Listening &amp; Speaking</span></a></td>
      <td><span class="status">95%</span></td>
    </tr>
    <tr>
      <td><a href="/Student/StudyCourse.aspx?cid=5502&amp;sco=ITEM-CCC-333">Unit 2 Vocabulary Task</a></td>
      <td><span>未完成</span></td>
    </tr>
  </tbody>
</table>
"""


class TestHomeworkProtocolParsing:
    def test_extract_task_id_supports_multiple_formats(self):
        assert welearn_common.extract_task_id({"TaskID": 1024}) == "1024"
        assert welearn_common.extract_task_id({"TaskId": "2048"}) == "2048"
        assert welearn_common.extract_task_id({"TaskHref": "/student/TaskSco.aspx?taskid=3072"}) == "3072"
        assert welearn_common.extract_task_id({"TaskAction": "openTask(4096)"}) == "4096"
        assert welearn_common.extract_task_id({"TaskHref": "StartTaskSco(123, 456)"}) == "123"
        assert welearn_common.extract_task_id({"TaskHref": "StartTaskScoReminder(789);"}) == "789"
        assert welearn_common.extract_task_id({}) == ""

    def test_chinese_score_and_submitted_statuses_normalized(self):
        fake = FakeSession()
        fake.routes[welearn_common.TASK_LIST_URL] = FakeResponse(json_data={
            "ret": 0,
            "count": 3,
            "list": [
                {"TaskHref": "StartTaskSco(101, 55)", "TaskName": "分数作业", "Status": "88 分"},
                {"TaskHref": "StartTaskScoReminder(102);", "TaskName": "提醒作业", "Status": "已提交"},
                {"TaskID": 103, "TaskName": "待做作业", "Status": "未完成"},
            ],
        })
        tasks = welearn_common.fetch_tasks(fake, cid="55", uid="7", classid="99")
        assert [t["taskid"] for t in tasks] == ["101", "102", "103"]
        assert tasks[0]["completed"] is True and tasks[0]["score"] == 88.0
        assert tasks[1]["completed"] is True and tasks[1]["score"] is None
        assert tasks[2]["completed"] is False

        html = (
            "<table><tbody>"
            "<tr><td><a onclick=\"StartSCO('SCO-1')\">P1</a></td><td><span>88 分</span></td></tr>"
            "<tr><td><a onclick=\"StartSCO('SCO-2')\">P2</a></td><td><span>已提交</span></td></tr>"
            "<tr><td><a onclick=\"StartSCO('SCO-3')\">P3</a></td><td><span>未完成</span></td></tr>"
            "</tbody></table>"
        )
        items = welearn_common.parse_task_items_html(html, default_cid="55")
        assert [(it["id"], it["complete"], it["score"]) for it in items] == [
            ("SCO-1", True, 88.0),
            ("SCO-2", True, None),
            ("SCO-3", False, None),
        ]

    def test_fetch_tasks_and_items_detect_session_expiry(self):
        fake = FakeSession()
        fake.routes[welearn_common.TASK_LIST_URL] = FakeResponse(
            text="<script>window.location='/user/prelogin.aspx';</script>"
        )
        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(
            text="<script>loginSSO();</script>"
        )
        with pytest.raises(welearn_common.WelearnError, match="登录会话已过期"):
            welearn_common.fetch_tasks(fake, cid="55", uid="7", classid="99")
        with pytest.raises(welearn_common.WelearnError, match="登录会话已过期"):
            welearn_common.fetch_task_items(fake, cid="55", taskid="10")

    def test_parse_task_items_html_extracts_all_variants(self):
        items = welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")
        assert len(items) == 3

        assert items[0]["id"] == "ITEM-AAA-111"
        assert items[0]["cid"] == "5500"
        assert items[0]["location"] == "Unit 2 Reading Homework"
        assert items[0]["complete"] is False
        assert items[0]["score"] is None

        assert items[1]["id"] == "ITEM-BBB-222"
        assert items[1]["cid"] == "5501"
        assert items[1]["location"] == "Unit 2 Listening & Speaking"
        assert items[1]["complete"] is True
        assert items[1]["score"] == 95.0

        assert items[2]["id"] == "ITEM-CCC-333"
        assert items[2]["cid"] == "5502"
        assert items[2]["complete"] is False

    def test_fetch_tasks_paginates_and_normalizes(self):
        fake = FakeSession()
        calls = {"n": 0}

        def task_list_handler(url, _data):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResponse(json_data={
                    "ret": 0,
                    "count": 3,
                    "list": [
                        {"TaskID": 10, "TaskName": "第一周作业", "TaskTypeName": "作业", "Status": "未完成", "EndDateStr": "2026/12/25 23:59"},
                        {"TaskID": 11, "TaskName": "第二周作业", "TaskTypeName": "练习", "Status": "已完成", "EndDateStr": "2026/12/28 23:59"},
                    ],
                })
            return FakeResponse(json_data={
                "ret": 0,
                "count": 3,
                "list": [
                    {"TaskID": 12, "TaskName": "第三周作业", "TaskTypeName": "作业", "Status": "未完成", "EndDateStr": "2026/12/30 23:59"},
                ],
            })

        fake.routes[welearn_common.TASK_LIST_URL] = task_list_handler
        tasks = welearn_common.fetch_tasks(fake, cid="55", uid="7", classid="99", page_size=2)
        assert len(tasks) == 3
        assert [t["taskid"] for t in tasks] == ["10", "11", "12"]
        assert tasks[0]["completed"] is False
        assert tasks[1]["completed"] is True
        assert tasks[2]["end_time"] == "2026/12/30 23:59"


class TestHomeworkTaskEngine:
    def _make_hw_task(self, fake, behavior=None):
        beh = behavior or HumanBehaviorConfig.zero_delay_for_test()
        ctrl = TaskController(tick_seconds=0.02)
        task = welearn_homework.HomeworkTask(
            "u", "p", on_log=lambda _m: None, session=fake, behavior=beh, controller=ctrl
        )
        task.cid, task.uid, task.classid = "5500", "U1", "CL1"
        return task

    def test_homework_accuracy_skips_completed_and_unsupported_strictly_serial(self):
        fake = FakeSession()

        def task_sco_handler(url, _data):
            if "taskid=10" in url:
                return FakeResponse(text=SAMPLE_TASK_HTML)
            # 作业 20 属于主观写作/无 StartSCO 练习
            return FakeResponse(text="<html><body><div>请上传作文附件</div></body></html>")

        fake.routes[welearn_common.TASK_SCO_URL] = task_sco_handler
        fake.routes[welearn_homework.AJAX_URL] = FakeResponse(text='{"ret":0}')

        # FakeSession.get 会直接记录 URL；params 由 request_with_retry 传递，兼容调整路由按调用顺序区分
        task = self._make_hw_task(fake)
        selected_tasks = [
            {"taskid": "10", "cid": "5500", "title": "Unit 2 老师作业", "completed": False, "href": ""},
            {"taskid": "20", "cid": "5500", "title": "Unit 2 写作附件", "completed": False, "href": ""},
        ]
        cached = {
            "10": welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500"),
            "20": [],
        }
        result = task.run(selected_tasks, sub_mode="accuracy", accuracy_param=(88, 96), cached_items=cached)

        assert result["kind"] == "homework"
        assert result["total"] == 3
        assert result["skipped"] == 1          # ITEM-BBB-222 已 95% 完成被跳过
        assert result["way1_succeed"] == 2     # ITEM-AAA-111 与 ITEM-CCC-333 均完成
        assert result["way2_succeed"] == 2
        assert result["unsupported_tasks"] == ["Unit 2 写作附件"]

        # 验证严格串行: 第一道练习 savescoinfo160928 必须早于第二道练习 startsco160928
        events = [
            (r[2]["scoid"], r[2]["action"])
            for r in fake.requests
            if r[1] == welearn_homework.AJAX_URL
        ]
        assert events.index(("ITEM-AAA-111", "savescoinfo160928")) < events.index(("ITEM-CCC-333", "startsco160928"))

        # 验证跨课程 cid 引用被保留(ITEM-CCC-333 的 cid=5502)
        c3_save = [r[2] for r in fake.requests if r[2] and r[2].get("scoid") == "ITEM-CCC-333" and r[2].get("action") == "savescoinfo160928"][0]
        assert c3_save["cid"] == "5502"
        assert 88 <= int(c3_save["crate"]) <= 96

    def test_homework_combo_mode_studies_and_submits(self):
        fake = FakeSession()
        cmi = {
            "score": {"scaled": ""},
            "completion_status": "not_attempted",
            "progress_measure": "0",
            "total_time": "20",
            "session_time": "0",
        }

        def sco_handler(_url, data):
            if data.get("action") == "getscoinfo_v7":
                return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi})})
            return FakeResponse(text='{"ret":0}')

        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(text=SAMPLE_TASK_HTML)
        fake.routes[welearn_homework.AJAX_URL] = sco_handler

        task = self._make_hw_task(fake)
        selected_tasks = [{"taskid": "10", "cid": "5500", "title": "Unit 2 老师作业", "completed": False, "href": ""}]
        cached = {"10": [welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")[0]]}

        result = task.run(
            selected_tasks,
            sub_mode="combo",
            accuracy_param=93,
            time_param=1,
            cached_items=cached,
        )
        assert result["way1_succeed"] == 1
        assert result["way2_succeed"] == 1
        assert result["learned_seconds"] >= 1
        actions = [r[2]["action"] for r in fake.requests if r[1] == welearn_homework.AJAX_URL]
        assert actions.index("keepsco_with_getticket_with_updatecmitime") < actions.index("setscoinfo")
        assert actions.index("setscoinfo") < actions.index("savescoinfo160928")

    def test_homework_selected_items_filter_and_quota(self):
        fake = FakeSession()
        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(text=SAMPLE_TASK_HTML)
        fake.routes[welearn_homework.AJAX_URL] = FakeResponse(text='{"ret":0}')

        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.skip_completed = False
        beh.max_sections_per_run = 1
        task = self._make_hw_task(fake, behavior=beh)
        selected_tasks = [{"taskid": "10", "cid": "5500", "title": "Unit 2 老师作业", "completed": False, "href": ""}]
        cached = {"10": welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")}

        result = task.run(
            selected_tasks,
            sub_mode="accuracy",
            accuracy_param=90,
            selected_items_map={"10": ["ITEM-BBB-222", "ITEM-CCC-333"]},
            cached_items=cached,
        )
        assert result["total"] == 2
        assert result["processed"] == 1
        assert result["stopped_by_quota"] is True
        saved_scos = [
            r[2]["scoid"]
            for r in fake.requests
            if r[2] and r[2].get("action") == "savescoinfo160928"
        ]
        assert saved_scos == ["ITEM-BBB-222"]

    def test_homework_referer_contains_tid(self):
        fake = FakeSession()
        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(text=SAMPLE_TASK_HTML)
        fake.routes[welearn_homework.AJAX_URL] = FakeResponse(text='{"ret":0}')

        task = self._make_hw_task(fake)
        selected_tasks = [{"taskid": "7788", "cid": "5500", "title": "带tid作业", "completed": False, "href": ""}]
        cached = {"7788": [welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")[0]]}

        res = task.run(selected_tasks, sub_mode="accuracy", accuracy_param=95, cached_items=cached)
        assert res["way2_succeed"] == 1
        sco_reqs = [d for d in fake.request_details if d[1] == welearn_homework.AJAX_URL]
        assert sco_reqs
        for _method, _url, _data, kw in sco_reqs:
            referer = (kw.get("headers") or {}).get("Referer", "")
            assert "tid=7788" in referer
            assert "sco=ITEM-AAA-111" in referer

    def test_homework_time_mode_saves_cmi_retries_invalid_and_skips_sufficient(self):
        fake = FakeSession()
        state = {"v7_calls": 0}
        cmi_first = {
            "score": {"scaled": "86"},
            "completion_status": "completed",
            "progress_measure": "100",
            "total_time": "15",
            "session_time": "0",
        }
        cmi_second = {
            "score": {"scaled": "92"},
            "completion_status": "completed",
            "progress_measure": "100",
            "total_time": "600",
            "session_time": "0",
        }

        def sco_handler(_url, data):
            act = data.get("action")
            scoid = data.get("scoid")
            if act == "getscoinfo_v7":
                if scoid == "ITEM-AAA-111":
                    state["v7_calls"] += 1
                    if state["v7_calls"] == 1:
                        return FakeResponse(text='{"ret":-1,"comment":"学习数据不正确"}')
                    return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi_first})})
                return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi_second})})
            return FakeResponse(text='{"ret":0}')

        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(text=SAMPLE_TASK_HTML)
        fake.routes[welearn_homework.AJAX_URL] = sco_handler

        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.skip_sufficient_time = True
        beh.min_existing_seconds = 300
        task = self._make_hw_task(fake, behavior=beh)
        selected_tasks = [{"taskid": "10", "cid": "5500", "title": "时长作业", "completed": False, "href": ""}]
        items = welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")
        cached = {"10": [items[0], items[2]]}

        result = task.run(selected_tasks, sub_mode="time", time_param=1, cached_items=cached)
        assert result["succeed"] == 1
        assert result["failed"] == 0
        assert result["skipped"] == 1  # ITEM-CCC-333 total_time=600 >= 300 自动跳过

        # 验证 ITEM-AAA-111 遇到「学习数据不正确」后重试并发送 savescoinfo160928 保留原有成绩
        aaa_reqs = [r[2] for r in fake.requests if r[1] == welearn_homework.AJAX_URL and r[2]["scoid"] == "ITEM-AAA-111"]
        aaa_actions = [r["action"] for r in aaa_reqs]
        assert aaa_actions[:3] == ["getscoinfo_v7", "startsco160928", "getscoinfo_v7"]
        assert "keepsco_with_getticket_with_updatecmitime" in aaa_actions
        assert aaa_actions[-1] == "savescoinfo160928"
        save_payload = aaa_reqs[-1]
        assert save_payload["crate"] == "86"
        assert save_payload["cstatus"] == "completed"
        assert save_payload["progress"] == "100"

        # 验证被跳过的 ITEM-CCC-333 没有发送 keepsco 或 savescoinfo160928
        ccc_actions = [r[2]["action"] for r in fake.requests if r[1] == welearn_homework.AJAX_URL and r[2]["scoid"] == "ITEM-CCC-333"]
        assert ccc_actions == ["getscoinfo_v7"]

    def test_homework_all_completed_logs_skip_hint(self):
        fake = FakeSession()
        logs = []
        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.skip_completed = True
        ctrl = TaskController(tick_seconds=0.02)
        task = welearn_homework.HomeworkTask(
            "u", "p", on_log=logs.append, session=fake, behavior=beh, controller=ctrl
        )
        task.cid, task.uid, task.classid = "5500", "U1", "CL1"
        selected_tasks = [{"taskid": "10", "cid": "5500", "title": "已完成作业", "completed": True, "href": ""}]
        completed_item = welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")[1]
        res = task.run(selected_tasks, sub_mode="accuracy", accuracy_param=95, cached_items={"10": [completed_item]})
        assert res["skipped"] == 1
        assert res["processed"] == 0
        assert any("拟人策略" in m and "自动跳过已完成小节" in m for m in logs)

    def test_homework_time_mode_save_on_stop_persists_when_stopped(self):
        fake = FakeSession()
        cmi = {
            "score": {"scaled": "78"},
            "completion_status": "incomplete",
            "progress_measure": "60",
            "total_time": "10",
            "session_time": "0",
        }

        def sco_handler(_url, data):
            if data.get("action") == "getscoinfo_v7":
                return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi})})
            return FakeResponse(text='{"ret":0}')

        fake.routes[welearn_common.TASK_SCO_URL] = FakeResponse(text=SAMPLE_TASK_HTML)
        fake.routes[welearn_homework.AJAX_URL] = sco_handler

        beh = HumanBehaviorConfig.zero_delay_for_test()
        beh.save_on_stop = True
        ctrl = TaskController(tick_seconds=0.02)
        # 模拟驻留 6 秒后收到停止指令，验证 save_on_stop 仍可通过 session.post 落盘
        ctrl.sleep_interruptible = lambda *_a, **_kw: (ctrl.request_stop() or False, 6.0)

        task = welearn_homework.HomeworkTask(
            "u", "p", on_log=lambda _m: None, session=fake, behavior=beh, controller=ctrl
        )
        task.cid, task.uid, task.classid = "5500", "U1", "CL1"
        selected_tasks = [{"taskid": "10", "cid": "5500", "title": "停止保存作业", "completed": False, "href": ""}]
        item = welearn_common.parse_task_items_html(SAMPLE_TASK_HTML, default_cid="5500")[0]

        res = task.run(selected_tasks, sub_mode="time", time_param=30, cached_items={"10": [item]})
        assert res["stopped_by_user"] is True
        save_calls = [
            r[2] for r in fake.requests
            if r[1] == welearn_homework.AJAX_URL and r[2].get("action") == "savescoinfo160928"
        ]
        assert len(save_calls) == 1
        assert save_calls[0]["crate"] == "78"
        assert save_calls[0]["cstatus"] == "incomplete"
        assert save_calls[0]["progress"] == "60"
