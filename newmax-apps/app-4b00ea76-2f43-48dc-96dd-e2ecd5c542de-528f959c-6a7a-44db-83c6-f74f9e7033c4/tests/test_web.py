# -*- coding: utf-8 -*-
"""局域网 Web 模式（--web）的离线测试：静态托管、口令登录、会话 Cookie、鉴权与只读限制。

只绑定 127.0.0.1 随机端口，不连 MySQL、不访问外网、不读写真实应用数据目录。
"""
import gzip
import http.client
import json
import os
import re
import socket
import stat
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))
import server  # noqa: E402


class _ServerCase(unittest.TestCase):
    WEB = True
    PASSCODE = "TEST-PASS"
    CONFIG = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        if self.CONFIG is not None:
            server.write_json_atomic(os.path.join(self.tmp.name, "config.json"), self.CONFIG, 0o600)
        self.state = server.AppState(self.tmp.name, "test-app", lambda m: None, web=self.WEB)
        if self.WEB:
            self.state.set_passcode(self.PASSCODE)
        server.Handler.state = self.state
        self.httpd = server._BoardHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        out = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, out, raw

    def login(self):
        st, hdrs, raw = self.req("POST", "/api/login", body={"passcode": self.PASSCODE})
        self.assertEqual(st, 200, raw)
        m = re.search(r"docboard_sid=([^;]+)", hdrs.get("set-cookie", ""))
        self.assertIsNotNone(m, hdrs.get("set-cookie"))
        return m.group(1)


class WebModeTest(_ServerCase):
    def test_static_pages_are_served_without_login(self):
        st, hdrs, raw = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", hdrs.get("content-type", ""))
        html = raw.decode("utf-8")
        self.assertIn('id="cfg-login"', html)
        self.assertIn('id="login-form"', html)
        st, hdrs, raw = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        self.assertIn("application/javascript", hdrs.get("content-type", ""))
        self.assertIn("webMode", raw.decode("utf-8"))
        st, hdrs, _ = self.req("GET", "/styles.css")
        self.assertEqual(st, 200)
        self.assertIn("text/css", hdrs.get("content-type", ""))

    def test_unknown_or_traversal_paths_are_rejected(self):
        paths = ("/nope.js", "/../backend/server.py", "/%2e%2e/backend/server.py", "/src/app.js")
        # 未登录：只有白名单静态文件可读，其余路径一律 401，不泄露任何文件
        for p in paths:
            st, _, raw = self.req("GET", p)
            self.assertEqual(st, 401, p)
            self.assertNotIn(b"def main", raw)
        # 登录后：未知/穿越路径按白名单返回 404，不读取 src/ 以外的任何文件
        sid = self.login()
        for p in paths:
            st, _, raw = self.req("GET", p, headers={"Cookie": "docboard_sid=" + sid})
            self.assertEqual(st, 404, p)
            self.assertNotIn(b"def main", raw)
            self.assertNotIn(b"pymysql", raw)

    def test_api_requires_login(self):
        st, _, raw = self.req("GET", "/api/state")
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(raw).get("code"), "unauthorized")
        st, _, _ = self.req("GET", "/health")
        self.assertEqual(st, 401)
        st, _, raw = self.req("GET", "/api/session")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw), {"ok": True, "web": True, "authenticated": False})

    def test_login_sets_cookie_and_grants_access(self):
        st, _, raw = self.req("POST", "/api/login", body={"passcode": "wrong"})
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(raw).get("code"), "bad_passcode")
        st, hdrs, raw = self.req("POST", "/api/login", body={"passcode": self.PASSCODE})
        self.assertEqual(st, 200)
        sc = hdrs.get("set-cookie", "")
        self.assertIn("docboard_sid=", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        sid = re.search(r"docboard_sid=([^;]+)", sc).group(1)
        cookie = {"Cookie": "docboard_sid=" + sid}
        st, _, raw = self.req("GET", "/api/state", headers=cookie)
        self.assertEqual(st, 200)
        body = json.loads(raw)
        self.assertTrue(body.get("ok"))
        self.assertTrue(body.get("web"))
        self.assertFalse(body.get("configured"))
        st, _, raw = self.req("GET", "/api/session", headers=cookie)
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw).get("authenticated"))

    def test_login_passcode_ignores_case_dashes_and_fullwidth(self):
        variants = [
            self.PASSCODE.lower(),                  # test-pass
            self.PASSCODE.replace("-", ""),         # TESTPASS
            self.PASSCODE.lower().replace("-", ""), # testpass
            "ＴＥＳＴ－ＰＡＳＳ",                       # 全角字母与全角连字符
            "  TEST-PASS  ",                        # 前后空格
        ]
        for v in variants:
            st, _, raw = self.req("POST", "/api/login", body={"passcode": v})
            self.assertEqual(st, 200, (v, raw))

    def test_logout_invalidates_session(self):
        sid = self.login()
        cookie = {"Cookie": "docboard_sid=" + sid}
        st, hdrs, _ = self.req("POST", "/api/logout", body={}, headers=cookie)
        self.assertEqual(st, 200)
        self.assertIn("Max-Age=0", hdrs.get("set-cookie", ""))
        st, _, _ = self.req("GET", "/api/state", headers=cookie)
        self.assertEqual(st, 401)

    def test_bearer_token_still_accepted_and_no_cors_headers(self):
        st, hdrs, _ = self.req("GET", "/health", headers={"Authorization": "Bearer " + self.state.token})
        self.assertEqual(st, 200)
        self.assertNotIn("access-control-allow-origin", hdrs)
        st, hdrs, _ = self.req("POST", "/api/login", body={"passcode": self.PASSCODE})
        self.assertEqual(st, 200)
        self.assertNotIn("access-control-allow-origin", hdrs)

    def test_config_write_is_forbidden_in_web_mode(self):
        sid = self.login()
        st, _, raw = self.req("POST", "/api/config", body={"host": "1.2.3.4", "user": "u", "password": "p"},
                              headers={"Cookie": "docboard_sid=" + sid})
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(raw).get("code"), "read_only")

    def test_data_endpoint_reports_unconfigured_after_login(self):
        sid = self.login()
        st, _, raw = self.req("GET", "/api/efficiency", headers={"Cookie": "docboard_sid=" + sid})
        self.assertEqual(st, 200)
        body = json.loads(raw)
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("code"), "unconfigured")

    def test_window_only_web_controls_are_forbidden_in_web_mode(self):
        cookie = {"Cookie": "docboard_sid=" + self.login()}
        for method, p in (("GET", "/api/web/status"), ("POST", "/api/web/start"), ("POST", "/api/web/stop")):
            st, _, raw = self.req(method, p, body=(None if method == "GET" else {}), headers=cookie)
            self.assertEqual(st, 403, (method, p))
            self.assertEqual(json.loads(raw).get("code"), "read_only")
        # 未登录时一律 401，不暴露口令
        st, _, raw = self.req("GET", "/api/web/status")
        self.assertEqual(st, 401)
        self.assertNotIn(b"passcode", raw)


