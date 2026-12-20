"""全类型扩展老师作业(试卷/写作/口语/讨论/附件/外链)、AI 助答、离线素材与 SCORM 交互解析测试。"""
import io
import json
import wave
import zipfile

import pytest

from ai_assistant import (
    AIAssistant,
    AIAssistantConfig,
    build_docx_bytes,
    synthesize_english_wav,
)
from behavior import AppSettings, HumanBehaviorConfig, TaskController
from tests.fakes import FakeResponse, FakeSession
import welearn_common
import welearn_homework
import welearn_task_handlers


class TestTaskClassificationAndScoInteractions:
    def test_classify_all_seven_categories_and_entry_urls(self):
        cases = [
            ("StartTaskSco(10);", "作业", "Unit 1", "sco", "TaskSco.aspx?taskid=10"),
            ("/test/SchoolTest.aspx?schooltestid=1330", "测验", "期中考试", "exam", "SchoolTest.aspx?schooltestid=1330"),
            ("/test/Test.aspx?testId=200", "测试", "Quiz 1", "exam", "Test.aspx?testId=200"),
            ("StartTaskWriting(301)", "写作", "Unit 3 Essay", "writing", "TaskWriting.aspx?taskid=301"),
            ("StartTaskHomework(401)", "作业", "实验报告附件上传", "attachment", "TaskHomework.aspx?taskid=401"),
            ("StartTaskNormal(501)", "讨论", "Unit 4 Topic Discussion", "discuss", "TaskNormal.aspx?taskid=501"),
            ("StartTaskNormal(601)", "口语", "Unit 5 Oral Recording", "oral", "TaskNormal.aspx?taskid=601"),
            ("https://example.edu/survey/99", "外链", "课前调查问卷", "external", "https://example.edu/survey/99"),
        ]
        for href, kind, title, exp_cat, exp_url_sub in cases:
            row = {"TaskHref": href, "TaskTypeName": kind, "TaskName": title, "Status": "未完成"}
            norm = welearn_common._normalize_task_row(row, cid="55")
            assert norm is not None
            assert norm["category"] == exp_cat
            assert exp_url_sub.lower() in norm["entry_url"].lower()

    def test_parse_sco_questions_and_generate_interactions(self):
        classic_html = (
            '<et-blank g>apple</et-blank>'
            '<et-blank g notscored>note</et-blank>'
            '<et-tof key="t"></et-tof>'
            '<et-choice key="C"></et-choice>'
            '<et-select key="B"></et-select>'
        )
        qs = welearn_common.parse_sco_questions_html(classic_html)
        assert len(qs) == 5
        inter_json, inter_info = welearn_common.generate_sco_interactions(qs, crate=100)
        assert len(inter_json) == 5
        assert all(o["result"] in ("correct", "neutral") for o in inter_json)
        assert "apple" in inter_info

        ai_html = '<input data-solution="hello/hi" /><li data-solution="">Option A</li>'
        qs2 = welearn_common.parse_sco_questions_html(ai_html)
        assert [q["answer"] for q in qs2] == ["hello", "Option A"]

    def test_offline_docx_and_wav_builders(self):
        docx = build_docx_bytes("Unit 2 Essay", "First paragraph.\n\nSecond paragraph with <tags> & symbols.")
        with zipfile.ZipFile(io.BytesIO(docx), "r") as zf:
            names = set(zf.namelist())
            assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= names
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "Unit 2 Essay" in doc_xml
            assert "&lt;tags&gt; &amp; symbols." in doc_xml

        wav_bytes, dur, engine = synthesize_english_wav("Hello world, this is a test.", use_system_tts=False)
        assert dur >= 1.5
        assert "PCM" in engine
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getframerate() == 16000
            assert wf.getnframes() > 0

    def test_ai_api_key_never_persisted(self):
        cfg = AIAssistantConfig(enabled=True, provider="deepseek", api_key="sk-secret-do-not-save", model="deepseek-chat")
        safe = cfg.to_safe_dict()
        assert "api_key" not in safe
        settings = AppSettings(ai_assistant={**safe, "api_key": "sk-leak"})
        dumped = settings.to_dict()
        assert "api_key" not in dumped["ai_assistant"]
        loaded = AppSettings.from_dict({"ai_assistant": {"enabled": True, "api_key": "sk-leak"}})
        assert "api_key" not in loaded.ai_assistant


