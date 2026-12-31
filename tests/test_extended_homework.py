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

        # 覆盖属性答案、大小写判断、子选项 correct、data-answer 与内嵌 JSON 题库
        ext_html = (
            '<et-blank key="world"></et-blank>'
            '<et-blank answer="peace" />'
            '<et-tof answer="false"></et-tof>'
            '<et-input data-answer="summary"></et-input>'
            '<et-choice><et-option key="A">a</et-option><et-option key="C" iscorrect="true">c</et-option></et-choice>'
        )
        qs3 = welearn_common.parse_sco_questions_html(ext_html)
        assert len(qs3) == 5
        assert [q["type"] for q in qs3] == ["fill-in", "fill-in", "true-false", "fill-in", "choice"]
        assert [q["answer"] for q in qs3] == ["world", "peace", "f", "summary", "C"]

        json_html = '<script type="application/json">[{"type":"choice","correctAnswer":"D"},{"type":"tof","answer":true}]</script>'
        qs4 = welearn_common.parse_sco_questions_html(json_html)
        assert qs4 == [
            {"type": "choice", "answer": "D", "scored": True},
            {"type": "true-false", "answer": "t", "scored": True},
        ]

    def test_read_sco_state_splits_interaction_info_suffix_and_fallback_template_urls(self):
        raw_comment = (
            json.dumps({
                "cmi": {"completion_status": "completed", "suspend_data": "S1", "interactions": [{"id": "i0"}]},
                "adl": {"data": []},
                "cci": {"retry_count": "1"},
            })
            + "[INTERACTIONINFO]0[]false[]false[]apple[]correct"
        )
        resp = FakeResponse(json_data={"ret": 0, "comment": raw_comment})
        cmi, adl, cci, inter_info = welearn_common.read_sco_state(resp)
        assert cmi["suspend_data"] == "S1"
        assert cci["retry_count"] == "1"
        assert inter_info == "0[]false[]false[]apple[]correct"

        fake = FakeSession()
        fake.routes[welearn_common.AJAX_SCO_URL] = FakeResponse(
            json_data={"ret": 0, "data": {"addr": "//course.sflep.com/newbook/index.html#/3/3-2b|meta"}}
        )
        fake.routes["https://course.sflep.com/newbook/data/3/3-2b.html"] = FakeResponse(status_code=404, text="not found")
        fake.routes["https://course.sflep.com/newbook/content/3/3-2b.html"] = FakeResponse(
            status_code=200, text='<et-blank>harmony</et-blank>'
        )
        inter_json, info_txt = welearn_common.fetch_sco_interactions(fake, "55", "S99", 100)
        assert len(inter_json) == 1
        assert inter_json[0]["student_response"] == "harmony"
        assert "harmony" in info_txt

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
            lambda txt: (*synthesize_english_wav(txt, use_system_tts=False)[:2], "测试模拟语音"),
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
        assert res["extended_succeed"] == 0
        assert res["draft_only"] == 1
        assert res["way2_succeed"] == 0
        assert len(res["draft_paths"]) == 1
        # auto_submit_exam=False 时绝不发起交卷 POST
        assert not any(r[0] == "POST" for r in fake.requests)
        saved = json.loads(open(res["draft_paths"][0], encoding="utf-8").read())
        assert saved["answers"] == {"q1": "C", "q2": "resilience"}


