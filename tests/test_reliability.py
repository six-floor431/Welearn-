"""网络和本地存储的失败路径，任何请求均仅使用 FakeSession。"""
import json
from pathlib import Path

import pytest

import behavior
import welearn_common as common
import welearn_task_handlers as handlers
from ai_assistant import AIAssistantConfig
from behavior import TaskController, HumanBehaviorConfig
from tests.fakes import FakeResponse, FakeSession
from tests.test_welearn_accuracy import make_task as accuracy_task
from tests.test_welearn_time import make_task as time_task
from welearn_homework import HomeworkTask


@pytest.mark.parametrize("text,status,ok", [
    ('{"ret":0}', 200, True), ('\ufeff{"ret":"0"}', 200, True),
    ('{"ret":false}', 200, False), ('{"ret":0,"success":false}', 200, False),
    ('{"ret":0}', 500, False), ('{"ret":0}', 302, False),
    ('{"data":{"ret":0}}', 200, False), ('{"ret":0', 200, False),
    ('<body>参数错误</body>', 200, False), ('', 204, True),
])
def test_server_acknowledgement(text, status, ok):
    assert common.response_ret_ok(FakeResponse(text=text, status_code=status), allow_empty=True) is ok


@pytest.mark.parametrize("data", [{"ret": 1}, {"ret": False}, {"success": "false"}, {"code": 503}, {"msg": "ERROR"}])
def test_rejected_forms(data):
    assert not handlers._check_submit_response(FakeResponse(json_data=data))[0]


def test_network_loss_never_replays_an_uncertain_post():
    fake = FakeSession()
    def fail(*_):
        raise ConnectionError("disconnected")
    fake.routes[common.AJAX_SCO_URL] = fail
    with pytest.raises(common.WelearnError, match="结果未确认"):
        common.request_with_retry(fake, "POST", common.AJAX_SCO_URL)
    assert len(fake.requests) == 1


def test_redirect_does_not_forward_body_or_private_headers():
    fake = FakeSession()
    site = "https://example.invalid/"
    fake.routes[common.AJAX_SCO_URL] = FakeResponse(status_code=307, headers={"Location": site})
    session = common.ThreadSafeSession(fake)
    with pytest.raises(common.WelearnError, match="转发"):
        session.post(common.AJAX_SCO_URL, data={"body": "draft"})
    assert len(fake.requests) == 1
    fake.routes[site] = FakeResponse(text="OK")
    session.get(common.AJAX_SCO_URL, headers={"Referer": "private", "Cookie": "private"})
    assert fake.request_details[-1][3]["headers"] == {}


@pytest.mark.parametrize("url", ["file:///C:/temp", "https://welearn.sflep.com.example.invalid/",
                                  "https://example.invalid/?q=welearn.sflep.com", "https://welearn.sflep.com@example.invalid/"])
def test_external_form_cannot_receive_materials(url):
    session = FakeSession()
    assert not common.is_welearn_url(url)
    assert not handlers.submit_parsed_form(session, {"action": url}, {"body": "draft"})[0]
    assert not session.requests


def test_text_only_session_expiry_stops_and_does_not_report_full_progress():
    events = []
    fake = FakeSession()
    fake.routes[common.AJAX_SCO_URL] = FakeResponse(text='\ufeff{"ret":1002}')
    task = accuracy_task(fake, [{"id": 1}, {"id": 2}])
    task.controller.on_progress = events.append
    result = task.run(1, 90)
    assert result["processed"] == result["way2_failed"] == 1
    assert events[-1].completed_count == 1 and events[-1].total_count == 2
    assert all(data["scoid"] == 1 for _, _, data in fake.requests if data)


def test_second_stage_disconnect_does_not_double_count_first_stage():
    fake = FakeSession()
    def reply(_, data):
        if data["action"] == "savescoinfo160928":
            raise ConnectionError("interrupted")
        return FakeResponse(text='{"ret":0}')
    fake.routes[common.AJAX_SCO_URL] = reply
    result = accuracy_task(fake, [{"id": 1}]).run(1, 90)
    assert result["way1_succeed"] == 1 and result["way1_failed"] == 0
    assert result["processed"] == result["way2_failed"] == 1


def test_no_time_save_after_invalid_record():
    fake = FakeSession()
    fake.routes[common.AJAX_SCO_URL] = FakeResponse(json_data={"ret": 1, "comment": "invalid"})
    result = time_task(fake, [{"id": 1}]).run(1, 1)
    assert result["failed"] == 1
    assert [d["action"] for _, _, d in fake.requests if d] == ["getscoinfo_v7"]


def test_reordered_course_cancels_selected_section():
    fake = FakeSession()
    task = accuracy_task(fake, [{"id": "new"}])
    task.units[0]["_expected_sections"] = {1: "old"}
    result = task.run([1], 90, {1: [1]})
    assert result["plan_errors"] and not any(method == "POST" for method, _, _ in fake.requests)


def test_multiple_tables_keep_all_homework_rows():
    rows = "".join(f"""<tbody><tr><td><a onclick="StartSCO('{i}')">Book</a></td></tr></tbody>""" for i in [1, 2, 1])
    assert [row["id"] for row in common.parse_task_items_html(rows)] == ["1", "2"]


def test_no_expansion_when_selected_homework_items_disappear():
    fake = FakeSession()
    task = HomeworkTask("u", "p", session=fake, on_log=lambda _: None)
    result = task.run([{"taskid": "t", "category": "writing", "title": "old"}],
                      selected_items_map={"t": ["missing"]}, cached_items={"t": []})
    assert result["unsupported_tasks"] == ["old"]
    assert not fake.requests


