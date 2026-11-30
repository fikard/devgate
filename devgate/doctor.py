"""devgate doctor — machine-checkable compliance scan.

Two things it looks for:
  1. hard-coded ports in project scripts (should come from `devgate port`)
  2. projects that clearly expose a web service but are not in the registry

Designed to be run by humans, CI, or an agent before declaring a project done.
"""

from __future__ import annotations

import os
import re

from . import registry

# 扫描根由使用者指定：DEVGATE_SCAN_ROOTS（冒号分隔）或 doctor.scan(roots=[...])。
# portable 分支不再硬编码本机目录；master 基线保留原来的四根作为本机默认值。
SCAN_ROOTS = [p for p in os.environ.get("DEVGATE_SCAN_ROOTS", "").split(":") if p]
SCAN_SUBDIRS = ["", "personal", "trading", "opc"]

WEB_MARKERS = ("src/webapp.py", "web/index.html", "webapp.py")
SCRIPT_GLOBS = (".sh", ".py", ".js")
PORT_NUMBER = re.compile(r"(?<![\d.])([3-9]\d{3})(?![\d.])")
# 数据库/缓存/消息中间件端口，不是 web 服务端口，不参与 devgate 分配
NON_WEB_PORTS = frozenset([3306, 5432, 6379, 9200, 11211, 27017, 5672, 9092])
SKIP_DIRS = {"node_modules", ".git", "venv", ".venv", "dist", "__pycache__",
             ".pytest_cache", "build", ".next"}


def _walk(root, max_depth=3):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        depth = dirpath[len(root):].count(os.sep)
        if depth >= max_depth:
            dirnames[:] = []
        yield dirpath, filenames


def has_web_service(path):
    for marker in WEB_MARKERS:
        if os.path.exists(os.path.join(path, marker)):
            return True
    pkg = os.path.join(path, "web", "package.json")
    if os.path.exists(pkg):
        return True
    for name in ("serve-web.sh", "start_web.sh", "web.sh"):
        if os.path.exists(os.path.join(path, "scripts", name)):
            return True
    return False


def hardcoded_ports(path, limit=8):
    """[(relpath, lineno, number, line)] for script files."""
    hits = []
    for dirpath, filenames in _walk(path):
        for name in filenames:
            if not name.endswith(SCRIPT_GLOBS):
                continue
            full = os.path.join(dirpath, name)
            try:
                with open(full, "r", encoding="utf-8", errors="ignore") as fh:
                    lines = fh.readlines()
            except OSError:
                continue
            for lineno, line in enumerate(lines, 1):
                low = line.lower()
                if "port" not in low:
                    continue
                if low.lstrip().startswith(("#", "//", "*", "rem ")):
                    continue        # 注释里提到的端口号不算
                # 从 devgate 取端口的行（含兜底值）不算硬编码
                if "devgate" in low or "dg_port" in low:
                    continue
                for match in PORT_NUMBER.finditer(line):
                    if int(match.group(1)) in NON_WEB_PORTS:
                        continue
                    hits.append((os.path.relpath(full, path), lineno,
                                 match.group(1), line.rstrip()[:90]))
                    if len(hits) >= limit:
                        return hits
    return hits


def scan(data, roots=None, check_paths=True):
    """Return list of (level, message); level in {'error','warn','info'}."""
    findings = []
    known_paths = {}
    for name, proj in registry.projects(data).items():
        p = os.path.expanduser(proj.get("path", "") or "")
        if p:
            known_paths[os.path.realpath(p)] = name

    # 1. registered projects: path alive / port state
    for name in sorted(registry.projects(data)):
        proj = registry.projects(data)[name]
        raw = proj.get("path", "")
        p = os.path.expanduser(raw) if raw else ""
        if check_paths:
            if not raw:
                findings.append(("warn", "%s: 未登记 path" % name))
            elif not os.path.exists(p):
                findings.append(("error", "%s: path 不存在 -> %s" % (name, raw)))
        for svc in sorted(registry.services(data, name)):
            port = registry.services(data, name)[svc]["port"]
            if not registry.port_in_use(port):
                findings.append(("info", "%s/%s :%s 未监听" % (name, svc, port)))

        # 端口扫描按项目做一次即可（做在服务循环里会重复报）
        if p and os.path.isdir(p):
            for rel, lineno, num, line in hardcoded_ports(p, limit=6):
                # 规矩只卡"启动脚本"：scripts/*.sh 里写死端口 = error。
                # 变量兜底值、以及应用配置/源码里的可覆盖默认值，只提示。
                is_script = rel.endswith(".sh") or rel.startswith("scripts/")
                if ":-" in line or "${" in line:
                    sev = "warn"
                elif not is_script:
                    sev = "warn"
                else:
                    sev = "error"
                findings.append((sev, "%s: 硬编码端口 %s (%s:%d)"
                                 % (name, num, rel, lineno)))

    # 2. unregistered projects that look like they serve the web
    for root in (roots or SCAN_ROOTS):
        root = os.path.expanduser(root)
        if not os.path.isdir(root):
            continue
        if os.path.realpath(root) in known_paths:
            continue
        for sub in SCAN_SUBDIRS:
            base = os.path.join(root, sub) if sub else root
            if not os.path.isdir(base):
                continue
            try:
                entries = sorted(os.listdir(base))
            except OSError:
                continue
            for entry in entries:
                path = os.path.join(base, entry)
                if not os.path.isdir(path) or entry.startswith("."):
                    continue
                if os.path.realpath(path) in known_paths:
                    continue
                if has_web_service(path):
                    findings.append(("warn", "未登记但有 web 服务: %s" % path))

    # 3. hub 配置合规：保留域名不能被项目占用，外网链接必须安全且指向已登记域名
    if registry.HUB_NAME in registry.projects(data):
        findings.append(("error", "hub 是网关保留域名，不能作为项目名：http://%s 会被内置页抢占"
                         % registry.hub_domain(data)))
    cfg = registry.hub_config(data)
    ext = cfg.get("external") if isinstance(cfg.get("external"), dict) else {}
    known = set(registry.projects(data))
    all_domain_names = {d for d, _p, _s in registry.all_domains(data)}
    for domain, url in sorted(ext.items()):
        u = str(url or "").strip()
        if not (u.startswith("http://") or u.startswith("https://")):
            findings.append(("error", "hub.external[%s] 必须是 http(s) URL -> %s" % (domain, u)))
        elif str(domain) not in all_domain_names:
            findings.append(("warn", "hub.external[%s] 不是已登记的域名" % domain))
    groups = cfg.get("groups") if isinstance(cfg.get("groups"), dict) else {}
    for gname, members in groups.items():
        names = members if isinstance(members, list) else [members]
        for name in names:
            if str(name) not in known:
                findings.append(("warn", "hub.groups[%s] 里的 %s 未登记（该分组项会被忽略）"
                                 % (gname, name)))
    return findings
