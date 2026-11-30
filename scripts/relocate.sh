#!/bin/bash
# 把 devgate 迁到 /usr/local/devgate —— 避开 macOS TCC。
#
# 背景：root 守护进程读不了 ~/Desktop（TCC 保护，连 root 也拦），
# 表现为 "Operation not permitted" + KeepAlive 疯狂重启。
# /usr/local 不在 TCC 保护范围内，root 可读。
#
# 迁移后在原位置留软链 ~/Desktop/self_project/devgate -> /usr/local/devgate，
# 所以项目脚本里的 $HOME/Desktop/self_project/devgate/bin/devgate 依然能解析，
# 不需要改任何项目脚本。
#
# ⚠️ 必须在 Terminal.app 里跑（需要 sudo）。
set -u

SRC="$HOME/Desktop/self_project/devgate"
DST="/usr/local/devgate"
LABEL="com.devgate.gateway"
PLIST="/Library/LaunchDaemons/${LABEL}.plist"

if [ -L "$SRC" ]; then
  echo "原位置已是软链 -> $(readlink "$SRC")，无需迁移"
  exit 0
fi
if [ ! -d "$SRC" ]; then
  echo "源目录不存在: $SRC"
  exit 1
fi

echo "1) 复制到 $DST"
# 注意：rsync 必须"不带 sudo"跑 —— root 读不了 ~/Desktop（TCC），带了必失败。
sudo mkdir -p "$DST"
sudo chown "$(id -u):$(id -g)" "$DST"
rsync -a --exclude 'logs/' "$SRC/" "$DST/"

echo "2) 原位置改名保留（不删除，确认无误后自行清理）"
MOVED="${SRC}.moved-$(date +%Y%m%d-%H%M%S)"
mv "$SRC" "$MOVED"

echo "3) 建立软链 $SRC -> $DST"
ln -s "$DST" "$SRC"

echo "4) 归属改为 $(whoami)，便于日常编辑"
sudo chown -R "$(id -u):$(id -g)" "$DST"
mkdir -p "$DST/logs"
sudo ln -sf "$DST/bin/devgate" /usr/local/bin/devgate

echo "5) 注册表落位 + 重新生成 plist 指向 $DST 并重载（交给 install.sh）"
# 注意 plist 模板有两个占位符（__DEVGATE_ROOT__ / __DEVGATE_CONFIG__），
# 只替换 ROOT 会把 DEVGATE_CONFIG 留成占位符字面量 —— 统一交给 install.sh 处理。
bash "${DST}/install.sh"
