"""生成项目统一的 `scripts/web.sh` 入口。

为什么要有它
------------
registry 里登记的 cmd 一开始是"各项目现状的快照"——裸 `uv run uvicorn`、
`python3 start.py`、`npm run dev` 都有。结果是：

* 想启一个服务，得先知道这个项目用的是哪种启动方式；
* devgate 的 start/stop 能用，但**人**在项目目录下没有统一入口
  （Master 在 chartiq 里跑 `bash scripts/web.sh start` 就撞上了这个）；
* 各项目自己再各写一份启停脚本，又会变成第二份维护。

所以把「项目侧入口」也规范化：`scripts/web.sh {start|stop|restart|status}`
`[--<service>]`，端口一律从 devgate 读（带兜底，devgate 不在也能跑），
PID/日志落在项目内 `.devgate/` 下。

生成之后 registry 的 cmd/stop 会改成指向这个脚本 —— 于是
`devgate start <域名>` 和 `bash scripts/web.sh start --xxx` 走的是同一条路，
不存在两套逻辑。

设计约束
--------
* **bash 3.2 兼容**（macOS 自带 bash 没有关联数组、没有 `declare -A`），
  所以用 `case` 分支做服务 → 端口/cmd/cwd 的映射。
* 命令里可以引用 `$<ENV_VAR>`：脚本会先 export 本项目所有端口变量，
  再由 `bash -c "exec $cmd"` 展开 —— cmd 里因此不用写死端口。
* 脚本是**生成物但允许手改**（生成后就是项目的文件了）；
  重生成必须显式 `--force`，否则拒绝覆盖。
"""

import os
import re
import stat

from . import registry

