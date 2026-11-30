#!/bin/bash
# 安装 devgate 网关为 root 常驻服务（launchd Daemon）+ 同步 /etc/hosts。
#
# ⚠️ 必须在 Terminal.app 里跑：需要 sudo 输密码，agent 非交互环境拿不到 tty。
#
# 用法: bash install.sh
set -u

# pwd -P：原位置 ~/Desktop/self_project/devgate 是软链，用逻辑路径会让下面的
# TCC 守卫误判成"装在桌面"而拒绝安装。
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
LABEL="com.devgate.gateway"
PLIST_DST="/Library/LaunchDaemons/${LABEL}.plist"

echo "devgate: ${ROOT}"

# TCC 守卫：root 守护进程读不了 ~/Desktop、~/Documents、~/Downloads，
# 装在这些地方会表现为 "Operation not permitted" + KeepAlive 疯狂重启。
case "${ROOT}" in
  "${HOME}"/Desktop/*|"${HOME}"/Documents/*|"${HOME}"/Downloads/*)
    echo ""
    echo "❌ devgate 不能装在 TCC 保护目录：${ROOT}"
    echo "   root 守护进程读不了这里，网关会启动失败并无限重启。"
    echo "   先迁移：bash ${ROOT}/scripts/relocate.sh"
    exit 1
    ;;
esac

# 1. 日志目录
mkdir -p "${ROOT}/logs"

# 1b. 注册表落位：实体放 ${ROOT}/config（TCC 管不到，root 能读），
#     ~/.config/devgate 建目录软链指过去 —— 用户态 CLI 写的还是同一份文件。
#     注意必须是**目录**软链：registry.save() 用 os.replace() 落盘，
#     文件软链会被替换成普通文件，链路就断了。
if [ ! -e "${ROOT}/config/registry.yaml" ] && [ -e "${HOME}/.config/devgate/registry.yaml" ]; then
  mkdir -p "${ROOT}/config"
  cp "${HOME}/.config/devgate/registry.yaml" "${ROOT}/config/registry.yaml"
fi
mkdir -p "${ROOT}/config"
if [ ! -L "${HOME}/.config/devgate" ]; then
  rm -rf "${HOME}/.config/devgate"
  ln -s "${ROOT}/config" "${HOME}/.config/devgate"
fi
echo "   注册表: ${ROOT}/config/registry.yaml  (~/.config/devgate -> 软链)"

# 2. 生成 plist（替换占位符）
TMP="$(mktemp -t devgate-plist)"
sed -e "s|__DEVGATE_ROOT__|${ROOT}|g" \
    -e "s|__DEVGATE_CONFIG__|${ROOT}/config|g" \
    "${ROOT}/com.devgate.gateway.plist" > "${TMP}"

# 2b. PATH 软链：让 `devgate` 在任意目录都能敲。
#     必须是**软链**且 wrapper 内部会解开软链（见 bin/devgate 顶部注释）——
#     若复制成副本，BASH_SOURCE 是调用路径，dirname/.. 会少算一层根目录。
if [ ! -e /usr/local/bin/devgate ]; then
  sudo ln -s "${ROOT}/bin/devgate" /usr/local/bin/devgate
  echo "   PATH: /usr/local/bin/devgate -> ${ROOT}/bin/devgate"
elif [ ! -L /usr/local/bin/devgate ]; then
  echo "   ⚠️ /usr/local/bin/devgate 是普通文件（不是软链），建议换成软链："
  echo "      sudo rm -f /usr/local/bin/devgate && sudo ln -s ${ROOT}/bin/devgate /usr/local/bin/devgate"
fi

# 3. 安装 plist
echo "→ 安装 ${PLIST_DST}（需要 sudo）"
sudo install -m 644 -o root -g wheel "${TMP}" "${PLIST_DST}" || { echo "安装失败"; rm -f "${TMP}"; exit 1; }
rm -f "${TMP}"

# 3b. 卸载旧的（若存在）再装载
sudo launchctl unload "${PLIST_DST}" 2>/dev/null || true
sudo launchctl load -w "${PLIST_DST}"

# 4. 同步 /etc/hosts
echo "→ 同步 /etc/hosts（需要 sudo）"
"${ROOT}/bin/devgate" hosts sync

# 5. 判定：不信 launchctl 的“已装载”，只看 :80 有没有真的按域名转发出去。
#    之前踩过：plist 装好了、launchctl 也在，但 root 读不到代码/注册表，
#    KeepAlive 疯狂重启，:80 完全无响应 —— 只有真实请求能暴露。
sleep 2
# 探测目标取「第一个运行中」的服务；都没有就退化为第一个已注册域名
PROBE="$("${ROOT}/bin/devgate" list 2>/dev/null | grep '运行中' | grep -oE 'http://[a-z0-9.-]+' | head -1)"
if [ -z "${PROBE}" ]; then
  PROBE="$("${ROOT}/bin/devgate" list 2>/dev/null | grep -oE 'http://[a-z0-9.-]+' | head -1)"
fi
PROBE_HOST="$(echo "${PROBE}" | sed -E 's|https?://||; s|/.*$||')"
echo "→ 实测转发: Host=${PROBE_HOST}"
CODE="$(curl -s -o /tmp/devgate-probe.html -w '%{http_code}' --max-time 8 \
        -H "Host: ${PROBE_HOST}" http://127.0.0.1/ 2>/dev/null)"
SIZE="$(wc -c < /tmp/devgate-probe.html 2>/dev/null | tr -d ' ')"
if [ "${CODE}" = "200" ] && ! grep -q "<title>devgate</title>" /tmp/devgate-probe.html; then
  echo ""
  echo "✅ 网关已常驻并正确转发（HTTP ${CODE}, ${SIZE}B, 非索引页）"
  echo "   浏览器打开: ${PROBE}"
else
  echo ""
  echo "❌ 转发异常：HTTP ${CODE}, ${SIZE}B"
  echo "   若返回的是 <title>devgate</title> 索引页，说明注册表没读到（root 路径问题）。"
  echo "   launchctl: sudo launchctl list | grep ${LABEL}"
  echo "   日志:      ${ROOT}/logs/gateway.log"
  exit 1
fi