class TestV115AnswerExtractionAndIntegrity:
    def test_rejects_falsy_correct_attrs_and_keeps_hybrid_dom_order(self):
        html = (
            '<et-choice>'
            '  <et-option key="A" correct="false">wrong A</et-option>'
            '  <et-option key="B" iscorrect="0">wrong B</et-option>'
            '  <et-option key="C" data-correct="true">right C</et-option>'
            '</et-choice>'
            '<input data-solution="false" />'
            '<input data-solution="bridge" />'
            '<et-blank>river</et-blank>'
            '<ul><li data-solution="false">bad</li><li data-correct="true" key="D">good D</li></ul>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert [q["answer"] for q in qs] == ["C", "bridge", "river", "D"]
        assert qs[0]["options"] == ["A", "B", "C"]

    def test_inline_script_json_questions_and_fill_variants_and_wrong_choice(self):
        script_html = (
            '<script>'
            'var exerciseData = ['
            '  {"type":"choice","correctAnswer":"B","options":["A","B","C"]},'
            '  {"type":"blank","answer":"go / went"}'
            '];'
            '</script>'
        )
        qs = welearn_common.parse_sco_questions_html(script_html)
        assert len(qs) == 2
        assert qs[0]["answer"] == "B"
        assert qs[1]["answer"] == "go / went"

        # 备选答案取首项，但保留 his/her 与 1/2 这类斜杠表达
        assert welearn_common._first_fill_variant("go / went") == "go"
        assert welearn_common._first_fill_variant("colour|color") == "colour"
        assert welearn_common._first_fill_variant("his/her") == "his/her"
        assert welearn_common._first_fill_variant("1/2") == "1/2"

        # 错误选项优先从真实备选项中挑选并保留大小写/数字风格
        assert welearn_common._pick_wrong_choice("A", ["A", "C", "D"]) == "C"
        assert welearn_common._pick_wrong_choice("1") == "2"
        assert welearn_common._pick_wrong_choice("a") == "b"

        inter_json, _info = welearn_common.generate_sco_interactions(
            [{"type": "fill-in", "answer": "go / went", "scored": True}],
            crate=100,
        )
        assert inter_json[0]["student_response"] == "go"
        assert inter_json[0]["correct_responses"] == [{"pattern": "go / went"}]

    def test_sco_addr_unescape_and_non_numeric_template_candidates(self):
        url = welearn_common._extract_sco_addr_url({
            "data": {"addr": r"https:\/\/course.sflep.com\/book\/index.html#\/unit1\/u1_1.html?v=1&amp;x=2|meta"}
        })
        assert url == "https://course.sflep.com/book/index.html#/unit1/u1_1.html?v=1&x=2"
        cands = welearn_common._candidate_sco_template_urls(url)
        assert "https://course.sflep.com/book/data/unit1/u1_1.html" in cands
        assert "https://course.sflep.com/book/content/unit1/u1_1.json" in cands

        single_cands = welearn_common._candidate_sco_template_urls("https://course.sflep.com/book/index.html#/intro")
        assert "https://course.sflep.com/book/data/intro.html" in single_cands
        assert "https://course.sflep.com/book/data/intro.json" in single_cands

    def test_exam_questions_boolean_solution_maps_to_control_value_and_ignores_false(self):
        html = """
        <div class="question">
          <p>1. Pick one:</p>
          <label><input type="radio" name="q1" value="optA" data-solution="false" /> A</label>
          <label><input type="radio" name="q1" value="optB" data-solution="true" /> B</label>
        </div>
        <div class="question">
          <p>2. Select one:</p>
          <select name="q2">
            <option value="">请选择</option>
            <option value="v1" data-correct="false">wrong</option>
            <option value="v2" correct>right</option>
          </select>
        </div>
        <div class="question">
          <p>3. Fill blank:</p>
          <input type="text" name="q3" data-answer="false" />
          <input type="text" name="q4" data-answer="clarity" />
        </div>
        """
        qs = welearn_task_handlers.extract_exam_questions(html)
        by_id = {q["qid"]: q for q in qs}
        assert by_id["q1"]["solution"] == "optB"
        assert by_id["q2"]["solution"] == "v2"
        assert by_id["q3"]["solution"] is None
        assert by_id["q4"]["solution"] == "clarity"

    def test_discuss_peer_review_skips_placeholder_option(self, monkeypatch, tmp_path):
        monkeypatch.setenv("APPDATA", str(tmp_path))
        discuss_html = """
        <form method="POST" action="/student/TaskNormal.aspx?taskid=510">
          <select name="peerRate">
            <option value="95">95</option>
            <option value="0">请选择</option>
          </select>
          <textarea name="replyBody"></textarea>
          <button type="submit" name="btnPost" value="发布">发布</button>
        </form>
        """
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/student/TaskNormal.aspx"] = (
            lambda _u, data: FakeResponse(text='{"ret":0}') if data is not None else FakeResponse(text=discuss_html)
        )
        beh = HumanBehaviorConfig.zero_delay_for_test()
        ctrl = TaskController(tick_seconds=0.02)
        hw = welearn_homework.HomeworkTask("u", "p", on_log=lambda _m: None, session=fake, behavior=beh, controller=ctrl)
        hw.cid, hw.uid, hw.classid = "5500", "U1", "CL1"
        res = hw.run(
            [{
                "taskid": "510",
                "cid": "5500",
                "title": "Unit 5 Discuss",
                "category": "discuss",
                "entry_url": "https://welearn.sflep.com/student/TaskNormal.aspx?taskid=510",
                "completed": False,
            }],
            sub_mode="accuracy",
            cached_items={"510": []},
        )
        assert res["extended_succeed"] == 1
        post = [r for r in fake.requests if r[0] == "POST" and "taskid=510" in r[1]][0]
        assert post[2]["peerRate"] == "95"

    def test_ajax_submit_hint_falls_back_to_query_action(self):
        html = '<script>$.post("/ajax/Essay.aspx?action=saveDraft", payload);</script>'
        hint = welearn_task_handlers.extract_ajax_submit_hint(html, "https://welearn.sflep.com/student/TaskWriting.aspx")
        assert hint == {
            "url": "https://welearn.sflep.com/ajax/Essay.aspx?action=saveDraft",
            "action": "saveDraft",
        }


