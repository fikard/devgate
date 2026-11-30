# devgate 外网访问方案（记录稿）

> 状态：**方案已定，实施中**。方案 = Cloudflare Tunnel（远程管理 / token 模式）+ Cloudflare Access 邮箱白名单 + 白名单 hostname 最小暴露。
> 记录时间：2026-11-28。原则：devgate 核心路由 / 端口 / 域名规则不改；只新增隧道 + Access 策略 + `hub.external` 配置。
> 决定权在 Master：本文只记录信号与依据，不构成"已接入"结论。

---

## 一、为什么不能直连（已实测的硬约束）

- 本机无公网入站地址：私网 `192.168.0.113`，默认路由走 VPN `utun6`，出口是代理 `79.110.55.162`，端口转发 / DMZ 物理上不成立。
- `.test` 是保留 TLD，公网 DNS 不解析；只在 `/etc/hosts` 标记块内生效。
- 网关 `gateway.py` 绑 `0.0.0.0:80`、**零鉴权**、按 `Host` 头路由：公网 Host 不匹配会全部落到索引页；不支持 WebSocket（vite HMR 穿透后失效）。
- 24 个服务多为 dev server，含 POST / PUT / DELETE 写接口，不能整体裸奔。
- ⇒ 只能走**出站隧道 + 身份鉴权 + Host 改写**。

## 二、方案对比与选择

| 方案 | 适用场景 | 改动范围 | 安全 / 权限影响 | 结论 |
|---|---|---|---|---|
| 直连网关（公网 IP / 端口转发 / DMZ） | 有公网入站 | 最小，防火墙 + DNS | 本机不可行；零鉴权纯 HTTP、Host 可伪造、root 网关直面公网 | 否决 |
| **CF Tunnel + Access** | 外部浏览器链接、长期、按站白名单 | 新隧道 + ingress/routes + Access 策略；`httpHostHeader` 改写 Host；`hub.external` 填公网 URL | 免公网 IP / 入站端口 / sudo；自动 HTTPS + 身份鉴权；流量经 CF；WebSocket 仍不支持 | **采用** |
| ngrok 临时隧道 | 一次性演示 | 客户端 + Host 改写 | 免费域名随机、多站点付费 | 备选 |
| Tailscale / WireGuard | "自己设备在外面用" | 装客户端 + split DNS；不改网关 / hosts | 零公网暴露、设备级授权，最安全；不能发公开链接 | 备选（若需求=自己设备） |
| VPS + Caddy/Nginx 回源 | 完全自主可控、要日志审计 | VPS + WireGuard 回源 + 认证 + 证书 | 数据路径自主，但 VPS 成新攻击面、运维成本最大 | 不取 |
| 站点生产化上云 | 只挑 1–2 个真正对外服务 | 每项目改构建 / 鉴权 / DB | 最彻底，但当前全是 dev server，不适合整体迁移 | 不取 |

**hub 入口范围**：Master 已确认 = **全部登记站点**（16 项目 / 24 服务），从 `registry.yaml` 自动生成；`hub.external` 只控制哪些站显示「外网入口」。

## 三、完整实施步骤（9 步 runbook）

### 前置
- 网关需常驻：Terminal.app 跑 `bash install.sh`（需 sudo）。**当前实测 `:80` 未监听、`com.devgate.gateway` 未装载 —— 待确认是否已执行**。
- 本机已装 `cloudflared`（x86_64 官方 darwin-amd64 二进制；brew 因旧 CLT 不可用，不要走 brew）。

### 步骤 1｜账号与域名
Cloudflare 账号 → 自有域名接入（NS 切到 CF）→ Zero Trust 同账号开通（免费版 ≤50 用户）。

### 步骤 2｜安装 cloudflared（已完成）
```bash
curl -fL -o /tmp/cloudflared.tgz https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-amd64.tgz
tar -xzf /tmp/cloudflared.tgz -C /tmp
sudo install -m 755 /tmp/cloudflared /usr/local/bin/cloudflared
cloudflared --version
```

### 步骤 3｜建隧道并常驻（已完成）
Dashboard → Zero Trust → Networks → **Tunnels**（直达：`https://dash.cloudflare.com/?to=/:account/tunnels`）→ Create a tunnel → **Cloudflared** → 命名 `devgate-home` → Save tunnel → 复制 token（`eyJ...`）。
```bash
sudo cloudflared service install '<TOKEN>'
```
确认：Dashboard 卡片状态 **HEALTHY** / Active replicas ≥ 1（当前实测 1）。