TEMPLATE = r'''#!/bin/bash
# {title}
#
# 用法:
#   bash scripts/web.sh start   [--fg] {flags}   # 默认全部服务；--fg 前台（仅单服务）
#   bash scripts/web.sh stop    {flags}
#   bash scripts/web.sh restart {flags}
#   bash scripts/web.sh status
#
# 端口唯一事实源 = devgate 注册表（{registry_path}）。
# devgate 不可用/未登记时回退到下方兜底值，保证脚本在任何机器上都能跑。
# PID 落 .devgate/pids/，日志落 .devgate/logs/。
set -u

ROOT="$(cd "$(dirname "${{BASH_SOURCE[0]}}")/.." && pwd)"
DEVGATE="${{DEVGATE_BIN:-$HOME/Desktop/self_project/devgate/bin/devgate}}"
dg_port() {{ [ -x "$DEVGATE" ] && "$DEVGATE" port "$1" "$2" 2>/dev/null || echo "$3"; }}

# ───────────── 还原用户 PATH ─────────────
# ⚠️ 从 agent 里跑这个脚本时，PATH 最前面是 agent 自带的 python
# （没装项目依赖），用它拉服务会得到 ModuleNotFoundError；
# 而同一个脚本在 Terminal 里跑是好的。行为必须一致，所以主动摘掉。
purge_path() {{
  local out="" seg oldifs="$IFS"
  IFS=":"
  for seg in $PATH; do
    case "$seg" in
      */.workbuddy/binaries/*|*/.workbuddy/plugins/*|*WorkBuddy.app/Contents/Resources/*) continue ;;
    esac
    out="${{out:+$out:}}$seg"
  done
  IFS="$oldifs"
  echo "$out"
}}
PATH="$(purge_path)"
export PATH
# agent 还用 PYTHONPATH 注入 sitecustomize —— 不清掉的话，项目代码里
# 普通的 mkdir/open 都会被它拦（实测 PermissionError: EEXIST on mkdir）。
# ⚠️ 同理别碰 CONDA_*：没有自带 venv 的项目靠 conda base 活着。
unset PYTHONHOME PYTHONPATH PYTHONEXECUTABLE VIRTUAL_ENV \
      __PYVENV_LAUNCHER__ PYTHONNOUSERSITE 2>/dev/null || true

# ───────────── 端口（devgate → 环境变量 → 兜底）─────────────
{port_block}
PID_DIR="$ROOT/.devgate/pids"
LOG_DIR="$ROOT/.devgate/logs"
mkdir -p "$PID_DIR" "$LOG_DIR"

# ───────────── 服务 → 端口 / 工作目录 / 命令 ─────────────
svc_port() {{ case "$1" in {port_case} esac; }}
svc_cwd()  {{ case "$1" in {cwd_case} esac; }}
svc_cmd()  {{ case "$1" in {cmd_case} esac; }}
SERVICES=({svc_list})

svc_pidfile() {{ echo "$PID_DIR/.web-$1.pid"; }}
svc_log()     {{ echo "$LOG_DIR/web-$1.log"; }}

# ───────────── 工具函数 ─────────────
is_running() {{
  local pf="$1" pid
  [ -f "$pf" ] || return 1
  pid="$(cat "$pf" 2>/dev/null)" || return 1
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null
}}

port_listening() {{
  # ⚠️ 必须 --noproxy：本机有 HTTP 代理时，curl 127.0.0.1:8082 会走代理，
  # 代理返回 502/503 也让 curl 退出 0 —— 于是"端口可达"永远为真，
  # 服务再也起不来。lsof 兜底是因为有些服务对 GET / 返回非 2xx。
  command -v curl >/dev/null 2>&1 &&
    curl -s -o /dev/null --noproxy '*' --max-time 2 "http://127.0.0.1:$1/" 2>/dev/null && return 0
  lsof -ti "tcp:$1" >/dev/null 2>&1
}}

start_one() {{
  local name="$1" port cwd cmd pidfile log
  port="$(svc_port "$name")"; cwd="$(svc_cwd "$name")"; cmd="$(svc_cmd "$name")"
  pidfile="$(svc_pidfile "$name")"; log="$(svc_log "$name")"
  if [ -z "$cmd" ]; then echo "[$name] 未定义启动命令"; return 1; fi
  if is_running "$pidfile"; then
    echo "[$name] 已在运行 (PID $(cat "$pidfile"))，跳过"; return 0
  fi
  if port_listening "$port"; then
    echo "[$name] 端口 $port 已被占用（可能由其它方式启动），跳过"; return 0
  fi
  echo "[$name] 启动中 → :$port  ($cmd)"
  # </dev/null 不能省：后台进程若继承 shell 的 stdin（管道），调用方会一直
  # 等到 stdin 关闭才返回 —— 实测 web.sh start 卡了 4 分钟不退出。
  ( cd "$cwd" && nohup bash -c "exec $cmd" </dev/null >>"$log" 2>&1 & echo $! >"$pidfile" )
  local i
  for i in $(seq 1 20); do port_listening "$port" && break; sleep 0.5; done
  if is_running "$pidfile"; then
    echo "[$name] 已启动 PID=$(cat "$pidfile")  日志=$log"
  else
    echo "[$name] 启动失败（进程已退出）。日志尾部："
    tail -n 20 "$log" 2>/dev/null
    rm -f "$pidfile"; return 1
  fi
}}

stop_one() {{
  local name="$1" pidfile port pid
  pidfile="$(svc_pidfile "$name")"; port="$(svc_port "$name")"
  if is_running "$pidfile"; then
    pid="$(cat "$pidfile")"
    echo "[$name] 停止中 (PID $pid)…"
    kill "$pid" 2>/dev/null || true
    local i
    for i in $(seq 1 10); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$pid" 2>/dev/null && {{ echo "[$name] 未退出，强制 kill -9"; kill -9 "$pid" 2>/dev/null || true; }}
    rm -f "$pidfile"; echo "[$name] 已停止"; return 0
  fi
  if port_listening "$port"; then
    local pids
    pids="$(lsof -ti "tcp:$port" 2>/dev/null)"
    if [ -n "$pids" ]; then
      echo "[$name] 非本脚本管理，按端口 kill: $pids"
      kill -TERM $pids 2>/dev/null || true
      rm -f "$pidfile"; return 0
    fi
    echo "[$name] 端口 $port 有服务但拿不到 PID，无法停止"
  fi
  rm -f "$pidfile"
  echo "[$name] 未运行"
}}

status_one() {{
  local name="$1" pidfile port extra=""
  pidfile="$(svc_pidfile "$name")"; port="$(svc_port "$name")"
  if is_running "$pidfile"; then
    if port_listening "$port"; then extra="端口可达"; else extra="PID存活"; fi
    printf "  [%-10s] 运行  PID=%-6s  http://127.0.0.1:%s/  (%s)\n" "$name" "$(cat "$pidfile")" "$port" "$extra"
  elif port_listening "$port"; then
    printf "  [%-10s] 运行  (端口 %s 被其它进程占用，非本脚本管理)\n" "$name" "$port"
  else
    printf "  [%-10s] 停止  http://127.0.0.1:%s/\n" "$name" "$port"
  fi
}}

# ───────────── 参数解析 ─────────────
ACTION="${{1:-status}}"; shift || true
FG=0; PICK=""
for a in "$@"; do
  case "$a" in{case_flags}
    --fg) FG=1 ;;
    *) echo "未知参数: $a"; exit 1 ;;
  esac
done
[ -n "$PICK" ] || PICK=" ${{SERVICES[*]}} "

case "$ACTION" in
  start)
    if [ "$FG" -eq 1 ]; then
      n="$(echo "$PICK" | wc -w | tr -d ' ')"
      [ "$n" -eq 1 ] || {{ echo "--fg 仅支持单个服务"; exit 1; }}
      name="$(echo "$PICK" | tr -d ' ')"
      cd "$(svc_cwd "$name")" && exec bash -c "$(svc_cmd "$name")"
    fi
    for name in $PICK; do start_one "$name"; done
    ;;
  stop)    for name in $PICK; do stop_one "$name"; done ;;
  restart) for name in $PICK; do stop_one "$name"; start_one "$name"; done ;;
  status)
    echo "{title} 服务状态："
    for name in ${{SERVICES[*]}}; do status_one "$name"; done
    ;;
  *)
    echo "用法: bash scripts/web.sh {{start|stop|restart|status}} [--fg] {flags}"
    exit 1
    ;;
esac
'''

