#!/usr/bin/env python3
"""devgate CLI — local web gateway: one domain per project, no ports to remember."""

from __future__ import annotations

import argparse
import os
import sys

_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

from devgate import (doctor, gateway, hosts, miniyaml, registry,  # noqa: E402
                     scaffold, service)

# Projects that must exist in the registry but are absent from
# ~/.config/trading-ports.env (astock never got registered there).
SEED = {
    "astock": {
        "path": "~/WorkBuddy/astock-signal-monitor",
        "services": {
            "monitor": {"port": 8765, "env_var": "ASTOCK_MONITOR_PORT"},
            "sim": {"port": 8770, "env_var": "ASTOCK_SIM_PORT"},
        },
    },
}

# Where each imported project actually lives (import cannot guess spelling).
PATH_HINTS = {
    "astock": "~/WorkBuddy/astock-signal-monitor",
    "ssc": "~/self_project/stock-signal-creator",
    "stock-signal-creator": "~/self_project/stock-signal-creator",
    "travel-design": "~/Desktop/self_project/personal/travle_design",
    "investment-hub": "~/Desktop/self_project/trading/investment-hub",
    "ashare-selector": "~/Desktop/self_project/trading/ashare_selector",
    "reports-v1": "~/Desktop/self_project/trading/reports_v1",
    "gostock": "~/Desktop/self_project/trading/gostock",
    "plugin-monitor": "~/Desktop/self_project/opc/plugin_monitor",
    "portfoliosync": "~/Desktop/self_project/opc/portfoliosync",
    "capybara": "~/Desktop/game/capybara",
}

# 启停命令种子：项目/服务 → {cmd, stop, cwd}。
# 原则：**复用项目自己的脚本**，devgate 不发明新启动方式、不自建 PID 体系
# （否则会和项目现有的 PID 文件互相打架）。cwd 默认项目根目录。
# `devgate import` 会幂等补进 registry，所以重装/迁移后能自动恢复。
COMMANDS = {
    "astock": {
        "cmd": "bash scripts/web.sh start",
        "stop": "bash scripts/web.sh stop",
        "services": {
            "monitor": {"cmd": "bash scripts/web.sh start --monitor",
                        "stop": "bash scripts/web.sh stop --monitor"},
            "sim": {"cmd": "bash scripts/web.sh start --sim",
                    "stop": "bash scripts/web.sh stop --sim"},
        },
    },
    "ssc": {
        "services": {
            "web": {"cmd": "bash scripts/start_web.sh",
                    "stop": "bash scripts/stop_web.sh"},
        },
    },
    "ashare-selector": {
        "services": {
            # start.py 自带 --backend-only / --frontend-only / --stop / --status
            "web": {"cmd": "python3 start.py --backend-only --skip-deps",
                    "stop": "python3 start.py --stop"},
            "frontend": {"cmd": "python3 start.py --frontend-only --skip-deps",
                         "stop": "python3 start.py --stop"},
        },
    },
    "investment-hub": {
        "services": {
            "backend": {"cmd": "python3 start.py --backend-only --skip-deps",
                        "stop": "python3 start.py --stop"},
            "frontend": {"cmd": "python3 start.py --frontend-only --skip-deps",
                         "stop": "python3 start.py --stop"},
        },
    },
    "reports-v1": {
        "services": {
            "web": {"cmd": "python3 web/server.py"},   # 无 stop 脚本 → 按端口 kill
        },
    },
    "plugin-monitor": {
        "cmd": "bash start.sh",
        "stop": "bash stop.sh",
    },
    "travel-design": {
        "cmd": "bash start.sh",
        "stop": "bash stop.sh",
    },
    "capybara": {
        "cmd": "bash start.sh",                        # 无 stop.sh → 按端口 kill
    },
    "chartiq": {
        "services": {
            "backend": {"cwd": "backend",
                        "cmd": "uv run uvicorn app.main:app --host 127.0.0.1 "
                               "--port \"$CHARTIQ_BACKEND_PORT\""},
        },
    },
    "earnings-scanner": {
        "services": {
            "backend": {"cwd": "backend",
                        "cmd": "uv run uvicorn app.main:app --host 127.0.0.1 "
                               "--port \"$EARNINGS_SCANNER_BACKEND_PORT\""},
            "workers": {"cwd": "workers/api-gateway",
                        "cmd": "npx wrangler dev --port "
                               "\"$EARNINGS_SCANNER_WORKERS_PORT\""},
        },
    },
    "web-plugins": {
        "services": {
            "dev": {"cmd": "npm run dev -- --port \"$WEB_PLUGINS_DEV_PORT\""},
        },
    },
    "portfoliosync": {
        "services": {
            "frontend": {"cwd": "extension",
                         "cmd": "npm run dev -- --port "
                                "\"$PORTFOLIOSYNC_FRONTEND_PORT\""},
        },
    },
    # gostock 是 Wails 桌面应用（无 HTTP 服务），故意不填 cmd：
    # 猜一个命令会起出占着端口的错误进程，不如明确拒绝。
}

