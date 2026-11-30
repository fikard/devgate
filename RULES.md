# devgate 规范

本地所有带 Web 服务的项目，统一用**域名**访问，端口由 devgate 分配。

## 四条硬规矩

1. **端口不许硬编码。** 脚本里的端口必须来自 `devgate port <project> <service>`，
   或来自 devgate 生成的 `~/.config/trading-ports.env`。允许写兜底值
   （`|| echo 8765`），但兜底值只在 devgate 不可用时才生效。
2. **唯一事实源是 `~/.config/devgate/registry.yaml`。**
   `~/.config/trading-ports.env` 是**生成物**（`devgate env --write`），不要手改。
3. **新项目有 Web 服务就要登记。** `devgate register <project> <service>`，
   然后 `devgate hosts sync`。
4. **项目侧统一入口 `scripts/web.sh`。** 有 Web 服务的项目都该有它
   （`devgate web-sh <project>` 生成）。人在项目目录下敲
   `bash scripts/web.sh start` 和 `devgate start <域名>` 走的是同一条路。

## 域名规则

| 用途 | 形式 | 例子 |
|---|---|---|
| 站点中心（内置页） | `hub.<suffix>` | `hub.test` |
| 项目入口 | `<project>.test` | `astock.test` |
| 具体服务 | `<service>.<project>.test` | `monitor.astock.test` |

单个服务的项目，`<project>.test` 直接转发到那个服务；多个服务则渲染导航页。
`hub.test` 是保留域名，由网关直接渲染，不占端口、不进 `projects`、不能启停；
`devgate hosts sync` 通过 `registry.all_hosts()` 自动包含它。

## 常用命令

```bash
devgate domains                  # 域名 → 服务 → 端口 → 状态 → 能否启停
devgate start monitor.astock.test    # 按域名启（也能写 monitor.astock.test start）
devgate stop  astock             # 按项目停（停该项目全部服务）
devgate restart astock/monitor   # project/service 写法
devgate status astock            # 只看该项目的存活
devgate port astock monitor      # 脚本里取端口
devgate list                     # 全部项目/服务/域名/存活
devgate hub                      # 站点中心地址与 hub 配置摘要
devgate register foo web         # 登记新服务（端口自动分配）
devgate web-sh foo               # 生成 scripts/web.sh 并把 cmd 指向它
devgate web-sh --all --force     # 全部项目重生成（会覆盖已存在的脚本）
devgate seed                     # 补入/刷新启停命令（幂等）
devgate hosts sync               # 同步 /etc/hosts（需 sudo）
devgate env --write              # 重新生成 trading-ports.env
devgate doctor                   # 合规扫描（硬编码端口 / 未登记项目）
```

## 启停约定（第四条规矩）

**在 registry 里登记 `cmd` / `stop` / `cwd`，就能用域名启停。**

```yaml
astock:                          # 项目级：一条命令带起/停全部服务
  cmd: bash scripts/web.sh start
  stop: bash scripts/web.sh stop
  services:
    monitor: {port: 8765}
    sim:
      port: 8770
      cmd: bash scripts/web.sh start --sim     # 服务级覆盖
      stop: bash scripts/web.sh stop --sim
```

规则：

- **复用项目自己的脚本。** devgate 不发明新的启动方式、不自建 PID 体系 ——
  否则会和项目现有的 PID 文件互相打架。
- `cmd` 用 `shell=True` 在项目根目录跑；`cwd` 可覆盖（相对项目根，如 `backend`）。
- 启动时自动注入本项目**全部**服务的 `<ENV_VAR>=<port>`，所以 cmd 里不用写死端口。
- 没有 `stop` 就按端口 kill（`lsof -ti tcp:<port>`），不碰其它进程。
- **没登记 `cmd` 就明确拒绝**，不猜命令（猜错会起出占着端口的错误进程）。
  例：gostock 是 Wails 桌面应用，故意不填。
- 判定成功看**端口是否真在监听**，不信脚本退出码（很多脚本后台化后立刻返回 0）。

### 项目侧统一入口：`scripts/web.sh`