class WebModeConfiguredTest(_ServerCase):
    CONFIG = {"host": "127.0.0.1", "port": 3306, "user": "readonly", "password": "secret", "database": "bi_analysis"}

    def test_state_reports_config_without_password(self):
        sid = self.login()
        st, _, raw = self.req("GET", "/api/state", headers={"Cookie": "docboard_sid=" + sid})
        self.assertEqual(st, 200)
        body = json.loads(raw)
        self.assertTrue(body.get("configured"))
        self.assertTrue(body.get("web"))
        self.assertEqual(body["db"]["host"], "127.0.0.1")
        self.assertNotIn("password", body["db"])
        self.assertNotIn("secret", raw.decode("utf-8"))


class WindowModeTest(_ServerCase):
    WEB = False

    def test_static_not_served_and_cors_present(self):
        # 非 web 模式（NewMax 窗口）：不托管静态页，未认证一律 401
        st, _, raw = self.req("GET", "/")
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(raw).get("code"), "unauthorized")
        st, hdrs, _ = self.req("GET", "/health", headers={"Authorization": "Bearer " + self.state.token})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("access-control-allow-origin"), "*")
        st, _, _ = self.req("GET", "/api/session", headers={"Authorization": "Bearer " + self.state.token})
        self.assertEqual(st, 404)

    def _auth(self):
        return {"Authorization": "Bearer " + self.state.token}

    def test_web_status_requires_auth_and_returns_control_state(self):
        st, _, _ = self.req("GET", "/api/web/status")
        self.assertEqual(st, 401)
        fake = {"running": False, "port": 8765, "localUrl": "http://127.0.0.1:8765/",
                "lanIp": "192.168.5.46", "lanUrl": "http://192.168.5.46:8765/",
                "passcode": "TEST-PASS", "pid": None}
        with mock.patch.object(server, "web_service_status", return_value=fake):
            st, _, raw = self.req("GET", "/api/web/status", headers=self._auth())
        self.assertEqual(st, 200)
        body = json.loads(raw)
        self.assertTrue(body.get("ok"))
        self.assertEqual(body["data"]["lanUrl"], "http://192.168.5.46:8765/")
        self.assertFalse(body["data"]["running"])

    def test_web_start_and_stop_routes_call_service_layer(self):
        with mock.patch.object(server, "start_web_service",
                               return_value={"running": True, "port": 8765, "passcode": "TEST-PASS"}) as m_start, \
             mock.patch.object(server, "stop_web_service",
                               return_value={"running": False, "port": 8765}) as m_stop:
            st, _, raw = self.req("POST", "/api/web/start", body={}, headers=self._auth())
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["data"]["running"])
            self.assertEqual(m_start.call_count, 1)
            self.assertEqual(m_start.call_args.args[0], self.tmp.name)
            st, _, raw = self.req("POST", "/api/web/stop", body={}, headers=self._auth())
            self.assertEqual(st, 200)
            self.assertFalse(json.loads(raw)["data"]["running"])
            self.assertEqual(m_stop.call_count, 1)

    def test_web_start_failure_returns_500_with_message(self):
        with mock.patch.object(server, "start_web_service",
                               side_effect=RuntimeError("端口 8765 已被占用")):
            st, _, raw = self.req("POST", "/api/web/start", body={}, headers=self._auth())
        self.assertEqual(st, 500)
        body = json.loads(raw)
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("code"), "web_ctl")
        self.assertIn("已被占用", body.get("error", ""))

    def test_web_start_rejects_oversized_body(self):
        big = {"pad": "x" * 5000}
        st, _, _ = self.req("POST", "/api/web/start", body=big, headers=self._auth())
        self.assertEqual(st, 400)