### 步骤 4｜加 Public Hostname（已尝试，因占位域名失败）
Tunnel → Routes → Add a route → **Published application**，逐条填：

| 字段 | ssc | hub |
|---|---|---|
| Domain | 真实域名（下拉选） | 同左 |
| Subdomain | `ssc` | `hub` |
| Path | 留空 | 留空 |
| Service Type / URL | HTTP / `127.0.0.1:80` | 同左 |
| **HTTP Host Header** | **`web.ssc.test`** | **`hub.test`** |

- Host Header 在 **Additional application settings → HTTP** 里，默认折叠，**最容易漏**。它把公网 Host 改写回 devgate 内网域名；不填全部落索引页。
- 不要选 `Private hostname` / `Private CIDR` / `Workers VPC`（非公网入口）；不要用 `*.domain` 通配。
- **当前状态**：曾填 `example.com`（占位域名）→ 提示 "This domain isn't a zone on your account"，DNS 未创建。必须用真实域名重加。

### 步骤 5｜DNS
Public Hostname 保存时自动建 CNAME；验证：
```bash
dig +short hub.<真实域名>     # 应返回 <id>.cfargotunnel.com，不是本机 IP
```

### 步骤 6｜Access 策略（未完成，不能跳过）
Zero Trust → Access controls → Applications → Add application → **Self-hosted**，Domain 分别填 `hub.<域名>` / `ssc.<域名>`：
- Action `Allow`，Include = **Email domain**（或先单个 Email 验证）
- Session duration 短一些（如 4h）；不留 `Everyone` 放行
- ⚠️ Route 一保存公网即可达，Access 未建 = 零鉴权裸奔；不要过夜。

### 步骤 7｜分层验证（别只看 200）
```bash
curl --noproxy '*' -H 'Host: web.ssc.test' http://127.0.0.1:80/   # 本机回源=目标页
curl --noproxy '*' -H 'Host: ssc.example.com' http://127.0.0.1:80/ # 应=索引页，证明 Host 改写必要
dig +short ssc.<真实域名>                                        # cfargotunnel.com
curl -sSI https://ssc.<真实域名>/ | head                         # 未登录应 302 → <team>.cloudflareaccess.com
curl -sSI https://未登记.<真实域名>/ | head                      # 应 404
```
最后用浏览器真登录一次，确认拿到**目标页内容**而不是 Access 登录页。
注意：未登录是 **302/403，不是 401**（401 是 Managed OAuth 场景）。

### 步骤 8｜回填 hub.external
`/usr/local/devgate/config/registry.yaml`：
```yaml
hub:
  external:
    web.ssc.test: https://ssc.<真实域名>
    hub.test: https://hub.<真实域名>
```
保存后 hub 对应行出现「外网入口」列；其余站点仍只内网可见。

### 步骤 9｜日常与撤销
- 新站点：`devgate register` → `hosts sync` → Routes 加一条（Host Header 填内网域名）→ Access 加一条 → 填 `hub.external`。
- 临时关闭：删 Access 应用或清空 Include，比停隧道快；彻底断开则删 Tunnel。

## 四、域名路线决策（A / B / C）

| 路线 | 要域名 | 固定 URL | Access | 适用 |
|---|---|---|---|---|
| **A 具名隧道**（当前方案） | 要 | ✅ | ✅ | 长期入口、发链接给别人 |
| **B Quick Tunnel** | 不要 | ❌ 随机 | ❌ | 临时演示 |
| **C Tailscale** | 不要 | ✅（仅网内） | 设备级 | 自己设备在外面用 |

- **A**：域名不一定要花钱买——有闲置域名接入 CF 即可；没有可走 Cloudflare Registrar（按成本价，低价后缀年费几美元）。`eu.org` 免费但审核慢，部分免费 DNS 不能把 NS 切到 CF。
- **B**（不买域名的即时验证）：
  ```bash
  cloudflared tunnel --url http://127.0.0.1:80 --http-host-header hub.test
  ```
  得到 `https://随机.trycloudflare.com`。代价：URL 每次重启变、一次只映射一个站点、**Access 建不了（域名不在账号下）= 零鉴权公网暴露**、hub 页内网链接点不开。只用于临时链路验证，不承载持仓/信号类站点。