ROLE_SUFFIXES = ("backend", "frontend", "web", "api")

# Short project keys — keeps domains short and keeps `import` idempotent
# even when the env var spells the project out in full.
ALIASES = {
    "stock-signal-creator": "ssc",
}


def _derive(var: str):
    """INVESTMENT_HUB_BACKEND_PORT -> ('investment-hub', 'backend')."""
    name = var[:-5] if var.endswith("_PORT") else var
    low = name.lower()
    for role in ROLE_SUFFIXES:
        if low.endswith("_" + role):
            key = low[: -(len(role) + 1)].replace("_", "-")
            return ALIASES.get(key, key), role
    key = low.replace("_", "-")
    return ALIASES.get(key, key), "web"


def _parse_env_file(path: str):
    out = []
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if key.endswith("_PORT") and value.isdigit():
                out.append((key, int(value)))
    return out


def cmd_init(args):
    data = registry.load(args.registry)
    if os.path.exists(args.registry) and not args.force:
        print("registry 已存在: %s（--force 覆盖）" % args.registry)
        return 0
    registry.save(data, args.registry)
    print("已初始化 %s" % args.registry)
    return 0


def _seed_commands(data, force=False):
    """把 COMMANDS 里的启停命令补进 registry（只补缺失的，force 则覆盖）。"""
    filled = []
    for project, spec in COMMANDS.items():
        if project not in registry.projects(data):
            continue
        proj = registry.get_project(data, project)
        for key in ("cmd", "stop", "cwd"):
            if spec.get(key) and (force or not proj.get(key)):
                proj[key] = spec[key]
                filled.append("%s.%s" % (project, key))
        for svc, meta in (spec.get("services") or {}).items():
            if svc not in registry.services(data, project):
                continue
            node = registry.services(data, project)[svc]
            for key in ("cmd", "stop", "cwd"):
                if meta.get(key) and (force or not node.get(key)):
                    node[key] = meta[key]
                    filled.append("%s/%s.%s" % (project, svc, key))
    return filled


def cmd_seed(args):
    data = registry.load(args.registry)
    filled = _seed_commands(data, force=args.force)
    registry.save(data, args.registry)
    print("补入 %d 条启停命令%s" % (len(filled), ("：" + ", ".join(filled)) if filled else "（无新增）"))
    return 0