class TestV116MultiTextbookAndAntiReject:
    def test_xml_and_nested_json_options_parsed_without_option_key_false_positive(self):
        xml_text = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<questions>'
            '  <question id="q1" type="choice">'
            '    <option key="A" correct="false">alpha</option>'
            '    <option key="B" correct="true">beta</option>'
            '  </question>'
            '  <question id="q2" type="blank" answer="horizon" />'
            '  <question id="q3" type="tof"><answer>false</answer></question>'
            '</questions>'
        )
        # XML <answer>false</answer> 作为假值过滤，因此此处验证前两题
        xqs = welearn_common.parse_sco_questions_html(xml_text)
        assert [(q["type"], q["answer"]) for q in xqs] == [
            ("choice", "B"),
            ("fill-in", "horizon"),
        ]
        assert xqs[0]["options"] == ["A", "B"]

        nested_json = json.dumps({
            "items": [
                {
                    "id": "j1",
                    "type": "single",
                    "options": [
                        {"key": "A", "text": "one", "isCorrect": False},
                        {"key": "B", "text": "two", "isCorrect": True},
                    ],
                },
                {
                    "id": "j2",
                    "type": "blank",
                    "answer": "signal",
                },
            ]
        })
        jqs = welearn_common.parse_sco_questions_html(nested_json)
        assert len(jqs) == 2
        assert jqs[0]["type"] == "choice" and jqs[0]["answer"] == "B"
        assert jqs[0]["options"] == ["A", "B"]
        assert jqs[1]["type"] == "fill-in" and jqs[1]["answer"] == "signal"

    def test_sco_addr_fallback_to_study_course_iframe_and_nested_json(self):
        fake = FakeSession()
        study_url = "https://welearn.sflep.com/student/StudyCourse.aspx?cid=900&sco=901"

        def sco_handler(_url, data):
            if data.get("action") == "scoAddr":
                return FakeResponse(json_data={"ret": 1, "msg": "not supported"})
            return FakeResponse(text='{"ret":0}')

        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = sco_handler
        fake.routes[study_url] = FakeResponse(
            status_code=200,
            text='<iframe src="//course.sflep.com/newbook/index.html#/u1/s1"></iframe>',
        )
        fake.routes["https://course.sflep.com/newbook/data/u1/s1_data.json"] = FakeResponse(
            status_code=200,
            text=json.dumps({"questions": [{"type": "blank", "answer": "compass"}]}),
        )
        logs = []
        inter_json, inter_info = welearn_common.fetch_sco_interactions(
            fake, "900", "901", crate=100, referer=study_url, on_log=logs.append
        )
        assert len(inter_json) == 1
        assert inter_json[0]["learner_response"] == "compass"
        assert "compass" in inter_info

    def test_entry_html_followup_extracts_json_question_file(self):
        fake = FakeSession()
        study_url = "https://welearn.sflep.com/student/StudyCourse.aspx?cid=902&sco=903"
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(
            json_data={"ret": 0, "scoUrl": "https://course.sflep.com/b2/entry.html"}
        )
        fake.routes["https://course.sflep.com/b2/entry.html"] = FakeResponse(
            status_code=200,
            text='<script>var cfg = { dataUrl: "./data/unit_data.json" };</script>',
        )
        fake.routes["https://course.sflep.com/b2/data/unit_data.json"] = FakeResponse(
            status_code=200,
            text=json.dumps({"questions": [{"type": "tof", "answer": "true"}]}),
        )
        inter_json, _info = welearn_common.fetch_sco_interactions(
            fake, "902", "903", crate=100, referer=study_url
        )
        assert len(inter_json) == 1
        assert inter_json[0]["type"] == "true-false"
        assert inter_json[0]["learner_response"] == "t"

    def test_submit_sco_info_fallback_strategies_and_readback_verification(self):
        import welearn_accuracy

        seen = []

        def reject_suffix(_data, headers):
            seen.append((_data["data"], _data["isend"], headers.get("Origin"), headers.get("X-Requested-With")))
            if "[INTERACTIONINFO]" in _data["data"]:
                return FakeResponse(json_data={"ret": 1, "msg": "bad suffix"})
            return FakeResponse(json_data={"ret": 0})

        payload = welearn_accuracy.build_sco_payload(
            crate=100,
            session_seconds=5,
            total_seconds=10,
            interactions=[{"id": "q1", "type": "fill-in", "student_response": "anchor", "learner_response": "anchor", "result": "correct", "weighting": "1"}],
            interaction_info="0[]false[]false[]anchor[]correct",
        )
        ok, strategy, detail = welearn_accuracy.submit_sco_info_with_fallback(
            reject_suffix,
            {"cid": "1", "scoid": "2", "uid": "3"},
            payload,
            {"Referer": "https://welearn.sflep.com/student/StudyCourse.aspx?cid=1&sco=2"},
            has_interactions=True,
            label="U1",
        )
        assert ok is True and strategy == "no_suffix" and detail == ""
        assert seen[0][2] == "https://welearn.sflep.com"
        assert seen[0][3] == "XMLHttpRequest"

        # 全部失败时绝不清空 interactions 伪造成功，且返回服务端原因
        always_fail = lambda _d, _h: FakeResponse(json_data={"ret": 2, "msg": "locked"})
        ok2, strategy2, detail2 = welearn_accuracy.submit_sco_info_with_fallback(
            always_fail, {"cid": "1", "scoid": "2", "uid": "3"}, payload, {"Referer": "https://welearn.sflep.com/"},
            has_interactions=True,
        )
        assert ok2 is False and strategy2 == "failed"
        assert "ret=2" in detail2 and "locked" in detail2

        # 写后回读发现服务器吞空 interactions 时必须如实告警并返回 False
        logs = []
        swallowed = lambda _d, _h: FakeResponse(json_data={
            "ret": 0,
            "comment": json.dumps({"cmi": {"completion_status": "completed", "interactions": []}}),
        })
        persisted = welearn_accuracy.verify_sco_interactions_persisted(
            swallowed, {"cid": "1", "scoid": "2", "uid": "3"}, {"Referer": "https://welearn.sflep.com/"},
            label="U1-swallowed", on_log=logs.append,
        )
        assert persisted is False
        assert any("未保留答题记录" in m for m in logs)