def test_captcha_breaks_batch_and_never_claims_already_complete():
    fake = FakeSession()
    fake.routes[common.TEST_URL] = FakeResponse(text="<body>人脸识别</body>")
    log = []
    task = HomeworkTask("u", "p", session=fake, on_log=log.append,
                        behavior=HumanBehaviorConfig.zero_delay_for_test())
    rows = [{"taskid": str(i), "category": "exam", "items": []} for i in (1, 2)]
    res = task.run(rows)
    assert res["captcha_blocked"] and res["skip_reasons"] == {"需要手动验证": 1}
    assert len(fake.requests) == 1
    assert not any("均处于已完成" in line for line in log)


def test_missing_custom_file_is_never_replaced(tmp_path):
    fake = FakeSession()
    task = HomeworkTask("u", "p", session=fake, on_log=lambda _: None)
    result = task.run([{"taskid": "2", "category": "attachment", "items": []}],
                      materials={"file_path": str(tmp_path / "missing.docx")})
    assert result["failed"] == 1 and not result["draft_paths"]
    assert not fake.requests


def test_drafts_unique_and_stay_local(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    paths = [Path(handlers._save_draft_text("../xx", "test", ".txt", str(i))) for i in range(2)]
    assert paths[0] != paths[1] and paths[0].parent == tmp_path / "WelearnJiefangHelper" / "task_drafts"
    assert [p.read_text("utf-8") for p in paths] == ["0", "1"]


def test_quota_clock_excludes_pause(monkeypatch):
    t = [10.]
    monkeypatch.setattr(behavior.time, "monotonic", lambda: t[0])
    ctrl = TaskController()
    t[0] += 2
    ctrl.pause()
    t[0] += 100
    ctrl.pause()
    assert ctrl.elapsed_total() == 2
    ctrl.resume()
    t[0] += 3
    assert ctrl.elapsed_total() == 5
    ctrl.reset_for_run()
    assert ctrl.elapsed_total() == 0


@pytest.mark.parametrize("value", ["inf", float("nan"), "00:inf", "1e999"])
def test_corrupt_times_are_not_fatal(value):
    assert behavior.parse_cmi_seconds(value) == 0


def test_invalid_settings_keep_safe_defaults():
    settings = behavior.AppSettings.from_dict({"behavior": {"preset": [], "skip_completed": "false"},
                                                "remember_username": "false", "last_username": "alice"})
    assert settings.last_username == "" and settings.behavior.preset == "steady"
    cfg = AIAssistantConfig.from_dict({"timeout_seconds": "no", "auto_submit_exam": "false"})
    assert cfg.timeout_seconds == 45 and not cfg.auto_submit_exam


def test_history_newest_first_and_corruption(tmp_path):
    path = tmp_path / "history.json"
    path.write_text(json.dumps([None, "bad"] + [{"course": i, "failed": "?"} for i in range(250)]))
    rows = behavior.load_history(path)
    assert [r["course"] for r in rows] == list(range(200))
    assert rows[0]["failed"] == 0
    path.write_text("broken")
    behavior.append_history({"course": "new"}, path)
    assert behavior.load_history(path) == [{"course": "new"}]
    assert next(tmp_path.glob("history.invalid-*.json")).read_text() == "broken"


def test_interrupted_settings_replace_preserves_original(tmp_path, monkeypatch):
    file = tmp_path / "settings.json"
    file.write_text("original")
    def fail(*_):
        raise PermissionError("locked")
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(PermissionError):
        behavior.save_settings(behavior.AppSettings(), file)
    assert file.read_text() == "original" and list(tmp_path.iterdir()) == [file]



@pytest.mark.parametrize("text", ["", "<html>请检查表单</html>", "not successfully submitted: 提交失败"])
def test_unconfirmed_submit_is_not_success(text):
    assert not handlers._check_submit_response(FakeResponse(text=text))[0]
    assert not common.response_ret_ok(FakeResponse(text=text), allow_empty=True)


def test_provided_attachment_never_replaced_with_a_text_only_post(tmp_path):
    fake = FakeSession()
    local = tmp_path / "task.txt"
    local.write_text("my document")
    fake.routes[common.TASK_HOMEWORK_URL] = FakeResponse(text='<form><textarea name="note"></textarea></form>')
    task = HomeworkTask("u", "p", session=fake, on_log=lambda _: None, behavior=HumanBehaviorConfig.zero_delay_for_test())
    result = task.run([{"taskid": "12", "category": "attachment", "items": []}],
                      materials={"file_path": str(local)})
    assert not result["succeed"] and not any(r[0] == "POST" for r in fake.requests)


def test_speech_failure_never_uploads_placeholder(monkeypatch):
    fake = FakeSession()
    fake.routes[common.TASK_NORMAL_URL] = FakeResponse(text='<form><input type="file" name="audio"></form>')
    monkeypatch.setattr(handlers, "synthesize_english_wav", lambda _: (b"test", 2, "标准 PCM 音频兜底"))
    task = HomeworkTask("u", "p", session=fake, on_log=lambda _: None, behavior=HumanBehaviorConfig.zero_delay_for_test())
    res = task.run([{"taskid": "3", "category": "oral", "items": []}], materials={"text": "test"})
    assert res["failed"] == 1 and "语音合成失败" in res["errors"][0]
    assert not any(r[0] == "POST" for r in fake.requests)

