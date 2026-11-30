# devgate

本地统一 Web 网关：**用域名访问项目，不用记端口，端口自动分配不冲突。**

```
http://monitor.astock.test  →  127.0.0.1:8765   (astock-signal-monitor)
http://sim.astock.test      →  127.0.0.1:8770
http://ssc.test             →  127.0.0.1:8766   (stock-signal-creator)
http://frontend.travel-design.test → 127.0.0.1:5177
```

## 站点清单（16 个项目 / 24 个服务 / 40 个项目域名 + hub.test）

域名一律 `http://<域名>`，走网关 `:80` 按 Host 转发，**不用带端口**。
多服务项目额外有一个导航页（`<project>.test`）。

**这里不再手抄站点表** —— 唯一事实源是 `~/.config/devgate/registry.yaml`：

```bash
devgate domains      # 域名 → 服务 → 端口 → 状态 → 能否启停
devgate list         # 项目/服务/域名/存活
open http://hub.test # 站点中心：分组、状态点、一键跳转
```

> 2026-11-27 删掉了原先那张静态表：它停在「12 项目 / 19 服务」，而 registry 已是
> 16 / 24 —— 第二份维护必然过时。新增站点执行 `devgate register` + `devgate hosts sync`
> 后自动出现在 hub，无需改任何文档。

示例：`http://monitor.astock.test` → `127.0.0.1:8765`；`http://web.ssc.test` → `:8766`；
`http://frontend.travel-design.test` → `:5177`；`http://astock.test` → 导航页。

### 类型说明（不是所有条目都是常规 Web 服务）

| 项目 | 类型 | 说明 |
|---|---|---|
| gostock | Wails 桌面应用 | 无 HTTP 服务，登记只为**占住 8095 防冲突**，域名访问无意义 |
| portfoliosync / web-plugins | Chrome 扩展 | `npm run dev` 会起 vite dev server（会抢端口），登记为占座；扩展本身是加载到浏览器的，不走域名 |
| earnings-scanner/workers | Cloudflare Wrangler | `wrangler dev` 本地 API，8787 |
| chartiq/backend、earnings-scanner/backend | FastAPI（依赖未就绪） | `uv run` 编译 `cryptography` 失败，域名目前起不来。registry 里已标 `note` |

### 明确未登记（无 Web 服务）

| 目录 | 理由 |
|---|---|
| `~/Desktop/self_project/opc/first` | 纯 Markdown 规划文档，无代码 |
| `~/Desktop/self_project/opc/auto_promotion` | growth-sdk，TS 库，scripts 只有 build / test / lint |

> 新增或改名后记得 `devgate hosts sync`（需 sudo）。

## 为什么

之前 `~/.config/trading-ports.env` 与 `~/.config/trading-ports-check.sh` **双份维护**
（check 脚本里硬编码了第二份端口清单），结果 astock-signal-monitor 直接漏登记。
devgate 把它收敛成一个注册表，`.env` 降级为生成物。

## 按域名启停服务

```bash
devgate domains                     # 域名 → 服务 → 端口 → 状态 → 能否启停
devgate start monitor.astock.test   # 起一个服务
devgate start astock                # 起整个项目（一条命令带起全部）
devgate stop web.ssc.test           # 停
devgate restart astock/monitor      # project/service 写法
devgate status astock               # 只看该项目
```

下面三种写法等价，随意挑顺手的：

```bash
devgate start monitor.astock.test
devgate monitor.astock.test start
devgate domain start monitor.astock.test
```

**前提**是 registry 里登记了 `cmd`（可选 `stop` / `cwd`）。约定：

- cmd **复用项目自己的启动脚本**，devgate 不发明新启动方式、不自建 PID 体系
- 启动时注入本项目全部服务的 `<ENV_VAR>=<port>`，cmd 里不用写死端口
- 有 `stop` 就用它（可能还要清 PID、停 pg/redis），没有就按端口 kill
- 没登记 cmd → **明确拒绝**，不猜命令（猜错会起出占着端口的错误进程）
- 判定成功看端口是否真在监听，不信脚本退出码

`devgate seed` 会按内置种子表补入/刷新这些命令（幂等，`devgate import` 也会带一遍）。

## 项目侧统一入口：scripts/web.sh

registry 里的 cmd 解决了「devgate 怎么起服务」，但**人在项目目录下**仍没有统一入口
（各项目启动方式五花八门：裸 `uv run`、`python3 start.py`、`npm run dev`）。所以再收敛一层：

```bash
devgate web-sh <project>      # 生成 <项目>/scripts/web.sh，并把 cmd 指向它
devgate web-sh --all          # 全部已登记项目（--force 覆盖已存在的脚本）
```

生成的脚本支持 `{start|stop|restart|status}` + `--<service>` 选服务，`--fg` 前台调试。
端口从 devgate 读（devgate 不在时回退兜底值，所以脚本单机也能跑），
PID 落 `<项目>/.devgate/pids/`，日志落 `.devgate/logs/`。