class TestV118ProtocolAndCoursewareCompatibility:
    def test_et_item_uuid_mobile_strip_matching_sort_multiblank_and_open_filter(self):
        html = (
            '<et-mobile-only><et-blank>dup_mobile</et-blank></et-mobile-only>'
            '<et-item uuid="abc-123">'
            '  <et-multi-blank><et-blank>c</et-blank><et-blank>e</et-blank></et-multi-blank>'
            '  <et-matching key="1-2,2-1"></et-matching>'
            '  <et-sort key="3,1,2"></et-sort>'
            '  <et-blank>Answers will vary.</et-blank>'
            '  <et-blank>signal</et-blank>'
            '</et-item>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert [(q["id"], q["type"], q["answer"]) for q in qs] == [
            ("uabc-123_0", "fill-in", "c,e"),
            ("uabc-123_1", "matching", "1-2,2-1"),
            ("uabc-123_2", "sequencing", "3,1,2"),
            ("uabc-123_4", "fill-in", "signal"),
        ]
        inter_json, info = welearn_common.generate_sco_interactions(qs, crate=100)
        assert [o["id"] for o in inter_json] == ["uabc-123_0", "uabc-123_1", "uabc-123_2", "uabc-123_4"]
        assert [o["type"] for o in inter_json] == ["fill-in", "matching", "sequencing", "fill-in"]
        from urllib.parse import unquote
        assert "1-2,2-1" in unquote(info) and "signal" in info

    def test_data_controltype_preserves_data_id_and_result_fallback(self):
        html = (
            '<div data-controltype="filling" data-id="u1_1_f1">'
            '  <input data-solution="nutritious" />'
            '</div>'
            '<div data-controltype="fillinglong" data-id="u1_1_f2">'
            '  <textarea></textarea>'
            '  <div data-itemtype="result">Sample translation</div>'
            '</div>'
            '<div data-controltype="choice" data-id="u1_2_tf1">'
            '  <ul data-itemtype="options">'
            '    <li data-solution="">True</li>'
            '    <li data-solution="false">False</li>'
            '  </ul>'
            '</div>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert [(q["id"], q["type"], q["answer"]) for q in qs] == [
            ("u1_1_f1", "fill-in", "nutritious"),
            ("u1_1_f2", "fill-in", "Sample translation"),
            ("u1_2_tf1", "choice", "True"),
        ]

    def test_sco_addr_falls_back_to_type_app_when_web_is_404_or_nosuchkey(self):
        fake = FakeSession()
        seen_types = []

        def sco_handler(_url, data):
            if data.get("action") == "scoAddr":
                seen_types.append(data.get("type"))
                if data.get("type") == "app":
                    return FakeResponse(json_data={"ret": 0, "addr": "https://appcourse.sflep.com/hash32/index.html#/1/1-2"})
                return FakeResponse(json_data={"ret": 0, "addr": "//centercourseware.sflep.com/broken book/index.html#/1/1-2"})
            return FakeResponse(text='{"ret":0}')

        fake.routes[welearn_common.AJAX_SCO_URL] = sco_handler
        fake.routes["https://centercourseware.sflep.com/broken%20book/"] = FakeResponse(status_code=404, text="<Error>NoSuchKey</Error>")
        fake.routes["https://appcourse.sflep.com/hash32/data/1/1-2.html"] = FakeResponse(
            status_code=200, text='<et-item uuid="app1"><et-blank>horizon</et-blank></et-item>'
        )
        logs = []
        inter_json, info = welearn_common.fetch_sco_interactions(fake, "2482", "S1", crate=100, on_log=logs.append)
        assert seen_types == [None, "app"]
        assert len(inter_json) == 1
        assert inter_json[0]["id"] == "uapp1_0"
        assert inter_json[0]["learner_response"] == "horizon"
        assert "horizon" in info

    def test_submit_protocol_tid_lowercase_isend_epoch_ms_and_auto_commit(self):
        import welearn_accuracy

        payload_str = welearn_accuracy.build_sco_payload(
            crate="90",
            session_seconds=12,
            total_seconds=30,
            interactions=[{"id": "u1_0", "type": "fill-in", "learner_response": "sky", "result": "correct", "weighting": "1"}],
            interaction_info="0[]false[]false[]sky[]correct",
        )
        root = json.loads(payload_str.split("[INTERACTIONINFO]", 1)[0])
        assert root["cmi"]["location"] == ""
        assert root["cmi"]["exit"] == ""
        assert root["cci"]["submit_time"].isdigit() and len(root["cci"]["submit_time"]) == 13

        calls = []

        def fake_post(data, _headers):
            calls.append(dict(data))
            if data["action"] == "setscoinfo":
                return FakeResponse(json_data={"ret": 0})
            if data["action"] == "savescoinfo160928":
                return FakeResponse(json_data={"ret": 0})
            return FakeResponse(json_data={"ret": 0})

        ok, strat, _ = welearn_accuracy.submit_sco_info_with_fallback(
            fake_post, {"cid": "1", "scoid": "2", "uid": "3"}, payload_str,
            {"Referer": "https://welearn.sflep.com/student/StudyCourse.aspx"}, has_interactions=True,
        )
        assert ok is True and strat == "full"
        assert calls[0]["tid"] == "-1"
        assert calls[0]["isend"] == "false"

        calls.clear()
        save_resp = FakeResponse(json_data={"ret": 0, "isAutoCommit": "true"})
        triggered, confirm_ok = welearn_accuracy.handle_auto_commit_if_needed(
            save_resp, fake_post, {"cid": "1", "scoid": "2", "uid": "3"},
            payload_str, {"progress": "100", "crate": "90", "status": "unknown", "cstatus": "completed", "trycount": "0"},
            {"Referer": "https://welearn.sflep.com/student/StudyCourse.aspx"},
        )
        assert triggered is True and confirm_ok is True
        assert [c["action"] for c in calls] == ["setscoinfo", "savescoinfo160928"]
        assert calls[0]["isend"] == "true" and calls[0]["tid"] == "-1"


