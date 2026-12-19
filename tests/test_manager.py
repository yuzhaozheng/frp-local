# -*- coding: utf-8 -*-
"""frp_manager.py 的自动化测试（用假的 frpc 可执行文件在 Linux/Windows 沙箱中验证核心逻辑）。"""

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import frp_manager as fm  # noqa: E402
import frp_panel.docker_env as docker_env_module  # noqa: E402
import frp_panel.server_ops as server_ops_module  # noqa: E402

LEGACY_TOKEN = "test-token-0123456789abcdef"

LEGACY_FRPC = """serverAddr = "203.0.113.10"
serverPort = 7000

auth.method = "token"
auth.token = "{token}"

transport.tls.enable = true

[[proxies]]
name = "web-dashboard"
type = "http"
localIP = "127.0.0.1"
localPort = 8080
customDomains = ["203.0.113.10"]
hostHeaderRewrite = "127.0.0.1:8080"
""".format(token=LEGACY_TOKEN)

LEGACY_7860 = """serverAddr = "203.0.113.10"
serverPort = 7000

auth.method = "token"
auth.token = "{token}"
transport.tls.enable = true

log.to = "./frpc-7860.log"
log.level = "info"
log.maxDays = 3

[[proxies]]
name = "panel-7860"
type = "tcp"
localIP = "127.0.0.1"
localPort = 7860
remotePort = 7001
""".format(token=LEGACY_TOKEN)

LEGACY_DOCKER = """serverAddr = "203.0.113.10"
serverPort = 7000

auth.method = "token"
auth.token = "{token}"
transport.tls.enable = true

log.to = "./frpc-docker.log"
log.level = "info"
log.maxDays = 3

[[proxies]]
name = "docker-service"
type = "tcp"
localIP = "127.0.0.1"
localPort = 9001
remotePort = 7002
""".format(token=LEGACY_TOKEN)


def make_legacy_frp_dir(base: Path) -> Path:
    frp_dir = base / "frp_runtime"
    frp_dir.mkdir(parents=True, exist_ok=True)
    (frp_dir / "frpc.toml").write_text(LEGACY_FRPC, encoding="utf-8")
    (frp_dir / "frpc-7860.toml").write_text(LEGACY_7860, encoding="utf-8")
    (frp_dir / "frpc-docker.toml").write_text(LEGACY_DOCKER, encoding="utf-8")
    (frp_dir / "frps.toml").write_text('bindPort = 12100\n', encoding="utf-8")
    (frp_dir / "frpc.note.txt").write_text("ignore me\n", encoding="utf-8")
    return frp_dir


TEST_ACCESS_KEY = "test-key-123"