FLAG_RE = re.compile(r"[^a-z0-9]+")


def _flag(service):
    return "--" + FLAG_RE.sub("-", service.lower()).strip("-")


def _sh_quote(s):
    """把字符串包进单引号（内部单引号按 POSIX 方式转义）。"""
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


SELF_PREFIX = "bash scripts/web.sh"


def _is_self(cmd):
    """cmd 是否已经指向生成的 web.sh（避免渲染出自我递归的脚本）。"""
    return bool(cmd) and str(cmd).strip().startswith(SELF_PREFIX)


def _raw(scope, key):
    """真实命令：raw_<key> 优先，其次 <key>（且不能是自指）。"""
    cmd = scope.get("raw_" + key) or scope.get(key)
    return None if _is_self(cmd) else cmd


def _cmd_for(data, project, service):
    """该服务真实的启动命令（service 级优先，其次 project 级）。"""
    svc = registry.services(data, project).get(service, {})
    return (_raw(svc, "cmd")
            or _raw(registry.get_project(data, project) or {}, "cmd"))


def render(data, project):
    """渲染出 scripts/web.sh 的文本。"""
    proj = registry.get_project(data, project) or {}
    svcs = list(registry.services(data, project))
    if not svcs:
        raise ValueError("项目 %s 没有登记任何服务" % project)

    port_block, port_case, cwd_case, cmd_case = [], [], [], []
    for name in svcs:
        cfg = registry.services(data, project)[name]
        port = cfg["port"]
        var = cfg.get("env_var") or "%s_%s_PORT" % (
            project.upper().replace("-", "_"), name.upper().replace("-", "_"))
        root = ("$ROOT/" + cfg["cwd"]) if cfg.get("cwd") else "$ROOT"
        cmd = _cmd_for(data, project, name) or ""

        port_block.append('%s="${%s:-$(dg_port %s %s %d)}"' % (var, var, project, name, port))
        port_block.append('export %s' % var)
        port_case.append('%s) echo "$%s" ;; ' % (name, var))
        cwd_case.append('%s) echo "%s" ;; ' % (name, root))
        cmd_case.append('%s) echo %s ;; ' % (name, _sh_quote(cmd)))

    flags = " ".join("[" + _flag(n) + "]" for n in svcs)
    case_flags = "".join(
        "\n    %s) PICK=\"$PICK %s\" ;;" % (_flag(n), n) for n in svcs)

    return TEMPLATE.format(
        title="%s Web 服务统一入口（devgate 生成）" % project,
        registry_path=registry.registry_path(),
        port_block="\n".join(port_block),
        port_case="".join(port_case),
        cwd_case="".join(cwd_case),
        cmd_case="".join(cmd_case),
        svc_list=" ".join('"%s"' % n for n in svcs),
        case_flags=case_flags,
        flags=flags,
    )


def write_web_sh(data, project, force=False):
    """生成 <项目>/scripts/web.sh。返回 (路径, 是否新写入)。"""
    proj = registry.get_project(data, project) or {}
    raw = proj.get("path")
    if not raw:
        raise ValueError("项目 %s 没有 path" % project)
    root = os.path.expanduser(raw)
    if not os.path.isdir(root):
        raise ValueError("项目目录不存在: %s" % root)

    scripts = os.path.join(root, "scripts")
    os.makedirs(scripts, exist_ok=True)
    out = os.path.join(scripts, "web.sh")

    if os.path.exists(out) and not force:
        return out, False
    with open(out, "w") as fh:
        fh.write(render(data, project))
    os.chmod(out, 0o755)
    return out, True


def relink(data, project):
    """把 registry 的 cmd/stop 改成指向 scripts/web.sh。返回改动数。

    真实命令移存到 `raw_cmd` / `raw_stop`：cmd 现在是指向 web.sh 的入口，
    而 web.sh 里内联的是 raw_cmd。少了这一步，第二次生成就会递归调用自己
    （实测过：脚本里出现 `bash scripts/web.sh start --web` 无限套娃）。
    """
    svcs = list(registry.services(data, project))
    changed = 0
    proj = registry.get_project(data, project) or {}

    def retarget(scope, key, new):
        nonlocal changed
        cur = scope.get(key)
        if cur and not _is_self(cur):
            scope["raw_" + key] = cur                 # 只在还不是自指时存档
        if scope.get(key) != new:
            scope[key] = new
            changed += 1

    for name in svcs:
        svc = registry.services(data, project)[name]
        if not _cmd_for(data, project, name):
            continue                                  # 原本就没命令的不凭空造
        flag = _flag(name)
        retarget(svc, "cmd", "bash scripts/web.sh start %s" % flag)
        retarget(svc, "stop", "bash scripts/web.sh stop %s" % flag)
    # 项目级：只有全部服务都有 cmd 时才有意义（否则一条命令起不齐）
    if len(svcs) > 1 and all(_cmd_for(data, project, s) for s in svcs):
        retarget(proj, "cmd", "bash scripts/web.sh start")
        retarget(proj, "stop", "bash scripts/web.sh stop")
    return changed