def cmd_web_sh(args):
    """生成项目统一的 scripts/web.sh，并把 registry 的 cmd 指向它。"""
    if not args.all and not args.project:
        print("error: 给一个项目名，或用 --all", file=sys.stderr)
        return 1
    if args.no_relink:
        args.relink = False
    data = registry.load(args.registry)
    targets = sorted(registry.projects(data)) if args.all else [args.project]
    wrote, skipped, relinked = [], [], 0
    for name in targets:
        if not registry.services(data, name):
            continue
        if not any(scaffold._cmd_for(data, name, s)
                   for s in registry.services(data, name)):
            skipped.append(name)
            continue
        try:
            out, is_new = scaffold.write_web_sh(data, name, force=args.force)
        except (ValueError, OSError) as exc:
            print("error: %s" % exc, file=sys.stderr)
            return 1
        if args.relink:
            relinked += scaffold.relink(data, name)
        wrote.append("%s%s" % (os.path.relpath(out, os.path.expanduser("~")),
                               "" if is_new else "（已存在，未覆盖）"))
    if relinked:
        registry.save(data, args.registry)
    for line in wrote:
        print("  %s" % line)
    if skipped:
        print("跳过（未登记 cmd，不知道怎么启动）: %s" % ", ".join(skipped))
    print("生成 %d 个脚本，改写了 %d 条 cmd/stop" % (len(wrote), relinked))
    return 0


def cmd_import(args):
    data = registry.load(args.registry)
    added = []
    for key, port in _parse_env_file(registry.PORTS_ENV):
        project, service = _derive(key)
        if service in registry.services(data, project):
            continue
        registry.register(data, project, service, port=port,
                          path=PATH_HINTS.get(project, ""),
                          env_var=key, explicit=True)
        added.append("%s/%s=%d" % (project, service, port))
    for project, spec in SEED.items():
        for service, meta in spec["services"].items():
            if service in registry.services(data, project):
                continue
            registry.register(data, project, service, port=meta["port"],
                              path=spec["path"], env_var=meta["env_var"],
                              explicit=True)
            added.append("%s/%s=%d" % (project, service, meta["port"]))
    filled = _seed_commands(data)
    registry.save(data, args.registry)
    print("导入 %d 项：%s" % (len(added), ", ".join(added) or "（无新增）"))
    if filled:
        print("补入启停命令 %d 条" % len(filled))
    return 0


def cmd_register(args):
    data = registry.load(args.registry)
    try:
        port = registry.register(data, args.project, args.service,
                                 port=args.port, path=args.path,
                                 env_var=args.env_var,
                                 explicit=args.port is not None,
                                 cmd=args.cmd, stop=args.stop, cwd=args.cwd,
                                 project_cmd=args.project_cmd,
                                 project_stop=args.project_stop)
    except registry.RegistryError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    registry.save(data, args.registry)
    print("已登记 %s/%s -> :%d  http://%s"
          % (args.project, args.service, port,
             registry.domain_for(data, args.project, args.service)))
    return 0


def cmd_port(args):
    data = registry.load(args.registry)
    svcs = registry.services(data, args.project)
    if args.service not in svcs:
        print("error: 未登记 %s/%s" % (args.project, args.service), file=sys.stderr)
        return 1
    print(svcs[args.service]["port"])
    return 0


def cmd_domain(args):
    data = registry.load(args.registry)
    print(registry.domain_for(data, args.project, args.service))
    return 0


def cmd_list(args):
    data = registry.load(args.registry)
    for name in sorted(registry.projects(data)):
        proj = registry.projects(data)[name]
        print("%-18s %s" % (name, registry.domain_for(data, name)))
        for svc in sorted(registry.services(data, name)):
            meta = registry.services(data, name)[svc]
            up = registry.port_in_use(meta["port"])
            print("   %-14s :%-6s %s  http://%s"
                  % (svc, meta["port"], "运行中" if up else "未启动",
                     registry.domain_for(data, name, svc)))
    return 0


def cmd_hub(args):
    """打印站点中心地址与 hub 配置摘要（入口维护自检用）。"""
    data = registry.load(args.registry)
    cfg = registry.hub_config(data)
    groups = cfg.get("groups") if isinstance(cfg.get("groups"), dict) else {}
    ext = cfg.get("external") if isinstance(cfg.get("external"), dict) else {}
    print("hub 域名:  http://%s" % registry.hub_domain(data))
    print("标题:      %s" % (cfg.get("title") or "devgate 站点中心（默认）"))
    print("分组:      %d 组" % len(groups))
    print("外网入口:  %d 条" % len(ext))
    for domain, url in sorted(ext.items()):
        print("   %-38s -> %s" % (domain, url))
    print("")
    print("入口全部来自 registry.yaml；改完执行 devgate hosts sync（需 sudo）。")
    return 0


