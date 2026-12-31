import json

from behavior import HumanBehaviorConfig, TaskController
from tests.fakes import FakeResponse, FakeSession
import welearn_combo


def test_combo_studies_then_submits_synced_completion():
    fake = FakeSession()
    cmi = {
        "score": {"scaled": ""},
        "completion_status": "not_attempted",
        "progress_measure": "0",
        "total_time": "10",
        "session_time": "0",
    }

    def sco_handler(_url, data):
        action = data.get("action")
        if action == "getscoinfo_v7":
            return FakeResponse(json_data={"comment": json.dumps({"cmi": cmi})})
        return FakeResponse(text='{"ret":0}')

    fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = sco_handler
    fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
        json_data={
            "info": [
                {"id": 77, "location": "U1 > Combo", "learntime": 10, "isvisible": "true", "iscomplete": "未完成"}
            ]
        }
    )

    beh = HumanBehaviorConfig.zero_delay_for_test()
    ctrl = TaskController(tick_seconds=0.02)
    task = welearn_combo.ComboTask("u", "p", on_log=lambda m: None, session=fake, behavior=beh, controller=ctrl)
    task.cid, task.uid, task.classid = "C1", "U1", "K1"
    task.units = [{"unitname": "U1", "name": "Unit One"}]

    result = task.run([1], accuracy_param=(88, 96), time_param=1)
    assert result["way1_succeed"] == 1
    assert result["way2_succeed"] == 1
    assert result["learned_seconds"] >= 1

    actions = [r[2]["action"] for r in fake.requests if r[1] == "https://welearn.sflep.com/Ajax/SCO.aspx"]
    assert actions.index("keepsco_with_getticket_with_updatecmitime") < actions.index("setscoinfo")
    assert actions.index("setscoinfo") < actions.index("savescoinfo160928")
    assert "scoAddr" in actions

    set_post = [r[2] for r in fake.requests if r[2] and r[2].get("action") == "setscoinfo"][0]
    submitted = json.loads(set_post["data"].replace("[INTERACTIONINFO]", ""))["cmi"]
    assert int(submitted["session_time"]) >= 1
    assert submitted["score"]["raw"] == submitted["score"]["scaled"]
    assert 88 <= int(submitted["score"]["scaled"]) <= 96
    assert "interactions_filled" in result and "interactions_empty" in result
