"""按域名启停项目服务 —— devgate 的服务编排层。

设计原则（与 RULES.md 的「最小接入」一脉相承）：

1. **复用项目自己的启动脚本**，不自建 PID 体系。
   项目已有的启停脚本（web.sh / start.py / start.sh）继续是唯一权威，
   devgate 只负责"调用它们 + 判断结果"，避免两套 PID 文件互相打架。

2. **端口即真相**。启动后轮询端口是否真的在监听，不信脚本的退出码
   （很多脚本后台化之后立刻返回 0，但服务其实还没起来）。

3. **后台化**：`start_new_session=True` + stdout/stderr 重定向到日志文件。
   否则 CLI 进程退出会带走服务（阻塞式脚本如 `start.py`、`wait` 型 shell 尤其明显）。

4. **没有 cmd 就明说**。registry 里没登记 cmd 的服务（如 gostock 桌面应用）
   拒绝执行而不是猜一个命令 —— 猜错会起出一个占着端口的错误进程。
"""

import os
import subprocess
import time

from . import registry


# ── 目标解析 ────────────────────────────────────────────────────
class Target(object):
    """一个启停目标：项目级（全部服务）或服务级。"""

    def __init__(self, project, service=None):
        self.project = project
        self.service = service

    @property
    def is_project(self):
        return self.service is None

    def label(self):
        return "%s/%s" % (self.project, self.service) if self.service else self.project

    def __repr__(self):                                   # pragma: no cover
        return "<Target %s>" % self.label()


class BadTarget(Exception):
    pass


def resolve(data, target):
    """把用户写的目标解析成 Target。

    支持四种写法，都能互相替代：
      monitor.astock.test   完整域名
      monitor.astock        省略后缀
      astock.test           项目导航页域名 → 该项目全部服务
      astock                项目名
      astock/monitor        project/service 显式写法
    """
    t = (target or "").strip().lower()
    if not t:
        raise BadTarget("目标为空")
    if "://" in t:                    # URL：只取 host，path 无意义
        t = t.split("://", 1)[1].split("/", 1)[0]
    elif "/" in t:                    # 显式 project/service
        parts = t.split("/", 1)
        return _checked(data, parts[0].strip(), parts[1].strip())
    t = t.split(":", 1)[0]            # 容忍带端口

    parts = t.split(".")
    suffix = str((data.get("defaults") or {}).get("suffix") or "test").lower()
    if len(parts) > 1 and parts[-1] == suffix:
        parts = parts[:-1]                                # 去掉 .test
    if not parts:
        raise BadTarget("无法解析: %s" % target)
    if len(parts) == 1:
        return _checked(data, parts[0], None)
    return _checked(data, ".".join(parts[1:]), parts[0])


def _checked(data, project, service):
    if project not in registry.projects(data):
        raise BadTarget("未登记的项目: %s（devgate list 看已登记清单）" % project)
    if service is None:
        return Target(project)
    svcs = registry.services(data, project)
    if service not in svcs:
        raise BadTarget("项目 %s 没有服务 %s（有: %s）"
                        % (project, service, ", ".join(sorted(svcs)) or "无"))
    return Target(project, service)


# ── 状态 ────────────────────────────────────────────────────────
def running(data, project, service):
    port = registry.services(data, project).get(service, {}).get("port")
    return bool(port) and registry.port_in_use(port)


def targets_of(data, tgt):
    """展开成具体的 [(project, service), ...]。"""
    if tgt.is_project:
        return [(tgt.project, s) for s in sorted(registry.services(data, tgt.project))]
    return [(tgt.project, tgt.service)]


# ── 命令取值 ────────────────────────────────────────────────────
def _pick(data, project, service, key):
    """service 级优先，其次 project 级。"""
    svc = registry.services(data, project).get(service, {})
    if svc.get(key):
        return svc[key]
    proj = registry.get_project(data, project) or {}
    return proj.get(key)


def start_cmd(data, project, service):
    return _pick(data, project, service, "cmd")


def stop_cmd(data, project, service):
    return _pick(data, project, service, "stop")


def workdir(data, project, service):
    """cwd：service 级 cwd → project 级 cwd → project.path。"""
    svc = registry.services(data, project).get(service, {})
    raw = svc.get("cwd") or (registry.get_project(data, project) or {}).get("cwd")
    if not raw:
        raw = (registry.get_project(data, project) or {}).get("path") or ""
    path = os.path.expanduser(raw)
    return path if os.path.isdir(path) else None


