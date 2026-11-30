"""scaffold（scripts/web.sh 生成器）的回归测试。"""

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from devgate import registry, scaffold  # noqa: E402


def _data():
    return {
        "version": 1,
        "defaults": {"suffix": "test", "block_start": 8700,
                     "block_end": 8869, "block_size": 10},
        "projects": {},
    }


class RenderTests(unittest.TestCase):
    def test_single_service_renders_cmd_and_port(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082,
                          env_var="DEMO_PORT", cmd="python3 web/server.py")
        text = scaffold.render(d, "demo")
        self.assertIn("DEMO_PORT=\"${DEMO_PORT:-$(dg_port demo web 8082)}\"",
                      text)
        self.assertIn("echo 'python3 web/server.py'", text)
        self.assertIn('SERVICES=("web")', text)
        self.assertIn("--web) PICK=\"$PICK web\"", text)

    def test_cwd_and_flag(self):
        d = _data()
        registry.register(d, "demo", "frontend", port=5175,
                          cwd="extension", cmd="npm run dev")
        text = scaffold.render(d, "demo")
        self.assertIn('echo "$ROOT/extension"', text)
        self.assertIn("--frontend)", text)

    def test_cmd_with_quotes_survives(self):
        """命令里的引号必须能在生成的脚本里原样展开。"""
        d = _data()
        registry.register(d, "demo", "web", port=8700,
                          env_var="DEMO_WEB_PORT",
                          cmd='npm run dev -- --port "$DEMO_WEB_PORT"')
        text = scaffold.render(d, "demo")
        self.assertIn("--port \"$DEMO_WEB_PORT\"", text)

    def test_port_listening_uses_noproxy(self):
        """有 HTTP 代理时 curl 会走代理，端口可达会恒为真。"""
        for proj in ("demo",):
            d = _data()
            registry.register(d, proj, "web", port=8082, cmd="true")
            text = scaffold.render(d, proj)
            self.assertIn("--noproxy '*'", text)

    def test_no_services(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082)
        d["projects"]["demo"]["services"] = {}
        with self.assertRaises(ValueError):
            scaffold.render(d, "demo")


class RelinkTests(unittest.TestCase):
    def test_relink_moves_real_cmd_to_raw(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082, cmd="python3 s.py")
        n = scaffold.relink(d, "demo")
        svc = registry.services(d, "demo")["web"]
        self.assertEqual(svc["cmd"], "bash scripts/web.sh start --web")
        self.assertEqual(svc["raw_cmd"], "python3 s.py")
        self.assertGreater(n, 0)

    def test_rerender_after_relink_is_not_recursive(self):
        """第二次生成不能把 web.sh 自己当成原始命令（曾实测出无限套娃）。"""
        d = _data()
        registry.register(d, "demo", "web", port=8082, cmd="python3 s.py")
        scaffold.relink(d, "demo")
        text = scaffold.render(d, "demo")
        self.assertIn("echo 'python3 s.py'", text)
        self.assertNotIn("bash scripts/web.sh start --web", text.split("svc_cmd")[-1])

    def test_relink_twice_is_idempotent(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082, cmd="python3 s.py")
        scaffold.relink(d, "demo")
        first = dict(registry.services(d, "demo")["web"])
        scaffold.relink(d, "demo")
        self.assertEqual(first, registry.services(d, "demo")["web"])

    def test_project_level_cmd_when_all_services_have_cmd(self):
        d = _data()
        registry.register(d, "demo", "backend", port=8000, cmd="a")
        registry.register(d, "demo", "frontend", port=5173, cmd="b")
        scaffold.relink(d, "demo")
        proj = d["projects"]["demo"]
        self.assertEqual(proj["cmd"], "bash scripts/web.sh start")
        self.assertEqual(proj["stop"], "bash scripts/web.sh stop")

    def test_no_project_level_when_service_missing_cmd(self):
        d = _data()
        registry.register(d, "demo", "backend", port=8000, cmd="a")
        registry.register(d, "demo", "frontend", port=5173)
        scaffold.relink(d, "demo")
        self.assertNotIn("cmd", d["projects"]["demo"])

    def test_service_without_cmd_is_untouched(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082)
        self.assertEqual(scaffold.relink(d, "demo"), 0)
        self.assertNotIn("cmd", registry.services(d, "demo")["web"])


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="devgate-scaffold-")
        self.root = os.path.join(self.tmp, "proj")
        os.makedirs(self.root)

    def _data(self, cmd="python3 s.py"):
        d = _data_ = {
            "version": 1,
            "defaults": {"suffix": "test"},
            "projects": {},
        }
        registry.register(d, "demo", "web", port=8082,
                          path=self.root, cmd=cmd)
        return d

    def test_writes_executable_script(self):
        d = self._data()
        out, is_new = scaffold.write_web_sh(d, "demo")
        self.assertTrue(is_new)
        self.assertTrue(os.path.exists(out))
        self.assertEqual(oct(os.stat(out).st_mode)[-3:], "755")

    def test_existing_file_not_overwritten_without_force(self):
        d = self._data()
        scaffold.write_web_sh(d, "demo")
        out, is_new = scaffold.write_web_sh(d, "demo")
        self.assertFalse(is_new)
        with open(out) as fh:
            pass

    def test_force_overwrites(self):
        d = self._data()
        out, _ = scaffold.write_web_sh(d, "demo")
        with open(out, "w") as fh:
            fh.write("# hand edited\n")
        out, is_new = scaffold.write_web_sh(d, "demo", force=True)
        self.assertTrue(is_new)
        with open(out) as fh:
            self.assertIn("devgate", fh.read())

    def test_missing_path(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082, cmd="x")
        with self.assertRaises(ValueError):
            scaffold.write_web_sh(d, "demo")

    def test_generated_script_is_bash_valid(self):
        d = self._data()
        out, _ = scaffold.write_web_sh(d, "demo")
        rc = subprocess.run(["bash", "-n", out], capture_output=True)
        self.assertEqual(rc.returncode, 0, rc.stderr.decode())

    def test_generated_script_status_runs(self):
        """status 不启动任何东西，可以安全实跑。"""
        d = self._data()
        out, _ = scaffold.write_web_sh(d, "demo")
        rc = subprocess.run(["bash", out, "status"], capture_output=True,
                            text=True, timeout=30)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertIn("web", rc.stdout)

    def test_generated_script_rejects_unknown_flag(self):
        d = self._data()
        out, _ = scaffold.write_web_sh(d, "demo")
        rc = subprocess.run(["bash", out, "start", "--nope"],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(rc.returncode, 1)
        self.assertIn("未知参数", rc.stderr + rc.stdout)


class RegisterPreservesPort(unittest.TestCase):
    """改元数据不该动端口 —— 曾经把 explicit 8082 悄悄改成 8080。"""

    def test_reregister_keeps_port(self):
        d = _data()
        registry.register(d, "demo", "web", port=8082, explicit=True)
        registry.register(d, "demo", "web", cmd="python3 s.py")
        svc = registry.services(d, "demo")["web"]
        self.assertEqual(svc["port"], 8082)
        self.assertTrue(svc["explicit"])
        self.assertEqual(svc["cmd"], "python3 s.py")

    def test_new_service_still_allocates(self):
        d = _data()
        registry.register(d, "demo", "web")
        self.assertEqual(registry.services(d, "demo")["web"]["port"], 8700)


if __name__ == "__main__":
    unittest.main()
