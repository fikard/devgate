import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

from devgate import gateway, miniyaml, registry  # noqa: E402

SAMPLE = """
# comment
version: 1
defaults:
  suffix: test
  block_start: 8700
  block_end: 8869
  block_size: 10
projects:
  astock:
    path: ~/WorkBuddy/astock-signal-monitor
    status: active
    services:
      monitor: {port: 8765, explicit: true, env_var: ASTOCK_MONITOR_PORT}
      sim:
        port: 8770
        explicit: true
  ssc:
    path: ~/self_project/stock-signal-creator
    services:
      web: {port: 8766, explicit: true, env_var: STOCK_SIGNAL_CREATOR_WEB_PORT}
"""

HUB_SAMPLE = """
version: 1
defaults:
  suffix: test
projects:
  astock:
    path: ~/WorkBuddy/astock-signal-monitor
    services:
      monitor: {port: 8765, explicit: true}
      sim: {port: 8770, explicit: true}
  ssc:
    services:
      web: {port: 8766, explicit: true}
hub:
  title: 站点中心
  default_group: 其他
  groups:
    投研: [astock]
  external:
    web.ssc.test: https://ssc.example.com
    monitor.astock.test: javascript:alert(1)
"""


class MiniYamlTest(unittest.TestCase):
    def test_roundtrip(self):
        data = miniyaml.load(SAMPLE)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["projects"]["astock"]["services"]["monitor"]["port"], 8765)
        self.assertTrue(data["projects"]["astock"]["services"]["monitor"]["explicit"])
        again = miniyaml.load(miniyaml.dump(data))
        self.assertEqual(again, data)

    def test_flow_and_block_mix(self):
        data = miniyaml.load(SAMPLE)
        self.assertEqual(data["projects"]["astock"]["services"]["sim"]["port"], 8770)
        self.assertEqual(data["projects"]["ssc"]["services"]["web"]["port"], 8766)

    def test_scalars(self):
        data = miniyaml.load("a: true\nb: 'true'\nc: null\nd: 1.5\ne: [1, 2]\nf: {}\n")
        self.assertEqual(data["a"], True)
        self.assertEqual(data["b"], "true")
        self.assertIsNone(data["c"])
        self.assertEqual(data["d"], 1.5)
        self.assertEqual(data["e"], [1, 2])
        self.assertEqual(data["f"], {})

    def test_error_on_bad_indent(self):
        with self.assertRaises(miniyaml.YamlError):
            miniyaml.load("a:\n  b: 1\n c: 2\n")


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "registry.yaml")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(SAMPLE)
        self.data = registry.load(self.path)

    def test_domains(self):
        self.assertEqual(registry.domain_for(self.data, "astock", "monitor"),
                         "monitor.astock.test")
        self.assertEqual(registry.domain_for(self.data, "astock"), "astock.test")

    def test_resolve_multi_service_is_nav(self):
        self.assertEqual(registry.resolve(self.data, "astock.test"), ("astock", None, None))
        self.assertEqual(registry.resolve(self.data, "sim.astock.test"), ("astock", "sim", 8770))

    def test_resolve_single_service_passthrough(self):
        self.assertEqual(registry.resolve(self.data, "ssc.test"), ("ssc", "web", 8766))
        self.assertEqual(registry.resolve(self.data, "web.ssc.test"), ("ssc", "web", 8766))

    def test_resolve_unknown(self):
        self.assertIsNone(registry.resolve(self.data, "nope.test"))
        self.assertIsNone(registry.resolve(self.data, ""))

    def test_allocate_avoids_taken(self):
        port = registry.allocate_port(self.data, "brandnew", "web")
        self.assertNotIn(port, registry.used_ports(self.data))
        self.assertEqual(port % 10, 0, "新项目应拿到块首端口")

    def test_allocate_reuses_project_block(self):
        registry.register(self.data, "projx", "one", port=8700, explicit=True)
        port = registry.register(self.data, "projx", "two")
        self.assertEqual(port, 8701)

    def test_env_lines(self):
        text = registry.env_lines(self.data)
        self.assertIn("ASTOCK_MONITOR_PORT=8765", text)
        self.assertIn("STOCK_SIGNAL_CREATOR_WEB_PORT", text)

    def test_save_then_load(self):
        registry.register(self.data, "projy", "web")
        registry.save(self.data, self.path)
        again = registry.load(self.path)
        self.assertIn("projy", again["projects"])


