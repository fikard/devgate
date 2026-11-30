import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

from devgate import registry, service  # noqa: E402
from devgate.cli import normalize_argv  # noqa: E402

SAMPLE = """
version: 1
defaults:
  suffix: test
projects:
  astock:
    path: ~/WorkBuddy/astock-signal-monitor
    cmd: bash scripts/web.sh start
    stop: bash scripts/web.sh stop
    services:
      monitor: {port: 8765, env_var: ASTOCK_MONITOR_PORT}
      sim: {port: 8770, env_var: ASTOCK_SIM_PORT, cmd: bash scripts/web.sh start --sim}
  ssc:
    path: ~/self_project/stock-signal-creator
    services:
      web: {port: 8766, env_var: SSC_WEB_PORT}
"""


def _data():
    from devgate import miniyaml
    return miniyaml.load(SAMPLE)


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.d = _data()

    def _r(self, t):
        tgt = service.resolve(self.d, t)
        return (tgt.project, tgt.service)

    def test_full_domain(self):
        self.assertEqual(self._r("monitor.astock.test"), ("astock", "monitor"))

    def test_domain_without_suffix(self):
        self.assertEqual(self._r("monitor.astock"), ("astock", "monitor"))

    def test_project_domain_is_project_level(self):
        self.assertEqual(self._r("astock.test"), ("astock", None))

    def test_bare_project(self):
        self.assertEqual(self._r("astock"), ("astock", None))

    def test_slash_form(self):
        self.assertEqual(self._r("astock/monitor"), ("astock", "monitor"))

    def test_with_scheme_and_path(self):
        self.assertEqual(self._r("http://monitor.astock.test/foo"), ("astock", "monitor"))

    def test_single_service_project_domain(self):
        """单服务项目：web.ssc.test 应解析到服务而不是项目。"""
        self.assertEqual(self._r("web.ssc.test"), ("ssc", "web"))

    def test_unknown_project(self):
        with self.assertRaises(service.BadTarget):
            self._r("nope.test")

    def test_unknown_service(self):
        with self.assertRaises(service.BadTarget):
            self._r("db.astock.test")


class CmdLookupTests(unittest.TestCase):
    def setUp(self):
        self.d = _data()

    def test_service_overrides_project(self):
        self.assertEqual(service.start_cmd(self.d, "astock", "sim"),
                         "bash scripts/web.sh start --sim")

    def test_falls_back_to_project_cmd(self):
        self.assertEqual(service.start_cmd(self.d, "astock", "monitor"),
                         "bash scripts/web.sh start")

    def test_missing_cmd_is_none(self):
        self.assertIsNone(service.start_cmd(self.d, "ssc", "web"))

    def test_workdir_expands_path(self):
        wd = service.workdir(self.d, "astock", "monitor")
        self.assertTrue(wd and wd.startswith("/") and "~" not in wd)


class EnvTests(unittest.TestCase):
    def setUp(self):
        self.d = _data()
        self._saved = os.environ.copy()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved)

    def test_injects_port_env(self):
        env = service.build_env(self.d, "astock", "monitor")
        self.assertEqual(env["ASTOCK_MONITOR_PORT"], "8765")
        self.assertEqual(env["ASTOCK_SIM_PORT"], "8770")   # 全家桶脚本也要拿到

    def test_scrubs_python_vars(self):
        os.environ["PYTHONHOME"] = "/bad"
        os.environ["PYTHONPATH"] = "/bad"
        env = service.build_env(self.d, "astock", "monitor")
        self.assertNotIn("PYTHONHOME", env)
        self.assertNotIn("PYTHONPATH", env)

    def test_keeps_conda(self):
        """别顺手清 CONDA_*：没 venv 的项目（ssc）就靠 conda 里的包活着。"""
        os.environ["CONDA_PREFIX"] = "/Users/fikard/miniconda3"
        env = service.build_env(self.d, "ssc", "web")
        self.assertEqual(env["CONDA_PREFIX"], "/Users/fikard/miniconda3")

    def test_user_path_drops_agent_dirs(self):
        p = service.user_path("/x/.workbuddy/binaries/python/bin:/usr/bin")
        self.assertNotIn(".workbuddy", p)
        self.assertIn("/usr/bin", p)

    def test_user_path_keeps_local_bin(self):
        """devgate 自己装在 /usr/local/bin，摘 PATH 时不能把它弄丢。"""
        p = service.user_path("/some/where")
        self.assertIn("/usr/local/bin", p)


class ArgvTests(unittest.TestCase):
    def test_canonical(self):
        self.assertEqual(normalize_argv(["start", "monitor.astock.test"]),
                         ["start", "monitor.astock.test"])

    def test_domain_first(self):
        self.assertEqual(normalize_argv(["monitor.astock.test", "start"]),
                         ["start", "monitor.astock.test"])

    def test_domain_prefix(self):
        self.assertEqual(normalize_argv(["domain", "start", "monitor.astock.test"]),
                         ["start", "monitor.astock.test"])

    def test_domain_prefix_domain_first(self):
        self.assertEqual(normalize_argv(["domain", "monitor.astock.test", "stop"]),
                         ["stop", "monitor.astock.test"])

    def test_alias_up(self):
        self.assertEqual(normalize_argv(["up", "astock"]), ["start", "astock"])

    def test_unrelated_untouched(self):
        self.assertEqual(normalize_argv(["list"]), ["list"])

    def test_global_flag_untouched(self):
        self.assertEqual(normalize_argv(["--registry", "/tmp/x", "list"]),
                         ["--registry", "/tmp/x", "list"])


if __name__ == "__main__":
    unittest.main()
