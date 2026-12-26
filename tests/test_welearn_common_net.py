import threading

import pytest

from tests.fakes import FakeResponse, FakeSession
import welearn_common
from welearn_common import LoginError, WelearnError

# 顺序经过 split("&") 后 index 4 是 code_challenge、index 6 是 state
LOC = ("https://sso.sflep.com/idsvr/connect/authorize?client_id=welearn_web"
       "&redirect_uri=https%3A%2F%2Fwelearn.sflep.com%2Fsignin-sflep"
       "&response_type=code&scope=openid&code_challenge=TEST_CHALLENGE"
       "&code_challenge_method=S256&state=TEST_STATE&x-client-SKU=ID_NET472")


def make_login_session(code=0):
    fake = FakeSession()
    fake.routes["https://welearn.sflep.com/user/prelogin.aspx"] = \
        FakeResponse(headers={"Location": LOC})
    fake.routes["https://sso.sflep.com/idsvr/account/login"] = \
        FakeResponse(json_data={"code": code, "data": "/next"})
    fake.routes["https://sso.sflep.com/idsvr/next"] = FakeResponse(text="ok")
    return fake


class TestLogin:
    def test_success(self):
        fake = make_login_session(code=0)
        logs = []
        welearn_common.login(fake, "user", "pw", on_log=logs.append)
        assert any("登录成功" in m for m in logs)
        assert any(m[0] == "POST" and "account/login" in m[1] for m in fake.requests)

    def test_wrong_password_raises_login_error(self):
        fake = make_login_session(code=1)
        with pytest.raises(LoginError):
            welearn_common.login(fake, "user", "bad")

    def test_stop_event_interrupts_retry_loop(self):
        fake = make_login_session(code=-1)
        stop = threading.Event()
        stop.set()
        with pytest.raises(WelearnError):
            welearn_common.login(fake, "user", "pw", stop_event=stop)

    def test_reordered_query_params_and_relative_redirect(self):
        """query 参数顺序变化与相对路径重定向均可正常完成登录。"""
        fake = FakeSession()
        reordered_loc = (
            "https://sso.sflep.com/idsvr/connect/authorize"
            "?state=REORDERED_STATE&response_type=code"
            "&code_challenge=REORDERED_CC&client_id=welearn_web"
        )
        fake.routes["https://welearn.sflep.com/user/prelogin.aspx"] = FakeResponse(
            headers={"Location": reordered_loc}
        )
        fake.routes["https://sso.sflep.com/idsvr/account/login"] = FakeResponse(
            json_data={"code": 0, "data": "/next"}
        )
        fake.routes["https://sso.sflep.com/idsvr/next"] = FakeResponse(
            status_code=302, headers={"Location": "/idsvr/final"}
        )
        fake.routes["https://sso.sflep.com/idsvr/final"] = FakeResponse(text="done")

        welearn_common.login(fake, "user", "pw")
        login_post = [r for r in fake.requests if r[0] == "POST" and "account/login" in r[1]][0]
        assert "code_challenge=REORDERED_CC" in login_post[2]["rturl"]
        assert "state=REORDERED_STATE" in login_post[2]["rturl"]
        assert any(r[1] == "https://sso.sflep.com/idsvr/final" for r in fake.requests)


class TestFetchCourses:
    def test_returns_clist(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/ajax/authCourse.aspx"] = FakeResponse(
            json_data={"clist": [{"cid": 11, "per": 60, "name": "课程A"}]})
        courses = welearn_common.fetch_courses(fake)
        assert courses == [{"cid": 11, "per": 60, "name": "课程A"}]

    def test_empty_clist_raises(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/ajax/authCourse.aspx"] = FakeResponse(
            json_data={"clist": []})
        with pytest.raises(WelearnError):
            welearn_common.fetch_courses(fake)


class TestGetCourseIds:
    def test_extracts_uid_and_classid(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
            text='var x = {"uid":12345,"name":"n"}; var y = {"classid":"C678"};')
        assert welearn_common.get_course_ids(fake, "99") == ("12345", "C678")

    def test_extracts_uid_and_classid_from_tasklist_fallback(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
            text="<script>var u='/ajax/task.aspx?action=gettasklist&cid=99&classid=22&uid=33';</script>"
        )
        assert welearn_common.get_course_ids(fake, "99") == ("33", "22")

    def test_detects_expired_session_html(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/student/course_info.aspx"] = FakeResponse(
            text="<script>top.location.href='/user/prelogin.aspx';</script>"
        )
        with pytest.raises(WelearnError, match="登录会话已过期"):
            welearn_common.get_course_ids(fake, "99")