registry 里的 `cmd` 最初只是"各项目现状的快照"——裸 `uv run uvicorn`、
`python3 start.py`、`npm run dev` 都有。后果是：**人在项目目录下没有统一入口**
（在 chartiq 里敲 `bash scripts/web.sh start` 会得到 No such file，
因为那个项目根本没有 scripts/）。所以项目侧入口也要规范化。

```bash
devgate web-sh <project>         # 生成 scripts/web.sh，并把 registry 的 cmd 指向它
devgate web-sh --all             # 全部已登记项目
```

生成的脚本支持：`{start|stop|restart|status}` + `--<service>` 选择服务，
`--fg` 前台运行（调试用）。端口一律从 devgate 读，devgate 不在时回退兜底值，
所以脚本在任何机器上都能跑。PID 落 `.devgate/pids/`，日志落 `.devgate/logs/`。

生成后 registry 会变成这样 —— `cmd` 指向脚本，**真实命令移存 `raw_cmd`**：

```yaml
reports-v1:
  services:
    web:
      port: 8082
      cmd:  bash scripts/web.sh start --web   # 入口
      stop: bash scripts/web.sh stop --web
      raw_cmd: python3 web/server.py          # 真实命令，供重新生成时内联
```

⚠️ **`raw_cmd` 不能省。** 少了它，第二次生成会把 `cmd`（已指向 web.sh）
当成真实命令渲染进脚本 —— 于是 web.sh 里出现 `bash scripts/web.sh start --web`
自我递归（实测过，无限套娃）。

例外：

- **项目已有自制入口**（astock 的 `scripts/web.sh`、ssc 的 `start_web.sh`）
  不覆盖 —— 生成器发现 `cmd` 已指向 `scripts/web.sh` 就跳过该项目。
- **没有 Web 服务的项目**（gostock 是 Wails 桌面应用）不生成。

### 环境净化（踩过三个坑，别改回去）

devgate 既会从 Terminal 跑，也会从 agent（IDE）跑，两种环境的 PATH/变量不同。
为了让行为一致，spawn 前（以及生成的 `scripts/web.sh` 里）会主动：

- **端口探测必须 `curl --noproxy '*'`。** 本机有 HTTP 代理时，
  `curl 127.0.0.1:8082` 会走代理，代理返回 502/503 也让 curl 退出 0 ——
  于是"端口可达"恒为真，脚本永远判定"已在运行、跳过启动"，
  服务再也起不来。（astock 的自制 web.sh 也踩过，已修。）

- **摘掉 PATH 里的 agent 运行时目录**（`~/.workbuddy/binaries/`、
  `WorkBuddy.app/.../shim/`）。否则 `python3` 会解析到 agent 自带的
  managed python（3.13.12，没装项目依赖）→ `No module named 'yaml' / 'flask'`。
- **清掉 `PYTHONHOME` / `PYTHONPATH`** 等外来变量。它们会让项目的 venv python
  找错 `exec_prefix`，报同样的 ModuleNotFoundError。
- ⚠️ **不要顺手清 `CONDA_*`** —— 没有自己 venv 的项目（ssc、reports-v1）
  就是靠 conda base 里的包活着，清掉 `CONDA_PREFIX` 会让 conda python
  找不到 site-packages，报一模一样的错。

## 一个 macOS 特有的坑

devgate 必须装在 **`/usr/local/devgate`**。macOS TCC 保护 `~/Desktop`、
`~/Documents`、`~/Downloads`，**root 守护进程也读不了** —— 表现为
`Operation not permitted` 且被 KeepAlive 无限重启。
`~/Desktop/self_project/devgate` 是指向 `/usr/local/devgate` 的软链，
日常编辑用它没问题，但**守护进程必须走 `/usr/local` 的真实路径**。

## 第二个坑：root 守护进程没有 HOME

launchd 以 root 拉起进程时**不设置 `HOME`**，Python 的 `os.path.expanduser("~")`
会回退到 pwd 里 root 的家目录 `/var/root` —— 于是 `~/.config/devgate/registry.yaml`
被解析成 `/var/root/.config/devgate/registry.yaml`，注册表"消失"。

