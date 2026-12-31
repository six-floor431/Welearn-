"""课程目录与任务计划一致性。所有请求均由本地假会话处理。"""
from urllib.parse import parse_qs, urlparse

import pytest

from behavior import HumanBehaviorConfig, TaskController
from tests.fakes import FakeResponse, FakeSession
import welearn_common as common
from welearn_combo import ComboTask


@pytest.mark.parametrize("value", [False, 0, "false", " 0 ", "未完成", "incomplete", "not_attempted", "50%"])
def test_incomplete_markers(value):
    assert common.completion_state(value) is False


@pytest.mark.parametrize("value", [True, 1, "1", "TRUE", "completed", "<span>已完成</span>", "100.0%"])
def test_complete_markers(value):
    assert common.completion_state(value) is True


@pytest.mark.parametrize("value", [None, "", "未知", "2", "N/A"])
def test_unknown_is_not_completed(value):
    assert common.completion_state(value) is None


def build_course(monkeypatch, states):
    session = FakeSession()
    def sections(url, _):
        index = int(parse_qs(urlparse(url).query)["unitidx"][0])
        return FakeResponse(json_data={"info": [
            {"id": index * 10 + no, "location": f"Unit {index+1} #{no}",
             "iscomplete": state, "isvisible": "true"}
            for no, state in enumerate(states, 1)
        ]})
    session.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = sections
    session.routes[common.AJAX_SCO_URL] = FakeResponse(text='{"ret":0}', json_data={"ret": 0})
    controller = TaskController()
    monkeypatch.setattr(controller, "sleep_interruptible", lambda seconds, *a, **kw: (True, seconds))
    task = ComboTask("u", "p", on_log=lambda _: None, session=session,
                     behavior=HumanBehaviorConfig.zero_delay_for_test(), controller=controller)
    task.cid, task.uid, task.classid = "C", "U", "K"
    task.units = [{"visible": 1}, {"visible": "false"}, {}, {}, {}]
    return task


def test_only_units_3_and_4_in_combo_match_subset_of_all(monkeypatch):
    task = build_course(monkeypatch, [False, 0, "incomplete"])
    result = task.run([3, 4], 90, 1)
    assert result["total"] == result["processed"] == result["way2_succeed"] == 6
    assert result["skipped"] == 0
    requested = [parse_qs(urlparse(url).query)["unitidx"][0]
                 for _, url, _ in task.session.requests if "scoLeaves" in url]
    assert requested == ["2", "3"]
    def started():
        return [data["scoid"] for _, _, data in task.session.requests
                if data and data["action"] == "startsco160928"]
    selected = started()
    assert sorted(selected) == [21, 22, 23, 31, 32, 33]
    task.session.requests.clear()
    task.run(0, 90, 1)
    assert sorted(started()) == [1, 2, 3, *sorted(selected), 41, 42, 43]


def test_completed_skip_reasons_and_repeat(monkeypatch):
    task = build_course(monkeypatch, [True, "已完成", "completed"])
    result = task.run([3, 4], 90, 1)
    assert result["skip_reasons"] == {"已完成": 6}
    assert result["processed"] == 0
    assert all(method == "GET" for method, _, _ in task.session.requests)
    task.behavior.skip_completed = False
    repeated = task.run([3, 4], 90, 1, {4: [2]})
    assert repeated["processed"] == 4
    assert repeated["skipped"] == 0


def test_task_page_one_fallback_and_no_count():
    session = FakeSession()
    pages = iter([{"ret": "2001", "mess": "参数错误"},
                  {"ret": 0, "list": [{"TaskID": 1}, {"TaskID": 2}]},
                  {"ret": 0, "list": [{"TaskID": 3}]}])
    session.routes[common.TASK_LIST_URL] = lambda *_: FakeResponse(json_data=next(pages))
    tasks = common.fetch_tasks(session, "C", "U", "K", page_size=2, max_pages=2)
    assert [row["taskid"] for row in tasks] == ["1", "2", "3"]
    assert [kw["params"]["pi"] for _, _, _, kw in session.request_details] == [0, 1, 2]


def test_real_parameter_error_still_surfaces():
    session = FakeSession()
    session.routes[common.TASK_LIST_URL] = FakeResponse(json_data={"ret": 2001, "mess": "参数错误"})
    with pytest.raises(common.WelearnError, match="2001"):
        common.fetch_tasks(session, "C", "U", "K")
    assert len(session.requests) == 2



def test_null_ids_do_not_override_concrete_values():
    session = FakeSession()
    session.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
        text='var course={"uid":null,"classid":"undefined"};'
             'var init={"classid":"0"};'
             'var url="/ajax/task.aspx?action=gettasklist&amp;uid=77&amp;classid=C-15";')
    assert common.get_course_ids(session, "1") == ("77", "C-15")


def test_fetch_tasks_skips_when_classid_is_zero_and_logs_diag_on_2001():
    session = FakeSession()
    logs = []
    assert common.fetch_tasks(session, "10", "77", "0", on_log=logs.append) == []
    assert len(session.requests) == 0
    assert any("classid=0" in m for m in logs)

    session2 = FakeSession()
    session2.routes[common.TASK_LIST_URL] = FakeResponse(json_data={"ret": 2001, "mess": "参数错误"})
    with pytest.raises(common.WelearnError, match=r"cid=10, uid=77, classid=88"):
        common.fetch_tasks(session2, "10", "77", "88")


def test_malformed_unit_and_section_do_not_look_like_success(monkeypatch):
    task = build_course(monkeypatch, [0])
    task.session.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = (
        lambda url, _: FakeResponse(json_data={"info": None if "unitidx=2" in url else [{"iscomplete": 0}]})
    )
    result = task.run([3, 4], 90, 1)
    assert result["processed"] == 0 and len(result["plan_errors"]) == 2
    assert all(method == "GET" for method, _, _ in task.session.requests)


def test_get_course_ids_ignores_js_variable_redata_and_falls_back_to_2019():
    session = FakeSession()
    session.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
        text='<script>var uid=12279326; var reData={}; $.post("/x",{classid:reData});'
             'var s = "classid=" + reData; var real = {"classid":"770346"};</script>'
    )
    assert common.get_course_ids(session, "3616") == ("12279326", "770346")

    session2 = FakeSession()
    session2.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
        text='<script>var uid=12279326; $.post("/x",{classid:reData});</script>'
    )
    session2.routes["https://welearn.sflep.com/2019/student/course_info.aspx"] = FakeResponse(
        text='<script>var info={"uid":12279326,"classid":"881122"};</script>'
    )
    assert common.get_course_ids(session2, "3616") == ("12279326", "881122")

    session3 = FakeSession()
    logs = []
    assert common.fetch_tasks(session3, "3616", "12279326", "reData", on_log=logs.append) == []
    assert len(session3.requests) == 0
    assert any("reData" in m for m in logs)