class TestFetchUnits:
    def test_returns_info_list(self):
        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/ajax/StudyStat.aspx"] = FakeResponse(
            json_data={"info": [{"unitname": "U1", "name": "第一单元", "visible": "true"}]})
        units = welearn_common.fetch_units(fake, "1", "2")
        assert units[0]["unitname"] == "U1"


class TestSessionExpiryAndRecovery:
    def test_masterpage_with_loginsso_and_prelogin_link_is_not_false_positive(self):
        """WE Learn 正常已登录母版页面自带 function loginSSO() 和 /user/prelogin.aspx，绝不能误判会话过期。"""
        master_html = (
            "<!DOCTYPE html><html><head><title>WE Learn</title>"
            "<script>function loginSSO(){location.href='/user/prelogin.aspx';}</script></head>"
            "<body><div class='nav'><a href='/user/prelogin.aspx'>切换账号</a></div>"
            "<script>var info = {\"uid\":99881, \"classid\":\"CLS-77\"};</script>"
            "<table><tr><td>Unit 1</td></tr></table></body></html>"
        )
        resp = FakeResponse(status_code=200, text=master_html)
        assert welearn_common.is_session_expired_response(resp) is False

        fake = FakeSession()
        fake.routes["https://welearn.sflep.com/student/course_info.aspx"] = resp
        assert welearn_common.get_course_ids(fake, "99") == ("99881", "CLS-77")

    def test_real_expiry_snippets_302_and_ret1002_detected(self):
        real_script = (
            "<script type='text/javascript'>"
            "if(this==top) location.href='/user/prelogin.aspx?loginret=https%3a%2f%2fwelearn.sflep.com%2f';"
            " else top.loginSSO();</script>"
        )
        assert welearn_common.is_session_expired_response(FakeResponse(text=real_script)) is True
        assert welearn_common.is_session_expired_response(
            FakeResponse(status_code=302, headers={"Location": "/user/prelogin.aspx?loginret=..."})
        ) is True
        assert welearn_common.is_session_expired_response(
            FakeResponse(json_data={"ret": 1002, "mess": "未获得进行此项操作的权限"})
        ) is True
        assert welearn_common.is_session_expired_response(
            FakeResponse(json_data={"ret": 0, "mess": ""})
        ) is False

    def test_new_session_uses_real_chrome_user_agent(self):
        sess = welearn_common.new_session()
        try:
            ua = sess.headers.get("User-Agent", "")
            assert "Chrome/120" in ua
            assert "tls-client" not in ua.lower()
        finally:
            sess.close()

    def test_thread_safe_session_follows_redirects_upgrades_https_and_stops_at_login(self):
        inner = FakeSession()
        inner.routes["https://welearn.sflep.com/start"] = FakeResponse(
            status_code=302, headers={"Location": "http://welearn.sflep.com/final"}
        )
        inner.routes["https://welearn.sflep.com/final"] = FakeResponse(status_code=200, text="FINAL_OK")
        inner.routes["https://welearn.sflep.com/protected"] = FakeResponse(
            status_code=302, headers={"Location": "/user/prelogin.aspx?loginret=foo"}
        )

        wrapped = welearn_common.ThreadSafeSession(inner)
        r1 = wrapped.get("https://welearn.sflep.com/start")
        assert r1.status_code == 200 and r1.text == "FINAL_OK"
        assert any(req[1] == "https://welearn.sflep.com/final" for req in inner.requests)

        r2 = wrapped.get("https://welearn.sflep.com/protected")
        assert r2.status_code == 302
        assert welearn_common.is_session_expired_response(r2) is True

    def test_request_with_retry_auto_relogins_once_and_recovers(self):
        inner = make_login_session(code=0)
        inner.routes[LOC] = FakeResponse(status_code=200, text="sso_ok")

        calls = {"n": 0}

        def auth_handler(_m, _u, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResponse(json_data={"ret": 1002, "mess": "未获得进行此项操作的权限"})
            return FakeResponse(json_data={"clist": [{"cid": 42, "per": 80, "name": "高阶英语"}]})

        inner.routes["https://welearn.sflep.com/ajax/authCourse.aspx"] = auth_handler
        wrapped = welearn_common.ThreadSafeSession(inner)
        wrapped.bind_credentials("user", "pw")

        logs = []
        courses = welearn_common.fetch_courses(wrapped, on_log=logs.append)
        assert len(courses) == 1 and courses[0]["cid"] == 42
        assert calls["n"] == 2
        assert any("自动重新登录" in m or "自动续期" in m for m in logs)