**症状很具迷惑性**：网关正常启动、`:80` 有响应、但**每个域名都返回 devgate 索引页**，
一个都转发不出去。所以判定安装成功**不能只看到 200**，要确认返回的不是索引页：

```bash
curl -s -H 'Host: monitor.astock.test' http://127.0.0.1/ | grep -q '<title>devgate</title>' && echo 注册表没读到
```

防御措施（三层，任一生效即可）：

1. plist 里显式写 `EnvironmentVariables.DEVGATE_CONFIG=/usr/local/devgate/config`；
2. `HOME` 缺失时 `registry.config_dir()` 回退到 `/usr/local/devgate/config`；
3. 注册表**实体**放在 `/usr/local/devgate/config/registry.yaml`，
   `~/.config/devgate` 是指向它的**目录软链**（必须是目录软链 —— `save()` 用
   `os.replace()` 落盘，文件软链会被替换成普通文件，链路就断了）。

## 站点中心 hub

- `hub.test` 是**保留域名**：网关内置页，不占端口、不进 `projects`、不能
  `devgate start`。别用 `hub` 当项目名（`devgate doctor` 会报 error）。
- 入口**只能来自 registry.yaml**：页面现算域名 / 端口 / 存活 / 项目路径，
  `devgate register` 新增的站点自动出现。禁止在页面、README 或脚本里再抄一份清单。
- `hub:` 段只管展示：`title` / `default_group` / `groups`（分组顺序）/
  `external`（外网白名单）。没分组的项目自动落到 `default_group`，一个都不漏。
- 项目一句话简介写在 `projects.<项目>.intro`，按该项目 README / 设计文档总结，
  与入口信息同为 registry 单一事实源；没填则回退到服务名摘要。禁止在 gateway 里
  运行时读项目文档（root launchd 读不到桌面目录），也别另建介绍清单。
- 状态徽标只高亮 `active`（绿色），其他状态保持中性，别把所有状态做成同款标签。
- `external` 的值只允许 `http(s)://`，键必须是已登记域名；非法值页面直接丢弃，
  `devgate doctor` 也会报错。
- `devgate hosts sync` 的域名集合是 `registry.all_hosts()` = 项目域名 + `hub.test`，
  新增 hub 或站点后都要同步。卸载必须走 `devgate hosts clear`（`uninstall.sh` 已改）——
  用「空 registry + sync」会残留 `hub.test`，因为 hub 不依赖 `projects`。
- 索引页 / 导航页 / 503 页都带「← 站点中心」回链；索引页 `<title>` 必须保持
  `devgate`（`install.sh` 靠它判定「注册表没读到」），别改成 hub 标题。

## 外网暴露（Cloudflare Tunnel + Access）

- 本机**没有公网入站**：私网 IP + VPN 出口，端口转发 / DMZ 不可行；`.test` 公网不解析；
  网关零鉴权、纯 HTTP、按 Host 路由、不支持 WebSocket。**直接暴露 `:80` 一律禁止**。
- 只走**出站隧道 + Access 身份鉴权 + `httpHostHeader` 改写 Host**，devgate 核心路由不改。
- **白名单最小暴露**：一个 public hostname 只对应一个内网站点，ingress 末尾必须有
  `http_status:404` 兜底；持仓 / 信号 / 复盘类站点默认不开放。
- 公网 URL 只写进 registry 的 `hub.external`，hub 才显示「外网入口」；
  别把链接散落在文档 / 脚本里（又变成第二份维护）。
- 隧道进程用普通用户跑，凭据不进版本库；代理环境下 `cloudflared` 出站连通性必须实测，
  判定看真实请求返回目标内容，别只看进程或 HTTP 200。

## 边界

- `devgate start/stop` **不代管进程**：它只是调用项目自己的脚本，然后看端口。
  PID 文件、日志轮转仍归项目管。服务没起时网关返回 503 诊断页，**不会自动拉起**
  （想自动拉起要改成"全托管"，那是另一套设计，当前不做）。
- 只做 HTTP，**不支持 WebSocket**。
- 网关以 root 常驻 `:80`（特权端口绕不开 root），但只做转发，不写任何东西。