def log_path(data, project, service):
    d = os.path.join(registry.config_dir(), "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = "/tmp"
    return os.path.join(d, "%s.%s.log" % (project, service))


# 从子进程环境里剔除的变量。
#
# 踩过的坑：从 agent 跑 devgate 时，agent shell 的环境会被带进项目服务 ——
# 外来的 PYTHONPATH / PYTHONHOME 会让项目的 venv python 找错 exec_prefix：
#   Could not find platform dependent libraries <exec_prefix>
#   ModuleNotFoundError: No module named 'yaml'
# 而同一条命令在 Terminal 里跑却是好的。devgate 既会从 Terminal 跑也会从
# agent 跑，行为必须一致，所以主动清干净。
#
# ⚠️ 反向教训：不要顺手清 CONDA_* —— 有项目（ssc、reports-v1）没有自己的
# venv，就是靠 conda base 里的 yaml/flask 活着，清掉 CONDA_PREFIX 会让
# conda python 找不到自己的 site-packages，报同样的 No module named 'yaml'。
SCRUB_ENV = (
    "PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE",
    "VIRTUAL_ENV", "__PYVENV_LAUNCHER__", "PYTHONNOUSERSITE",
)


# 从 PATH 里摘掉的目录特征串 —— 都是 agent 运行时注入的，不属于用户环境。
#
# 为什么要摘：agent 会把自己的 managed python（3.13.12，没装项目依赖）
# 排在 PATH 最前面。用它拉起项目服务会得到
#   ModuleNotFoundError: No module named 'yaml' / 'flask'
# 而同一条命令在 Terminal 里跑是好的（那里 python3 = 用户默认的 conda）。
# 服务是用户的东西，就该用用户的 PATH —— 摘掉后 devgate 从哪跑行为都一致。
AGENT_PATH_MARKS = (
    "/.workbuddy/binaries/",
    "/.workbuddy/plugins/",
    "WorkBuddy.app/Contents/Resources/",
)

BASE_PATH = ("/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


def user_path(fallback=None):
    """还原「用户自己的 PATH」：去掉 agent 注入的目录，补上系统基础目录。"""
    raw = fallback if fallback is not None else os.environ.get("PATH", "")
    parts = [s for s in raw.split(os.pathsep)
             if s and not any(m in s for m in AGENT_PATH_MARKS)]
    for base in BASE_PATH:                    # 别把 devgate 自己（/usr/local/bin）弄丢
        if base not in parts:
            parts.append(base)
    return os.pathsep.join(parts)


def build_env(data, project, service):
    """把本项目所有服务的 <ENV_VAR>=<port> 注入子进程环境。

    这样 cmd 里不用写死端口，项目脚本（web.sh / start.py / vite）照旧从
    环境变量读；全家桶脚本也能一次拿到全部端口。
    """
    env = {k: v for k, v in os.environ.items() if k not in SCRUB_ENV}
    env["PATH"] = user_path()
    for name, cfg in (registry.services(data, project) or {}).items():
        var = cfg.get("env_var")
        port = cfg.get("port")
        if var and port:
            env[str(var)] = str(port)
    env.setdefault("DEVGATE_PROJECT", project)
    env.setdefault("DEVGATE_SERVICE", service)
    return env


# ── 端口等待 ────────────────────────────────────────────────────
def wait_up(port, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if registry.port_in_use(port):
            return True
        time.sleep(0.4)
    return registry.port_in_use(port)


def wait_down(port, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not registry.port_in_use(port):
            return True
        time.sleep(0.4)
    return not registry.port_in_use(port)


# ── 执行 ────────────────────────────────────────────────────────
def _spawn(cmd, cwd, env, logfile):
    """后台化执行：脱离本进程会话，输出进日志。"""
    try:
        fh = open(logfile, "ab", buffering=0)
    except OSError:
        fh = subprocess.DEVNULL
    return subprocess.Popen(
        cmd, shell=True, cwd=cwd, env=env,
        stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
        start_new_session=True,          # 关键：CLI 退出后服务继续跑
        close_fds=True,
    )


def start_one(data, project, service, wait=30.0, quiet=False):
    port = registry.services(data, project).get(service, {}).get("port")
    cmd = start_cmd(data, project, service)
    cwd = workdir(data, project, service)

    if not cmd:
        return False, "未登记 cmd —— 不知道怎么启动。在 registry 里给它加 cmd/cwd 即可"
    if not cwd:
        return False, "项目目录不存在: %s" % (registry.get_project(data, project) or {}).get("path")
    if registry.port_in_use(port):
        return True, "已在运行 :%s" % port

    log = log_path(data, project, service)
    try:
        _spawn(cmd, cwd, build_env(data, project, service), log)
    except Exception as exc:                              # noqa: BLE001
        return False, "启动失败: %s" % exc

    ok = wait_up(port, wait) if port else True
    if ok:
        return True, "已启动 :%s  日志 %s" % (port, log)
    msg = "超时未监听 :%s，看日志 %s" % (port, log)
    note = registry.services(data, project).get(service, {}).get("note")
    if note:                       # registry 里标注了"起不来"的原因，别让人瞎查
        msg += "\n  registry 标注: %s" % note
    return False, msg


def stop_one(data, project, service, wait=10.0):
    port = registry.services(data, project).get(service, {}).get("port")
    if not registry.port_in_use(port):
        return True, "未在运行"

    cmd = stop_cmd(data, project, service)
    cwd = workdir(data, project, service)
    if cmd and cwd:
        # 项目自带 stop 脚本优先 —— 它可能还要清 PID 文件、停依赖（pg/redis）
        try:
            subprocess.run(cmd, shell=True, cwd=cwd,
                           env=build_env(data, project, service),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=max(wait, 15))
        except subprocess.TimeoutExpired:
            pass
        if wait_down(port, wait):
            return True, "已停止（项目 stop 脚本）"
        return False, "stop 脚本跑完但 :%s 仍在监听" % port

    # 无 stop 脚本：按端口 kill。只杀监听该端口的进程，不动同端口的其它服务。
    pids = _pids_on_port(port)
    if not pids:
        return True, "未在运行"
    for pid in pids:
        subprocess.run(["kill", "-TERM", pid], capture_output=True)
    if wait_down(port, wait):
        return True, "已停止 :%s（kill %s）" % (port, ",".join(pids))
    for pid in pids:                                      # 兜底强杀
        subprocess.run(["kill", "-KILL", pid], capture_output=True)
    return (wait_down(port, 3.0), "已强停 :%s" % port)


def _pids_on_port(port):
    out = subprocess.run(["lsof", "-ti", "tcp:%s" % port],
                         capture_output=True, text=True)
    return [p for p in out.stdout.split() if p.isdigit()]


# ── 项目级（一条命令带起/停全部服务）────────────────────────────
def start_all(data, project, wait=30.0):
    """项目级启动。

    优先用 project.cmd —— 多数项目的启动脚本本身就是"全家桶"
    （如 astock 的 web.sh start 一次起 monitor+sim）。
    逐个调 service.cmd 会重复触发同一个脚本，第二次通常撞上"已在运行"。
    """
    proj = registry.get_project(data, project) or {}
    svcs = sorted(registry.services(data, project))
    ports = [registry.services(data, project)[s]["port"] for s in svcs]

    if not proj.get("cmd"):
        return [(s,) + start_one(data, project, s, wait) for s in svcs]

    alive = [p for p in ports if registry.port_in_use(p)]
    if len(alive) == len(ports):
        return [(None, True, "全部已在运行（%s）" % ", ".join(str(p) for p in ports))]

    cwd = workdir(data, project, svcs[0] if svcs else None)
    if not cwd:
        return [(None, False, "项目目录不存在: %s" % proj.get("path"))]
    log = os.path.join(os.path.dirname(log_path(data, project, "all")),
                       "%s.all.log" % project)
    try:
        _spawn(proj["cmd"], cwd, build_env(data, project, "all"), log)
    except Exception as exc:                              # noqa: BLE001
        return [(None, False, "启动失败: %s" % exc)]

    deadline = time.time() + wait
    while time.time() < deadline:
        if all(registry.port_in_use(p) for p in ports):
            break
        time.sleep(0.4)
    up = [p for p in ports if registry.port_in_use(p)]
    if len(up) == len(ports):
        return [(None, True, "已启动全部服务（%s）" % ", ".join(str(p) for p in ports))]
    if up:
        return [(None, False, "部分启动 :%s 已起，:%s 未起，看日志 %s"
                 % (",".join(str(p) for p in up),
                    ",".join(str(p) for p in ports if p not in up), log))]
    return [(None, False, "超时未监听（%s），看日志 %s"
             % (", ".join(str(p) for p in ports), log))]


def stop_all(data, project, wait=10.0):
    proj = registry.get_project(data, project) or {}
    svcs = sorted(registry.services(data, project))
    ports = [registry.services(data, project)[s]["port"] for s in svcs]

    if not any(registry.port_in_use(p) for p in ports):
        return [(None, True, "全部未在运行")]

    if proj.get("stop"):
        cwd = workdir(data, project, svcs[0] if svcs else None)
        try:
            subprocess.run(proj["stop"], shell=True, cwd=cwd,
                           env=build_env(data, project, "all"),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=max(wait, 15))
        except subprocess.TimeoutExpired:
            pass
        deadline = time.time() + wait
        while time.time() < deadline:
            if not any(registry.port_in_use(p) for p in ports):
                return [(None, True, "已停止（项目 stop 脚本）")]
            time.sleep(0.4)
        left = [p for p in ports if registry.port_in_use(p)]
        return [(None, False, "stop 跑完但仍在监听 :%s"
                 % ",".join(str(p) for p in left))]

    return [(s,) + stop_one(data, project, s, wait) for s in svcs
            if registry.port_in_use(registry.services(data, project)[s]["port"])]
