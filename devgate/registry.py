"""devgate registry — the single source of truth for ports and domains.

Layout: ~/.config/devgate/registry.yaml

    version: 1
    defaults:
      suffix: test
      block_start: 8700
      block_end: 8869
      block_size: 10
    projects:
      demo:
        path: ~/projects/demo
        status: active
        services:
          web: {port: 8700, explicit: true, env_var: DEMO_WEB_PORT}

Domain rule: ``<service>.<project>.<suffix>``; ``<project>.<suffix>`` is the
project entry (proxies straight through when the project has exactly one
service, otherwise renders a navigation page).
"""

from __future__ import annotations

import os
import socket

from . import miniyaml

# ── 路径解析 ──────────────────────────────────────────────────
# 坑（2026-10-18 实测）：守护进程以 root 跑在 launchd 下时 **HOME 环境变量不存在**，
# os.path.expanduser("~") 会回退到 pwd 里 root 的家目录 /var/root —— 注册表就像凭空
# 消失了，表现为「所有域名都返回索引页、没有一个能转发」。所以不能只在导入时算一次
# ~，必须按下面的优先级解析：
#   1) DEVGATE_CONFIG 环境变量显式指定（plist 里写死，最稳）；
#   2) 有 HOME 时走 ~/.config/devgate（CLI / 用户态）；
#   3) 都没有时走 DAEMON_CONFIG_DIR（root 守护进程兜底）。
# ~/.config/devgate 是 /usr/local/devgate/config 的**目录软链**，两边看到的是同一个
# 文件：root 读的是 TCC 管不到的 /usr/local，用户写的还是熟悉的 ~/.config 路径。
DAEMON_CONFIG_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")


def _config_dir():
    env = os.environ.get("DEVGATE_CONFIG")
    if env:
        return env
    home = os.environ.get("HOME")
    if home:
        return os.path.join(home, ".config", "devgate")
    return DAEMON_CONFIG_DIR


def config_dir():
    """当前生效的配置目录（惰性解析，不要在导入时固化）。"""
    return _config_dir()


def registry_path():
    """当前生效的 registry.yaml 路径。"""
    return os.path.join(_config_dir(), "registry.yaml")


def ports_env_path():
    home = os.environ.get("HOME")
    base = os.path.join(home, ".config") if home else DAEMON_CONFIG_DIR
    return os.path.join(base, "trading-ports.env")


# 兼容旧引用；CLI 场景下 HOME 一定存在，取值正确。守护进程请用 registry_path()。
REGISTRY_PATH = registry_path()
CONFIG_DIR = _config_dir()
PORTS_ENV = ports_env_path()

DEFAULTS = {
    "suffix": "test",
    "block_start": 8700,
    "block_end": 8869,
    "block_size": 10,
}


class RegistryError(Exception):
    pass


def _blank():
    return {"version": 1, "defaults": dict(DEFAULTS), "projects": {}}


def load(path: str = None):
    path = path or registry_path()
    if not os.path.exists(path):
        return _blank()
    with open(path, "r", encoding="utf-8") as fh:
        try:
            data = miniyaml.load(fh.read())
        except miniyaml.YamlError as exc:
            raise RegistryError("registry.yaml 解析失败: %s" % exc)
    if not isinstance(data, dict):
        raise RegistryError("registry.yaml 根节点必须是映射")
    data.setdefault("version", 1)
    data.setdefault("projects", {})
    defaults = dict(DEFAULTS)
    defaults.update(data.get("defaults") or {})
    data["defaults"] = defaults
    return data


def save(data, path: str = None):
    path = path or registry_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(miniyaml.dump(data))
    os.replace(tmp, path)


def defaults(data):
    return data.get("defaults") or DEFAULTS


def projects(data):
    """Always returns the dict that is actually attached to `data`.

    `data.get("projects") or {}` is a trap here: an empty dict is falsy, so it
    hands back a brand-new dict and every mutation is silently dropped.
    """
    projs = data.get("projects")
    if not isinstance(projs, dict):
        projs = data["projects"] = {}
    return projs


def get_project(data, name):
    return projects(data).get(name)


def services(data, name):
    proj = get_project(data, name)
    if not isinstance(proj, dict):
        return {}
    svcs = proj.get("services")
    return svcs if isinstance(svcs, dict) else {}


def used_ports(data):
    out = set()
    for proj in projects(data).values():
        for svc in (proj.get("services") or {}).values():
            port = svc.get("port")
            if port:
                out.add(int(port))
    return out


def port_in_use(port, host="127.0.0.1", timeout=0.3) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        sock.close()


