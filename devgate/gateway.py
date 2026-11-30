"""devgate gateway — host-based reverse proxy on :80.

Reads the registry, maps the Host header to a project service, and proxies
to 127.0.0.1:<port>. ``hub.<suffix>`` renders the site hub (all registered
entries, generated from the registry); unknown hosts get the legacy index
page; a registered host whose service is down gets a 503 diagnostics page.

Page bodies are pure functions of the registry so they can be unit-tested
without a socket. WebSockets are not supported (plain HTTP only) — none of
the current projects need them.
"""

from __future__ import annotations

import html
import http.client
import os
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import registry

HOP_BY_HOP = frozenset([
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
])

# 所有内置页面共用这一套深色样式。hub 只是往里加了几个 class，
# 不另起主题 —— 索引页 / 导航页 / 503 页 / hub 页看起来是同一个系统。
PAGE = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>{title}</title><style>
body{{background:#16161a;color:#e6e6e6;font:14px/1.6 -apple-system,"PingFang SC",sans-serif;
margin:0;padding:32px 28px;max-width:820px}}
h1{{font-size:17px;font-weight:500;margin:0 0 4px}}
h2{{font-size:14px;font-weight:500;margin:22px 0 8px;color:#b9b9c2}}
p{{margin:6px 0;color:#9a9aa4}}
code{{background:#23232b;padding:2px 6px;border-radius:4px;font-size:13px;color:#c9c9d4}}
a{{color:#85b7eb;text-decoration:none}} a:hover{{text-decoration:underline}}
table{{border-collapse:collapse;width:100%;margin-top:6px}}
td{{padding:6px 10px 6px 0;border-bottom:1px solid #2a2a33;vertical-align:top}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}}
.up{{background:#5dcaa5}} .down{{background:#888780}}
.card{{background:#1e1e24;border:1px solid #2a2a33;border-radius:8px;padding:12px 14px;margin:8px 0 14px}}
.phead{{font-size:14px;margin-bottom:6px}}
.muted{{color:#7f7f8a;font-size:12px}}
.stat{{display:inline-block;background:#23232b;border-radius:6px;padding:3px 9px;color:#b9b9c2;font-size:12px}}
.nav{{margin:14px 0 4px;font-size:13px}} .nav a{{margin-right:14px}}
.ext{{color:#5dcaa5;font-size:12px}}
.tag{{font-size:11px;color:#9a9aa4;border:1px solid #33333d;border-radius:4px;padding:1px 5px;white-space:nowrap}}
.back{{margin-top:18px;font-size:13px}}
.foot{{margin-top:22px;font-size:12px;color:#7f7f8a}}
{extra_css}
</style></head><body class="{body_class}">{body}</body></html>"""

# hub 专用样式。只作用于 body.hub，索引页 / 导航页 / 503 页仍用原来的紧凑版式。
# 注意：这段作为 PAGE.format 的「值」插入，花括号不会被二次解析。
HUB_CSS = """
body.hub {
  --hub-bg: #16161a; --hub-surface: #1b1b21; --hub-line: #2d2d37;
  --hub-text: #e6e6e6; --hub-muted: #9a9aa4; --hub-faint: #7f7f8a;
  --hub-accent: #85b7eb; --hub-up: #5dcaa5;
  max-width: 1080px;
  padding: clamp(20px, 4vw, 48px) clamp(16px, 4vw, 40px) 64px;
}
body.hub a:focus-visible { outline: 2px solid var(--hub-accent); outline-offset: 3px; border-radius: 2px; }
.hub-shell { display: flex; flex-direction: column; gap: 0; }
.hub-hero { border-left: 2px solid var(--hub-accent); padding-left: clamp(14px, 2.4vw, 24px); }
.hub-eyebrow {
  font-size: 0.6875rem; letter-spacing: 0.14em; text-transform: uppercase;
  color: var(--hub-accent); margin-bottom: 0.75rem;
}
.hub-hero h1 { font-size: clamp(1.5rem, 3vw, 2rem); font-weight: 600; letter-spacing: -0.02em; line-height: 1.2; }
.hub-lede { max-width: 62ch; color: var(--hub-text); font-size: 0.9375rem; margin: 0.75rem 0 0.4rem; }
.hub-route { font-size: 0.8125rem; color: var(--hub-muted); margin: 0; }
.hub-stats-line { margin: 1.25rem 0 0; }
.hub-stat {
  display: inline-block; background: var(--hub-surface); border: 1px solid var(--hub-line);
  border-radius: 6px; padding: 0.4rem 0.75rem; color: var(--hub-muted);
  font-size: 0.8125rem; font-variant-numeric: tabular-nums;
}
.hub-note { margin: 0.75rem 0 0; color: var(--hub-muted); font-size: 0.8125rem; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.9em; color: #c9c9d4; }
.hub-section {
  display: grid; grid-template-columns: 3.5rem minmax(0, 1fr);
  gap: clamp(0.75rem, 2.4vw, 2.5rem);
  padding: clamp(1.75rem, 3.6vw, 2.75rem) 0;
  border-top: 1px solid var(--hub-line);
}
.hub-section:first-of-type { margin-top: clamp(1.5rem, 3vw, 2.5rem); }
.section-index { font-size: 0.75rem; font-weight: 600; color: var(--hub-accent); letter-spacing: 0.08em; padding-top: 0.25rem; }
.section-body { min-width: 0; }
.section-body h2 { font-size: 1.0625rem; font-weight: 600; color: var(--hub-text); margin: 0 0 0.4rem; }
.section-lede { max-width: 68ch; color: var(--hub-muted); font-size: 0.875rem; margin: 0 0 1.25rem; }
.overview-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: 0.75rem; }
.overview-item { background: var(--hub-surface); border: 1px solid var(--hub-line); border-radius: 6px; padding: 0.9rem 1rem; }
.overview-item span { display: block; font-size: 0.75rem; color: var(--hub-faint); letter-spacing: 0.04em; }
.overview-item strong { display: block; font-size: 1.375rem; line-height: 1.3; font-weight: 500; font-variant-numeric: tabular-nums; margin-top: 0.2rem; }
.overview-item small { color: var(--hub-muted); font-size: 0.75rem; }
.quick-links { display: grid; grid-template-columns: repeat(auto-fit, minmax(15rem, 1fr)); gap: 0.625rem; }
.quick-link {
  display: flex; flex-direction: column; gap: 0.15rem; min-height: 3.5rem;
  padding: 0.7rem 0.85rem; background: var(--hub-surface);
  border: 1px solid var(--hub-line); border-radius: 6px; text-decoration: none;
}
.quick-link:hover { border-color: var(--hub-accent); text-decoration: none; }
.quick-link b { font-size: 0.875rem; font-weight: 500; color: var(--hub-text); }
.quick-link span { font-size: 0.75rem; color: var(--hub-muted); word-break: break-all; }
.empty-state { color: var(--hub-muted); font-size: 0.875rem; margin: 0; }
.group-nav { display: flex; flex-wrap: wrap; gap: 0.4rem; margin-bottom: 1.75rem; }
.group-nav a {
  display: inline-flex; align-items: center; min-height: 2.25rem; padding: 0.3rem 0.7rem;
  border: 1px solid var(--hub-line); border-radius: 999px;
  color: var(--hub-muted); font-size: 0.8125rem; text-decoration: none;
}
.group-nav a:hover { color: var(--hub-accent); border-color: var(--hub-accent); text-decoration: none; }
.group + .group { margin-top: 2rem; }
.group-head { padding-bottom: 0.75rem; border-bottom: 1px solid var(--hub-line); }
.group-head h3 { font-size: 1rem; font-weight: 600; margin: 0; color: var(--hub-text); }
.group-meta { font-size: 0.75rem; color: var(--hub-faint); font-variant-numeric: tabular-nums; }
.group-lede { margin: 0.35rem 0 0; color: var(--hub-muted); font-size: 0.8125rem; }
.project-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(20rem, 1fr)); gap: 0.75rem; margin-top: 0.875rem; }
.project { background: var(--hub-surface); border: 1px solid var(--hub-line); border-radius: 6px; padding: 1rem; min-width: 0; }
.project-head { display: flex; align-items: baseline; justify-content: space-between; gap: 0.5rem; }
.project-title { font-size: 0.9375rem; font-weight: 500; word-break: break-all; }
.project-desc { margin: 0.45rem 0 0.85rem; color: var(--hub-muted); font-size: 0.8125rem; overflow-wrap: anywhere; }
/* active 是唯一的高亮状态徽标，其余状态沿用中性 .tag，避免一眼扫过去全是标签。 */
.project .tag-active {
  color: var(--hub-up); background: #17302a; border-color: #31604f; font-weight: 500;
}
.project .tag-active::before { content: '●'; font-size: 0.6rem; margin-right: 0.3rem; vertical-align: 1px; }
.svc-table { width: 100%; border-collapse: collapse; font-size: 0.8125rem; }
.svc-table th:last-child { min-width: 2.5rem; }
.svc-table th {
  text-align: left; font-weight: 400; font-size: 0.6875rem; letter-spacing: 0.06em;
  color: var(--hub-faint); padding: 0 0.5rem 0.4rem 0; border-bottom: 1px solid var(--hub-line);
}
.svc-table td { padding: 0.5rem 0.5rem 0.5rem 0; border-bottom: 1px solid var(--hub-line); vertical-align: top; }
.svc-table tr:last-child td { border-bottom: 0; }
.svc-table .svc-name { color: var(--hub-text); }
.svc-table .svc-host { word-break: break-all; }
.svc-table .svc-port { font-variant-numeric: tabular-nums; color: var(--hub-muted); }
.svc-table .svc-state { white-space: nowrap; }
.svc-table .ext { color: var(--hub-up); font-size: 0.75rem; }
.hub-foot { border-top: 1px solid var(--hub-line); margin-top: clamp(1.5rem, 3vw, 2.5rem); padding-top: 1.25rem; }
@media (max-width: 640px) {
  .hub-section { grid-template-columns: 1fr; gap: 0.5rem; }
  .section-index { padding-top: 0; }
  .svc-table thead { display: none; }
  .svc-table tr {
    display: grid; grid-template-columns: 1fr auto; gap: 0.2rem 0.75rem;
    padding: 0.6rem 0; border-bottom: 1px solid var(--hub-line);
  }
  .svc-table td { display: flex; gap: 0.5rem; border: 0; padding: 0.1rem 0; }
  .svc-table td::before { content: attr(data-label); color: var(--hub-faint); font-size: 0.6875rem; min-width: 2.5rem; }
  .svc-table td:first-child { grid-column: 1 / -1; }
  .svc-table td:first-child::before { display: none; }
}
@media (prefers-reduced-motion: no-preference) {
  .quick-link, .group-nav a { transition: border-color 150ms ease, color 150ms ease; }
}
"""


def _page(title, body, body_class="", extra_css=""):
    return PAGE.format(title=html.escape(title), body=body,
                       body_class=html.escape(body_class),
                       extra_css=extra_css).encode("utf-8")


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def _safe_external(url):
    """外网入口只接受 http(s)，挡掉 registry 里误写的 javascript: / data:。"""
    u = str(url or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return ""
    return _esc(u)


def _back_link(data):
    hub = _esc(registry.hub_domain(data))
    return "<p class='back'><a href='http://%s'>← 站点中心 %s</a></p>" % (hub, hub)


# ── hub 页面（数据全部来自 registry.yaml，不另维护一份入口清单）──────
def hub_sections(data):
    """按 hub.groups 分组；没被分组的项目自动落到「其他」，一个都不漏。"""
    cfg = registry.hub_config(data)
    groups = cfg.get("groups") if isinstance(cfg.get("groups"), dict) else {}
    external = cfg.get("external") if isinstance(cfg.get("external"), dict) else {}
    projs = registry.projects(data)

    assigned, sections = set(), []
    for gname, members in groups.items():
        names = members if isinstance(members, list) else [members]
        picked = [str(n) for n in names if str(n) in projs and str(n) not in assigned]
        assigned.update(picked)
        if picked:
            sections.append((str(gname), picked))
    rest = sorted(n for n in projs if n not in assigned)
    if rest:
        sections.append((str(cfg.get("default_group") or "其他"), rest))
    return sections, external


def _service_row(data, project, svc, external):
    meta = registry.services(data, project)[svc]
    port = meta.get("port")
    up = bool(port) and registry.port_in_use(port)
    domain = registry.domain_for(data, project, svc)
    proj_domain = registry.domain_for(data, project)
    ext = _safe_external(external.get(domain) or external.get(proj_domain) or "")
    ext_cell = ("<a class='ext' href='%s' rel='noopener noreferrer'>外网入口</a>" % ext
                if ext else "<span class='muted'>—</span>")
    state = "运行中" if up else "未启动"
    if meta.get("note"):
        state += " <span class='tag' title='%s'>有备注</span>" % _esc(meta["note"])
    return (
        "<tr>"
        '<td class="svc-host" data-label="域名"><span class="dot %s"></span>'
        '<a href="http://%s">%s</a></td>'
        '<td class="svc-name" data-label="服务">%s</td>'
        '<td class="svc-port" data-label="端口">:%s</td>'
        '<td class="svc-state" data-label="状态">%s</td>'
        '<td data-label="外网">%s</td>'
        "</tr>"
        % ("up" if up else "down", _esc(domain), _esc(domain),
           _esc(svc), _esc(port), state, ext_cell))


def _project_intro(data, name):
    """项目简介：优先用 registry 的 intro（由项目文档总结而来），缺省才复述服务名。"""
    proj = registry.projects(data).get(name) or {}
    intro = str(proj.get("intro") or "").strip()
    if intro:
        return _esc(intro)
    svcs = sorted(registry.services(data, name))
    if not svcs:
        return "未登记服务入口"
    label = "、".join(_esc(s) for s in svcs)
    suffix = "一个入口" if len(svcs) == 1 else "%d 个入口" % len(svcs)
    return "提供 %s %s" % (label, suffix)


def _status_badge(status):
    """active 用绿色高亮徽标；其他状态用中性徽标，视觉上一眼可区分。"""
    value = str(status or "active")
    cls = "tag tag-active" if value.lower() == "active" else "tag"
    return "<span class='%s'>%s</span>" % (cls, _esc(value))


def _group_intro(data, names):
    """分组摘要：项目数 / 服务数 / 运行中数，全部现算。"""
    total = 0
    up = 0
    for name in names:
        for meta in registry.services(data, name).values():
            total += 1
            port = meta.get("port")
            if port and registry.port_in_use(port):
                up += 1
    return "%d 个项目 · %d 个服务 · %d 个运行中" % (len(names), total, up)


def hub_page(data):
    cfg = registry.hub_config(data)
    title = str(cfg.get("title") or "devgate 站点中心")
    sections, external = hub_sections(data)
    projs = registry.projects(data)

    svc_count = up_count = 0
    for name in projs:
        for meta in registry.services(data, name).values():
            svc_count += 1
            port = meta.get("port")
            if port and registry.port_in_use(port):
                up_count += 1

    # 区块 01：项目概览 —— 数字全部现算，文案只陈述事实。
    external_count = len([k for k, v in external.items() if _safe_external(v)])
    if external_count:
        ext_text = "%d 个外网入口" % external_count
        ext_hint = "外网入口来自 hub.external，仅白名单站点开放。"
    else:
        ext_text = "尚未配置外网入口"
        ext_hint = "接入步骤见 README「外网访问」。"
    overview = (
        '<section class="hub-section" aria-labelledby="hub-overview">'
        '<div class="section-index">01</div><div class="section-body">'
        '<h2 id="hub-overview">项目概览</h2>'
        '<p class="section-lede">本机统一网关按 Host 转发到 '
        '<code>127.0.0.1</code>；入口与状态来自唯一事实源 '
        '<code>~/.config/devgate/registry.yaml</code>。</p>'
        '<div class="overview-grid">'
        '<div class="overview-item"><span>登记项目</span><strong>%d</strong>'
        '<small>全部来自 registry</small></div>'
        '<div class="overview-item"><span>服务入口</span><strong>%d</strong>'
        '<small>域名按 Host 命中</small></div>'
        '<div class="overview-item"><span>运行中</span><strong>%d</strong>'
        '<small>端口当前有监听</small></div>'
        '<div class="overview-item"><span>外网入口</span><strong>%d</strong>'
        '<small>%s</small></div>'
        '</div><p class="hub-note">%s</p>'
        '</div></section>'
        % (len(projs), svc_count, up_count, external_count,
           _esc(ext_text), _esc(ext_hint)))

    # 区块 02：分类亮点 —— 分组导航 + 现算的项目 / 服务 / 状态摘要。
    nav = " ".join("<a href='#g%d'>%s</a>" % (i, _esc(g))
                   for i, (g, _names) in enumerate(sections))
    nav = ("<nav class='group-nav' aria-label='分组导航'>%s</nav>" % nav) if nav else ""
    group_blocks = []
    for i, (gname, names) in enumerate(sections):
        cards = []
        for name in sorted(names):
            proj = projs.get(name) or {}
            svcs = registry.services(data, name)
            rows = "".join(_service_row(data, name, s, external) for s in sorted(svcs))
            if not rows:
                rows = ("<tr><td colspan='5' class='muted' data-label='状态'>"
                        "未登记服务</td></tr>")
            domain = registry.domain_for(data, name)
            note = ""
            if proj.get("note"):
                note = "<p class='hub-note'>%s</p>" % _esc(proj["note"])
            cards.append(
                "<article class='project'>"
                "<div class='project-head'>"
                "<a class='project-title' href='http://%s'>%s</a> %s</div>"
                "<p class='project-desc'>%s</p>"
                "<p class='project-desc mono'>%s</p>%s"
                "<table class='svc-table'><thead><tr>"
                "<th scope='col'>域名</th><th scope='col'>服务</th>"
                "<th scope='col'>端口</th><th scope='col'>状态</th>"
                "<th scope='col'>外网</th></tr></thead><tbody>%s</tbody></table>"
                "</article>"
                % (_esc(domain), _esc(domain),
                   _status_badge(proj.get("status") or "active"),
                   _project_intro(data, name),
                   _esc(proj.get("path") or "（未登记项目路径）"), note, rows))
        group_blocks.append(
            "<article class='group' id='g%d' aria-labelledby='g%d-title'>"
            "<header class='group-head'><h3 id='g%d-title'>%s</h3>"
            "<span class='group-meta'>%s</span></header>"
            "<div class='project-grid'>%s</div></article>"
            % (i, i, i, _esc(gname), _esc(_group_intro(data, names)),
               "".join(cards)))
    groups = (
        '<section class="hub-section" aria-labelledby="hub-groups">'
        '<div class="section-index">02</div><div class="section-body">'
        '<h2 id="hub-groups">分类亮点</h2>'
        '<p class="section-lede">按 registry 的分组顺序浏览；项目简介摘自各自文档并写入 '
        '<code>registry.yaml</code> 的 <code>intro</code> 字段，绿色圆点表示端口正在监听。</p>'
        '%s%s</div></section>'
        % (nav, "".join(group_blocks)))

    # 区块 03：项目展示（按状态排序的快速入口）。
    quick = []
    for name in projs:
        for svc in sorted(registry.services(data, name)):
            meta = registry.services(data, name)[svc]
            port = meta.get("port")
            if not (port and registry.port_in_use(port)):
                continue
            domain = registry.domain_for(data, name, svc)
            quick.append((name, svc, domain))
    quick.sort(key=lambda row: (row[0], row[1]))
    if quick:
        links = "".join(
            "<a class='quick-link' href='http://%s'>"
            "<b>%s · %s</b><span>%s</span></a>"
            % (_esc(domain), _esc(name), _esc(svc), _esc(domain))
            for name, svc, domain in quick)
    else:
        links = ("<p class='empty-state'>当前没有服务在监听。"
                 "用项目目录下的 <code>scripts/web.sh start</code> 启动后，"
                 "入口会自动出现在这里。</p>")
    showcase = (
        '<section class="hub-section" aria-labelledby="hub-showcase">'
        '<div class="section-index">03</div><div class="section-body">'
        '<h2 id="hub-showcase">项目展示 · 当前可用</h2>'
        '<p class="section-lede">只列出端口正在监听的 %d 个入口，'
        '点击直接跳转；完整清单见上方分类亮点。</p>'
        '<div class="quick-links">%s</div>'
        '</div></section>' % (len(quick), links))

    foot = (
        "<footer class='hub-foot'><p class='foot'>入口全部由 registry.yaml 生成："
        "新增站点执行 <code>devgate register</code> + "
        "<code>devgate hosts sync</code>，本页自动出现。"
        "标题、分组、外网链接改 registry 的 <code>hub:</code> 段；"
        "项目简介改对应项目的 <code>intro</code> 字段。</p></footer>")
    body = (
        "<div class='hub-shell'>"
        "<header class='hub-hero'><p class='hub-eyebrow'>LOCAL GATEWAY · HOST ROUTING</p>"
        "<h1>%s</h1>"
        "<p class='hub-lede'>把分散在本机各端口的 Web 服务集中到一页："
        "先看运行状态，再按分类进入对应入口。</p>"
        "<p class='hub-route'>访问域名 <span class='mono'>%s</span> · "
        "统一走网关 <span class='mono'>:80</span></p>"
        "<p class='hub-stats-line'><span class='hub-stat'>"
        "%d 个项目 · %d 个服务 · %d 个运行中</span></p>"
        "</header>%s%s%s%s</div>"
        % (_esc(title), _esc(registry.hub_domain(data)),
           len(projs), svc_count, up_count,
           overview, groups, showcase, foot))
    return _page(title, body, body_class="hub", extra_css=HUB_CSS)


# ── 索引页 / 导航页 / 503 诊断页 ────────────────────────────────
# ⚠️ 索引页的 <title> 必须保持 "devgate"：install.sh 用它判定
# 「root 守护进程没读到注册表、所有域名都落到索引页」这个典型故障。
# 改标题会让那个健康检查静默失效。
def index_page(data):
    hub = _esc(registry.hub_domain(data))
    rows = []
    for name in sorted(registry.projects(data)):
        proj = registry.projects(data)[name]
        domain = registry.domain_for(data, name)
        svcs = registry.services(data, name)
        lines = []
        for svc in sorted(svcs):
            port = svcs[svc]["port"]
            up = registry.port_in_use(port)
            lines.append(
                '<tr><td><span class="dot %s"></span><a href="http://%s">%s</a></td>'
                "<td>%s</td><td>:%s</td></tr>"
                % ("up" if up else "down",
                   _esc(registry.domain_for(data, name, svc)),
                   _esc(registry.domain_for(data, name, svc)),
                   _esc(svc), _esc(port)))
        rows.append(
            "<h2>%s <span class='muted'>%s</span></h2><table>%s</table>"
            % (_esc(name), _esc(domain), "".join(lines)))
    if not rows:
        rows.append("<p>registry 里还没有项目。运行 "
                    "<code>devgate import</code> 或 <code>devgate register</code>。</p>")
    head = ("<h1>devgate</h1><p>本地统一网关 · 按 Host 转发 · "
            "唯一事实源 <code>~/.config/devgate/registry.yaml</code> · "
            "<a href='http://%s'>站点中心 %s</a></p>" % (hub, hub))
    return _page("devgate", head + "".join(rows))


def nav_page(data, project):
    proj = registry.projects(data)[project] or {}
    svcs = registry.services(data, project)
    rows = []
    for svc in sorted(svcs):
        port = svcs[svc]["port"]
        up = registry.port_in_use(port)
        domain = registry.domain_for(data, project, svc)
        rows.append(
            '<tr><td><span class="dot %s"></span><a href="http://%s">%s</a></td>'
            "<td>:%s</td><td>%s</td></tr>"
            % ("up" if up else "down", _esc(domain), _esc(domain),
               _esc(port), "运行中" if up else "未启动"))
    body = ("<h1>%s</h1><p>%s</p><table>%s</table>%s"
            % (_esc(project), _esc(proj.get("path", "")), "".join(rows),
               _back_link(data)))
    return _page(project, body)


def down_page(data, project, service, port):
    proj = registry.projects(data)[project] or {}
    body = (
        "<h1>%s 未启动</h1>"
        "<p>网关已按域名找到目标，但 <code>127.0.0.1:%s</code> 没有服务在监听。</p>"
        "<h2>项目路径</h2><p><code>%s</code></p>"
        "<h2>拉起方式</h2><p>用项目自己的启动脚本（devgate 不代管进程）：</p>"
        "<p><code>cd %s &amp;&amp; bash scripts/web.sh start</code></p>"
        "<p><a href=\"http://%s\">重新加载本页</a></p>%s"
        % (_esc(service or project), _esc(port),
           _esc(proj.get("path", "（未登记路径）")),
           _esc(proj.get("path", ".")),
           _esc(registry.domain_for(data, project, service)),
           _back_link(data))
    )
    return _page("服务未启动", body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "devgate"
    registry_path = None          # None = 每次用 registry.registry_path() 现算
    _cache = {"mtime": None, "data": None}

    # ── registry ──────────────────────────────────────────────
    def rpath(self):
        return self.registry_path or registry.registry_path()

    def data(self):
        path = self.rpath()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        cache = self._cache
        # 注意：文件缺失时 mtime 为 None，缓存里也是 None —— 两者相等会一直复用
        # 空缓存。所以只有在「路径变了」或「文件从无到有/从有到无」时才失效，
        # 这里额外比较路径以避免旧路径的空缓存被永久钉住。
        if cache["data"] is None or cache["mtime"] != mtime or cache.get("path") != path:
            try:
                cache["data"] = registry.load(path)
                cache["mtime"] = mtime
                cache["path"] = path
            except Exception as exc:                      # noqa: BLE001
                self.log_error("registry load failed: %s (path=%s)", exc, path)
                cache["data"] = cache["data"] or {"projects": {}, "defaults": {}}
        return cache["data"]

    # ── routing ───────────────────────────────────────────────
    def route(self):
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        return registry.resolve(self.data(), host)

    # ── handlers ──────────────────────────────────────────────
    def do_GET(self):
        self.handle_request()

    def do_HEAD(self):
        self.handle_request(body=False)

    def do_POST(self):
        self.handle_request()

    def do_PUT(self):
        self.handle_request()

    def do_PATCH(self):
        self.handle_request()

    def do_DELETE(self):
        self.handle_request()

    def do_OPTIONS(self):
        self.handle_request()

    def handle_request(self, body=True):
        target = self.route()
        if not target:
            self.send_index()
            return
        project, service, port = target
        if project == registry.HUB_PROJECT:
            self.send_hub()
            return
        if port is None:
            self.send_nav(project)
            return
        self.proxy(project, service, port)

    # ── pages ─────────────────────────────────────────────────
    def send_hub(self):
        self._respond(200, hub_page(self.data()), "text/html; charset=utf-8")

    def send_index(self):
        self._respond(200, index_page(self.data()), "text/html; charset=utf-8")

    def send_nav(self, project):
        self._respond(200, nav_page(self.data(), project), "text/html; charset=utf-8")

    def send_down(self, project, service, port):
        self._respond(503, down_page(self.data(), project, service, port),
                      "text/html; charset=utf-8")

    # ── proxy ─────────────────────────────────────────────────
    def proxy(self, project, service, port):
        length = int(self.headers.get("Content-Length") or 0)
        payload = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP_BY_HOP}
        headers["Host"] = "127.0.0.1:%d" % port
        headers["Connection"] = "close"
        if payload:
            headers["Content-Length"] = str(len(payload))

        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            conn.request(self.command, self.path, body=payload, headers=headers)
            resp = conn.getresponse()
        except (ConnectionRefusedError, socket.timeout, OSError):
            self.send_down(project, service, port)
            return

        body = resp.read()
        out_headers = [(k, v) for k, v in resp.getheaders()
                       if k.lower() not in HOP_BY_HOP]
        conn.close()
        self._respond(resp.status, body, resp.getheader("Content-Type"), out_headers)

    # ── output ────────────────────────────────────────────────
    def _respond(self, status, payload, ctype=None, headers=None):
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        for k, v in (headers or []):
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload or b"")))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and payload:
            self.wfile.write(payload)

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s %s\n" % (time.strftime("%H:%M:%S"),
                                           self.headers.get("Host", "-"),
                                           fmt % args))


def serve(port=80, registry_path=None, host="0.0.0.0"):
    # 不在导入期解析路径：守护进程下 HOME 缺失会让 ~ 指向 /var/root。
    Handler.registry_path = registry_path or registry.registry_path()
    sys.stderr.write("devgate registry: %s\n" % Handler.registry_path)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    sys.stderr.write("devgate gateway listening on %s:%d\n" % (host, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