class TestV120MultiCoursewareAndHeartbeat:
    def test_choosebox_and_extra_answer_attrs_parsed(self):
        html = """
        <div data-controltype="choosebox" data-id="cb_1">
          <input data-itemtype="input" data-right-answer="alpha" />
          <input data-itemtype="input" data-ans="beta" />
        </div>
        <div data-controltype="filling" data-id="f_1">
          <input data-itemtype="input" data-answers="gamma" />
        </div>
        <div data-controltype="filling" data-id="f_bad">
          <input data-itemtype="input" data-solution="Answers will vary" />
        </div>
        <div data-controltype="choice" data-id="ch_1">
          <ul>
            <li data-solution="false">Wrong Option</li>
            <li data-right-answer="true">Right Option</li>
          </ul>
        </div>
        <input data-id="standalone_1" data-ans="delta" />
        """
        qs = welearn_common.parse_sco_questions_html(html)
        by_id = {q.get("id"): q for q in qs}
        assert by_id["cb_1"]["answer"] == "alpha,beta"
        assert by_id["f_1"]["answer"] == "gamma"
        assert "f_bad" not in by_id
        assert by_id["ch_1"]["answer"] == "Right Option"
        assert by_id["standalone_1"]["answer"] == "delta"

    def test_extract_startsco_timelimitsec(self):
        assert welearn_common.extract_startsco_timelimitsec(FakeResponse(json_data={"ret": 0, "timelitsec": 1800})) == 1800
        assert welearn_common.extract_startsco_timelimitsec(FakeResponse(json_data={"data": {"timelimitsec": "900"}})) == 900
        assert welearn_common.extract_startsco_timelimitsec(FakeResponse(json_data={"ret": 0, "timelitsec": 0})) == 0
        assert welearn_common.extract_startsco_timelimitsec(FakeResponse(text="not-json")) == 0

    def test_time_combo_accuracy_homework_send_timelimitsec_and_endcaltime(self):
        import welearn_accuracy
        import welearn_combo
        import welearn_time

        def make_ajax(captured, timelit=1800):
            def handler(_url, data):
                captured.append(dict(data or {}))
                act = (data or {}).get("action", "")
                if act == "startsco160928":
                    return FakeResponse(json_data={"ret": 0, "timelitsec": timelit})
                if act == "getscoinfo_v7":
                    cmi = {"score": {"scaled": ""}, "completion_status": "unknown", "progress_measure": "0", "total_time": "0", "session_time": "0"}
                    return FakeResponse(json_data={"ret": 0, "timelitsec": timelit, "comment": json.dumps({"cmi": cmi})})
                return FakeResponse(json_data={"ret": 0})
            return handler

        # TimeTask
        cap_t = []
        fake_t = FakeSession()
        fake_t.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = make_ajax(cap_t, timelit=1200)
        fake_t.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
            json_data={"info": [{"id": 11, "location": "T1", "learntime": 0, "isvisible": "true"}]}
        )
        t = welearn_time.TimeTask("u", "p", session=fake_t, on_log=lambda _m: None, behavior=HumanBehaviorConfig.zero_delay_for_test())
        t.cid, t.uid, t.classid, t.units = "C1", "U1", "K1", [{"unitname": "U1", "name": "Unit 1"}]
        assert t.run(0, 1)["succeed"] == 1
        t_hb = [c for c in cap_t if c.get("action") == "keepsco_with_getticket_with_updatecmitime"]
        t_sv = [c for c in cap_t if c.get("action") == "savescoinfo160928"]
        assert t_hb and all(c.get("timelimitsec") == "1200" and c.get("endcaltime") == "false" for c in t_hb)
        assert t_sv and all(c.get("endcaltime") == "false" for c in t_sv)

        # ComboTask
        cap_c = []
        fake_c = FakeSession()
        fake_c.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = make_ajax(cap_c, timelit=1800)
        fake_c.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
            json_data={"info": [{"id": "SCO-C1", "location": "C1", "iscomplete": "未完成", "learntime": 0, "isvisible": "true"}]}
        )
        beh_c = HumanBehaviorConfig.zero_delay_for_test()
        beh_c.sync_interactions = False
        c = welearn_combo.ComboTask("u", "p", session=fake_c, on_log=lambda _m: None, behavior=beh_c)
        c.cid, c.uid, c.classid, c.units = "C1", "U1", "K1", [{"unitname": "U1", "name": "Unit 1"}]
        assert c.run(0, 100, 1)["way2_succeed"] == 1
        c_hb = [x for x in cap_c if x.get("action") == "keepsco_with_getticket_with_updatecmitime"]
        c_sv = [x for x in cap_c if x.get("action") == "savescoinfo160928"]
        assert c_hb and all(x.get("timelimitsec") == "1800" and x.get("endcaltime") == "false" for x in c_hb)
        assert c_sv and all(x.get("endcaltime") == "false" for x in c_sv)

        # AccuracyTask (with heartbeat enabled via dwell >= heartbeat_min)
        cap_a = []
        fake_a = FakeSession()
        fake_a.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = make_ajax(cap_a, timelit=1500)
        fake_a.routes["https://welearn.sflep.com/ajax/StudyStat.aspx?action=scoLeaves"] = FakeResponse(
            json_data={"info": [{"id": "SCO-A1", "location": "A1", "iscomplete": "未完成", "learntime": 0, "isvisible": "true"}]}
        )
        beh_a = HumanBehaviorConfig.zero_delay_for_test()
        beh_a.sync_interactions = False
        beh_a.answer_dwell_min = 15
        beh_a.answer_dwell_max = 15
        beh_a.heartbeat_min = 15
        beh_a.heartbeat_max = 15
        a = welearn_accuracy.AccuracyTask("u", "p", session=fake_a, on_log=lambda _m: None, behavior=beh_a)
        a.controller.sleep_interruptible = lambda seconds, base_event=None, allow_skip=True, on_second=None: (
            (on_second(int(seconds)) if on_second else None) or (True, float(seconds))
        )
        a.cid, a.uid, a.classid, a.units = "C1", "U1", "K1", [{"unitname": "U1", "name": "Unit 1"}]
        assert a.run(0, 100)["way2_succeed"] == 1
        a_hb = [x for x in cap_a if x.get("action") == "keepsco_with_getticket_with_updatecmitime"]
        a_sv = [x for x in cap_a if x.get("action") == "savescoinfo160928"]
        assert len(a_hb) >= 2 and all(x.get("timelimitsec") == "1500" and x.get("endcaltime") == "false" for x in a_hb)
        assert a_sv and all(x.get("endcaltime") == "false" for x in a_sv)

        # HomeworkTask (combo mode)
        cap_h = []
        fake_h = FakeSession()
        fake_h.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = make_ajax(cap_h, timelit=2100)
        beh_h = HumanBehaviorConfig.zero_delay_for_test()
        beh_h.sync_interactions = False
        h = welearn_homework.HomeworkTask("u", "p", session=fake_h, on_log=lambda _m: None, behavior=beh_h)
        h.cid, h.uid, h.classid = "C1", "U1", "K1"
        res_h = h.run(
            [{
                "taskid": "T99",
                "title": "HW99",
                "category": "sco",
                "items": [{"id": "ITEM-H1", "cid": "C1", "location": "Sec 1", "complete": False, "learntime": 0}],
            }],
            sub_mode="combo",
            accuracy_param=95,
            time_param=1,
        )
        assert res_h["way2_succeed"] == 1
        h_hb = [x for x in cap_h if x.get("action") == "keepsco_with_getticket_with_updatecmitime"]
        h_sv = [x for x in cap_h if x.get("action") == "savescoinfo160928"]
        assert h_hb and all(x.get("timelimitsec") == "2100" and x.get("endcaltime") == "false" for x in h_hb)
        assert h_sv and all(x.get("endcaltime") == "false" for x in h_sv)

    def test_spa_main_js_bookinfo_fallback_resolves_item_uuid(self):
        welearn_common.clear_courseware_caches()
        fake = FakeSession()
        base = "https://centercourseware.sflep.com/spabook_v120"
        main_js = """
        angular.module("app").constant("bookInfo", {
          items: [
            {
              title: "Unit 2 Challenges",
              items: [
                {
                  title: "Listening",
                  items: [
                    { id: "ABC-1234-UUID", title: "Task 1", resid: "r1", active: !0, },
                    { id: "DEF-5678-UUID", title: "Task 2", active: !1 }
                  ]
                }
              ]
            }
          ]
        });
        """
        routes = welearn_common.parse_spa_book_sco_routes(main_js)
        assert routes["ITEM-ABC-1234-UUID"] == "/2/1-1"
        assert routes["DEF-5678-UUID"] == "/2/1-2"

        # 第一次 scoAddr 正常返回其他小节地址，写入课程基址缓存
        welearn_common._remember_course_base("C-SPA-120", f"{base}/index.html#/1/1-1")
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(json_data={"ret": 1, "mess": "missing"})
        fake.routes[f"{base}/res/script/main.js"] = FakeResponse(text=main_js)
        fake.routes[f"{base}/data/2/1-1.html"] = FakeResponse(
            text='<et-item uuid="u9"><et-blank>resilience</et-blank></et-item>'
        )
        inters, _info = welearn_common.fetch_sco_interactions(fake, "C-SPA-120", "ITEM-ABC-1234-UUID", 100)
        assert len(inters) == 1
        assert inters[0]["id"] == "uu9_0"
        assert inters[0]["student_response"] == "resilience"

    def test_legacy_unit_main_page_scoid_fallback_isolates_section(self):
        welearn_common.clear_courseware_caches()
        fake = FakeSession()
        base = "https://centercourseware.sflep.com/legacy_v120"
        welearn_common._remember_course_base("C-LEG-120", f"{base}/unit_01/main1.html")
        fake.routes["https://welearn.sflep.com/Ajax/SCO.aspx"] = FakeResponse(json_data={"ret": 1, "mess": "no addr"})
        fake.routes[f"{base}/unit_03/main1.html"] = FakeResponse(
            text="""
            <div data-scoid="m-1-3-1">
              <div data-controltype="filling" data-id="other_q"><input data-solution="wrong_section"/></div>
            </div>
            """
        )
        fake.routes[f"{base}/unit_03/main2.html"] = FakeResponse(
            text="""
            <div data-scoid="m-1-3-2">
              <div data-controltype="filling" data-id="target_q"><input data-solution="exact_answer"/></div>
            </div>
            <div data-scoid="m-1-3-3">
              <div data-controltype="filling" data-id="next_q"><input data-solution="next_section"/></div>
            </div>
            """
        )
        inters, _info = welearn_common.fetch_sco_interactions(fake, "C-LEG-120", "m-1-3-2", 100)
        assert len(inters) == 1
        assert inters[0]["id"] == "target_q"
        assert inters[0]["student_response"] == "exact_answer"