def cmd_domains(args):
    """列出全部域名 → 服务 → 端口 → 状态 → 能不能用 devgate 启停。"""
    data = registry.load(args.registry)
    rows = []
    rows.append((registry.hub_domain(data), "devgate hub（内置页）", "-", "内置页", "—"))
    for name in sorted(registry.projects(data)):
        svcs = sorted(registry.services(data, name))
        multi = len(svcs) > 1
        if multi:
            rows.append((registry.domain_for(data, name),
                         "%s（%d 服务）" % (name, len(svcs)), "-", "导航页",
                         "✓" if (registry.get_project(data, name) or {}).get("cmd") else "—"))
        for svc in svcs:
            meta = registry.services(data, name)[svc]
            up = registry.port_in_use(meta["port"])
            can = "✓" if service.start_cmd(data, name, svc) else "—"
            rows.append((registry.domain_for(data, name, svc),
                         "%s/%s" % (name, svc), str(meta["port"]),
                         "运行中" if up else "未启动", can))
    if args.running:
        rows = [r for r in rows if r[3] == "运行中"]
    w = max([len(r[0]) for r in rows] + [4])
    print("%-*s  %-22s %-6s %-8s %s" % (w, "域名", "服务", "端口", "状态", "可启停"))
    print("%s  %s %s %s %s" % ("-" * w, "-" * 22, "-" * 6, "-" * 8, "-" * 6))
    for r in rows:
        print("%-*s  %-22s %-6s %-8s %s" % ((w,) + r))
    print("")
    print("启停: devgate start <域名> / devgate stop <域名>   （也可写 <域名> start）")
    return 0


def _report(project, results, action):
    ok = True
    for item in results:
        svc, good, msg = item
        label = "%s/%s" % (project, svc) if svc else project
        print("%s %-24s %s" % ("✓" if good else "✗", label, msg))
        ok = ok and good
    return 0 if ok else 1


def cmd_start(args):
    data = registry.load(args.registry)
    try:
        tgt = service.resolve(data, args.target)
    except service.BadTarget as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if tgt.is_project:
        return _report(tgt.project, service.start_all(data, tgt.project, args.wait), "start")
    return _report(tgt.project,
                   [(tgt.service,) + service.start_one(data, tgt.project, tgt.service, args.wait)],
                   "start")


def cmd_stop(args):
    data = registry.load(args.registry)
    try:
        tgt = service.resolve(data, args.target)
    except service.BadTarget as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if tgt.is_project:
        return _report(tgt.project, service.stop_all(data, tgt.project, args.wait), "stop")
    return _report(tgt.project,
                   [(tgt.service,) + service.stop_one(data, tgt.project, tgt.service, args.wait)],
                   "stop")


def cmd_restart(args):
    rc = cmd_stop(args)
    return cmd_start(args) if rc == 0 else rc


def cmd_svc_status(args):
    data = registry.load(args.registry)
    try:
        tgt = service.resolve(data, args.target)
    except service.BadTarget as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    for project, svc in service.targets_of(data, tgt):
        meta = registry.services(data, project)[svc]
        up = registry.port_in_use(meta["port"])
        print("%s %-24s :%-6s %s  http://%s"
              % ("●" if up else "○", "%s/%s" % (project, svc), meta["port"],
                 "运行中" if up else "未启动", registry.domain_for(data, project, svc)))
    return 0


def cmd_status(args):
    if getattr(args, "target", None):          # devgate status <域名>
        return cmd_svc_status(args)
    data = registry.load(args.registry)
    print("registry: %s" % args.registry)
    print("suffix:   .%s" % registry.suffix(data))
    print("")
    for name in sorted(registry.projects(data)):
        proj = registry.projects(data)[name]
        raw = proj.get("path", "")
        path = os.path.expanduser(raw) if raw else ""
        alive = "存在" if path and os.path.isdir(path) else ("未登记" if not raw else "缺失")
        print("%-18s [%s] %s" % (name, proj.get("status", "active"), alive))
        for svc in sorted(registry.services(data, name)):
            meta = registry.services(data, name)[svc]
            up = registry.port_in_use(meta["port"])
            print("   %-14s :%-6s %s" % (svc, meta["port"], "运行中" if up else "未启动"))
    return 0


