#!/usr/bin/env bash
# BJTU 校园网自动登录 V4 —— Linux / Raspberry Pi 安装脚本（有线优先，无线兜底）
# 用法: sudo bash install.sh
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR=/opt/bjtu-autologin
SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SCRIPT="${APP_DIR}/src/autologin.py"
WPA_CONF="/etc/wpa_supplicant/wpa_supplicant.conf"
SSID="${BJTU_SSID:-web.wlan.bjtu}"

if [[ ! "$SSID" =~ ^[a-zA-Z0-9._-]{1,32}$ ]]; then
    echo "[X] 无效的 SSID"
    exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

if (( $# > 1 )) || [[ $# == 1 && $1 != --repair ]]; then
    echo '用法 sudo bash install.sh [--repair]' >&2
    exit 2
fi
echo 'BJTU 校园网自动登录  /  Linux 安装'
runtime=(src/autologin.py src/bjtu.py uninstall.sh src/__init__.py
         src/core/config.py src/core/runtime.py src/core/manager.py
         src/tui/menu.py src/tui/terminal.py src/assets/bjtu-intermediate.pem)
for file in "${runtime[@]}"; do
    if [[ ! -f "$SOURCE_DIR/$file" ]]; then
        echo "[X] 缺少 $file"
        exit 1
    fi
done
CLI=/usr/local/bin/bjtu
if [[ -L "$CLI" ]] || { [[ -e "$CLI" ]] && ! grep -qx '# BJTU campus manager' "$CLI"; }; then
    echo "[X] $CLI 已被其他程序占用" >&2
    exit 1
fi

PATH=/usr/sbin:/usr/bin:/sbin:/bin
# Install only missing tools. Preserve network managers and DHCP clients.
has_cmd() {
    command -v "$1" >/dev/null 2>&1
}

apt_checked=0
install_missing() {
    if ! has_cmd apt-get; then
        echo "[!] 未检测到 apt-get，请手动安装 $*" >&2
        return 1
    fi
    if (( ! apt_checked )); then
        apt_checked=1
        apt-get update || echo "[!] 软件源更新失败，尝试使用已有的包索引" >&2
    fi
    apt-get install -y --no-install-recommends "$@"
}

if ! has_cmd systemctl || [ ! -d /run/systemd/system ]; then
    echo "[X] 需要正在运行的 systemd，未修改服务" >&2
    exit 1
fi

required=()
has_cmd python3 || required+=(python3)
has_cmd ip || required+=(iproute2)
if [ ! -s /etc/ssl/certs/ca-certificates.crt ] && has_cmd apt-get; then
    required+=(ca-certificates)
fi
if (( ${#required[@]} )); then
    echo "[*] 补齐运行依赖 ${required[*]}"
    if ! install_missing "${required[@]}"; then
        echo "[X] 请检查软件源及网络，安装 ${required[*]} 后重试" >&2
        exit 1
    fi
fi
if ! has_cmd python3 || ! has_cmd ip; then
    echo "[X] 需要 python3 和 ip 命令，未修改服务" >&2
    exit 1
fi
PYTHON_BIN="$(command -v python3)"
if ! "$PYTHON_BIN" -I -c 'import sys, ssl; sys.exit(0 if sys.version_info >= (3, 7) else 1)'; then
    echo "[X] 需要支持 SSL 的 Python 3.7 或更高版本" >&2
    exit 1
fi
if ! "$PYTHON_BIN" -I -c 'import ssl, sys; ssl.create_default_context().load_verify_locations(sys.argv[1])' "$SOURCE_DIR/src/assets/bjtu-intermediate.pem"; then
    echo "[X] 无法加载中间证书，未修改服务" >&2
    exit 1
fi

configure_nm=0
configure_wpa=0
if compgen -G '/sys/class/net/*/wireless' >/dev/null || compgen -G '/sys/class/net/*/phy80211' >/dev/null; then
    if systemctl is-active --quiet NetworkManager; then
        if ! has_cmd nmcli; then
            echo "[!] NetworkManager 已启动但找不到 nmcli，请检查无线配置" >&2
        elif [ "${BJTU_KEEP_NETWORK:-0}" != 1 ]; then
            configure_nm=1
        fi
    elif [ "${BJTU_KEEP_NETWORK:-0}" != 1 ]; then
        if ! has_cmd wpa_cli; then
            install_missing wpasupplicant || echo "[!] 无线工具安装失败，仍可使用有线认证" >&2
        fi
        if has_cmd wpa_cli; then
            configure_wpa=1
            if ! has_cmd dhcpcd && ! has_cmd dhclient && ! has_cmd udhcpc &&
               ! systemctl is-active --quiet systemd-networkd; then
                echo "[!] 未检测到常见 DHCP 客户端，请确认无线接口可自动获取 IPv4 地址" >&2
            fi
        else
            echo "[!] 找不到 wpa_cli，跳过无线配置" >&2
        fi
    elif ! has_cmd wpa_cli && ! has_cmd iw && ! has_cmd iwgetid; then
        echo "[!] 保留现有网络，需要无线认证时请安装 iw 或 wpa_cli" >&2
    fi
fi

# Never run a root service directly from a writable checkout.
if [[ -L "$APP_DIR" || -L "$SERVICE_FILE" || -L "$APP_DIR/logs" ]] ||
   { [[ -e "$SERVICE_FILE" ]] && ! grep -Fq -e " \"$SCRIPT\"" -e " \"$APP_DIR/autologin_v4.py\"" "$SERVICE_FILE"; }; then
    echo '[X] 安装路径或服务不属于当前程序' >&2
    exit 1
fi
if [[ -e "$APP_DIR" && $(stat -c %u "$APP_DIR") != 0 ]]; then
    echo '[X] 安装目录必须属于 root' >&2
    exit 1
fi
if has_cmd flock; then
    exec 9>/run/bjtu-autologin.install.lock
    flock -n 9 || { echo '[X] 已有安装程序正在运行' >&2; exit 1; }
fi
mkdir -p /usr/local/bin
umask 077
for dir in "$APP_DIR" "$APP_DIR/src" "$APP_DIR/src"/{core,tui,assets}; do
    if [[ -L "$dir" || ( -e "$dir" && ( ! -d "$dir" || $(stat -c %u "$dir") != 0 ) ) ]]; then
        echo "[X] 安装目录异常 $dir" >&2
        exit 1
    fi
    install -d -o root -g root -m 700 "$dir"
done
targets=("$SERVICE_FILE" "$CLI" "$APP_DIR"/{credentials.json,config.json,status.json,.config.lock,.recheck})
for file in "${runtime[@]}"; do targets+=("$APP_DIR/$file"); done
for path in "${targets[@]}"; do
    if [[ -L "$path" || ( -e "$path" && ! -f "$path" ) ]]; then
        echo "[X] 安装路径异常 $path" >&2
        exit 1
    fi
done
active=0
fresh=1
if [[ -f "$SERVICE_FILE" ]]; then
    fresh=0
    if [[ -t 0 && $# == 0 && -f "$APP_DIR/src/bjtu.py" ]]; then
        rc=0
        "$PYTHON_BIN" -I -B "$APP_DIR/src/bjtu.py" maintenance || rc=$?
        if (( rc != 10 )); then exit "$rc"; fi
    fi
    if systemctl is-active --quiet "$SERVICE_NAME"; then active=1; fi
elif systemctl cat "$SERVICE_NAME" >/dev/null 2>&1; then
    echo '[X] 存在其他来源的同名服务' >&2
    exit 1
fi

backup=$(mktemp -d /opt/.bjtu-install.XXXXXXXX)
changed=0
finish_install() {
    local rc=$? failed=0 i path
    trap - EXIT INT TERM
    set +e
    if (( changed )); then
        echo '[!] 安装未完成，正在恢复原文件及服务' >&2
        if (( fresh )); then
            systemctl disable --now "$SERVICE_NAME" 2>/dev/null
        else
            systemctl stop "$SERVICE_NAME" || failed=1
        fi
        for i in "${!targets[@]}"; do
            path=${targets[i]}
            if [[ -f "$backup/$i" ]]; then
                cp -p -- "$backup/$i" "$path" || failed=1
            else
                rm -f -- "$path" || failed=1
            fi
        done
        systemctl daemon-reload || failed=1
        if (( active )); then systemctl start "$SERVICE_NAME" || failed=1; fi
    fi
    if (( failed )); then
        echo "[X] 恢复不完整，已保留备份 $backup" >&2
        exit 1
    fi
    for i in "${!targets[@]}"; do rm -f -- "$backup/$i"; done
    rm -f -- "$backup"/{config.json,credentials.json,.config.lock}
    rmdir "$backup/logs" 2>/dev/null
    rmdir "$backup"
    exit "$rc"
}
trap finish_install EXIT
trap 'exit 130' INT TERM
for file in config.json credentials.json; do
    if [[ -f "$APP_DIR/$file" ]]; then cp -p "$APP_DIR/$file" "$backup/"; fi
done
"$PYTHON_BIN" -I -B -c 'import sys; sys.path.insert(0,sys.argv[1]); from src.bjtu import Store, initialize; initialize(Store(sys.argv[2]))' "$SOURCE_DIR" "$backup"
unset BJTU_USER_ACCOUNT BJTU_USER_PASSWORD
for i in "${!targets[@]}"; do
    if [[ -f "${targets[i]}" ]]; then cp -p -- "${targets[i]}" "$backup/$i"; fi
done

echo '正在启动后台并检查网络…'
changed=1
if (( active )); then systemctl stop "$SERVICE_NAME"; fi
for file in "${runtime[@]}"; do
    install -o root -g root -m 600 "$SOURCE_DIR/$file" "$APP_DIR/$file"
done
for file in config.json credentials.json; do
    if [[ ! -f "$APP_DIR/$file" ]]; then install -m 600 "$backup/$file" "$APP_DIR/$file"; fi
done
cat > "$CLI" <<SCRIPT
#!/bin/sh
# BJTU campus manager
exec "$PYTHON_BIN" -I -B /opt/bjtu-autologin/src/bjtu.py "\$@"
SCRIPT
chmod 755 "$CLI"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=BJTU campus network auto login (V4.3)
After=network.target
Wants=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=${PYTHON_BIN} -I -B "${SCRIPT}"
UMask=0077
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
if (( fresh )); then systemctl enable "$SERVICE_NAME"; fi
systemctl restart "$SERVICE_NAME"
"$CLI" verify
systemctl is-active --quiet "$SERVICE_NAME"
changed=0

SSID=$("$PYTHON_BIN" -I -B -c 'import sys; sys.path.insert(0,sys.argv[1]); from src.core.config import Store; v=Store().settings(); print(v["ssid"] if v["mode"]!="wired" and v["auto_connect_wifi"] else "")' "$APP_DIR")
if [[ -z "$SSID" ]]; then
    configure_nm=0
    configure_wpa=0
elif [[ ! "$SSID" =~ ^[a-zA-Z0-9._-]{1,32}$ ]]; then
    echo "[!] 自定义 SSID 请自行配置无线连接，保留现有网络"
    configure_nm=0
    configure_wpa=0
fi
# 2. WiFi：保留用户已有配置，不在安装时切换网络。
configure_nm_wifi() {
    local profiles uuid type existing
    profiles=$(nmcli -t -f UUID,TYPE connection show) || return 1
    while IFS=: read -r uuid type; do
        [[ "$type" == 802-11-wireless || "$type" == wifi ]] || continue
        existing=$(nmcli -g 802-11-wireless.ssid connection show uuid "$uuid") || return 1
        if [[ "$existing" == "$SSID" ]]; then
            return 0
        fi
    done <<< "$profiles"
    nmcli connection add type wifi ifname '*' con-name "BJTU-$SSID" ssid "$SSID" \
        connection.autoconnect no
}

if (( configure_nm )); then
    configure_nm_wifi >/dev/null || echo "[!] 无法添加 NetworkManager 无线配置，请检查 nmcli" >&2
fi
configure_wpa_wifi() (
    set -e
    if [[ -L "$WPA_CONF" ]]; then exit 1; fi
    if [[ -f "$WPA_CONF" ]] && grep -Fq "ssid=\"$SSID\"" "$WPA_CONF"; then
        exit 0
    fi
    mkdir -p /etc/wpa_supplicant
    tmp=$(mktemp "$WPA_CONF.XXXXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    if [[ -f "$WPA_CONF" ]]; then
        cat "$WPA_CONF" > "$tmp"
    else
        cat > "$tmp" <<EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=CN
EOF
    fi
    cat >> "$tmp" <<EOF

network={
    ssid="$SSID"
    key_mgmt=NONE
    priority=10
}
EOF
    mv -f -- "$tmp" "$WPA_CONF"
)
if (( configure_wpa )); then
    set +e
    configure_wpa_wifi
    rc=$?
    set -e
    if (( rc )); then echo '[!] 未添加无线配置，请检查 wpa_supplicant' >&2; fi
fi

printf '\n安装完成，后台已启动\n'
echo '  打开管理器    sudo bjtu'