class TestV121GitHubSolutions:
    def test_task_method_classification_and_entry_urls(self):
        # TaskMethod 字段兜底（无 TaskHref / TaskAction 时也能识别）
        row_punch = {"TaskId": "501", "TaskName": "Daily Check", "TaskMethod": "StartTaskPunchHomework(501)", "Status": "未完成"}
        norm_p = welearn_common._normalize_task_row(row_punch, "88")
        assert norm_p is not None
        assert norm_p["category"] == "external"
        assert "PunchTaskSubmit.aspx?taskid=501&cid=88" in norm_p["entry_url"]

        row_mat = {"TaskId": "502", "TaskName": "Read Material", "method": "StartTaskMaterialReminder(502)", "Status": "未完成"}
        norm_m = welearn_common._normalize_task_row(row_mat, "88")
        assert norm_m is not None
        assert "TaskMaterial.aspx?taskid=502" in norm_m["entry_url"]

        row_ct = {"TaskId": "503", "TaskName": "Class Test", "Method": "StartTaskClassTest(503)", "Status": "未完成"}
        norm_ct = welearn_common._normalize_task_row(row_ct, "88")
        assert norm_ct is not None
        assert norm_ct["category"] == "exam"
        assert "Test.aspx?taskid=503" in norm_ct["entry_url"]

        row_vt = {"TaskId": "504", "TaskName": "Done Test", "TaskMethod": "ViewTaskClassTest(504)", "Status": "已完成"}
        norm_vt = welearn_common._normalize_task_row(row_vt, "88")
        assert norm_vt is not None
        assert norm_vt["category"] == "exam"
        assert "testview.aspx?taskid=504" in norm_vt["entry_url"]

    def test_et_script_stripped_et_choice_join_and_key_result_fallback(self):
        html = """
        <et-script>
          <et-blank>SHOULD_NOT_BE_PARSED</et-blank>
        </et-script>
        <et-choice join="1" key="2">
          <span>apple</span>
          <span>banana</span>
          <span>cherry</span>
        </et-choice>
        <div data-controltype="choice" data-id="q_key_fb">
          <ul data-itemtype="options">
            <li>Option A</li>
            <li>Option B</li>
            <li>Option C</li>
          </ul>
          <div data-itemtype="result">Key: C</div>
        </div>
        """
        qs = welearn_common.parse_sco_questions_html(html)
        assert all(q["answer"] != "SHOULD_NOT_BE_PARSED" for q in qs)
        assert any(q["type"] == "choice" and q["answer"] == "banana" for q in qs)
        by_id = {q.get("id"): q for q in qs}
        assert by_id["q_key_fb"]["answer"] == "Option C"

    def test_writing_sample_essay_and_multipage_isolation(self):
        sample_html = """
        <div data-controltype="page" data-id="m-2-5-9">
          <div data-controltype="filling" data-id="other_p"><input data-solution="wrong_page"/></div>
        </div>
        <div data-controltype="page" data-id="m-2-5-10">
          <div data-controltype="writing" data-id="w_10">
            <textarea></textarea>
            <div class="samplePageBox">
              <div class="samplecon">
                <p>Technology has reshaped how modern students study and collaborate across campuses.</p>
                <p>By using digital tools thoughtfully, learners gain flexibility and deeper understanding.</p>
              </div>
            </div>
          </div>
        </div>
        """
        qs = welearn_common._extract_legacy_scoid_questions(sample_html, "m-2-5-10")
        assert len(qs) == 1
        assert qs[0]["id"] == "w_10"
        assert "Technology has reshaped" in qs[0]["answer"]
        assert "wrong_page" not in qs[0]["answer"]

    def test_encode_courseware_url_and_accepted_seconds(self):
        raw = "https://centercourseware.sflep.com/New Progressive College English/index.html#/1/1-1"
        enc = welearn_common._encode_courseware_url(raw)
        assert "%20" in enc and " " not in enc
        # 不二次转义已编码的 %20
        assert welearn_common._encode_courseware_url(enc) == enc
        assert "%2520" not in welearn_common._encode_courseware_url(enc)

        assert welearn_common.extract_sco_accepted_seconds(FakeResponse(json_data={"ret": 0, "seconds": 25})) == 25
        assert welearn_common.extract_sco_accepted_seconds(FakeResponse(json_data={"ret": 0, "seconds": 0})) == 0
        assert welearn_common.extract_sco_accepted_seconds(FakeResponse(json_data={"ret": 0})) is None

    def test_task_writing_uses_subject_and_essay_setask_api(self):
        fake = FakeSession()
        captured = []

        def route_writing(url, data=None):
            captured.append((url, data))
            if "TaskWriting.aspx" in url:
                return FakeResponse(text='<html><body><li id="li_elist_7788">Topic</li></body></html>')
            if "ajax/subject.aspx" in url:
                return FakeResponse(json_data={"ret": 0, "subject": {"exTitle": "My Essay Title", "Requirement": "Write 100 words about teamwork."}})
            if "ajax/Essay.aspx" in url:
                return FakeResponse(json_data={"ret": 0, "mess": "ok"})
            return FakeResponse(json_data={"ret": 0})

        fake.routes["https://welearn.sflep.com/student/TaskWriting.aspx"] = route_writing
        fake.routes["https://welearn.sflep.com/ajax/subject.aspx"] = route_writing
        fake.routes["https://welearn.sflep.com/ajax/Essay.aspx"] = route_writing

        res = welearn_task_handlers.execute_extended_task(
            session=fake,
            task={
                "taskid": "T77",
                "title": "Essay Task",
                "category": "writing",
                "entry_url": "https://welearn.sflep.com/student/TaskWriting.aspx?taskid=T77&cid=9",
            },
            cid="9",
            uid="U1",
            classid="K1",
            ai_config=AIAssistantConfig(enabled=False),
            behavior=HumanBehaviorConfig.zero_delay_for_test(),
            controller=TaskController(tick_seconds=0.01),
            on_log=lambda _m: None,
        )
        assert res["ok"] is True
        essay_calls = [(u, d) for u, d in captured if "ajax/Essay.aspx" in u and d]
        assert len(essay_calls) == 1
        assert "action=setask" in essay_calls[0][0]
        assert "sid=7788" in essay_calls[0][0]
        assert essay_calls[0][1]["action"] == "setask"
        assert essay_calls[0][1]["sid"] == "7788"
        assert essay_calls[0][1]["tid"] == "T77"
        assert essay_calls[0][1]["title"] == "My Essay Title"
        assert int(essay_calls[0][1]["seconds"]) >= 30

    def test_punch_task_submit_window_and_post(self):
        from datetime import datetime, timedelta
        now = datetime.now()
        begin = (now - timedelta(hours=1)).strftime("%Y/%m/%d %H:%M:%S")
        end = (now + timedelta(hours=1)).strftime("%Y/%m/%d %H:%M:%S")
        html = f"""
        <html><body>
          <input type="hidden" id="__VIEWSTATE" value="VS_TOKEN" />
          <input type="hidden" id="__VIEWSTATEGENERATOR" value="GEN123" />
          <input type="hidden" id="ctl00$baseMaterContent$hdSessionID" value="SID1" />
          <input type="hidden" id="ctl00$baseMaterContent$hdAuth" value="AUTH1" />
          <div id="punchId9991" onclick="ChangePunchNo(this,1,0,'{begin}','{end}','{end}')">打卡</div>
        </body></html>
        """
        fake = FakeSession()
        posts = []

        def punch_handler(url, data=None):
            if data is not None:
                posts.append(dict(data))
                return FakeResponse(text="<html>已完成本次打卡任务</html>")
            return FakeResponse(text=html)

        fake.routes["https://welearn.sflep.com/student/PunchTaskSubmit.aspx"] = punch_handler
        res = welearn_task_handlers.execute_extended_task(
            session=fake,
            task={
                "taskid": "P88",
                "title": "打卡任务",
                "category": "external",
                "entry_url": "https://welearn.sflep.com/student/PunchTaskSubmit.aspx?taskid=P88&cid=9",
            },
            cid="9",
            uid="U1",
            classid="K1",
            ai_config=AIAssistantConfig(enabled=False),
            behavior=HumanBehaviorConfig.zero_delay_for_test(),
            controller=TaskController(tick_seconds=0.01),
            on_log=lambda _m: None,
        )
        assert res["ok"] is True
        assert len(posts) == 1
        assert posts[0]["__VIEWSTATE"] == "VS_TOKEN"
        assert posts[0]["ctl00$baseMaterContent$hiddenPunchID"] == "9991"
        assert posts[0]["ctl00$baseMaterContent$hdSessionID"] == "SID1"


