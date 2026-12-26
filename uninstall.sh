#!/usr/bin/env bash
# BJTU 校园网自动登录 V4 —— Linux / Raspberry Pi 卸载脚本
# 用法: sudo bash uninstall.sh
set -euo pipefail

SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

if [ -f "$SERVICE_FILE" ]; then
    grep -Fq -e '/opt/bjtu-autologin/src/autologin.py' -e '/opt/bjtu-autologin/autologin_v4.py' "$SERVICE_FILE" || exit 1
    systemctl disable --now "$SERVICE_NAME"
fi
if grep -qx '# BJTU campus manager' /usr/local/bin/bjtu 2>/dev/null; then
    rm -f /usr/local/bin/bjtu
fi
rm -f "$SERVICE_FILE"
systemctl daemon-reload

echo "[OK] 已停止并移除服务 ${SERVICE_NAME}（保留 WiFi 配置）"
