#!/bin/bash
# 卸载 devgate 网关守护进程，并从 /etc/hosts 移除 devgate 管理块。
# 用法: bash uninstall.sh
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
LABEL="com.devgate.gateway"
PLIST_DST="/Library/LaunchDaemons/${LABEL}.plist"

if [ -f "${PLIST_DST}" ]; then
  sudo launchctl unload -w "${PLIST_DST}" 2>/dev/null || true
  sudo rm -f "${PLIST_DST}"
  echo "已卸载 ${LABEL}"
else
  echo "${LABEL} 未安装"
fi

# 清掉 /etc/hosts 里的 devgate 块（含 hub.test）。
# ⚠️ 不能用「空 registry + hosts sync」：hub 是网关内置域名、不依赖 projects，
#    那样同步完会留下一条 127.0.0.1 hub.test。hosts clear 显式写空块才干净。
DEVGATE="${ROOT}/bin/devgate"
"${DEVGATE}" hosts clear 2>/dev/null || true

echo "判定: sudo launchctl list | grep ${LABEL}   (无输出 = 已卸载)"