class TestV125AnswerPersistenceAlignment:
    def test_et_item_uuid_indices_follow_document_order_across_types(self):
        html = (
            '<et-item uuid="mix1">'
            '<et-choice key="B"><et-option key="A">a</et-option><et-option key="B">b</et-option></et-choice>'
            '<et-tof key="t"></et-tof>'
            '<et-blank>horizon</et-blank>'
            '</et-item>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert [(q["id"], q["type"], q["answer"]) for q in qs] == [
            ("umix1_0", "choice", "B"),
            ("umix1_1", "true-false", "t"),
            ("umix1_2", "fill-in", "horizon"),
        ]

    def test_generate_interactions_uses_scoid_fallback_id_not_interaction_0(self):
        qs = [{"type": "fill-in", "answer": "clarity", "scored": True}]
        inters, info = welearn_common.generate_sco_interactions(qs, crate=100, scoid="ITEM-abc123")
        assert inters[0]["id"] == "uabc123_0"
        assert "clarity" in info

    def test_submit_sco_info_falls_back_to_scorm2004_only_keeping_suffix(self):
        import welearn_accuracy

        payload = welearn_accuracy.build_sco_payload(
            crate="100",
            session_seconds=10,
            total_seconds=20,
            interactions=[{
                "id": "uabc_0",
                "type": "fill-in",
                "student_response": "spark",
                "learner_response": "spark",
                "result": "correct",
                "weighting": "1",
            }],
            interaction_info="0[]false[]false[]spark[]correct",
        )
        seen = []

        def reject_student_response(data, _headers):
            seen.append(data["data"])
            if "student_response" in data["data"]:
                return FakeResponse(json_data={"ret": 1, "msg": "unknown field"})
            return FakeResponse(json_data={"ret": 0})

        ok, strategy, detail = welearn_accuracy.submit_sco_info_with_fallback(
            reject_student_response,
            {"cid": "1", "scoid": "ITEM-abc", "uid": "U1"},
            payload,
            {"Referer": "https://welearn.sflep.com/student/StudyCourse.aspx"},
            has_interactions=True,
        )
        assert ok is True and strategy == "scorm2004_only" and detail == ""
        assert "[INTERACTIONINFO]0[]false[]false[]spark[]correct" in seen[1]
        assert "student_response" not in seen[1]

    def test_fetch_sco_interactions_isolates_multipage_data_scoid(self):
        fake = FakeSession()
        multipage = (
            '<div data-controltype="page" data-id="m-1-1-1">'
            '  <div data-controltype="filling" data-id="wrong_q"><input data-solution="wrong_ans" /></div>'
            '</div>'
            '<div data-controltype="page" data-id="m-1-1-2">'
            '  <div data-controltype="filling" data-id="right_q"><input data-solution="right_ans" /></div>'
            '</div>'
        )
        fake.routes[welearn_common.AJAX_SCO_URL] = FakeResponse(
            json_data={"ret": 0, "addr": "//course.sflep.com/legacy/unit_01/main2.html?m-1-1-2"}
        )
        fake.routes["https://course.sflep.com/legacy/unit_01/main2.html"] = FakeResponse(
            status_code=200, text=multipage
        )
        inters, info = welearn_common.fetch_sco_interactions(fake, "10", "m-1-1-2", crate=100)
        assert len(inters) == 1
        assert inters[0]["id"] == "right_q"
        assert inters[0]["learner_response"] == "right_ans"
        assert "wrong_ans" not in info


