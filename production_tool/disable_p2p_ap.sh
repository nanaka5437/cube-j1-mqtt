#!/system/bin/sh

# Decides, on every boot, whether the factory Wi-Fi Direct/P2P AP (visible as
# "CubeJ-xxxxxx") stays up. Only ever touches p2p-wlan0-0 and its dedicated
# dnsmasq; the regular home Wi-Fi connection on wlan0 is left alone.
#
# No home network configured yet  -> SETUP MODE: leave the AP up so a phone
#                                    can reach the Wi-Fi setup page, and
#                                    replace the OEM's DHCP-only dnsmasq with
#                                    one that also answers DNS, so phones show
#                                    a captive-portal "sign in" prompt instead
#                                    of quietly falling back to mobile data.
# Home network configured         -> disable the AP, as before.

LOG=/data/local/cubej1_p2p_ap.log
LOG_MAX_BYTES=262144
LOCK_DIR=/data/local/disable_p2p_ap.lock
WPA_CONF=/data/misc/wifi/wpa_supplicant.conf
WPA_CLI="wpa_cli -p /data/misc/wifi/sockets"
SETUP_AP_IP=192.168.100.1
SETUP_AP_IFACE=p2p-wlan0-0
DHCP_RANGE=192.168.100.2,192.168.100.100,255.255.255.0,14400m

rotate_log_if_needed() {
    if [ -f "$LOG" ]; then
        size=$(wc -c < "$LOG" 2>/dev/null || echo 0)
        if [ "$size" -ge "$LOG_MAX_BYTES" ] 2>/dev/null; then
            mv -f "$LOG" "$LOG.1" 2>/dev/null || : > "$LOG"
        fi
    fi
}

log() {
    rotate_log_if_needed
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"
}

acquire_lock() {
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        echo "$$" > "$LOCK_DIR/pid"
        trap 'rm -rf "$LOCK_DIR"' EXIT INT TERM
        return 0
    fi
    if [ -f "$LOCK_DIR/pid" ]; then
        old_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null)
        if [ -n "$old_pid" ] && ! kill -0 "$old_pid" 2>/dev/null; then
            rm -rf "$LOCK_DIR"
            if mkdir "$LOCK_DIR" 2>/dev/null; then
                echo "$$" > "$LOCK_DIR/pid"
                trap 'rm -rf "$LOCK_DIR"' EXIT INT TERM
                return 0
            fi
        fi
    fi
    log "another disable_p2p_ap.sh instance is already running; exiting"
    exit 0
}

# ---------------------------------------------------------------------------
# Is a real home network configured?
# ---------------------------------------------------------------------------

configured_ssid() {
    sed -n '/^[[:space:]]*#/d; s/^[[:space:]]*ssid="\([^"]*\)".*$/\1/p' "$WPA_CONF" 2>/dev/null | head -n 1
}

wifi_configured() {
    ssid="$(configured_ssid)"
    [ -n "$ssid" ] && [ "$ssid" != "ssid" ]
}

# ---------------------------------------------------------------------------
# P2P AP teardown (configured case)
# ---------------------------------------------------------------------------

ensure_p2p_disabled_config() {
    if [ -f "$WPA_CONF" ] && ! grep -q '^[[:space:]]*p2p_disabled=1' "$WPA_CONF"; then
        log "adding p2p_disabled=1 to wpa_supplicant.conf"
        if ! $WPA_CLI -i wlan0 set p2p_disabled 1 >/dev/null 2>&1; then
            log "warning: wpa_cli set p2p_disabled 1 failed"
        fi
        if ! $WPA_CLI -i wlan0 save_config >/dev/null 2>&1; then
            log "warning: wpa_cli save_config failed"
        fi
    fi
}

ensure_p2p_enabled_config() {
    if [ -f "$WPA_CONF" ] && grep -q '^[[:space:]]*p2p_disabled=1' "$WPA_CONF"; then
        log "clearing p2p_disabled for setup mode (takes effect next boot)"
        if ! $WPA_CLI -i wlan0 set p2p_disabled 0 >/dev/null 2>&1; then
            log "warning: wpa_cli set p2p_disabled 0 failed"
        fi
        if ! $WPA_CLI -i wlan0 save_config >/dev/null 2>&1; then
            log "warning: wpa_cli save_config failed"
        fi
    fi
}