- **C**：若"外网"= 自己手机/笔记本在外访问，Tailscale 更优：无域名、无公网入口、设备级授权、直接访问 `http://hub.test`（配 split DNS），改网关为零；代价是访问端装客户端。
- **建议**：只自己在外看 → C；发链接 / 固定入口 → A；B 仅临时验证。
- **待 Master 决定**：属于哪种场景。

## 五、Cloudflare Registrar 域名要点（来自两篇官方文档，已翻译）

- **注册**：域名强制用 Cloudflare NS，注册期间不能换 DNS 服务商；不支持 IDN（Unicode）；账号邮箱须已验证；ICANN 要求验证注册人邮箱，未验证会暂停域名并换成停放 NS；多数 TLD 最长 10 年，默认开自动续费；联系人只能用 ASCII，姓名至少 2 字母，地址不能全数字。
- **转移**：先把域名**添加到 Cloudflare 且状态 Active**（否则不能输授权码）；原注册商若有 DNSSEC 先关、等 ≥24h 再改 NS；域名注册满 60 天、近 60 天无转移 / 无改注册人信息；解锁域名（WHOIS 无 `clientTransferProhibited`）；授权码临近输入再申请；多数转移含延长一年，`.uk` 等免转移费且不加一年；提交转移后原注册商发邮件确认，通常 5 个工作日（`.mx` 最长 10 天）。
- **Shopify / Block 托管的域名**：无法直接转，需先转第三方注册商 → 等 60 天 → 再转 Cloudflare；只想用 DNS/CDN/安全功能则改完 NS 即可停。

## 六、当前进度与待办

**已完成**
- [x] 通读项目、方案对比、Master 确认采用 CF Tunnel + Access，hub 展示全部站点
- [x] `hub.test` 站点中心实现（74 单测 + 8 项临时网关 HTTP 验证通过）
- [x] README / RULES 补配置说明；`uninstall.sh` 修 `hosts clear`；doctor 加 hub 合规
- [x] cloudflared 安装；隧道 `devgate-home` 建成并 HEALTHY（Active replicas 1）
- [x] 尝试添加 Public Hostname（因 `example.com` 占位域名未生成 DNS，需重做）

**未完成 / 阻塞**
- [ ] 取得真实域名（Master 决策：买 / 用闲置 / 改走 Tailscale）
- [ ] 用真实域名重加 ssc / hub 两条 route（填对 HTTP Host Header）
- [ ] `dig` 确认 CNAME 生效
- [ ] 建 Access 应用与策略（**优先于公网验证**）
- [ ] 分层验证 302 / 404 / 目标页内容
- [ ] 回填 `hub.external`
- [ ] 确认 `bash install.sh` 是否已跑（`:80` 当前未监听）

## 七、本机专属坑（按优先级）

1. **代理出口**：cloudflared 默认 QUIC（UDP 7844）经本机代理大概率不通 → 先 `cloudflared tunnel run --protocol http2` 前台实测；别看进程活着就算通。curl 本机必须 `--noproxy '*'`。
2. **root HOME / TCC**：若改用本地 `config.yml` 模式，配置必须放 `/usr/local/etc/cloudflared/config.yml`、凭据同目录；**别放 `~/.cloudflared`**（root launchd 的 HOME 是 `/var/root`，且读不了桌面目录）。当前 token 模式无此问题。
3. **brew**：本机 CLT 过旧，brew 拒绝工作；cloudflared 走官方二进制。
4. **局域网裸奔**：网关绑 `0.0.0.0:80` 且零鉴权，Access 只挡隧道路径；同网段直连 `Host: web.ssc.test` 仍可达。彻底收口需把 `gateway.serve()` 改绑 `127.0.0.1` 并重载 launchd。
5. **hub 外链体验**：hub 主链接仍是 `http://<内网域名>`，外网点开会解析失败，得点「外网入口」列。可改成「有 external 时主链接优先公网 URL」（小改动，未做）。
6. **文档措辞**：README「先验证未登录返回 401」不准确，应为 302/403（401 属 Managed OAuth）；未修正。
7. **既有遗留**（非本次引入）：`devgate doctor` 1 个 ERROR — `astock/scripts/fetch_events.py:5` 硬编码端口 4621。

## 八、参考

- 官方文档：Cloudflare One — Tunnels / Origin parameters（`httpHostHeader`）、Cloudflare Access、Cloudflare Registrar（注册 / 转移）
- 项目内：`README.md`「外网访问」章、`RULES.md`、`config/registry.yaml` 的 `hub:` 段
- 中文翻译记录：本会话已翻译注册 / 转移两页全文（要点见第五节）