def cmd_hosts(args):
    data = registry.load(args.registry)
    # all_hosts = 全部项目域名 + hub 保留域名；hub 也要能被浏览器解析。
    # clear 用于卸载：hub 不依赖 projects，用空 registry 同步会留下 hub.test。
    domains = [] if args.action == "clear" else registry.all_hosts(data)
    if args.action == "check":
        bad = [d for d in domains if not hosts.resolves(d)]
        if bad:
            print("以下域名未解析到 127.0.0.1（需 devgate hosts sync）：")
            for d in bad:
                print("  %s" % d)
            return 1
        print("全部 %d 个域名已解析" % len(domains))
        return 0
    if hosts.in_sync(domains):
        print("/etc/hosts 已是最新（%d 个域名）" % len(domains))
        return 0
    if args.dry_run:
        hosts.sync(domains, dry_run=True)
        return 0
    ok = hosts.sync(domains)
    print("已同步 %d 个域名到 /etc/hosts" % len(domains) if ok else "同步失败")
    return 0 if ok else 1


def cmd_env(args):
    data = registry.load(args.registry)
    text = registry.env_lines(data)
    if not args.write:
        print(text)
        return 0
    target = registry.PORTS_ENV
    if os.path.exists(target) and not os.path.exists(target + ".orig"):
        with open(target, "r", encoding="utf-8") as fh:
            with open(target + ".orig", "w", encoding="utf-8") as out:
                out.write(fh.read())
        print("已备份原文件 -> %s.orig" % target)
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("已生成 %s" % target)
    return 0


def cmd_doctor(args):
    data = registry.load(args.registry)
    findings = doctor.scan(data)
    counts = {"error": 0, "warn": 0, "info": 0}
    for level, message in findings:
        counts[level] += 1
        print("%-5s %s" % (level.upper(), message))
    print("")
    print("error=%d warn=%d info=%d" % (counts["error"], counts["warn"], counts["info"]))
    return 1 if counts["error"] else 0


def cmd_gw(args):
    return gateway.serve(port=args.port, registry_path=args.registry)


def cmd_check_yaml(args):
    with open(args.registry, "r", encoding="utf-8") as fh:
        try:
            data = miniyaml.load(fh.read())
        except miniyaml.YamlError as exc:
            print("解析失败: %s" % exc, file=sys.stderr)
            return 1
    print("解析通过，%d 个项目" % len((data.get("projects") or {})))
    return 0


ACTIONS = ("start", "stop", "restart", "status", "up", "down")
ACTION_ALIAS = {"up": "start", "down": "stop"}


def normalize_argv(argv):
    """把口语写法归一成 `<action> <target>`，几种都能用：

        devgate start monitor.astock.test          规范形式
        devgate monitor.astock.test start          域名在前
        devgate domain start monitor.astock.test   domain 只是语义前缀
        devgate domain monitor.astock.test start   混着写也行
    """
    a = list(argv or [])
    if a and a[0] == "domain":
        a.pop(0)                       # "domain" 不承担任何实际参数
    if not a:
        return a
    if a[0] in ACTIONS:                # 规范形式，只做别名归一（up→start）
        return [ACTION_ALIAS.get(a[0], a[0])] + a[1:]
    for i, tok in enumerate(a):        # 域名在前：把动作词提到最前
        if tok in ACTIONS:
            return [ACTION_ALIAS.get(tok, tok)] + a[:i] + a[i + 1:]
    return a