class TestConfigPath(unittest.TestCase):
    """守护进程下 HOME 缺失导致注册表"消失"的回归测试。

    2026-10-18 实测：launchd 以 root 跑时没有 HOME，os.path.expanduser("~")
    回退到 /var/root，网关读不到注册表 → 所有域名都返回索引页。
    """

    def _resolve(self, env):
        old = {k: os.environ.get(k) for k in ("HOME", "DEVGATE_CONFIG")}
        for k in ("HOME", "DEVGATE_CONFIG"):
            os.environ.pop(k, None)
        os.environ.update({k: v for k, v in env.items() if v is not None})
        try:
            return registry.config_dir(), registry.registry_path()
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v

    def test_home_set(self):
        d, p = self._resolve({"HOME": "/Users/fikard"})
        self.assertEqual(d, "/Users/fikard/.config/devgate")
        self.assertTrue(p.endswith("registry.yaml"))

    def test_no_home_falls_back_to_daemon_dir(self):
        d, p = self._resolve({})
        self.assertEqual(d, registry.DAEMON_CONFIG_DIR)
        self.assertEqual(p, os.path.join(registry.DAEMON_CONFIG_DIR, "registry.yaml"))

    def test_devgate_config_wins(self):
        d, _ = self._resolve({"HOME": "/Users/fikard", "DEVGATE_CONFIG": "/tmp/dgx"})
        self.assertEqual(d, "/tmp/dgx")

    def test_daemon_and_user_see_same_file(self):
        """~/.config/devgate 必须是 /usr/local/devgate/config 的目录软链。"""
        user = os.path.expanduser("~/.config/devgate")
        if not os.path.islink(user):
            self.skipTest("尚未建软链（未安装）")
        self.assertTrue(os.path.isdir(user), "软链断了，~/.config/devgate 不是目录")
        a = os.path.realpath(os.path.join(user, "registry.yaml"))
        b = os.path.realpath(os.path.join(registry.DAEMON_CONFIG_DIR, "registry.yaml"))
        self.assertEqual(a, b)