class TestV126SlotIndexAndSilentDropRetry:
    def test_et_item_slot_indices_count_media_noinput_recorder_and_explicit_et_index(self):
        html = (
            '<et-item uuid="slot1">'
            '  <et-media src="a.mp3"><et-recorder></et-recorder></et-media>'
            '  <et-blank noinput>example</et-blank>'
            '  <et-recorder></et-recorder>'
            '  <et-blank g>horizon</et-blank>'
            '  <et-choice et-index="9" key="b"><ol><li>opt1</li><li>opt2</li></ol></et-choice>'
            '  <et-tof key="t"></et-tof>'
            '</et-item>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert [(q["id"], q["type"], q["answer"]) for q in qs] == [
            ("uslot1_3", "fill-in", "horizon"),
            ("uslot1_9", "choice", "b"),
            ("uslot1_5", "true-false", "t"),
        ]

    def test_et_blank_prefers_key_over_hint_and_filling_keeps_child_input_id(self):
        html = (
            '<et-blank key="apple">type a fruit</et-blank>'
            '<div data-controltype="filling"><input id="q_child" data-solution="emerald" /></div>'
        )
        qs = welearn_common.parse_sco_questions_html(html)
        assert qs[0]["answer"] == "apple"
        assert qs[1]["id"] == "q_child"
        assert qs[1]["answer"] == "emerald"

    def test_js_escape_interaction_uses_utf16_percent_u_for_cjk(self):
        assert welearn_common._js_escape_interaction("你好 A+B") == "%u4F60%u597D%20A+B"

    def test_fetch_sco_interactions_falls_back_to_app_when_web_addr_empty(self):
        fake = FakeSession()
        seen_types = []

        def sco_handler(_url, data):
            if data.get("action") == "scoAddr":
                seen_types.append(data.get("type"))
                if data.get("type") == "app":
                    return FakeResponse(json_data={"ret": 0, "addr": "https://appcourse.sflep.com/h99/index.html#/2/1-3"})
                return FakeResponse(json_data={"ret": -1, "addr": ""})
            return FakeResponse(text='{"ret":0}')

        fake.routes[welearn_common.AJAX_SCO_URL] = sco_handler
        fake.routes["https://appcourse.sflep.com/h99/data/2/1-3.html"] = FakeResponse(
            status_code=200, text='<et-item uuid="app2"><et-blank>beacon</et-blank></et-item>'
        )
        logs = []
        inters, info = welearn_common.fetch_sco_interactions(fake, "300", "S2", crate=100, on_log=logs.append)
        assert seen_types == [None, "app"]
        assert len(inters) == 1 and inters[0]["learner_response"] == "beacon"
        assert "beacon" in info
        assert any("已从课件提取 1 道题目" in m for m in logs)

    def test_resubmit_on_swallowed_interactions_retries_scorm2004_only_and_recovers(self):
        import welearn_accuracy

        payload = welearn_accuracy.build_sco_payload(
            crate="100",
            session_seconds=12,
            total_seconds=20,
            interactions=[{
                "id": "u1_0",
                "type": "fill-in",
                "student_response": "anchor",
                "learner_response": "anchor",
                "result": "correct",
                "weighting": "1",
            }],
            interaction_info="0[]false[]false[]anchor[]correct",
            submit_time="1700000000000",
        )
        state = {"saved": []}
        actions = []

        def fake_post(data, _headers):
            actions.append(data["action"])
            if data["action"] == "setscoinfo":
                if "student_response" in data["data"]:
                    # Simulate silent drop when SCORM 1.2 mirror field is present
                    state["saved"] = []
                else:
                    state["saved"] = json.loads(data["data"].split("[INTERACTIONINFO]", 1)[0])["cmi"]["interactions"]
                return FakeResponse(json_data={"ret": 0})
            if data["action"] == "getscoinfo_v7":
                return FakeResponse(json_data={
                    "ret": 0,
                    "comment": json.dumps({
                        "cmi": {"completion_status": "completed", "interactions": state["saved"]},
                        "cci": {"submit_time": "1700000000000"},
                    }),
                })
            return FakeResponse(json_data={"ret": 0})

        logs = []
        persisted, strat, final_payload = welearn_accuracy.resubmit_on_swallowed_interactions(
            fake_post,
            {"cid": "1", "scoid": "2", "uid": "3"},
            payload,
            {"Referer": "https://welearn.sflep.com/student/StudyCourse.aspx"},
            used_strategy="full",
            expected_submit_time="1700000000000",
            label="U1",
            on_log=logs.append,
        )
        assert persisted is True
        assert strat == "scorm2004_only"
        assert "student_response" not in final_payload
        assert any("自动补写" in m for m in logs)
        assert actions.count("setscoinfo") == 1