```bash
cd ~/Desktop/self_project/trading/reports_v1
bash scripts/web.sh status          # 看状态
bash scripts/web.sh start --web     # 起单个服务
bash scripts/web.sh stop            # 全部停
```

生成后 registry 变成：`cmd` 指向脚本，**真实命令移存 `raw_cmd`**（供下次重新生成时内联）。
跳过两种情况：项目已有自制入口（astock）、项目没有 web 服务（gostock）。

## 组件

| 文件 | 作用 |
|---|---|
| `devgate/registry.py` | 注册表读写、端口分块分配、域名推导 |
| `devgate/gateway.py` | Host 反代；hub 站点中心 / 导航页 / 503 诊断页 / 索引页 |
| `devgate/service.py` | 按域名启停：目标解析、环境净化、端口等待 |
| `devgate/scaffold.py` | 生成项目侧 `scripts/web.sh` 统一入口 |
| `devgate/hosts.py` | `/etc/hosts` 幂等同步（只动标记块） |
| `devgate/doctor.py` | 合规扫描：硬编码端口、未登记的 web 项目 |
| `devgate/miniyaml.py` | 极简 YAML 子集解析（stdlib only） |
| `devgate/cli.py` | CLI + 启停命令种子表 |
| `bin/devgate` | 包装脚本，自动挑一个 python3（会先解开软链） |

零第三方依赖，可跑在 macOS `/usr/bin/python3`（3.8，无 PyYAML）。

## 安装

> ⚠️ **必须装在 `/usr/local/devgate`，不能装在 `~/Desktop`。**
> macOS TCC 保护桌面/文档/下载，**连 root 也读不了**。守护进程若从 `~/Desktop` 加载，
> 会 `Operation not permitted` 并被 KeepAlive 无限重启。
> 首次从 Desktop 迁移：`bash scripts/relocate.sh`（迁到 `/usr/local/devgate` + 原位置留软链）。

```bash
bash install.sh      # 必须在 Terminal.app 跑（要 sudo）
```

它做四件事：注册表落位（实体放 `/usr/local/devgate/config`，`~/.config/devgate` 建目录
软链）、装 `/Library/LaunchDaemons/com.devgate.gateway.plist`（root 常驻 `:80`、KeepAlive）、
同步 `/etc/hosts`，最后**用真实请求验证转发**（不只看到 200 —— 索引页也是 200）。
卸载：`bash uninstall.sh`。

> 第二个 macOS 坑：launchd 下 root 进程**没有 `HOME`**，`~` 会解析成 `/var/root`，
> 症状是「每个域名都返回索引页」。已用 plist 的 `DEVGATE_CONFIG` + 代码回退 + 目录软链
> 三层堵住。详见 [RULES.md](RULES.md)。

## 接入（项目侧）

最小改动 —— 只换端口来源，启停仍归项目自己：

```bash
DEVGATE="${DEVGATE_BIN:-$HOME/Desktop/self_project/devgate/bin/devgate}"
PORT="${WEB_PORT:-$([ -x "$DEVGATE" ] && "$DEVGATE" port astock monitor 2>/dev/null || echo 8765)}"
```

## 站点中心：http://hub.test

`hub.test` 是网关内置的**保留域名**：不占端口、不进 `projects`、不能 `devgate start`。
它把全部登记站点集中到一页，带分组、状态点和可点击跳转；索引页 / 项目导航页 /
503 诊断页都带「← 站点中心」回链，风格与路由沿用现有内置页。

**入口信息不另维护一份清单**：域名、端口、存活、项目路径、状态全部从
`registry.yaml` 现算，`devgate register` 新增的站点自动出现。registry 里新增的 `hub:`
段只管展示与外网白名单：

```yaml
hub:
  title: devgate 站点中心          # 页面标题
  default_group: 其他             # 未分组项目的归组名
  groups:                         # 只决定分组与顺序，漏掉的项目自动落 default_group
    交易与投研: [astock, investment-hub, reports-v1]
    工具与运维: [plugin-monitor, chartiq, earnings-scanner]
  external:                       # 外网入口白名单：键=内网域名，值=公网 URL
    web.ssc.test: https://ssc.example.com
```

- 只有 `external` 里列出的站点显示「外网入口」链接，其余只显示内网 `*.test` 链接。
- 值只允许 `http(s)://`；`javascript:` / `data:` 会被丢弃，页面同时做 HTML 转义。
- `devgate hub` 打印 hub 域名与配置摘要；`devgate doctor` 检查保留名冲突、
  非法外网 URL、分组里未登记的项目名。
- `devgate hosts sync` 已包含 `hub.test`（`registry.all_hosts()`），新增后同步一次即可。

**项目简介**写在同一个 registry 的 `projects.<项目>.intro` 字段，内容是该项目文档
（README / 设计文档）的一句话总结，不另建一份说明清单：

```yaml
projects:
  astock:
    status: active
    intro: A股持仓与观察池信号提醒系统：三层指标共振生成信号，仅强信号推送，只读提醒且永不自动下单
```