p2p_dnsmasq_pids() {
    for p in /proc/[0-9]*; do
        [ -r "$p/cmdline" ] || continue
        pid="${p#/proc/}"
        cmd="$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)" || continue
        case "$cmd" in
            *dnsmasq*"--dhcp-range=192.168.100."* | *dnsmasq*"$SETUP_AP_IFACE"*)
                echo "$pid"
                ;;
        esac
    done
}

stop_p2p_dnsmasq() {
    for pid in $(p2p_dnsmasq_pids); do
        log "stopping P2P AP dnsmasq: pid=$pid"
        kill "$pid" >/dev/null 2>&1
    done
}

stop_p2p_once() {
    $WPA_CLI -i "$SETUP_AP_IFACE" p2p_group_remove "$SETUP_AP_IFACE" >/dev/null 2>&1
    $WPA_CLI -i wlan0 p2p_group_remove "$SETUP_AP_IFACE" >/dev/null 2>&1
    $WPA_CLI -i wlan0 p2p_stop_find >/dev/null 2>&1
    $WPA_CLI -i wlan0 p2p_flush >/dev/null 2>&1

    ifconfig "$SETUP_AP_IFACE" down >/dev/null 2>&1
    stop_p2p_dnsmasq
}

p2p_dnsmasq_is_active() {
    [ -n "$(p2p_dnsmasq_pids)" ]
}

p2p_is_active() {
    ip addr show "$SETUP_AP_IFACE" >/dev/null 2>&1 && return 0
    p2p_dnsmasq_is_active && return 0
    return 1
}

disable_p2p() {
    log "Home Wi-Fi is configured - stopping factory P2P/AP"
    ensure_p2p_disabled_config

    i=0
    while [ "$i" -lt 30 ]; do
        stop_p2p_once
        if ! p2p_is_active; then
            log "P2P/AP stopped"
            exit 0
        fi
        i=$((i + 1))
        sleep 2
    done

    log "Timed out stopping P2P/AP"
    exit 1
}

# ---------------------------------------------------------------------------
# Setup mode (no home network yet)
# ---------------------------------------------------------------------------

wait_for_p2p_iface() {
    i=0
    while [ "$i" -lt 30 ]; do
        if ip addr show "$SETUP_AP_IFACE" 2>/dev/null | grep -q "$SETUP_AP_IP"; then
            return 0
        fi
        i=$((i + 1))
        sleep 2
    done
    return 1
}

start_setup_dns() {
    old_pids="$(p2p_dnsmasq_pids)"
    for pid in $old_pids; do
        log "replacing OEM dnsmasq (pid=$pid) for setup mode"
        kill "$pid" >/dev/null 2>&1
    done

    # Wait for old dnsmasq processes to exit before binding port 53/67
    wait_i=0
    while [ "$wait_i" -lt 5 ]; do
        still_running=""
        for pid in $old_pids; do
            if kill -0 "$pid" 2>/dev/null; then
                still_running="$still_running $pid"
            fi
        done
        [ -z "$still_running" ] && break
        sleep 1
        wait_i=$((wait_i + 1))
    done
    for pid in $old_pids; do
        if kill -0 "$pid" 2>/dev/null; then
            log "force-killing stubborn OEM dnsmasq (pid=$pid)"
            kill -9 "$pid" >/dev/null 2>&1
        fi
    done

    # Bound to the P2P interface only. The OEM's binds 0.0.0.0, which would
    # also answer on the home network once wlan0 comes up.
    dnsmasq --dhcp-range="$DHCP_RANGE" \
            --address=/#/"$SETUP_AP_IP" \
            --interface="$SETUP_AP_IFACE" \
            --except-interface=lo \
            --bind-interfaces >/dev/null 2>&1 &
    new_pid=$!
    sleep 1
    if kill -0 "$new_pid" 2>/dev/null; then
        log "setup-mode dnsmasq running (pid=$new_pid, DHCP + wildcard DNS on $SETUP_AP_IFACE)"
    else
        log "setup-mode dnsmasq failed to start - falling back to OEM DHCP only"
    fi
}

enable_setup_mode() {
    log "No home Wi-Fi configured - entering setup mode, leaving factory AP up"
    ensure_p2p_enabled_config

    if wait_for_p2p_iface; then
        log "setup AP is up on $SETUP_AP_IFACE ($SETUP_AP_IP)"
        start_setup_dns
        exit 0
    fi

    log "setup AP did not appear on $SETUP_AP_IFACE within timeout"
    exit 1
}

# ---------------------------------------------------------------------------

acquire_lock

if wifi_configured; then
    disable_p2p
else
    enable_setup_mode
fi