class WebControlServiceLayerTest(unittest.TestCase):
    """「局域网访问」开关的服务层：目录初始化、真实子进程启动/状态/停止（仅本地回环，不连 MySQL）。"""

    def test_ensure_web_dir_copies_config_and_cache_once_and_creates_passcode(self):
        with tempfile.TemporaryDirectory() as d:
            server.write_json_atomic(os.path.join(d, "config.json"),
                                     {"host": "127.0.0.1", "port": 3306, "user": "u",
                                      "password": "p", "database": "bi_analysis"}, 0o600)
            with gzip.open(os.path.join(d, "cache_efficiency.json.gz"), "wt", encoding="utf-8") as f:
                f.write('{"schema": 2}')
            web_dir, passcode = server.ensure_web_dir(d)
            self.assertEqual(web_dir, os.path.join(d, "web"))
            self.assertTrue(os.path.exists(os.path.join(web_dir, "config.json")))
            self.assertTrue(os.path.exists(os.path.join(web_dir, "cache_efficiency.json.gz")))
            self.assertFalse(os.path.exists(os.path.join(web_dir, "cache_cost.json.gz")))
            self.assertRegex(passcode, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(web_dir, "web_auth.json")).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(web_dir, "config.json")).st_mode), 0o600)
            # 再次初始化不覆盖已有口令
            _, passcode2 = server.ensure_web_dir(d)
            self.assertEqual(passcode2, passcode)

    def test_start_status_stop_real_subprocess(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with tempfile.TemporaryDirectory() as d:
            st0 = server.web_service_status(d)
            self.assertFalse(st0["running"])
            self.assertIsNone(st0["pid"])
            st1 = server.start_web_service(d, port=port, log=lambda m: None)
            try:
                self.assertTrue(st1["running"], st1)
                self.assertEqual(st1["port"], port)
                self.assertRegex(st1["passcode"], r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "web", "web_connection.json")).st_mode), 0o600)
                st2 = server.web_service_status(d)
                self.assertTrue(st2["running"])
                # 已运行时再次 start 直接返回当前状态，不重复拉起进程
                st3 = server.start_web_service(d, port=port, log=lambda m: None)
                self.assertEqual(st3["pid"], st1["pid"])
            finally:
                st4 = server.stop_web_service(d, log=lambda m: None)
            self.assertFalse(st4["running"])
            # 停止后端口释放
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(1.0)
                self.assertNotEqual(s.connect_ex(("127.0.0.1", port)), 0)

    def test_start_reports_port_conflict(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", 0))
            s.listen(1)
            port = s.getsockname()[1]
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(RuntimeError) as ctx:
                    server.start_web_service(d, port=port, log=lambda m: None)
                self.assertIn("已被占用", str(ctx.exception))


class PasscodeAndSessionTest(unittest.TestCase):
    def test_generate_passcode_format(self):
        for _ in range(20):
            pc = server.generate_passcode()
            self.assertRegex(pc, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")

    def test_session_expiry_and_mode_flag(self):
        with tempfile.TemporaryDirectory() as d:
            st = server.AppState(d, "a", lambda m: None, web=True)
            st.set_passcode("PASS-1234")
            self.assertTrue(st.check_passcode("PASS-1234"))
            self.assertTrue(st.check_passcode("  PASS-1234 "))
            self.assertTrue(st.check_passcode("pass1234"))
            self.assertTrue(st.check_passcode("PASS1234"))
            self.assertTrue(st.check_passcode("ＰＡＳＳ－１２３４"))
            self.assertFalse(st.check_passcode("wrong"))
            self.assertFalse(st.check_passcode("PASS-1235"))
            tok = st.create_session()
            self.assertTrue(st.check_session(tok))
            st.sessions[tok] = 1.0  # 模拟过期
            self.assertFalse(st.check_session(tok))
            self.assertFalse(st.check_session("no-such-token"))
            st2 = server.AppState(d, "a", lambda m: None, web=False)
            self.assertFalse(st2.check_session(tok))


if __name__ == "__main__":
    unittest.main()