def main(argv=None):
    argv = normalize_argv(argv if argv is not None else sys.argv[1:])
    parser = argparse.ArgumentParser(prog="devgate", description=__doc__)
    parser.add_argument("--registry", default=registry.REGISTRY_PATH)
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("init", help="创建空 registry")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("import", help="从 ~/.config/trading-ports.env 导入 + 补 astock + 启停命令")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("seed", help="补入/刷新各服务的启停命令（幂等）")
    p.add_argument("--force", action="store_true", help="覆盖已登记的 cmd/stop")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("web-sh", help="生成项目统一的 scripts/web.sh 入口")
    p.add_argument("project", nargs="?", help="项目名；不给则用 --all")
    p.add_argument("--all", action="store_true", help="全部已登记项目")
    p.add_argument("--force", action="store_true", help="覆盖已存在的 scripts/web.sh")
    p.add_argument("--no-relink", action="store_true",
                   help="只生成脚本，不改写 registry 的 cmd/stop")
    p.set_defaults(func=cmd_web_sh, relink=True)

    p = sub.add_parser("register", help="登记一个服务")
    p.add_argument("project")
    p.add_argument("service")
    p.add_argument("--port", type=int, default=None, help="不指定则自动分配")
    p.add_argument("--path", default=None)
    p.add_argument("--env-var", default=None)
    p.add_argument("--cmd", default=None, help="该服务的启动命令（cwd=项目根，除非 --cwd）")
    p.add_argument("--stop", default=None, help="停止命令；留空则由 devgate 按端口 kill")
    p.add_argument("--cwd", default=None, help="启动命令的工作目录（相对项目根）")
    p.add_argument("--project-cmd", default=None, help="项目级启动命令（一条带起全部服务）")
    p.add_argument("--project-stop", default=None, help="项目级停止命令")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("port", help="打印端口（供项目脚本引用）")
    p.add_argument("project")
    p.add_argument("service")
    p.set_defaults(func=cmd_port)

    p = sub.add_parser("domain", help="打印域名")
    p.add_argument("project")
    p.add_argument("service", nargs="?")
    p.set_defaults(func=cmd_domain)

    sub.add_parser("list", help="列出全部项目/服务/域名").set_defaults(func=cmd_list)

    sub.add_parser("hub", help="打印站点中心地址与 hub 配置摘要").set_defaults(func=cmd_hub)

    p = sub.add_parser("domains", help="列出域名 → 服务 → 端口 → 状态")
    p.add_argument("--running", action="store_true", help="只看运行中的")
    p.set_defaults(func=cmd_domains)

    p = sub.add_parser("start", help="按域名/项目启动服务")
    p.add_argument("target", help="monitor.astock.test | astock | astock/monitor")
    p.add_argument("--wait", type=float, default=30.0, help="等待端口起来的秒数")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="按域名/项目停止服务")
    p.add_argument("target")
    p.add_argument("--wait", type=float, default=10.0)
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("restart", help="先停再起")
    p.add_argument("target")
    p.add_argument("--wait", type=float, default=30.0)
    p.set_defaults(func=cmd_restart)

    p = sub.add_parser("up", help="start 的别名")
    p.add_argument("target")
    p.add_argument("--wait", type=float, default=30.0)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("down", help="stop 的别名")
    p.add_argument("target")
    p.add_argument("--wait", type=float, default=10.0)
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("status", help="项目路径与端口存活；带域名则只看该服务")
    p.add_argument("target", nargs="?")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("hosts", help="同步 /etc/hosts")
    p.add_argument("action", choices=["sync", "check", "clear"], nargs="?", default="check",
                   help="clear 用于卸载：移除整个 devgate 块（含 hub.test）")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_hosts)

    p = sub.add_parser("env", help="生成 ~/.config/trading-ports.env")
    p.add_argument("--write", action="store_true")
    p.set_defaults(func=cmd_env)

    sub.add_parser("doctor", help="规范合规扫描").set_defaults(func=cmd_doctor)

    p = sub.add_parser("gw", help="前台运行网关（默认 :80，需 root）")
    p.add_argument("--port", type=int, default=80)
    p.set_defaults(func=cmd_gw)

    sub.add_parser("check", help="校验 registry.yaml 可解析").set_defaults(func=cmd_check_yaml)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except registry.RegistryError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