def http_call(base, method, path, body=None, cookie=None, want_headers=False, extra_headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if cookie:
        headers["Cookie"] = cookie
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = raw
            if want_headers:
                return resp.status, parsed, resp.headers
            return resp.status, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        if want_headers:
            return exc.code, parsed, exc.headers
        return exc.code, parsed


def login_cookie(base, key):
    code, data, headers = http_call(base, "POST", "/api/auth/login", {"key": key}, want_headers=True)
    if code != 200:
        return code, data, None
    set_cookie = headers.get("Set-Cookie", "") if headers else ""
    cookie = set_cookie.split(";", 1)[0]
    return code, data, cookie


class FrpManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin_tmp = tempfile.mkdtemp(prefix="fake-frpc-")
        cls.fake_frpc = Path(cls.bin_tmp) / "frpc"
        src = Path(__file__).resolve().parent / "fake_frpc.c"
        if shutil.which("gcc"):
            subprocess.run(["gcc", "-O0", "-o", str(cls.fake_frpc), str(src)], check=True)
        elif os.name == "nt":
            # Windows 测试环境没有 gcc 时跳过进程相关用例（核心逻辑仍可在 Linux CI 验证）
            cls.fake_frpc = None
        else:
            raise RuntimeError("需要 gcc 来编译测试用的假 frpc")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.bin_tmp, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="frp-mgr-test-")
        self.base = Path(self.tmp.name)
        self.data_dir = self.base / "data"

    def tearDown(self):
        try:
            self.tmp.cleanup()
        except Exception:
            pass

    def new_manager(self, frp_dir=None, run_supervisor=False):
        if frp_dir is None:
            frp_dir = make_legacy_frp_dir(self.base)
        mgr = fm.Manager(data_dir=self.data_dir, frp_dir=str(frp_dir), run_supervisor=run_supervisor, access_key=TEST_ACCESS_KEY)
        return mgr

    def only_fake_frp_dir(self):
        frp_dir = self.base / "frp_fake"
        frp_dir.mkdir(parents=True, exist_ok=True)
        if self.fake_frpc is not None:
            shutil.copy2(self.fake_frpc, frp_dir / "frpc")
            os.chmod(frp_dir / "frpc", 0o755)
        return frp_dir

    # ------------------------------------------------------------------

    def test_toml_fallback_parser(self):
        data = fm._parse_toml_value  # 确保函数存在
        parsed = {
            "a": fm._parse_toml_value('"hello \\"x\\""'),
            "b": fm._parse_toml_value("[1, 2, 3]"),
            "c": fm._parse_toml_value('["a,b", "c"]'),
            "d": fm._parse_toml_value("true"),
        }
        self.assertEqual(parsed["a"], 'hello "x"')
        self.assertEqual(parsed["b"], [1, 2, 3])
        self.assertEqual(parsed["c"], ["a,b", "c"])
        self.assertIs(parsed["d"], True)
        # 即使有 tomllib，也强制走容错解析分支做一次结构校验
        root = fm.toml_loads(LEGACY_7860)
        self.assertEqual(root["serverPort"], 7000)
        self.assertEqual(root["auth"]["token"], LEGACY_TOKEN)
        self.assertEqual(root["proxies"][0]["name"], "panel-7860")
        self.assertEqual(root["proxies"][0]["remotePort"], 7001)

    def test_import_legacy_configs(self):
        mgr = self.new_manager()
        names = sorted(t["name"] for t in mgr.tunnels)
        self.assertEqual(names, ["docker-service", "panel-7860", "web-dashboard"])
        self.assertEqual(mgr.settings["auth_token"], LEGACY_TOKEN)
        self.assertEqual(mgr.settings["server_addr"], "203.0.113.10")
        self.assertEqual(mgr.settings["server_port"], 7000)
        self.assertTrue(mgr.settings["tls_enable"])
        self.assertTrue(all(t["auto_start"] for t in mgr.tunnels))

        gw = mgr._find_tunnel("web-dashboard")
        self.assertEqual(gw["type"], "http")
        self.assertEqual(gw["custom_domains"], ["203.0.113.10"])
        self.assertEqual(gw["host_header_rewrite"], "127.0.0.1:8080")
        ep = fm.public_endpoint(gw, mgr.settings)
        self.assertEqual(ep["url"], "http://203.0.113.10:7000")
        self.assertEqual(ep["display"], "http://203.0.113.10:7000")

        docker_svc = mgr._find_tunnel("docker-service")
        self.assertEqual(docker_svc["remote_port"], 7002)
        self.assertEqual(fm.public_endpoint(docker_svc, mgr.settings)["display"], "203.0.113.10:7002")

        text = mgr.render_frpc_config(docker_svc)
        generated = fm.toml_loads(text)
        self.assertEqual(generated["serverAddr"], "203.0.113.10")
        self.assertEqual(generated["auth"]["token"], LEGACY_TOKEN)
        self.assertEqual(generated["proxies"][0]["name"], "docker-service")
        self.assertEqual(generated["proxies"][0]["remotePort"], 7002)
        self.assertTrue(generated["log"]["to"].endswith("logs/docker-service.log"))
        self.assertTrue((self.data_dir / "config.json").exists())

    def test_public_settings_hides_secrets(self):
        mgr = self.new_manager()
        pub = mgr.public_settings()
        self.assertNotIn("auth_token", pub)
        self.assertTrue(pub["auth_token_set"])
        self.assertTrue(pub["auth_token_hint"].startswith("test"))
        self.assertNotIn("ssh_password_enc", pub)
        self.assertTrue(pub["frpc_exe"].endswith("frpc"))

    def test_crud_and_validation(self):
        mgr = self.new_manager()
        res = mgr.create_tunnel({
            "name": "demo-tcp", "type": "tcp", "local_ip": "127.0.0.1",
            "local_port": 18080, "remote_port": 7100, "auto_start": False, "note": "测试",
        })
        self.assertTrue(res["ok"], res)
        demo_id = res["tunnel"]["id"]
        self.assertTrue(mgr.tunnel_config_path(res["tunnel"]).exists())

        dup_name = mgr.create_tunnel({"name": "demo-tcp", "type": "tcp", "local_port": 18081, "remote_port": 7101})
        self.assertFalse(dup_name["ok"])
        self.assertIn("已存在", dup_name["error"])

        dup_port = mgr.create_tunnel({"name": "demo-2", "type": "tcp", "local_port": 18081, "remote_port": 7100})
        self.assertFalse(dup_port["ok"])
        self.assertIn("占用", dup_port["error"])

        reserved = mgr.create_tunnel({"name": "demo-3", "type": "tcp", "local_port": 18081, "remote_port": 7000})
        self.assertFalse(reserved["ok"])
        self.assertIn("frps 占用", reserved["error"])

        bad_http = mgr.create_tunnel({"name": "demo-http", "type": "http", "local_port": 18082, "custom_domains": "http://example.com"})
        self.assertFalse(bad_http["ok"])
        self.assertIn("域名格式", bad_http["error"])

        dup_http = mgr.create_tunnel({"name": "demo-http", "type": "http", "local_port": 18082, "custom_domains": ["203.0.113.10"]})
        self.assertFalse(dup_http["ok"])
        self.assertIn("已被 HTTP 隧道", dup_http["error"])

        ok_http = mgr.create_tunnel({"name": "new-web", "type": "http", "local_port": 18082, "custom_domains": ["example.com"], "host_header_rewrite": "127.0.0.1:18082"})
        self.assertTrue(ok_http["ok"], ok_http)

        upd = mgr.update_tunnel(demo_id, {
            "name": "demo-tcp", "type": "tcp", "local_ip": "127.0.0.1",
            "local_port": 18099, "remote_port": 7100, "auto_start": True,
        })
        self.assertTrue(upd["ok"], upd)
        self.assertEqual(mgr._find_tunnel(demo_id)["local_port"], 18099)
        self.assertTrue(mgr._find_tunnel(demo_id)["auto_start"])

        auto = mgr.set_autostart(demo_id, False)
        self.assertTrue(auto["ok"])
        self.assertFalse(mgr._find_tunnel(demo_id)["auto_start"])

        deleted = mgr.delete_tunnel(demo_id)
        self.assertTrue(deleted["ok"], deleted)
        self.assertIsNone(mgr._find_tunnel(demo_id))
        self.assertFalse(mgr.tunnel_config_path({"id": demo_id}).exists())
        self.assertTrue(mgr._find_tunnel("new-web"))

    @unittest.skipIf(os.name == "nt", "假 frpc 为 POSIX 二进制")
    def test_process_lifecycle_and_logs(self):
        frp_dir = self.only_fake_frp_dir()
        mgr = self.new_manager(frp_dir=frp_dir)
        try:
            res = mgr.create_tunnel({
                "name": "probe-svc", "type": "tcp", "local_ip": "127.0.0.1",
                "local_port": 18080, "remote_port": 7100, "auto_start": False,
            })
            self.assertTrue(res["ok"], res)
            tid = res["tunnel"]["id"]

            started = mgr.start_tunnel(tid)
            self.assertTrue(started["ok"], started)
            self.assertTrue(started["pid"] > 0)
            time.sleep(0.25)

            procs = mgr.processes_for_tunnel(mgr._find_tunnel(tid), mgr.list_frpc_processes(fresh=True))
            self.assertEqual([p["pid"] for p in procs], [started["pid"]])

            log_res = mgr.read_tunnel_log(tid, lines=50)
            self.assertTrue(log_res["ok"])
            self.assertTrue(log_res["exists"])
            self.assertTrue(any("start proxy success" in ln for ln in log_res["lines"]))

            status = mgr.tunnel_status(mgr._find_tunnel(tid))
            self.assertTrue(status["running"])
            self.assertEqual(status["log"]["log_state"], "online")
            self.assertFalse(status["adopted"])

            again = mgr.start_tunnel(tid)
            self.assertTrue(again["ok"])
            self.assertTrue(again.get("already_running"))

            restarted = mgr.restart_tunnel(tid)
            self.assertTrue(restarted["ok"], restarted)
            self.assertIn("已重启", restarted["message"])
            time.sleep(0.2)
            procs2 = mgr.processes_for_tunnel(mgr._find_tunnel(tid), mgr.list_frpc_processes(fresh=True))
            self.assertEqual(len(procs2), 1)
            self.assertNotEqual(procs2[0]["pid"], started["pid"])

            stopped = mgr.stop_tunnel(tid)
            self.assertTrue(stopped["ok"], stopped)
            self.assertFalse(mgr.processes_for_tunnel(mgr._find_tunnel(tid), mgr.list_frpc_processes(fresh=True)))

            # 立即退出的配置
            bad = mgr.create_tunnel({
                "name": "bad-immediate", "type": "tcp", "local_port": 18081,
                "remote_port": 7101, "auto_start": False,
            })
            self.assertTrue(bad["ok"], bad)
            bad_res = mgr.start_tunnel(bad["tunnel"]["id"])
            self.assertFalse(bad_res["ok"])
            self.assertIn("退出", bad_res["error"])
            bad_status = mgr.tunnel_status(mgr._find_tunnel(bad["tunnel"]["id"]))
            self.assertFalse(bad_status["running"])
            self.assertEqual(bad_status["log"]["log_state"], "error")
            mgr.delete_tunnel(bad["tunnel"]["id"])

            # 批量操作
            mgr.set_autostart(tid, True)
            bulk = mgr.bulk_action("start")
            self.assertTrue(bulk["ok"], bulk)
            time.sleep(0.2)
            bulk2 = mgr.bulk_action("stop")
            self.assertTrue(bulk2["ok"], bulk2)
            self.assertFalse(mgr.processes_for_tunnel(mgr._find_tunnel(tid), mgr.list_frpc_processes(fresh=True)))
        finally:
            for t in list(mgr.tunnels):
                try:
                    mgr.stop_tunnel(t["id"], quiet=True)
                except Exception:
                    pass

    @unittest.skipIf(os.name == "nt", "假 frpc 为 POSIX 二进制")
    def test_adopt_legacy_process(self):
        frp_dir = make_legacy_frp_dir(self.base)
        if self.fake_frpc is not None:
            shutil.copy2(self.fake_frpc, frp_dir / "frpc")
        legacy_cfg = frp_dir / "frpc-7860.toml"
        proc = subprocess.Popen(
            [str(frp_dir / "frpc"), "-c", str(legacy_cfg)],
            cwd=str(frp_dir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        mgr = None
        try:
            time.sleep(0.25)
            mgr = self.new_manager(frp_dir=frp_dir)
            tunnel = mgr._find_tunnel("panel-7860")
            self.assertIsNotNone(tunnel)
            status = mgr.tunnel_status(tunnel)
            self.assertTrue(status["running"])
            self.assertIn(proc.pid, status["pids"])
            self.assertTrue(status["adopted"])
            self.assertTrue(status["log"]["log_path"].endswith("frpc-7860.log"))
            self.assertEqual(status["log"]["log_state"], "online")
            log_res = mgr.read_tunnel_log(tunnel["id"], lines=20)
            self.assertTrue(any("start proxy success" in ln for ln in log_res["lines"]))

            stopped = mgr.stop_tunnel(tunnel["id"])
            self.assertTrue(stopped["ok"], stopped)
            time.sleep(0.2)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            if mgr is not None:
                for t in list(mgr.tunnels):
                    try:
                        mgr.stop_tunnel(t["id"], quiet=True)
                    except Exception:
                        pass

    @unittest.skipIf(os.name == "nt", "假 frpc 为 POSIX 二进制")
    def test_unmanaged_process_detection(self):
        frp_dir = self.only_fake_frp_dir()
        mgr = self.new_manager(frp_dir=frp_dir)
        cfg = frp_dir / "mystery.toml"
        log_path = self.base / "mystery.log"
        cfg.write_text(
            'serverAddr = "203.0.113.10"\nserverPort = 7000\n\nlog.to = "%s"\n\n[[proxies]]\n'
            'name = "mystery-svc"\ntype = "tcp"\nlocalIP = "127.0.0.1"\nlocalPort = 19999\nremotePort = 7199\n'
            % log_path.as_posix(),
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [str(frp_dir / "frpc"), "-c", str(cfg)],
            cwd=str(frp_dir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            time.sleep(0.25)
            state = mgr.get_state()
            self.assertEqual(state["summary"]["total"], 0)
            self.assertEqual(state["unmanaged"]["count"], 1)
            item = state["unmanaged"]["processes"][0]
            self.assertEqual(item["pid"], proc.pid)
            self.assertEqual(item["config"], str(cfg))

            # 同一份配置若被导入为隧道，则不再算未纳管
            mgr2 = fm.Manager(data_dir=self.base / "data2", frp_dir=str(frp_dir), run_supervisor=False)
            state2 = mgr2.get_state()
            self.assertEqual(state2["summary"]["total"], 1)
            self.assertEqual(state2["summary"]["running"], 1)
            self.assertTrue(state2["tunnels"][0]["adopted"])
            self.assertEqual(state2["unmanaged"]["count"], 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)

    def test_autostart_vbs(self):
        startup_dir = self.base / "startup"
        old = os.environ.get("FRP_MANAGER_STARTUP_DIR")
        os.environ["FRP_MANAGER_STARTUP_DIR"] = str(startup_dir)
        try:
            mgr = self.new_manager()
            status0 = mgr.autostart_status()
            self.assertTrue(status0["supported"])
            self.assertFalse(status0["installed"])
            res = mgr.install_autostart()
            self.assertTrue(res["ok"], res)
            vbs = startup_dir / fm.STARTUP_FILE_NAME
            self.assertTrue(vbs.exists())
            content = vbs.read_text(encoding="utf-16")
            self.assertIn("--autostart --no-browser --port 18765", content)
            self.assertIn("frp_manager.py", content)
            self.assertTrue(mgr.autostart_status()["installed"])
            res2 = mgr.remove_autostart()
            self.assertTrue(res2["ok"], res2)
            self.assertFalse(vbs.exists())
            self.assertFalse(mgr.autostart_status()["installed"])
        finally:
            if old is None:
                os.environ.pop("FRP_MANAGER_STARTUP_DIR", None)
            else:
                os.environ["FRP_MANAGER_STARTUP_DIR"] = old

    def test_update_settings_keeps_token_and_protects_password(self):
        mgr = self.new_manager()
        res = mgr.update_settings({
            "server_port": 7000,
            "log_level": "debug",
            "auth_token": "",
            "ssh_host": "127.0.0.1",
            "ssh_port": 1,
            "ssh_user": "root",
            "ssh_password": "s3cret-pass",
        })
        self.assertTrue(res["ok"], res)
        self.assertEqual(mgr.settings["auth_token"], LEGACY_TOKEN)
        self.assertEqual(mgr.settings["log_level"], "debug")
        self.assertTrue(mgr.settings["ssh_password_enc"])
        self.assertNotIn("s3cret-pass", mgr.settings["ssh_password_enc"])
        self.assertEqual(fm.unprotect_secret(mgr.settings["ssh_password_enc"]), "s3cret-pass")
        pub = mgr.public_settings()
        self.assertTrue(pub["ssh_password_set"])
        self.assertTrue(pub["ssh_password_decryptable"])
        self.assertNotIn("ssh_password", pub)
        self.assertNotIn("ssh_password_enc", pub)
        # 重新加载后仍能解密
        mgr2 = fm.Manager(data_dir=self.data_dir, frp_dir=str(make_legacy_frp_dir(self.base)), run_supervisor=False)
        self.assertEqual(fm.unprotect_secret(mgr2.settings["ssh_password_enc"]), "s3cret-pass")

        bad = mgr.update_settings({"server_port": "abc"})
        self.assertFalse(bad["ok"])
        clear = mgr.update_settings({"clear_ssh_password": True, "clear_auth_token": True})
        self.assertTrue(clear["ok"])
        self.assertEqual(mgr.settings["auth_token"], "")
        self.assertEqual(mgr.settings["ssh_password_enc"], "")

    def test_server_status_without_credentials(self):
        mgr = self.new_manager()
        res = mgr.server_status(force=True)
        self.assertFalse(res["ok"])
        if fm._paramiko is None:
            self.assertEqual(res["code"], "no_paramiko")
        else:
            self.assertEqual(res["code"], "no_credentials")

    def _tcp_listener(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        self.addCleanup(srv.close)
        return srv.getsockname()[1]

    def _fake_ssh_client(self, handler):
        class _Channel:
            def __init__(self, code):
                self._code = code

            def recv_exit_status(self):
                return self._code

        class _Stream:
            def __init__(self, text="", code=0):
                self._data = text.encode("utf-8")
                self.channel = _Channel(code)

            def read(self):
                return self._data

            def close(self):
                pass

        class _Client:
            def set_missing_host_key_policy(self, policy):
                pass

            def connect(self, **kwargs):
                pass

            def exec_command(self, command, timeout=None):
                code, out, err = handler(command)
                return _Stream(""), _Stream(out, code), _Stream(err)

            def close(self):
                pass

        return _Client()

    def _free_port(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def _http_server_command(self, port):
        if os.name == "nt":
            return f'"{sys.executable}" -m http.server {port} --bind 127.0.0.1'
        return f"{shlex.quote(sys.executable)} -m http.server {port} --bind 127.0.0.1"

    def _wait_project_port(self, mgr, project_id, timeout=4.0):
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            status = mgr.project_status(mgr._find_project(project_id))
            if status.get("port_ok"):
                return status
            time.sleep(0.1)
        return status

    def test_project_crud_validation_and_persistence(self):
        mgr = self.new_manager()
        bad = mgr.create_project({"name": "", "work_dir": "", "command": "", "port": "abc"})
        self.assertFalse(bad["ok"])
        joined = " ".join(bad["errors"])
        for needle in ("项目名称", "工作目录", "启动命令", "端口"):
            self.assertIn(needle, joined)

        bad2 = mgr.create_project({"name": "p1", "work_dir": str(self.base), "command": "echo\nhi", "port": 70000})
        self.assertFalse(bad2["ok"])
        self.assertIn("一行", bad2["error"])
        self.assertIn("端口", bad2["error"])

        res = mgr.create_project({
            "name": "p1", "work_dir": str(self.base), "command": "echo hi",
            "port": 19001, "note": "n", "requires_docker": True, "auto_start": True,
        })
        self.assertTrue(res["ok"], res)
        proj = res["project"]
        self.assertEqual(proj["port"], 19001)
        self.assertTrue(proj["requires_docker"])
        self.assertTrue(proj["auto_start"])

        dup = mgr.create_project({"name": "p1", "work_dir": str(self.base), "command": "echo hi"})
        self.assertFalse(dup["ok"])
        self.assertIn("已存在", dup["error"])
        dup_port = mgr.create_project({"name": "p2", "work_dir": str(self.base), "command": "echo hi", "port": 19001})
        self.assertFalse(dup_port["ok"])
        self.assertIn("已被项目", dup_port["error"])

        res2 = mgr.create_project({"name": "p2", "work_dir": str(self.base), "command": "echo hi", "port": ""})
        self.assertTrue(res2["ok"])
        self.assertIsNone(res2["project"]["port"])

        upd = mgr.update_project(proj["id"], {
            "name": "p1", "work_dir": str(self.base), "command": "echo bye",
            "port": "", "requires_docker": False, "auto_start": False,
        })
        self.assertTrue(upd["ok"], upd)
        self.assertIsNone(upd["project"]["port"])
        self.assertFalse(upd["project"]["requires_docker"])
        self.assertEqual(upd["project"]["command"], "echo bye")
        self.assertEqual(upd["project"]["created_at"], proj["created_at"])

        auto = mgr.set_project_autostart(proj["id"], True)
        self.assertTrue(auto["ok"])
        self.assertTrue(auto["project"]["auto_start"])

        saved = json.loads((self.data_dir / "projects.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved["projects"]), 2)
        mgr2 = self.new_manager()
        self.assertEqual([x["name"] for x in mgr2.projects], ["p1", "p2"])
        self.assertTrue(mgr2._find_project(proj["id"])["auto_start"])

        log = mgr.read_project_log(proj["id"], 50)
        self.assertTrue(log["ok"])
        self.assertFalse(log["exists"])
        self.assertEqual(log["lines"], [])

        dele = mgr.delete_project(proj["id"])
        self.assertTrue(dele["ok"])
        self.assertIsNone(mgr._find_project(proj["id"]))
        self.assertEqual(len(mgr.projects), 1)

    def test_project_process_lifecycle(self):
        mgr = self.new_manager()
        port = self._free_port()
        res = mgr.create_project({
            "name": "web", "work_dir": str(self.base),
            "command": self._http_server_command(port), "port": port,
        })
        self.assertTrue(res["ok"], res)
        pid = res["project"]["id"]

        start = mgr.start_project(pid)
        self.assertTrue(start["ok"], start)
        self.assertIsInstance(start.get("pid"), int)
        status = self._wait_project_port(mgr, pid)
        self.assertTrue(status["managed"])
        self.assertTrue(status["port_ok"])
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["pid"], start["pid"])

        again = mgr.start_project(pid)
        self.assertTrue(again["ok"])
        self.assertTrue(again.get("already_running"))

        log = mgr.read_project_log(pid, 100)
        self.assertTrue(log["exists"])
        self.assertTrue(any("启动「web」" in ln for ln in log["lines"]))

        # 面板重启后通过 project_pids.json 接管存活进程
        mgr2 = self.new_manager()
        adopted = mgr2.project_status(mgr2._find_project(pid))
        self.assertTrue(adopted["managed"])
        self.assertTrue(adopted["port_ok"])

        restarted = mgr.restart_project(pid)
        self.assertTrue(restarted["ok"], restarted)
        status2 = self._wait_project_port(mgr, pid)
        self.assertTrue(status2["managed"])
        self.assertTrue(status2["port_ok"])
        self.assertNotEqual(status2["pid"], start["pid"])

        # 由新面板进程停止（模拟接管后停止）
        mgr3 = self.new_manager()
        stop = mgr3.stop_project(pid)
        self.assertTrue(stop["ok"], stop)
        self.assertTrue(stop.get("pids"))
        if pid in mgr._project_popen:
            try:
                mgr._project_popen[pid].poll()
            except Exception:
                pass
        deadline = time.time() + 3
        while time.time() < deadline and self._project_port_open(port):
            time.sleep(0.1)
        self.assertFalse(self._project_port_open(port))
        pids_data = json.loads((self.data_dir / "project_pids.json").read_text(encoding="utf-8"))
        self.assertNotIn(pid, pids_data["pids"])
        status3 = mgr3.project_status(mgr3._find_project(pid))
        self.assertFalse(status3["active"])
        self.assertEqual(status3["state"], "stopped")
        self.assertTrue(mgr.delete_project(pid)["ok"])

    @staticmethod
    def _project_port_open(port):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.3)
        try:
            sock.connect(("127.0.0.1", port))
            return True
        except Exception:
            return False
        finally:
            sock.close()

    def test_project_failures_and_external_port(self):
        mgr = self.new_manager()
        script = self.base / "exit3.py"
        script.write_text("print('boom')\nimport sys\nsys.exit(3)\n", encoding="utf-8")
        if os.name == "nt":
            cmd = f'"{sys.executable}" "{script}"'
        else:
            cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
        res = mgr.create_project({"name": "bad", "work_dir": str(self.base), "command": cmd})
        self.assertTrue(res["ok"])
        bad_id = res["project"]["id"]
        start = mgr.start_project(bad_id)
        self.assertFalse(start["ok"])
        self.assertIn("立即退出", start["error"])
        self.assertIn("boom", start["error"])
        self.assertFalse(mgr.project_status(mgr._find_project(bad_id))["active"])

        missing = mgr.create_project({"name": "nodir", "work_dir": str(self.base / "nope"), "command": "echo hi"})
        self.assertTrue(missing["ok"])
        start2 = mgr.start_project(missing["project"]["id"])
        self.assertFalse(start2["ok"])
        self.assertIn("工作目录不存在", start2["error"])

        # 外部监听端口：识别为 external，不重复启动，也不允许面板停止外部进程
        port = self._free_port()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", port))
        srv.listen(5)
        self.addCleanup(srv.close)
        ext = mgr.create_project({"name": "ext", "work_dir": str(self.base), "command": "echo hi", "port": port})
        self.assertTrue(ext["ok"])
        ext_id = ext["project"]["id"]
        st = mgr.project_status(mgr._find_project(ext_id))
        self.assertEqual(st["state"], "external")
        self.assertTrue(st["external"])
        s = mgr.start_project(ext_id)
        self.assertFalse(s["ok"])
        self.assertIn("已被其他程序占用", s["error"])
        stp = mgr.stop_project(ext_id)
        self.assertFalse(stp["ok"])
        self.assertIn("无法停止", stp["error"])

    def test_project_docker_prerequisite_starts_before_project(self):
        mgr = self.new_manager()
        port = self._free_port()
        fake_desktop = self.base / "Docker Desktop.exe"
        fake_desktop.write_bytes(b"")
        docker_state = {"ready": False, "launched": []}

        def fake_probe():
            if docker_state["ready"]:
                return mgr._docker_payload(
                    available=True, ready=True, version="27.0", cli_path="docker",
                    desktop_path=str(fake_desktop), reason="ok",
                    message="Docker 引擎已就绪（27.0）",
                )
            return mgr._docker_payload(
                available=True, ready=False, cli_path="docker",
                desktop_path=str(fake_desktop), reason="daemon_down",
                message="Docker Desktop 未运行（Docker 引擎未就绪）",
            )

        def fake_launch(path):
            docker_state["launched"].append(path)
            docker_state["ready"] = True

        with mock.patch.object(mgr, "_probe_docker", side_effect=fake_probe), \
             mock.patch.object(mgr, "_launch_docker_desktop", side_effect=fake_launch), \
             mock.patch.object(docker_env_module, "DOCKER_POLL_INTERVAL", 0.02):
            res = mgr.create_project({
                "name": "docker-app", "work_dir": str(self.base),
                "command": self._http_server_command(port), "port": port,
                "requires_docker": True,
            })
            self.assertTrue(res["ok"], res)
            project_id = res["project"]["id"]

            before = mgr.project_status(mgr._find_project(project_id))
            self.assertEqual(before["state"], "waiting")
            self.assertEqual(before["state_label"], "等待 Docker")
            self.assertFalse(before["active"])
            self.assertTrue(before["requires_docker"])
            self.assertFalse(before["docker_ready"])

            started = mgr.start_project(project_id)
            self.assertTrue(started["ok"], started)
            self.assertEqual(docker_state["launched"], [str(fake_desktop)])
            self.assertIn("Docker Desktop", started["message"])
            self.assertTrue(started["docker"]["ready"])

            after = self._wait_project_port(mgr, project_id)
            self.assertTrue(after["managed"], after)
            self.assertTrue(after["port_ok"], after)
            self.assertEqual(after["state"], "running")
            self.assertTrue(after["docker_ready"])

            full = mgr.get_state()
            self.assertIn("docker", full)
            self.assertTrue(full["docker"]["ready"])
            self.assertTrue(mgr.stop_project(project_id)["ok"])
            self.assertTrue(mgr.delete_project(project_id)["ok"])

    def test_project_supervisor_orders_docker_dependents_last(self):
        mgr = self.new_manager()
        mgr.tunnels = []
        dep = mgr.create_project({
            "name": "docker-app", "work_dir": str(self.base), "command": "echo docker",
            "requires_docker": True, "auto_start": True,
        })
        plain = mgr.create_project({
            "name": "plain", "work_dir": str(self.base), "command": "echo plain",
            "auto_start": True,
        })
        self.assertTrue(dep["ok"] and plain["ok"])
        dep_id = dep["project"]["id"]
        plain_id = plain["project"]["id"]
        calls = []
        with mock.patch.object(mgr, "project_status", return_value={"active": False}), \
             mock.patch.object(mgr, "start_project", side_effect=lambda pid: calls.append(pid) or {"ok": True}):
            mgr._supervisor_tick()
        self.assertEqual(calls, [plain_id, dep_id])

    def test_project_adopts_matching_external_process(self):
        import frp_panel.projects as projects_module

        # WorkBuddy 使用 python.exe 配置启动，实际可能由 pythonw.exe 手动启动；
        # 脚本路径一致时应识别为同一项目。
        self.assertTrue(projects_module._command_matches_project(
            {
                "work_dir": r"E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy",
                "command": r'"E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy\python\python.exe" "E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy\wb_proxy.py" --port 8788',
            },
            {
                "name": "pythonw.exe",
                "executable_path": r"E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy\python\pythonw.exe",
                "command_line": r'"E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy\python\pythonw.exe"  "E:\airuanjian\workbuddy2api-hub-v1.7.29\wb-proxy\wb_proxy.py" --port 8788',
            },
        ))
        # Docker 端口代理进程不能被误认成 start-xianyu.cmd 项目进程。
        self.assertFalse(projects_module._command_matches_project(
            {"work_dir": r"D:\project\vbcod\xianyu-auto-reply", "command": "start-xianyu.cmd"},
            {
                "name": "com.docker.backend.exe",
                "executable_path": r"D:\Docker\resources\com.docker.backend.exe",
                "command_line": r'"D:\Docker\resources\com.docker.backend.exe"',
            },
        ))

        mgr = self.new_manager()
        port = self._free_port()
        args = [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"]
        popen_kwargs = {
            "cwd": str(self.base), "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ext = subprocess.Popen(args, **popen_kwargs)

        def cleanup_ext():
            if ext.poll() is None:
                try:
                    ext.kill()
                    ext.wait(timeout=2)
                except Exception:
                    pass

        self.addCleanup(cleanup_ext)
        deadline = time.time() + 4.0
        while time.time() < deadline and not self._project_port_open(port):
            time.sleep(0.05)
        self.assertTrue(self._project_port_open(port))

        command = self._http_server_command(port)
        proc_info = {
            "pid": ext.pid,
            "name": Path(sys.executable).name,
            "executable_path": sys.executable,
            "command_line": subprocess.list2cmdline(args),
        }

        def fake_snapshot(force=False):
            return {port: [dict(proc_info)]} if ext.poll() is None else {}

        with mock.patch.object(mgr, "_project_process_snapshot", side_effect=fake_snapshot):
            res = mgr.create_project({
                "name": "adopted-app", "work_dir": str(self.base),
                "command": command, "port": port,
            })
            self.assertTrue(res["ok"], res)
            project_id = res["project"]["id"]

            status = mgr.project_status(mgr._find_project(project_id))
            self.assertTrue(status["managed"], status)
            self.assertTrue(status["adopted"], status)
            self.assertFalse(status["external"], status)
            self.assertEqual(status["state"], "running")
            self.assertEqual(status["pid"], ext.pid)

            stopped = mgr.stop_project(project_id)
            self.assertTrue(stopped["ok"], stopped)
            self.assertTrue(stopped.get("adopted"))
            ext.wait(timeout=4)
            self.assertFalse(mgr.project_status(mgr._find_project(project_id))["active"])

            started = mgr.start_project(project_id)
            self.assertTrue(started["ok"], started)
            managed = self._wait_project_port(mgr, project_id)
            self.assertTrue(managed["managed"], managed)
            self.assertFalse(managed["adopted"], managed)
            self.assertEqual(managed["state"], "running")

            self.assertTrue(mgr.stop_project(project_id)["ok"])
            self.assertTrue(mgr.delete_project(project_id)["ok"])

    def test_project_autostart_supervisor(self):
        mgr = self.new_manager(frp_dir=self.only_fake_frp_dir())
        port = self._free_port()
        res = mgr.create_project({
            "name": "auto", "work_dir": str(self.base),
            "command": self._http_server_command(port), "port": port, "auto_start": True,
        })
        self.assertTrue(res["ok"], res)
        pid = res["project"]["id"]

        mgr._supervisor_tick()
        status = self._wait_project_port(mgr, pid, timeout=5.0)
        self.assertTrue(status["managed"], status)
        self.assertTrue(status["port_ok"], status)

        # 手动停止后进入抑制，守护进程不会立刻重新拉起
        stop = mgr.stop_project(pid)
        self.assertTrue(stop["ok"], stop)
        self.assertIn(pid, mgr.suppress_project_auto)
        mgr._supervisor_tick()
        time.sleep(0.3)
        self.assertFalse(mgr.project_status(mgr._find_project(pid))["active"])

        # 手动启动解除抑制，结束后清理
        again = mgr.start_project(pid)
        self.assertTrue(again["ok"], again)
        self.assertNotIn(pid, mgr.suppress_project_auto)
        self._wait_project_port(mgr, pid)
        self.assertTrue(mgr.delete_project(pid)["ok"])

    def test_docker_ports_clean(self):
        clean = fm.Manager._clean_docker_ports
        self.assertEqual(
            clean("0.0.0.0:15212->9000/tcp, :::15212->9000/tcp"),
            "15212->9000/tcp",
        )
        self.assertEqual(
            clean("127.0.0.1:8080->80/tcp, [::]:80->80/tcp, 0.0.0.0:53->53/udp"),
            "127.0.0.1:8080->80/tcp, 80->80/tcp, 53->53/udp",
        )
        self.assertEqual(clean(""), "")

    def test_docker_info_parsing_and_errors(self):
        mgr = self.new_manager()
        ps_lines = [
            json.dumps({
                "ID": "111111111111222222222222", "Names": "redis", "Image": "redis:7",
                "State": "exited", "Status": "Exited (0) 2 hours ago", "Ports": "", "Labels": "",
            }),
            json.dumps({
                "ID": "aaaaaaaaaaaa333333333333", "Names": "xianyu", "Image": "xianyu:latest",
                "State": "running", "Status": "Up 2 hours",
                "Ports": "0.0.0.0:15212->9000/tcp, :::15212->9000/tcp",
                "Labels": "com.docker.compose.project=xianyu,com.docker.compose.service=backend",
            }),
            json.dumps({
                "ID": "cccccccccccc444444444444", "Names": "nginx", "Image": "nginx:1.25",
                "State": "running", "Status": "Up 5 minutes",
                "Ports": "0.0.0.0:80->80/tcp, [::]:80->80/tcp", "Labels": "",
            }),
        ]
        ps_out = "\n".join(ps_lines) + "\n"
        client = self._fake_ssh_client(lambda cmd: (0, ps_out, ""))
        info = mgr._server_docker_info(client)
        self.assertTrue(info["available"])
        self.assertEqual(info["total"], 3)
        self.assertEqual(info["running"], 2)
        names = [c["name"] for c in info["containers"]]
        self.assertEqual(names[0], "nginx")  # 运行中优先，按名称排序
        self.assertEqual(names[1], "xianyu")
        self.assertEqual(names[2], "redis")
        xianyu = next(c for c in info["containers"] if c["name"] == "xianyu")
        self.assertEqual(xianyu["id"], "aaaaaaaaaaaa")
        self.assertEqual(xianyu["ports"], "15212->9000/tcp")
        self.assertEqual(xianyu["project"], "xianyu")
        self.assertEqual(xianyu["service"], "backend")
        self.assertEqual(xianyu["state"], "running")
        self.assertEqual(xianyu["status"], "Up 2 hours")

        # 空列表
        empty = mgr._server_docker_info(self._fake_ssh_client(lambda cmd: (0, "", "")))
        self.assertTrue(empty["available"])
        self.assertEqual(empty["total"], 0)

        # docker 未安装
        missing = mgr._server_docker_info(self._fake_ssh_client(
            lambda cmd: (0, "/bin/sh: line 1: docker: command not found\n", "")))
        self.assertFalse(missing["available"])
        self.assertEqual(missing["reason"], "not_installed")

        # 无权限
        denied = mgr._server_docker_info(self._fake_ssh_client(
            lambda cmd: (0, "permission denied while trying to connect to the Docker daemon socket\n", "")))
        self.assertFalse(denied["available"])
        self.assertEqual(denied["reason"], "permission")

        # daemon 未运行
        down = mgr._server_docker_info(self._fake_ssh_client(
            lambda cmd: (0, "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?\n", "")))
        self.assertFalse(down["available"])
        self.assertEqual(down["reason"], "daemon_down")

        # 带 warning 但仍有 JSON 时应正常解析
        warned = mgr._server_docker_info(self._fake_ssh_client(
            lambda cmd: (0, "WARNING: something deprecated\n" + ps_out, "")))
        self.assertTrue(warned["available"])
        self.assertEqual(warned["total"], 3)

    def test_server_docker_logs(self):
        mgr = self.new_manager()
        bad = mgr.server_docker_logs("bad;rm -rf /", 100)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "bad_name")

        mgr.update_settings({
            "ssh_host": "203.0.113.10", "ssh_port": 22, "ssh_user": "root",
            "ssh_password": "pw-docker-test", "frps_service": "frps",
        })
        commands = []

        def handler(cmd):
            commands.append(cmd)
            if "NoSuch" in cmd:
                return 1, "Error response from daemon: No such container: NoSuch\n", ""
            return 0, "line1\nline2\nline3\n", ""

        fake_paramiko = type("FakeParamiko", (), {
            "SSHClient": lambda: self._fake_ssh_client(handler),
            "AutoAddPolicy": staticmethod(lambda: object()),
        })
        with mock.patch.object(server_ops_module, "_paramiko", fake_paramiko):
            res = mgr.server_docker_logs("xianyu", 100)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["lines"], ["line1", "line2", "line3"])
            self.assertTrue(any("docker logs --tail 100 xianyu" in c for c in commands))

            missing = mgr.server_docker_logs("NoSuch", 100)
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["code"], "docker_error")
            self.assertIn("No such container", missing["message"])

    def test_server_selftest_overrides_and_local_checks(self):
        frp_dir = self.only_fake_frp_dir()
        mgr = self.new_manager(frp_dir=frp_dir)
        port = self._tcp_listener()
        res = mgr.server_selftest({
            "server_addr": "127.0.0.1", "server_port": port, "public_host": "127.0.0.1",
            "vhost_http_port": port, "frp_dir": str(frp_dir), "frpc_bin": "frpc",
            "ssh_host": "", "frps_config": "",
        })
        self.assertTrue(res["ok"])
        self.assertTrue(res["passed"], res["checks"])
        by_key = {c["key"]: c for c in res["checks"]}
        self.assertEqual(by_key["control_port"]["status"], "ok")
        self.assertEqual(by_key["ssh"]["status"], "skip")
        if self.fake_frpc is not None:
            self.assertEqual(by_key["frpc"]["status"], "ok")
        self.assertEqual(res["summary"]["fail"], 0)
        # 测通时传入的临时值不应写入已保存设置
        self.assertNotEqual(mgr.settings["server_addr"], "127.0.0.1")

        # 端口未监听时应判定失败
        tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tmp.bind(("127.0.0.1", 0))
        closed_port = tmp.getsockname()[1]
        tmp.close()
        res_fail = mgr.server_selftest({
            "server_addr": "127.0.0.1", "server_port": closed_port,
            "frp_dir": str(frp_dir), "frpc_bin": "frpc", "ssh_host": "",
        })
        self.assertFalse(res_fail["passed"])
        fail_map = {c["key"]: c for c in res_fail["checks"]}
        self.assertEqual(fail_map["control_port"]["status"], "fail")

    def test_server_selftest_ssh_config_checks(self):
        frp_dir = self.only_fake_frp_dir()
        mgr = self.new_manager(frp_dir=frp_dir)
        port = self._tcp_listener()

        class _Channel:
            def recv_exit_status(self):
                return 0

        class _Stream:
            def __init__(self, text=""):
                self._data = text.encode("utf-8")
                self.channel = _Channel()

            def read(self):
                return self._data

            def close(self):
                pass

        state = {"cfg": f'bindPort = {port}\nauth.method = "token"\nauth.token = "tok-abc-123456"\ntransport.tls.force = true\n'}
        created = []

        class _FakeClient:
            def __init__(self):
                self.connect_kwargs = None
                created.append(self)

            def set_missing_host_key_policy(self, policy):
                pass

            def connect(self, **kwargs):
                self.connect_kwargs = kwargs

            def exec_command(self, command, timeout=None):
                out = (
                    "__FRPMGR_SVC__\nactive\n"
                    "__FRPMGR_SS__\n"
                    "State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
                    f"LISTEN 0      4096         0.0.0.0:{port}      0.0.0.0:*\n"
                    "__FRPMGR_CFG__\n" + state["cfg"] + "__FRPMGR_CFG_EXIT__0\n"
                )
                return _Stream(""), _Stream(out), _Stream("")

            def close(self):
                pass

        fake_paramiko = type("FakeParamiko", (), {
            "SSHClient": _FakeClient,
            "AutoAddPolicy": staticmethod(lambda: object()),
        })
        base_overrides = {
            "server_addr": "127.0.0.1", "server_port": port, "public_host": "127.0.0.1",
            "vhost_http_port": port, "frp_dir": str(frp_dir), "frpc_bin": "frpc",
            "auth_token": "tok-abc-123456", "tls_enable": True,
            "ssh_host": "203.0.113.10", "ssh_port": 22, "ssh_user": "root",
            "ssh_password": "pw-plain-test", "frps_service": "frps",
            "frps_config": "/opt/frp/frps.toml",
        }
        with mock.patch.object(server_ops_module, "_paramiko", fake_paramiko):
            res = mgr.server_selftest(base_overrides)
            by_key = {c["key"]: c for c in res["checks"]}
            self.assertTrue(res["passed"], res["checks"])
            for key in ("ssh", "frps_service", "listen_ports", "frps_port_cfg", "frps_token", "frps_tls"):
                self.assertEqual(by_key[key]["status"], "ok", key)
            self.assertEqual(created[-1].connect_kwargs.get("password"), "pw-plain-test")
            self.assertNotIn("tok-abc-123456", json.dumps(res, ensure_ascii=False))

            # 配置不一致：Token 不同、TLS 强制但本机未开、bindPort 不同
            state["cfg"] = f'bindPort = {port + 1}\nauth.token = "other-token"\ntransport.tls.force = true\n'
            bad_overrides = dict(base_overrides)
            bad_overrides["tls_enable"] = False
            res2 = mgr.server_selftest(bad_overrides)
            by_key2 = {c["key"]: c for c in res2["checks"]}
            self.assertFalse(res2["passed"])
            self.assertEqual(by_key2["frps_token"]["status"], "fail")
            self.assertEqual(by_key2["frps_tls"]["status"], "fail")
            self.assertEqual(by_key2["frps_port_cfg"]["status"], "fail")

    # ------------------------------------------------------------------

    def test_access_key_store_and_limiter(self):
        store = fm.AccessKeyStore(self.base / "auth_data", initial_key="my-test-key")
        self.assertTrue((self.base / "auth_data" / "access_key.json").exists())
        self.assertFalse((self.base / "auth_data" / "access_key_initial.txt").exists())
        raw = (self.base / "auth_data" / "access_key.json").read_text(encoding="utf-8")
        self.assertNotIn("my-test-key", raw)
        self.assertTrue(store.verify("my-test-key"))
        self.assertFalse(store.verify("wrong"))
        ok, msg = store.update("short")
        self.assertFalse(ok)
        ok, msg = store.update("new-test-key-2")
        self.assertTrue(ok)
        self.assertTrue(store.verify("new-test-key-2"))
        self.assertFalse(store.verify("my-test-key"))
        # 重新加载后仍能校验新密钥
        store2 = fm.AccessKeyStore(self.base / "auth_data")
        self.assertTrue(store2.verify("new-test-key-2"))

        # 未显式提供密钥时生成随机密钥并写入初始密钥文件
        store3 = fm.AccessKeyStore(self.base / "auth_data_auto")
        initial_file = self.base / "auth_data_auto" / "access_key_initial.txt"
        self.assertTrue(initial_file.exists())
        auto_key = initial_file.read_text(encoding="utf-8").strip()
        self.assertGreaterEqual(len(auto_key), 8)
        self.assertTrue(store3.verify(auto_key))

        limiter = fm.LoginLimiter(max_failures=3, window=300)
        self.assertEqual(limiter.retry_after("1.2.3.4"), 0)
        for _ in range(3):
            limiter.fail("1.2.3.4")
        self.assertGreater(limiter.retry_after("1.2.3.4"), 0)
        self.assertEqual(limiter.retry_after("5.6.7.8"), 0)
        limiter.success("1.2.3.4")
        self.assertEqual(limiter.retry_after("1.2.3.4"), 0)

    def test_analyze_log_stale_error_recovery(self):
        import datetime as _dt
        mgr = self.new_manager()
        now = _dt.datetime.now()
        fmt = "%Y-%m-%d %H:%M:%S.%f"
        old = (now - _dt.timedelta(minutes=5)).strftime(fmt)[:-3]
        recent = (now - _dt.timedelta(seconds=5)).strftime(fmt)[:-3]
        log = self.base / "analyze.log"
        log.write_text(
            old + " [I] [proxy] start proxy success\n" + old + " [E] connect to local service error: refused\n",
            encoding="utf-8",
        )
        info = mgr.analyze_log(log, [])
        self.assertEqual(info["log_state"], "online")
        self.assertTrue(info["error_recovered"])
        log.write_text(
            old + " [I] [proxy] start proxy success\n" + recent + " [E] connect to local service error: refused\n",
            encoding="utf-8",
        )
        info2 = mgr.analyze_log(log, [])
        self.assertEqual(info2["log_state"], "error")
        self.assertFalse(info2["error_recovered"])
        log.write_text(
            recent + " [E] connect to local service error: refused\n" + recent + " [I] start proxy success\n",
            encoding="utf-8",
        )
        info3 = mgr.analyze_log(log, [])
        self.assertEqual(info3["log_state"], "online")
        self.assertFalse(info3["error_recovered"])

    def test_http_api_integration(self):
        frp_dir = make_legacy_frp_dir(self.base)
        if self.fake_frpc is not None and os.name != "nt":
            shutil.copy2(self.fake_frpc, frp_dir / "frpc")
        mgr = self.new_manager(frp_dir=frp_dir)
        server = fm.FrpHTTPServer(("127.0.0.1", 0), fm.Handler, mgr)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % port
        created_ids = []
        try:
            # 静态文件无需登录；API 默认拒绝
            with urllib.request.urlopen(base + "/", timeout=10) as resp:
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("FRP 隧道台", html)
                self.assertIn("login-screen", html)
            with urllib.request.urlopen(base + "/style.css", timeout=10) as resp:
                self.assertIn("--accent", resp.read().decode("utf-8"))
            code, auth_status = http_call(base, "GET", "/api/auth/status")
            self.assertEqual(code, 200)
            self.assertFalse(auth_status["authenticated"])
            code, unauth = http_call(base, "GET", "/api/state")
            self.assertEqual(code, 401)
            self.assertEqual(unauth["code"], "unauthorized")
            code, _ = http_call(base, "POST", "/api/tunnels", {"name": "x", "type": "tcp", "local_port": 18000, "remote_port": 7200})
            self.assertEqual(code, 401)

            # 错误密钥 → 401；正确密钥 → 会话 Cookie
            code, bad_login, bad_cookie = login_cookie(base, "wrong-key")
            self.assertEqual(code, 401)
            self.assertEqual(bad_login["code"], "invalid_key")
            self.assertIsNone(bad_cookie)
            code, ok_login, cookie = login_cookie(base, TEST_ACCESS_KEY)
            self.assertEqual(code, 200, ok_login)
            self.assertTrue(ok_login["authenticated"])
            self.assertTrue(cookie and cookie.startswith(fm.SESSION_COOKIE_NAME + "="))

            code, auth_status2 = http_call(base, "GET", "/api/auth/status", cookie=cookie)
            self.assertTrue(auth_status2["authenticated"])

            def call(method, path, body=None):
                return http_call(base, method, path, body, cookie=cookie)

            code, state = call("GET", "/api/state")
            self.assertEqual(code, 200)
            self.assertTrue(state["ok"])
            self.assertIn("docker", state)
            self.assertEqual(state["summary"]["total"], 3)
            self.assertEqual(len(state["tunnels"]), 3)
            self.assertNotIn("auth_token", state["settings"])
            self.assertTrue(state["settings"]["auth_token_set"])
            self.assertIn("autostart", state)
            panel = next(t for t in state["tunnels"] if t["name"] == "panel-7860")
            self.assertEqual(panel["public_endpoint"]["display"], "203.0.113.10:7001")
            self.assertIn("local", panel)
            self.assertIn("public", panel)

            code, missing = call("GET", "/api/nope")
            self.assertEqual(code, 404)

            # 日志接口
            code, log_res = call("GET", "/api/tunnels/panel-7860/log?lines=20")
            self.assertEqual(code, 200)
            self.assertTrue(log_res["ok"])
            self.assertIn("path", log_res)

            # 跨站写请求被拒绝；同源正常
            code, bad_origin = http_call(base, "POST", "/api/bulk", {"action": "stop"}, cookie=cookie, extra_headers={"Origin": "http://evil.example"})
            self.assertEqual(code, 403)
            self.assertEqual(bad_origin["code"], "bad_origin")
            code, good_origin = http_call(base, "POST", "/api/bulk", {"action": "stop"}, cookie=cookie, extra_headers={"Origin": base})
            self.assertEqual(code, 200, good_origin)

            # 新增
            code, created = call("POST", "/api/tunnels", {
                "name": "api-demo", "type": "tcp", "local_ip": "127.0.0.1",
                "local_port": 18080, "remote_port": 7100, "auto_start": False, "note": "api",
            })
            self.assertEqual(code, 200, created)
            self.assertTrue(created["ok"])
            new_id = created["tunnel"]["id"]
            created_ids.append(new_id)

            # 冲突 → 400
            code, conflict = call("POST", "/api/tunnels", {
                "name": "api-demo-2", "type": "tcp", "local_port": 18081, "remote_port": 7100,
            })
            self.assertEqual(code, 400)
            self.assertFalse(conflict["ok"])
            self.assertIn("占用", conflict["error"])

            # 修改
            code, updated = call("PUT", "/api/tunnels/" + new_id, {
                "name": "api-demo", "type": "tcp", "local_ip": "127.0.0.1",
                "local_port": 18085, "remote_port": 7100, "auto_start": True,
            })
            self.assertEqual(code, 200, updated)
            self.assertTrue(updated["ok"])

            # 自启动开关
            code, auto = call("POST", "/api/tunnels/" + new_id + "/autostart", {"enabled": False})
            self.assertEqual(code, 200)
            self.assertFalse(auto["tunnel"]["auto_start"])

            if self.fake_frpc is not None and os.name != "nt":
                # 启动 → 状态 → 日志 → 停止
                code, started = call("POST", "/api/tunnels/" + new_id + "/start", {})
                self.assertEqual(code, 200, started)
                self.assertTrue(started["ok"])
                time.sleep(0.25)
                code, state2 = call("GET", "/api/state")
                row = next(t for t in state2["tunnels"] if t["id"] == new_id)
                self.assertTrue(row["running"])
                self.assertEqual(row["pids"], [started["pid"]])
                code, log2 = call("GET", "/api/tunnels/" + new_id + "/log?lines=50")
                self.assertTrue(any("start proxy success" in ln for ln in log2["lines"]))
                code, stopped = call("POST", "/api/tunnels/" + new_id + "/stop", {})
                self.assertEqual(code, 200, stopped)
                self.assertTrue(stopped["ok"])

            # 批量停止（含旧隧道，此时本机没有真实 frpc，只是 no-op）
            code, bulk = call("POST", "/api/bulk", {"action": "stop"})
            self.assertEqual(code, 200, bulk)
            self.assertTrue(bulk["ok"], bulk)

            # 设置保存：token 留空不覆盖
            code, settings_res = call("PUT", "/api/settings", {
                "frp_dir": str(frp_dir), "frpc_bin": "frpc", "server_addr": "203.0.113.10",
                "server_port": 7000, "public_host": "203.0.113.10", "vhost_http_port": 7000,
                "auth_token": "", "log_level": "info", "log_max_days": 3, "tls_enable": True,
                "ssh_host": "203.0.113.10", "ssh_port": 22, "ssh_user": "root",
                "frps_service": "frps", "frps_config": "/opt/frp/frps.toml", "panel_port": 18765,
            })
            self.assertEqual(code, 200, settings_res)
            self.assertTrue(settings_res["ok"])
            self.assertEqual(mgr.settings["auth_token"], LEGACY_TOKEN)

            # 服务器状态（未配置 SSH 密码）
            code, srv = call("GET", "/api/server/status?force=1")
            self.assertEqual(code, 200)
            self.assertFalse(srv["ok"])
            self.assertIn(srv["code"], ("no_paramiko", "no_credentials"))

            # 服务器测通（未登录 401；登录后返回逐项结果）
            code, _ = http_call(base, "POST", "/api/server/test", {})
            self.assertEqual(code, 401)
            code, test_res = call("POST", "/api/server/test", {})
            self.assertEqual(code, 200)
            self.assertTrue(test_res["ok"])
            self.assertIn("passed", test_res)
            self.assertIn("control_port", {c["key"] for c in test_res["checks"]})

            # Docker 容器日志接口（未登录 401；登录后无 SSH 凭据时返回结构化错误）
            code, _ = http_call(base, "GET", "/api/server/docker/logs?name=xianyu&lines=50")
            self.assertEqual(code, 401)
            code, dlog = call("GET", "/api/server/docker/logs?name=xianyu&lines=50")
            self.assertEqual(code, 200)
            self.assertFalse(dlog["ok"])
            self.assertIn(dlog.get("code"), ("no_paramiko", "no_credentials"))

            # 本机 Docker 前置条件接口：未登录 401；登录后可查询并触发启动
            code, _ = http_call(base, "GET", "/api/docker/status")
            self.assertEqual(code, 401)
            code, _ = http_call(base, "POST", "/api/docker/start", {})
            self.assertEqual(code, 401)
            code, dstatus = call("GET", "/api/docker/status?force=1")
            self.assertEqual(code, 200, dstatus)
            self.assertTrue(dstatus["ok"])
            self.assertIn("ready", dstatus["docker"])
            with mock.patch.object(mgr, "ensure_docker", return_value={
                "ok": True, "started": True, "message": "Docker Desktop 已启动并可用",
                "docker": mgr._docker_payload(available=True, ready=True, version="27.0"),
            }) as ensure_mock:
                code, dstart = call("POST", "/api/docker/start", {})
                self.assertEqual(code, 200, dstart)
                self.assertTrue(dstart["ok"])
                self.assertTrue(dstart["started"])
                ensure_mock.assert_called_once_with()

            # 本机项目接口：未登录 401；登录后可增删改查、自启与日志
            code, _ = http_call(base, "POST", "/api/projects", {"name": "x"})
            self.assertEqual(code, 401)
            code, pres = call("POST", "/api/projects", {
                "name": "api-proj", "work_dir": str(self.base), "command": "echo hi",
                "port": 19981, "requires_docker": True, "auto_start": False, "note": "api",
            })
            self.assertEqual(code, 200, pres)
            self.assertTrue(pres["ok"])
            self.assertTrue(pres["project"]["requires_docker"])
            proj_id = pres["project"]["id"]
            code, plist = call("GET", "/api/projects")
            self.assertEqual(code, 200)
            self.assertIn("api-proj", [p["name"] for p in plist["projects"]])
            code, full_state = call("GET", "/api/state")
            self.assertIn("projects", full_state)
            self.assertTrue(any(p["id"] == proj_id for p in full_state["projects"]))
            code, pupd = call("PUT", "/api/projects/" + proj_id, {
                "name": "api-proj", "work_dir": str(self.base), "command": "echo bye",
                "port": "", "requires_docker": False, "auto_start": True,
            })
            self.assertEqual(code, 200, pupd)
            self.assertTrue(pupd["ok"])
            self.assertFalse(pupd["project"]["requires_docker"])
            code, pauto = call("POST", "/api/projects/" + proj_id + "/autostart", {"enabled": False})
            self.assertEqual(code, 200)
            self.assertFalse(pauto["project"]["auto_start"])
            code, plog = call("GET", "/api/projects/" + proj_id + "/log?lines=20")
            self.assertEqual(code, 200)
            self.assertTrue(plog["ok"])
            code, pdel = call("DELETE", "/api/projects/" + proj_id)
            self.assertEqual(code, 200)
            self.assertTrue(pdel["ok"])

            # 删除
            code, deleted = call("DELETE", "/api/tunnels/" + new_id)
            self.assertEqual(code, 200, deleted)
            self.assertTrue(deleted["ok"])
            created_ids.remove(new_id)
            code, state3 = call("GET", "/api/state")
            self.assertEqual(state3["summary"]["total"], 3)

            # 修改访问密钥：短密钥被拒绝；合法密钥更新后旧密钥失效、当前会话仍有效
            code, short_res = call("POST", "/api/auth/key", {"new_key": "123"})
            self.assertEqual(code, 400)
            code, key_res = call("POST", "/api/auth/key", {"new_key": "new-test-key-456"})
            self.assertEqual(code, 200, key_res)
            self.assertTrue(key_res["ok"])
            code, old_login, _ = login_cookie(base, TEST_ACCESS_KEY)
            self.assertEqual(code, 401)
            code, new_login, new_cookie = login_cookie(base, "new-test-key-456")
            self.assertEqual(code, 200, new_login)
            self.assertTrue(new_cookie)
            code, state4 = call("GET", "/api/state")
            self.assertEqual(code, 200)

            # 退出登录后 Cookie 失效
            code, logout_res = call("POST", "/api/auth/logout", {})
            self.assertEqual(code, 200)
            self.assertTrue(logout_res["ok"])
            code, after_logout = call("GET", "/api/state")
            self.assertEqual(code, 401)
            code, after_logout2 = http_call(base, "GET", "/api/state", cookie=new_cookie)
            self.assertEqual(code, 200)
        finally:
            for tid in created_ids:
                try:
                    mgr.stop_tunnel(tid, quiet=True)
                except Exception:
                    pass
            for t in list(mgr.tunnels):
                try:
                    mgr.stop_tunnel(t["id"], quiet=True)
                except Exception:
                    pass
            server.shutdown()
            server.server_close()
            mgr.shutdown()
            thread.join(timeout=3)

if __name__ == "__main__":
    unittest.main(verbosity=2)