class WrapperSymlinkTests(unittest.TestCase):
    """bin/devgate 被软链到别处（/usr/local/bin/devgate）后仍要找对根目录。

    踩过的坑：只做 dirname/.. 时，从 /usr/local/bin 调用会解析成 /usr/local
    （少一层），拼出 /usr/local/devgate/cli.py —— 文件不存在，但报错看着像
    路径对得上。所以 wrapper 必须先解开软链。
    """

    def _wrapper(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(here, "bin", "devgate")

    def test_via_symlink(self):
        wrapper = self._wrapper()
        if not os.path.exists(wrapper):
            self.skipTest("bin/devgate 不存在")
        tmp = tempfile.mkdtemp()
        try:
            link = os.path.join(tmp, "devgate")
            os.symlink(wrapper, link)
            out = subprocess.run(["bash", link, "--help"], capture_output=True,
                                 text=True, timeout=60)
            combined = out.stdout + out.stderr
            self.assertNotIn("找不到入口", combined, combined)
            self.assertNotIn("No such file or directory", combined, combined)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_via_symlinked_parent_dir(self):
        """整层目录被软链（~/Desktop/self_project/devgate 就是这个情况）。"""
        wrapper = self._wrapper()
        if not os.path.exists(wrapper):
            self.skipTest("bin/devgate 不存在")
        root = os.path.dirname(os.path.dirname(wrapper))
        tmp = tempfile.mkdtemp()
        try:
            os.symlink(root, os.path.join(tmp, "dg"))
            out = subprocess.run(["bash", os.path.join(tmp, "dg", "bin", "devgate"),
                                  "port", "astock", "monitor"],
                                 capture_output=True, text=True, timeout=60)
            self.assertNotIn("找不到入口", out.stderr, out.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class HubTest(unittest.TestCase):
    """站点中心：保留域名路由、registry 驱动、页面安全与现有页面回归。"""

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.path = os.path.join(tmp, "registry.yaml")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(HUB_SAMPLE)
        self.data = registry.load(self.path)

    def test_hub_domain_and_hosts(self):
        self.assertEqual(registry.hub_domain(self.data), "hub.test")
        hosts = registry.all_hosts(self.data)
        self.assertIn("hub.test", hosts)
        self.assertEqual(len(hosts), len(registry.all_domains(self.data)) + 1)

    def test_hosts_block_contains_hub_and_clear_empties_it(self):
        """卸载走 hosts clear，不能残留 hub.test。"""
        from devgate import hosts
        block = hosts.render_block(registry.all_hosts(self.data))
        self.assertIn("hub.test", block)
        self.assertNotIn("hub.test", hosts.render_block([]))

    def test_resolve_hub_and_no_regression(self):
        self.assertEqual(registry.resolve(self.data, "hub.test"),
                         (registry.HUB_PROJECT, None, None))
        self.assertEqual(registry.resolve(self.data, "astock.test"), ("astock", None, None))
        self.assertEqual(registry.resolve(self.data, "monitor.astock.test"),
                         ("astock", "monitor", 8765))
        self.assertIsNone(registry.resolve(self.data, "nope.test"))

    def test_hub_config_roundtrip(self):
        """devgate seed / import 会 save() 整个 registry，hub 段不能被写坏。"""
        again = miniyaml.load(miniyaml.dump(self.data))
        self.assertEqual(again["hub"]["groups"]["投研"], ["astock"])
        self.assertEqual(again["hub"]["external"]["web.ssc.test"],
                         "https://ssc.example.com")
        self.assertEqual(again, self.data)

    def test_hub_sections_never_drop_projects(self):
        sections, _ext = gateway.hub_sections(self.data)
        listed = [n for _g, names in sections for n in names]
        self.assertEqual(sorted(listed), sorted(registry.projects(self.data)))

    def test_hub_page_lists_every_service(self):
        page = gateway.hub_page(self.data).decode("utf-8")
        for name in registry.projects(self.data):
            for svc in registry.services(self.data, name):
                self.assertIn(registry.domain_for(self.data, name, svc), page)
        self.assertIn("3 个服务", page)
        self.assertIn("站点中心", page)

    def test_hub_external_whitelist_and_protocol(self):
        page = gateway.hub_page(self.data).decode("utf-8")
        self.assertIn("https://ssc.example.com", page)
        self.assertIn("外网入口", page)
        self.assertNotIn("javascript:", page)

    def test_hub_escapes_registry_text(self):
        registry.projects(self.data)["ssc"]["path"] = "<script>alert(1)</script>"
        page = gateway.hub_page(self.data).decode("utf-8")
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_hub_ui_sections_and_responsive_css(self):
        """UI 改版只动呈现：区块结构 / 响应式样式在，数据仍全部可见。"""
        page = gateway.hub_page(self.data).decode("utf-8")
        for label in ("项目概览", "分类亮点", "项目展示 · 当前可用",
                      "group-nav", "svc-table", "@media (max-width: 640px)"):
            self.assertIn(label, page)
        # 缺省介绍仍由 registry 的服务名现算，不维护第二份清单。
        self.assertIn("提供 monitor、sim 2 个入口", page)

    def test_hub_intro_override_and_escaping(self):
        """intro 来自项目文档总结并写进 registry；未填时回退到服务名摘要。"""
        self.data["projects"]["astock"]["intro"] = "<script>alert(1)</script>：A股信号提醒"
        page = gateway.hub_page(self.data).decode("utf-8")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;：A股信号提醒", page)
        self.assertNotIn("提供 monitor、sim 2 个入口", page)
        self.assertIn("提供 web 一个入口", page)

    def test_hub_active_badge_distinct(self):
        """active 用高亮徽标，其他状态保持中性，不能一眼看过去全是同款标签。"""
        self.assertIn("class='tag tag-active'>active", gateway._status_badge("active"))
        neutral = gateway._status_badge("paused")
        self.assertNotIn("tag-active", neutral)
        self.assertIn("paused", neutral)
        page = gateway.hub_page(self.data).decode("utf-8")
        self.assertIn("class='tag tag-active'>active</span>", page)

    def test_index_page_title_and_hub_link(self):
        """install.sh 靠 <title>devgate</title> 判定「注册表没读到」，别改。"""
        page = gateway.index_page(self.data).decode("utf-8")
        self.assertIn("<title>devgate</title>", page)
        self.assertIn("http://hub.test", page)

    def test_nav_and_down_link_back_to_hub(self):
        self.assertIn("http://hub.test",
                      gateway.nav_page(self.data, "astock").decode("utf-8"))
        self.assertIn("http://hub.test",
                      gateway.down_page(self.data, "astock", "monitor", 8765).decode("utf-8"))

    def test_real_registry_every_entry_is_listed(self):
        real = registry.load(registry.registry_path())
        if not registry.projects(real):
            self.skipTest("未安装 registry")
        page = gateway.hub_page(real).decode("utf-8")
        for name in registry.projects(real):
            for svc in registry.services(real, name):
                self.assertIn(registry.domain_for(real, name, svc), page)


if __name__ == "__main__":
    unittest.main()