class TestExtendedHomeworkExecution:
    def _make_task(self, fake, ai_cfg=None, logs=None):
        beh = HumanBehaviorConfig.zero_delay_for_test()
        ctrl = TaskController(tick_seconds=0.02)
        hw = welearn_homework.HomeworkTask(
            "u",
            "p",
            on_log=(logs.append if logs is not None else (lambda _m: None)),
            session=fake,
            behavior=beh,
            controller=ctrl,
            ai_config=ai_cfg,
        )
        hw.cid, hw.uid, hw.classid = "5500", "U1", "CL1"
        return hw

    def test_exam_task_parses_questions_uses_solution_and_submits(self, monkeypatch, tmp_path):
        monkeypatch.setenv("APPDATA", str(tmp_path))
        exam_html = """
        <html><body>
          <form method="POST" action="/test/TestSubmit.aspx">
            <input type="hidden" name="__VIEWSTATE" value="VS123" />
            <div class="question">
              <span id="question_1">1. Choose the right word:</span>
              <label><input type="radio" name="q1" value="A" /> apple</label>
              <label><input type="radio" name="q1" value="B" data-solution="B" /> banana</label>
            </div>
            <div class="question">
              <span id="question_2">2. Fill blank:</span>
              <input type="text" name="q2" data-solution="freedom/liberty" />
            </div>
            <button type="submit" name="btnSubmit" value="交卷">交卷</button>
          </form>
        </body></html>
        """
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/test/Test.aspx"] = FakeResponse(text=exam_html)
        fake.routes["https://welearn.sflep.com/test/TestSubmit.aspx"] = FakeResponse(json_data={"ret": 0}, text='{"ret":0}')

        hw = self._make_task(fake, ai_cfg=AIAssistantConfig(auto_submit_exam=True))
        selected = [{
            "taskid": "200",
            "cid": "5500",
            "title": "Unit 1 随堂测试",
            "category": "exam",
            "entry_url": "https://welearn.sflep.com/test/Test.aspx?testId=200",
            "completed": False,
        }]
        res = hw.run(selected, sub_mode="accuracy", cached_items={"200": []})
        assert res["extended_succeed"] == 1
        assert res["way2_succeed"] == 1
        assert len(res["draft_paths"]) == 1

        posts = [r for r in fake.requests if r[0] == "POST" and "TestSubmit.aspx" in r[1]]
        assert len(posts) == 1
        assert posts[0][2]["__VIEWSTATE"] == "VS123"
        assert posts[0][2]["q1"] == "B"
        assert posts[0][2]["q2"] == "freedom"

    def test_exam_task_blocks_on_captcha_or_proctor(self, monkeypatch, tmp_path):
        monkeypatch.setenv("APPDATA", str(tmp_path))
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/test/SchoolTest.aspx"] = FakeResponse(
            text="<html><body><div>本场考试启用防切屏与人脸识别核验，请开启摄像头</div></body></html>"
        )
        logs = []
        hw = self._make_task(fake, logs=logs)
        selected = [{
            "taskid": "999",
            "cid": "5500",
            "title": "期末监考卷",
            "category": "exam",
            "entry_url": "https://welearn.sflep.com/test/SchoolTest.aspx?schooltestid=999",
            "completed": False,
        }]
        res = hw.run(selected, sub_mode="accuracy", cached_items={"999": []})
        assert res["extended_succeed"] == 0
        assert res["skipped"] == 1
        assert len(res["captcha_blocked"]) == 1
        assert any("人脸识别" in m or "防切屏" in m for m in logs)

    def test_writing_discuss_attachment_oral_external_end_to_end(self, monkeypatch, tmp_path):
        monkeypatch.setenv("APPDATA", str(tmp_path))
        # 避免 CI/测试慢调用系统 TTS，用快速合法 PCM 音频验证端到端上传链路
        monkeypatch.setattr(
            welearn_task_handlers,
            "synthesize_english_wav",
            lambda txt: synthesize_english_wav(txt, use_system_tts=False),
        )

        writing_html = """
        <form method="POST" action="/student/TaskWriting.aspx?taskid=301">
          <p>Write an essay of at least 150 words about AI education.</p>
          <input type="hidden" name="taskid" value="301" />
          <textarea name="essayContent"></textarea>
          <input type="submit" name="btnSave" value="提交作文" />
        </form>
        """
        discuss_html = """
        <div class="topic-reply">I think teamwork matters a lot in language learning.</div>
        <form method="POST" action="/student/TaskNormal.aspx?taskid=501">
          <input type="number" name="peer_score" />
          <textarea name="replyBody"></textarea>
          <button type="submit" name="btnPost" value="发布">发布</button>
        </form>
        """
        attach_html = """
        <form method="POST" action="/student/TaskHomework.aspx?taskid=401" enctype="multipart/form-data">
          <input type="hidden" name="taskid" value="401" />
          <input type="file" name="hwFile" accept=".docx,.pdf" />
          <textarea name="remark"></textarea>
          <input type="submit" name="btnUpload" value="提交作业" />
        </form>
        """
        oral_html = """
        <form method="POST" action="/student/TaskNormal.aspx?taskid=601" enctype="multipart/form-data">
          <p>Read aloud: Practice makes perfect in spoken English communication.</p>
          <input type="file" name="audioFile" accept=".wav,.mp3" />
          <button type="submit" name="btnUploadAudio" value="上传录音">上传录音</button>
        </form>
        """
        external_html = "<html><body><h1>Reading Article</h1><p>External course reading material.</p></body></html>"

        fake = FakeSession()
        def route_handler(url, data):
            if "taskid=301" in url:
                return FakeResponse(text='{"ret":0}') if data is not None else FakeResponse(text=writing_html)
            if "taskid=501" in url:
                return FakeResponse(text='{"ret":0}') if data is not None else FakeResponse(text=discuss_html)
            if "taskid=401" in url:
                return FakeResponse(text='{"ret":0}') if data is not None else FakeResponse(text=attach_html)
            if "taskid=601" in url:
                return FakeResponse(text='{"ret":0}') if data is not None else FakeResponse(text=oral_html)
            return FakeResponse(text=external_html)

        fake.routes["https://welearn.sflep.com/student/"] = route_handler
        fake.routes["https://reading.example.org/"] = FakeResponse(text=external_html)

        hw = self._make_task(fake, ai_cfg=AIAssistantConfig(auto_generate_assets=True))
        selected = [
            {"taskid": "301", "cid": "5500", "title": "Unit 3 Writing", "category": "writing",
             "entry_url": "https://welearn.sflep.com/student/TaskWriting.aspx?taskid=301", "completed": False},
            {"taskid": "501", "cid": "5500", "title": "Unit 4 Discussion", "category": "discuss",
             "entry_url": "https://welearn.sflep.com/student/TaskNormal.aspx?taskid=501", "completed": False},
            {"taskid": "401", "cid": "5500", "title": "Unit 4 Report Upload", "category": "attachment",
             "entry_url": "https://welearn.sflep.com/student/TaskHomework.aspx?taskid=401", "completed": False},
            {"taskid": "601", "cid": "5500", "title": "Unit 5 Read Aloud", "category": "oral",
             "entry_url": "https://welearn.sflep.com/student/TaskNormal.aspx?taskid=601", "completed": False},
            {"taskid": "701", "cid": "5500", "title": "External Reading", "category": "external",
             "entry_url": "https://reading.example.org/article/1", "completed": False},
        ]
        cached = {t["taskid"]: [] for t in selected}

        res = hw.run(selected, sub_mode="accuracy", cached_items=cached)
        assert res["extended_succeed"] == 5
        assert res["extended_failed"] == 0
        assert len(res["draft_paths"]) == 4  # 写作.txt + 讨论.txt + 自动生成.docx + 语音.wav

        # 验证写作 POST 包含正文
        w_post = [r for r in fake.requests if r[0] == "POST" and "taskid=301" in r[1]][0]
        assert len(w_post[2]["essayContent"]) > 50

        # 验证讨论互评 POST 含高分数字与回复内容
        d_post = [r for r in fake.requests if r[0] == "POST" and "taskid=501" in r[1]][0]
        assert 88 <= int(d_post[2]["peer_score"]) <= 96
        assert len(d_post[2]["replyBody"]) > 20

        # 验证附件上传 POST 为合法 multipart 且内含 .docx PK 头
        a_post = [r for r in fake.requests if r[0] == "POST" and "taskid=401" in r[1]][0]
        assert isinstance(a_post[2], bytes)
        assert b'name="hwFile"' in a_post[2]
        assert b".docx" in a_post[2]
        assert b"PK\x03\x04" in a_post[2]

        # 验证口语音频上传 POST 为合法 multipart 且内含 RIFF WAVE 头
        o_post = [r for r in fake.requests if r[0] == "POST" and "taskid=601" in r[1]][0]
        assert isinstance(o_post[2], bytes)
        assert b'name="audioFile"' in o_post[2]
        assert b"RIFF" in o_post[2] and b"WAVE" in o_post[2]

    def test_ai_exam_solver_and_draft_only_mode(self, monkeypatch, tmp_path):
        monkeypatch.setenv("APPDATA", str(tmp_path))

        class _MockHTTPResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": '```json\n{"q1": "C", "q2": "resilience"}\n```'}}]
                }).encode("utf-8")

        monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=45: _MockHTTPResp())

        exam_html = """
        <form method="POST" action="/test/TestSubmit.aspx">
          <div class="question">
            <p>1. Which word fits best?</p>
            <label><input type="radio" name="q1" value="A" /> A. cat</label>
            <label><input type="radio" name="q1" value="C" /> C. courage</label>
          </div>
          <div class="question">
            <p>2. Fill in the noun:</p>
            <input type="text" name="q2" />
          </div>
          <button type="submit" name="btnSubmit" value="交卷">交卷</button>
        </form>
        """
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/test/Test.aspx"] = FakeResponse(text=exam_html)

        ai_cfg = AIAssistantConfig(
            enabled=True,
            provider="deepseek",
            base_url="https://api.deepseek.com/v1",
            api_key="sk-test-only",
            model="deepseek-chat",
            auto_submit_exam=False,
        )
        hw = self._make_task(fake, ai_cfg=ai_cfg)
        selected = [{
            "taskid": "205",
            "cid": "5500",
            "title": "AI 助答草稿测试卷",
            "category": "exam",
            "entry_url": "https://welearn.sflep.com/test/Test.aspx?testId=205",
            "completed": False,
        }]
        res = hw.run(selected, sub_mode="accuracy", cached_items={"205": []})
        assert res["extended_succeed"] == 1
        assert len(res["draft_paths"]) == 1
        # auto_submit_exam=False 时绝不发起交卷 POST
        assert not any(r[0] == "POST" for r in fake.requests)
        saved = json.loads(open(res["draft_paths"][0], encoding="utf-8").read())
        assert saved["answers"] == {"q1": "C", "q2": "resilience"}