- hub 优先展示 `intro`；未填时回退到「提供 xxx 若干入口」的服务名摘要，新登记项目不会空白。
- `status: active` 在 hub 上显示绿色高亮徽标，其他状态显示中性徽标。
- 网关不在运行时读项目目录：root 守护进程受 macOS TCC 限制，读不到桌面的项目文档。
  文档语义变化后手动同步 `intro` 即可，改动随 registry 保存即时生效。

⚠️ `hub` 是保留项目名，别拿它 `devgate register`，否则 `hub.test` 会被内置页抢占。

## 外网访问（Cloudflare Tunnel + Access，白名单最小暴露）

**为什么是隧道**：实测本机只有私网 IP `192.168.0.113`、默认路由走 VPN `utun6`、
出口是代理 `79.110.55.162` —— 没有可路由的公网入站地址，端口转发 / DMZ 物理上不成立；
`.test` 是保留 TLD，公网 DNS 不解析；网关零鉴权、纯 HTTP、按 Host 路由（公网 Host
不匹配会全部落到索引页），且不支持 WebSocket。所以走**出站隧道 + 身份鉴权 + Host 改写**，
不改 devgate 的核心路由。

| 项 | 结论 |
|---|---|
| 适用场景 | 外部浏览器通过链接访问、长期稳定、按站白名单 |
| 改动范围 | 新增 `cloudflared` 出站长连接 + ingress 规则 + Access 策略；registry 的 `hub.external` 填公网 URL；**devgate 源码 / 端口 / 域名规则不变** |
| 权限影响 | 不需要公网 IP、不开入站端口、不需要 sudo；隧道进程普通用户即可；流量经 Cloudflare；root 网关不直接暴露 |
| 安全边界 | 自动 HTTPS + Access 强制身份；**持仓 / 信号 / 复盘类站点默认不开放**；网关零鉴权的短板被挡在隧道后；vite HMR 等 WebSocket 功能仍不可用 |

### 配置步骤（凭据就绪后执行）

1. Cloudflare 上准备自有域名并创建 Tunnel，`cloudflared` 以本机用户跑出站连接。
2. 每个**只开放一个白名单站点**的 public hostname 配一条 ingress。关键是
   `httpHostHeader` —— 把公网 Host 改写回内网域名，网关才能按现有规则命中：

   ```yaml
   tunnel: <TUNNEL_ID>
   credentials-file: /usr/local/devgate/config/<TUNNEL_ID>.json
   ingress:
     - hostname: ssc.example.com
       service: http://127.0.0.1:80
       originRequest:
         httpHostHeader: web.ssc.test
     - hostname: hub.example.com
       service: http://127.0.0.1:80
       originRequest:
         httpHostHeader: hub.test
     - service: http_status:404
   ```

   最后一条是兜底：**未列出的 hostname 一律拒绝**。
3. 在 Cloudflare Access 给这些 hostname 建策略（指定邮箱 / OTP），**先验证未登录返回 401**，
   再放通。
4. 把公网 URL 写进 registry 的 `hub.external`，hub 页面即显示「外网入口」：

   ```yaml
   hub:
     external:
       web.ssc.test: https://ssc.example.com
   ```

5. 确认 `devgate hosts sync`（含 `hub.test`）已跑、网关已按 `bash install.sh` 常驻。

### 边界

- **不要**把整个 `:80` 网关一次性映射到公网 —— 那等于把 24 个 dev 服务（含
  POST / PUT / DELETE 写接口）整体裸奔。只映射白名单 hostname。
- 本机出网经代理，`cloudflared` 出站连通性需在 Terminal.app 实测（QUIC 可能被拦，
  必要时 `--protocol http2`）；别只看进程起来了，要看真实请求返回目标内容。
- 凭据 / token 不进版本库、不外发；上面只是配置模板，本轮不实际接入外网。

## 校验

```bash
/usr/bin/python3 -m unittest discover -s tests     # 73 项（含 10 项 hub）
devgate check                                     # registry.yaml 可解析（含 hub 段）
devgate hub                                       # hub 域名 / 分组 / 外网白名单
devgate domains | grep '^hub\.test'                # hub.test 已列入域名清单
devgate doctor                                    # 保留名冲突 / 非法外网 URL
devgate hosts check                               # hub.test 是否解析到 127.0.0.1
curl -s --noproxy '*' -H 'Host: hub.test' http://127.0.0.1/ | grep '站点中心'
```

**首次启用 / 新增站点后**：在 Terminal.app 跑 `bash install.sh`（需 sudo），
它会同步 `/etc/hosts`（已包含 `hub.test`）并装载 root 网关 `:80`，然后浏览器打开
`http://hub.test`。判定成功要看**响应体**，不能只看 200 —— 索引页也是 200：

```bash
curl -s --noproxy '*' -H 'Host: monitor.astock.test' http://127.0.0.1/ \
  | grep -q '<title>devgate</title>' && echo "注册表没读到"
```

> ⚠️ 本机当前 `:80` 未监听、`com.devgate.gateway` 未装载；上面基于 `:80` 的验证需先跑
> `install.sh`。不依赖 `:80` 的页面验证可用 `devgate gw --port 18080` 临时起网关。

规范详见 [RULES.md](RULES.md)。