def allocate_port(data, project, service):
    """Pick a port for a new service.

    Reuses the project's existing block when it has one (so a project's
    services stay consecutive); otherwise takes the first fully-free block.
    Never returns a port already claimed elsewhere in the registry, nor one
    that is actually listening right now.
    """
    cfg = defaults(data)
    size = int(cfg["block_size"])
    start = int(cfg["block_start"])
    end = int(cfg["block_end"])
    taken = used_ports(data)

    proj = get_project(data, project) or {}
    existing = [int(s.get("port")) for s in (proj.get("services") or {}).values() if s.get("port")]
    if existing:
        base = (min(existing) // size) * size
        for port in range(base, base + size):
            if port not in taken and not port_in_use(port):
                return port

    for base in range(start, end - size + 2, size):
        block = list(range(base, base + size))
        if any(p in taken for p in block):
            continue
        for port in block:
            if port_in_use(port):
                break
        else:
            return block[0]
    raise RegistryError("没有可用端口块（%d-%d 已满），请调整 defaults.block_*" % (start, end))


def register(data, project, service, port=None, path=None, env_var=None,
             explicit=False, status="active", cmd=None, stop=None, cwd=None,
             project_cmd=None, project_stop=None):
    projs = projects(data)
    proj = projs.setdefault(project, {})
    if path:
        proj["path"] = path
    proj.setdefault("status", status)
    svcs = proj.get("services")
    if not isinstance(svcs, dict):
        svcs = proj["services"] = {}
    svc = svcs.setdefault(service, {})
    if port is None:
        # ⚠️ 已登记的服务必须保留原端口。曾经这里无条件 allocate_port()，
        # 结果 `register demo web --cmd ...`（只想改命令）把 explicit
        # 端口 8700 悄悄改成了别的 —— 只改元数据不该动端口。
        port = svc.get("port") or allocate_port(data, project, service)
        if "explicit" not in svc:
            svc["explicit"] = False
    else:
        port = int(port)
        svc["explicit"] = bool(explicit)
    svc["port"] = port
    if env_var:
        svc["env_var"] = env_var
    elif "env_var" not in svc:
        svc["env_var"] = "%s_%s_PORT" % (project.upper().replace("-", "_"),
                                         service.upper().replace("-", "_"))
    if cmd is not None:                 # 空串表示"显式清除"
        svc["cmd"] = cmd
    if stop is not None:
        svc["stop"] = stop
    if cwd is not None:
        svc["cwd"] = cwd
    if project_cmd is not None:         # 项目级：一条命令带起全部服务
        proj["cmd"] = project_cmd
    if project_stop is not None:
        proj["stop"] = project_stop
    for key, val in (("cmd", cmd), ("stop", stop), ("cwd", cwd)):
        if val == "":
            svc.pop(key, None)
    for key, val in (("cmd", project_cmd), ("stop", project_stop)):
        if val == "":
            proj.pop(key, None)
    return port


def suffix(data):
    return str(defaults(data).get("suffix", "test"))


# ── hub（站点中心）──────────────────────────────────────────────
# hub 不是注册项目，而是网关内置的保留域名：它没有端口、没有 cmd，不该被
# 端口分配 / doctor 的项目扫描 / devgate start 当成真实服务。用独立的内部
# 标记 HUB_PROJECT 走特殊路由分支，projects 里完全不出现它。
# `hub` 因此是保留项目名，doctor.scan 会检查有没有人占用。
HUB_NAME = "hub"
HUB_PROJECT = "__hub__"


def hub_domain(data):
    """站点中心的保留域名：hub.<suffix>。"""
    return "%s.%s" % (HUB_NAME, suffix(data))


def hub_config(data):
    """registry 里的 `hub:` 配置段（标题 / 分组 / 外网链接），缺省为空。"""
    cfg = data.get("hub")
    return cfg if isinstance(cfg, dict) else {}


def all_hosts(data):
    """所有需要写进 /etc/hosts 的域名 = 项目域名 + hub 保留域名。"""
    return [d for d, _p, _s in all_domains(data)] + [hub_domain(data)]


def domain_for(data, project, service=None):
    suf = suffix(data)
    if service:
        return "%s.%s.%s" % (service, project, suf)
    return "%s.%s" % (project, suf)


def all_domains(data):
    """Every domain the gateway should answer for -> (domain, project, service|None)."""
    out = []
    for name in sorted(projects(data)):
        out.append((domain_for(data, name), name, None))
        for svc in sorted(services(data, name)):
            out.append((domain_for(data, name, svc), name, svc))
    return out


def resolve(data, host):
    """Map a Host header to (project, service, port).

    Returns None when unknown; ('<project>', None, None) when the host is a
    project entry that should render the navigation page;
    (HUB_PROJECT, None, None) for the built-in hub page.
    """
    host = (host or "").split(":")[0].strip().lower().rstrip(".")
    if not host:
        return None
    if host == hub_domain(data):
        return (HUB_PROJECT, None, None)
    for domain, project, service in all_domains(data):
        if domain == host:
            if service is None:
                svcs = services(data, project)
                if len(svcs) == 1:
                    only = sorted(svcs)[0]
                    return project, only, int(svcs[only]["port"])
                return project, None, None
            return project, service, int(services(data, project)[service]["port"])
    return None


def env_lines(data):
    """Render the legacy ~/.config/trading-ports.env from the registry."""
    lines = [
        "# 本文件由 devgate 生成，请勿手工编辑",
        "# 唯一事实源: ~/.config/devgate/registry.yaml",
        "# 重新生成: devgate env --write",
        "",
    ]
    for name in sorted(projects(data)):
        proj = projects(data)[name]
        lines.append("# %s" % name)
        for svc in sorted(services(data, name)):
            meta = services(data, name)[svc]
            var = meta.get("env_var") or "%s_%s_PORT" % (name.upper().replace("-", "_"),
                                                         svc.upper().replace("-", "_"))
            lines.append("%s=%s" % (var, meta["port"]))
        lines.append("")
    return "\n".join(lines)
