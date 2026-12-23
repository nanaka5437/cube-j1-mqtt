#!/usr/bin/python
# -*- coding: utf-8 -*-
"""
config_server.py - tiny web UI for /data/local/config.json
Python 2.7 stdlib only.
"""

from __future__ import print_function

import base64
import binascii
import collections
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

try:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
    from SocketServer import ThreadingMixIn
    from urlparse import parse_qs
except ImportError:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn
    from urllib.parse import parse_qs

try:
    from html import escape as _html_escape
except ImportError:
    from cgi import escape as _html_escape


CONFIG_PATH = "/data/local/config.json"
LOG_PATH = "/data/local/config_server.log"
STATUS_PATH = "/data/local/mqtt_status.json"
OTA_STATUS_PATH = "/data/local/ota_status.json"
OTA_UPLOAD_PATH = "/data/local/cube-j1-mqtt-update.zip"
OTA_STAGING_DIR = "/data/local/ota_staging"
OTA_APPLY_SCRIPT = "/data/local/apply_ota_update.sh"
OTA_VERSION_PATH = "/data/local/cube-j1-mqtt.version"
OTA_LOG_PATH = "/data/local/ota_apply.log"
BRIDGE_LOG_PATH = "/data/local/mqtt_bridge.log"
SERIAL_LOG_PATH = "/data/local/serial.log"
PAN_CACHE_PATH = "/data/local/pan_cache.json"
WPA_CONF_PATH = "/data/misc/wifi/wpa_supplicant.conf"
WPA_SOCKETS = "/data/misc/wifi/sockets"
P2P_CONTROL_SCRIPT = "/data/local/disable_p2p_ap.sh"

# The factory Wi-Fi Direct AP always comes up on this address. A request whose
# local socket address is this one arrived from a phone joined to that setup AP
# rather than from the home LAN, and is answered with the Wi-Fi form only - the
# AP's passphrase is a published constant, so nothing secret may cross it.
SETUP_AP_IP = "192.168.100.1"
SETUP_HTTP_PORT = 80

# Placeholder shipped in production_tool/wpa_supplicant.conf; means "not set up".
PLACEHOLDER_SSID = "ssid"
AVAHI_CONF_PATH = "/system/etc/avahi-daemon.conf"
AVAHI_SERVICE_TYPE = "_cubej1-mqtt._tcp"
AVAHI_PUBLISH_PID_PATH = "/data/local/avahi_publish.pid"
# Written by an early version. This firmware's avahi-daemon does load it, and
# then refuses our live registration of the same name.
AVAHI_LEGACY_SERVICE_PATH = "/data/misc/avahi/services/cube-j1-mqtt.service"
# This firmware's dbus-daemon listens on the Android-style socket path below instead of
# the upstream default (/var/run/dbus/system_bus_socket), which is what avahi-publish-service
# is linked against, so it must be told explicitly or it reports "Daemon not running".
AVAHI_DBUS_SYSTEM_BUS_ADDRESS = "unix:path=/dev/socket/dbus"
MAX_OTA_PACKAGE_SIZE = 2 * 1024 * 1024
MAX_CONFIG_IMPORT_SIZE = 64 * 1024

# Each target's apply action is fixed here in code, not read from the
# package's manifest - letting a manifest dictate what gets restarted
# would turn that field into an arbitrary-command injection point.
OTA_ALLOWED_TARGETS = {
    "/data/local/mqtt_bridge.py": {
        "rel_path": "mqtt_bridge.py",
        "restart_service": "mqtt_ha_bridge",
    },
    "/data/local/config_server.py": {
        "rel_path": "config_server.py",
        "restart_service": "cubej_web_ui",
    },
    "/data/local/disable_p2p_ap.sh": {
        "rel_path": "disable_p2p_ap.sh",
        "restart_service": "disable_p2p_ap",
    },
}

DEFAULTS = collections.OrderedDict([
    ("br_id", ""),
    ("br_pwd", ""),
    ("mqtt_host", ""),
    ("mqtt_port", 1883),
    ("mqtt_user", ""),
    ("mqtt_pass", ""),
    ("device_id", "cubej1"),
    ("serial_port", "/dev/ttyS1"),
    ("poll_interval", 60),
    ("web_port", 8080),
    ("web_user", "admin"),
    ("web_pass", "cubej1"),
    ("log_max_bytes", 10 * 1024 * 1024),
    ("adb_enabled", True),
    ("pan_cache_enabled", True),
    # Wi-SUN timing/retry knobs; defaults match mqtt_bridge.TUNING_DEFAULTS.
    ("scan_duration_start", 4),
    ("scan_duration_max", 10),
    ("join_timeout", 90),
    ("response_timeout", 15),
    ("property_map_max_retries", 3),
    ("property_map_retry_delay", 3),
    ("request_interval_ms", 0),
    ("max_consecutive_timeouts", 3),
    ("wisun_retry_delay", 60),
])

FIELDS = [
    ("br_id", "B-route ID", "text"),
    ("br_pwd", "B-route Password", "password"),
    ("mqtt_host", "MQTT Host", "text"),
    ("mqtt_port", "MQTT Port", "number"),
    ("mqtt_user", "MQTT User", "text"),
    ("mqtt_pass", "MQTT Password", "password"),
    ("device_id", "Device ID", "text"),
    ("serial_port", "Serial Port", "text"),
    ("poll_interval", "Poll Interval (sec)", "number"),
    ("web_port", "Web Port", "number"),
    ("web_user", "Web User", "text"),
    ("web_pass", "Web Password", "password"),
    ("log_max_bytes", "Log Max Size (bytes)", "number"),
    ("adb_enabled", "ADB over network (port 5555)", "checkbox"),
    ("pan_cache_enabled", "Reuse last PAN (skip scan on restart)", "checkbox"),
    ("scan_duration_start", "Scan Duration Start (2-14)", "number"),
    ("scan_duration_max", "Scan Duration Max (2-14)", "number"),
    ("join_timeout", "SKJOIN Timeout (sec)", "number"),
    ("response_timeout", "Response Timeout (sec)", "number"),
    ("property_map_max_retries", "Property Map Retries", "number"),
    ("property_map_retry_delay", "Property Map Retry Delay (sec)", "number"),
    ("request_interval_ms", "Delay Between Requests (ms)", "number"),
    ("max_consecutive_timeouts", "Timeouts Before Rejoin", "number"),
    ("wisun_retry_delay", "Join Retry Delay (sec)", "number"),
]

TUNING_FIELDS = ["scan_duration_start", "scan_duration_max", "join_timeout",
                 "response_timeout", "property_map_max_retries",
                 "property_map_retry_delay", "request_interval_ms",
                 "max_consecutive_timeouts", "wisun_retry_delay"]

# Accepted range per tuning key. The upper bounds are deliberately generous -
# they exist to catch typos (a stray zero turning 15s into 150s of blocking),
# not to second-guess someone tuning for a marginal Wi-SUN link.
TUNING_RANGES = {
    "scan_duration_start":      (2, 14),
    "scan_duration_max":        (2, 14),
    "join_timeout":             (10, 600),
    "response_timeout":         (3, 120),
    "property_map_max_retries": (1, 10),
    "property_map_retry_delay": (0, 120),
    "request_interval_ms":      (0, 10000),
    "max_consecutive_timeouts": (1, 50),
    "wisun_retry_delay":        (10, 3600),
}

INT_FIELDS = set(["mqtt_port", "poll_interval", "web_port", "log_max_bytes"] + TUNING_FIELDS)
BOOL_FIELDS = set(["adb_enabled", "pan_cache_enabled"])
SECTION_NAMES = ["status", "measurements", "config", "maintenance", "logs"]


LOG_MAX_BYTES = 2 * 1024 * 1024
_log_lock = threading.Lock()


def log(msg):
    with _log_lock:
        try:
            if os.path.getsize(LOG_PATH) >= LOG_MAX_BYTES:
                os.rename(LOG_PATH, LOG_PATH + ".1")
        except Exception:
            pass   # not created yet
        try:
            with open(LOG_PATH, "a") as f:
                f.write("[{}] {}\n".format(now_str(), msg))
        except Exception:
            pass


def load_config():
    cfg = collections.OrderedDict(DEFAULTS)
    try:
        with open(CONFIG_PATH) as f:
            loaded = json.load(f, object_pairs_hook=collections.OrderedDict)
        for key, val in loaded.items():
            cfg[key] = val
    except Exception as e:
        log("load_config failed: {}".format(e))
    return cfg


def load_status():
    try:
        with open(STATUS_PATH) as f:
            return json.load(f, object_pairs_hook=collections.OrderedDict)
    except Exception as e:
        return collections.OrderedDict([
            ("status_unavailable", True),
            ("message", "Status is not available yet: {}".format(e)),
        ])


def is_locked_mode():
    # Deliberately not in DEFAULTS/FIELDS: this reads the on-disk file
    # directly so locked_mode can only ever be set by the one-time USB
    # installer, never via /save or /config/import.
    try:
        with open(CONFIG_PATH) as f:
            raw = json.load(f)
        return bool(raw.get("locked_mode", False))
    except Exception:
        return False


def save_config(cfg):
    # Force locked_mode to whatever is already on disk, regardless of what
    # the caller's cfg has - it must not be changeable through any Web UI
    # write path (see is_locked_mode()).
    cfg = collections.OrderedDict(cfg)
    cfg["locked_mode"] = is_locked_mode()
    directory = os.path.dirname(CONFIG_PATH)
    fd, tmp_path = tempfile.mkstemp(prefix=".config.", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=4)
            f.write("\n")
        os.chmod(tmp_path, 0o600)
        os.rename(tmp_path, CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise


def validate_config_values(cfg):
    errors = []
    for key in INT_FIELDS:
        # Absent keys fall back to the default, not 0: a config.json written
        # before a knob existed would otherwise coerce to 0 and be rejected
        # by that knob's range check, blocking every save until the user
        # filled in a field they never set.
        raw_val = cfg.get(key, DEFAULTS.get(key, 0))
        if isinstance(raw_val, bool):
            errors.append("{} must be a number".format(key))
            continue
        try:
            cfg[key] = int(raw_val)
        except Exception:
            errors.append("{} must be a number".format(key))

    if cfg.get("web_port", 0) < 1 or cfg.get("web_port", 0) > 65535:
        errors.append("web_port must be between 1 and 65535")
    elif cfg.get("web_port", 0) == 80:
        errors.append("web_port 80 is already used by the device's built-in nginx; choose another port")
    if cfg.get("mqtt_port", 0) < 1 or cfg.get("mqtt_port", 0) > 65535:
        errors.append("mqtt_port must be between 1 and 65535")
    if cfg.get("poll_interval", 0) < 30:
        errors.append("poll_interval must be 30 seconds or more (Wi-SUN duty cycle limit)")
    if not to_native_str(cfg.get("web_user", "")):
        errors.append("web_user must not be empty")
    if not to_native_str(cfg.get("serial_port", "")).strip():
        errors.append("serial_port must not be empty")
    if cfg.get("log_max_bytes", 0) < 65536:
        errors.append("log_max_bytes must be at least 65536 (64KB)")
    elif cfg.get("log_max_bytes", 0) > 100 * 1024 * 1024:
        errors.append("log_max_bytes must be 104857600 (100MB) or less")
    if cfg.get("poll_interval", 0) > 86400:
        errors.append("poll_interval must be 86400 seconds (1 day) or less")
    # Same character set as mqtt_bridge._sanitize_device_id().
    device_id = cfg.get("device_id") or "cubej1"
    if (not isinstance(device_id, (str, type(u"")))
            or not re.match(r"^[A-Za-z0-9_-]+\Z", device_id)):
        errors.append("device_id may only contain letters, digits, '_' and '-'")

    for key, (low, high) in sorted(TUNING_RANGES.items()):
        value = cfg.get(key)
        if not isinstance(value, int):
            continue   # already reported as "must be a number" above
        if value < low or value > high:
            errors.append("{} must be between {} and {}".format(key, low, high))
    if (isinstance(cfg.get("scan_duration_start"), int)
            and isinstance(cfg.get("scan_duration_max"), int)
            and cfg["scan_duration_max"] < cfg["scan_duration_start"]):
        # skscan() walks duration upward from start to max, so an inverted
        # pair would skip the loop entirely and report "no PAN found"
        # without ever transmitting a scan.
        errors.append("scan_duration_max must be greater than or equal to scan_duration_start")

    for key in BOOL_FIELDS:
        cfg[key] = cfg.get(key) in ("1", "true", "True", True)
    return errors


JST_OFFSET_SECONDS = 9 * 3600

def now_str():
    # The device clock runs in UTC with no timezone configured, so apply a
    # fixed JST (UTC+9) offset here rather than relying on system tzdata.
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + JST_OFFSET_SECONDS))


def load_ota_status():
    try:
        with open(OTA_STATUS_PATH) as f:
            return json.load(f, object_pairs_hook=collections.OrderedDict)
    except Exception:
        return collections.OrderedDict([
            ("state", "idle"),
            ("message", "No OTA update has been applied yet"),
            ("updated_at", now_str()),
        ])


_ota_lock = threading.Lock()
MAX_OTA_UNCOMPRESSED_FILE_SIZE = 2 * 1024 * 1024
MAX_OTA_UNCOMPRESSED_TOTAL_SIZE = 4 * 1024 * 1024


def ota_script_running():
    """True while the detached apply/rollback script is actually alive.

    Deliberately not derived from ota_status.json: losing power mid-apply
    leaves "applying" on disk forever, and trusting it would lock the user
    out of both a retry and a rollback - exactly when they need one.
    """
    needle = OTA_APPLY_SCRIPT.encode("ascii")
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/{}/cmdline".format(entry), "rb") as f:
                if needle in f.read():
                    return True
        except Exception:
            pass   # the process exited while we were looking
    return False


def _safe_version_str(ver):
    s = str(ver or "").strip()
    return s if validate_version(s) else "unknown"


def _read_zip_member_bounded(zf, rel_path, max_bytes):
    info = zf.getinfo(rel_path)
    if info.file_size > max_bytes:
        raise ValueError("Uncompressed file too large: {}".format(rel_path))
    with zf.open(info, "r") as fp:
        data = fp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Uncompressed file exceeds limit: {}".format(rel_path))
    return data


def write_ota_status(state, message, version=None):
    status = collections.OrderedDict([
        ("state", state),
        ("message", message),
        ("updated_at", now_str()),
    ])
    if version:
        status["version"] = version
    directory = os.path.dirname(OTA_STATUS_PATH)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".ota_status.", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w") as f:
            json.dump(status, f, indent=2)
            f.write("\n")
        os.rename(tmp_path, OTA_STATUS_PATH)
    except Exception as e:
        log("ota status write failed: {}".format(e))
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def load_current_version():
    try:
        with open(OTA_VERSION_PATH) as f:
            return f.read().strip()
    except Exception:
        return ""


def has_ota_backup():
    # any(), not all(): not every OTA package necessarily touches every
    # allowed target, so requiring every target to have a backup would
    # make rollback permanently unavailable once a target-specific package
    # (e.g. disable_p2p_ap.sh alone) is applied.
    return any(os.path.isfile(target + ".bak") for target in OTA_ALLOWED_TARGETS)


def format_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "{:.1f} {}".format(n, unit) if unit != "B" else "{} {}".format(n, unit)
        n /= 1024.0


def get_disk_free(path):
    try:
        st = os.statvfs(path)
        free = st.f_bavail * st.f_frsize
        total = st.f_blocks * st.f_frsize
        return "{} free of {}".format(format_bytes(free), format_bytes(total))
    except Exception:
        return ""


_wpa_cli_lock = threading.Lock()


def _const_time_eq(a, b):
    if hasattr(hmac, "compare_digest"):
        try:
            return hmac.compare_digest(a, b)
        except TypeError:
            pass
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= ord(x) ^ ord(y)
    return diff == 0


def _is_root_mounted_ro():
    # The last "/" entry wins: a "rootfs / rootfs rw" line can precede the
    # real root filesystem.
    opts = []
    try:
        with open("/proc/mounts", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == "/":
                    opts = parts[3].split(",")
    except Exception:
        pass
    return "ro" in opts


def get_wifi_status():
    # wpa_cli creates a reply socket using the caller's umask; under the
    # service's default (restrictive) umask, wpa_supplicant (running as a
    # different user) can't connect back to deliver the reply and the
    # command times out, so relax the umask just for this call.
    tmp_path = None
    result = {}
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".wifi_status.", suffix=".tmp", dir="/data/local")
        os.close(fd)
        with _wpa_cli_lock:
            old_umask = os.umask(0)
            try:
                os.system("wpa_cli -p /data/misc/wifi/sockets -i wlan0 status > {} 2>&1".format(shell_quote(tmp_path)))
            finally:
                os.umask(old_umask)
        with open(tmp_path) as f:
            output = f.read()
        for line in output.splitlines():
            if line.startswith("ssid="):
                result["ssid"] = line[len("ssid="):].strip()
            elif line.startswith("wpa_state="):
                result["wpa_state"] = line[len("wpa_state="):].strip()
            elif line.startswith("ip_address="):
                result["ip_address"] = line[len("ip_address="):].strip()
            elif line.startswith("address="):
                result["mac_address"] = line[len("address="):].strip()
    except Exception:
        pass
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
    return result


def tail_log_file(path, max_bytes=8192):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read()
        if not isinstance(data, str):
            data = data.decode("utf-8", "replace")
        return data
    except Exception:
        return ""


def load_ota_log(max_bytes=8192):
    return tail_log_file(OTA_LOG_PATH, max_bytes)


def load_bridge_log(max_bytes=8192):
    return tail_log_file(BRIDGE_LOG_PATH, max_bytes)


def load_serial_log(max_bytes=8192):
    return tail_log_file(SERIAL_LOG_PATH, max_bytes)


def is_safe_zip_name(name):
    if not name or name.startswith("/") or "\\" in name or ":" in name:
        return False
    norm = os.path.normpath(name)
    if norm == "." or norm.startswith("../") or norm == "..":
        return False
    return norm == name


def validate_version(version):
    if not version:
        return False
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-+"
    return all(ch in allowed for ch in str(version))


def json_loads_zip(data):
    if not isinstance(data, str):
        data = data.decode("utf-8")
    return json.loads(data, object_pairs_hook=collections.OrderedDict)


def validate_ota_package(package_path):
    with zipfile.ZipFile(package_path, "r") as zf:
        names = zf.namelist()
        for name in names:
            if not is_safe_zip_name(name):
                raise ValueError("Unsafe path in update package: {}".format(name))
        if "manifest.json" not in names:
            raise ValueError("manifest.json is missing")

        manifest = json_loads_zip(_read_zip_member_bounded(zf, "manifest.json", 64 * 1024))
        if manifest.get("name") != "cube-j1-mqtt":
            raise ValueError("Unsupported package name")
        if int(manifest.get("format", 0)) != 1:
            raise ValueError("Unsupported package format")
        if manifest.get("device") not in (None, "cube-j1"):
            raise ValueError("Unsupported device")
        if manifest.get("min_installer_format") not in (None, 1):
            raise ValueError("Installer is too old for this package")
        version = str(manifest.get("version", ""))
        if not validate_version(version):
            raise ValueError("Invalid package version")

        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise ValueError("manifest files must not be empty")

        seen_targets = set()
        total_uncompressed = 0
        for item in files:
            rel_path = str(item.get("path", ""))
            install_to = str(item.get("install_to", ""))
            expected_sha = str(item.get("sha256", "")).lower()
            mode = str(item.get("mode", "755"))

            if install_to not in OTA_ALLOWED_TARGETS:
                raise ValueError("Install target is not allowed: {}".format(install_to))
            if install_to in seen_targets:
                raise ValueError("Duplicate install target: {}".format(install_to))
            if OTA_ALLOWED_TARGETS[install_to]["rel_path"] != rel_path:
                raise ValueError("Path does not match install target: {}".format(rel_path))
            if rel_path not in names:
                raise ValueError("Package file is missing: {}".format(rel_path))
            if mode not in ("644", "755"):
                raise ValueError("Unsupported file mode for {}: {}".format(rel_path, mode))
            data = _read_zip_member_bounded(zf, rel_path, MAX_OTA_UNCOMPRESSED_FILE_SIZE)
            total_uncompressed += len(data)
            if total_uncompressed > MAX_OTA_UNCOMPRESSED_TOTAL_SIZE:
                raise ValueError("Total uncompressed OTA package size exceeds limit")
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError("SHA-256 mismatch for {}".format(rel_path))
            seen_targets.add(install_to)

        return manifest


def stage_ota_package(package_path, manifest):
    if os.path.isdir(OTA_STAGING_DIR):
        shutil.rmtree(OTA_STAGING_DIR)
    os.makedirs(OTA_STAGING_DIR)

    with zipfile.ZipFile(package_path, "r") as zf:
        for item in manifest.get("files", []):
            rel_path = str(item.get("path"))
            target = os.path.join(OTA_STAGING_DIR, rel_path)
            with open(target, "wb") as f:
                f.write(_read_zip_member_bounded(zf, rel_path, MAX_OTA_UNCOMPRESSED_FILE_SIZE))
            os.chmod(target, int(str(item.get("mode", "755")), 8))

        manifest_path = os.path.join(OTA_STAGING_DIR, "manifest.json")
        with open(manifest_path, "w") as f:
            json.dump(manifest, f, indent=2)
            f.write("\n")


def to_native_str(value):
    """str() that also accepts non-ASCII text on Python 2 (as UTF-8 bytes)."""
    if isinstance(value, type(u"")) and not isinstance(value, str):
        return value.encode("utf-8")
    return str(value)


def shell_quote(s):
    return "'" + to_native_str(s).replace("'", "'\"'\"'") + "'"


def make_status_json(state, message, version):
    status = collections.OrderedDict([
        ("state", state),
        ("message", message),
        ("updated_at", now_str()),
    ])
    if version:
        status["version"] = version
    return json.dumps(status)


def shell_status_heredoc(state, message, version):
    return [
        "cat > $STATUS <<'JSON'",
        make_status_json(state, message, version),
        "JSON",
    ]


def ota_restart_services(install_to_list):
    """Split the restart_service for each install_to into (immediate, deferred).

    cubej_web_ui (this process's own service) is always deferred to the end
    of the apply/rollback script, after the success status is written, so
    the page that triggered the request stays reachable for as long as
    possible. Everything else restarts inline as files are swapped.
    """
    services = set(OTA_ALLOWED_TARGETS[t]["restart_service"]
                   for t in install_to_list if t in OTA_ALLOWED_TARGETS)
    immediate = sorted(s for s in services if s != "cubej_web_ui")
    deferred = sorted(s for s in services if s == "cubej_web_ui")
    return immediate, deferred


def start_ota_apply(manifest):
    version = str(manifest.get("version", ""))
    targets = [str(item.get("install_to")) for item in manifest.get("files", [])]
    immediate_services, deferred_services = ota_restart_services(targets)

    lines = [
        "#!/system/bin/sh",
        "LOG={}".format(shell_quote(OTA_LOG_PATH)),
        "STATUS={}".format(shell_quote(OTA_STATUS_PATH)),
        "RESTORE_LIST=\"\"",
        "VERSION_SAVED=\"\"",
        "restore_backups() {",
        "  for TARGET in $RESTORE_LIST; do",
        "    if [ -f \"$TARGET.bak\" ]; then",
        "      cp -p \"$TARGET.bak\" \"$TARGET\"",
        "    fi",
        "  done",
        "  if [ -n \"$VERSION_SAVED\" ]; then cp {} {}; fi".format(
            shell_quote(OTA_VERSION_PATH + ".bak"), shell_quote(OTA_VERSION_PATH)),
        "}",
        "fail() {",
        "  MSG=\"$1\"",
        "  echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] apply failed: $MSG\" >> $LOG",
        "  restore_backups",
        "  cat > $STATUS <<JSON",
        "{\"state\":\"rolled_back\",\"message\":\"OTA apply failed and rollback was attempted: $MSG\",\"updated_at\":\"$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')\",\"version\":\"" + version + "\"}",
        "JSON",
    ]
    lines.extend("  start {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.extend([
        "  exit 1",
        "}",
        "echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] apply start version={}\" >> $LOG".format(version),
    ])
    lines.extend(shell_status_heredoc("applying", "Applying OTA update", version))
    lines.extend("stop {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.append("sleep 1")

    for item in manifest.get("files", []):
        rel_path = str(item.get("path"))
        install_to = str(item.get("install_to"))
        mode = str(item.get("mode", "755"))
        staged = os.path.join(OTA_STAGING_DIR, rel_path)
        tmp_target = install_to + ".ota"
        lines.extend([
            "cp -p {} {} || fail {}".format(shell_quote(install_to), shell_quote(install_to + ".bak"), shell_quote("backup " + rel_path)),
            "RESTORE_LIST=\"$RESTORE_LIST {}\"".format(install_to),
            "cp {} {} || fail {}".format(shell_quote(staged), shell_quote(tmp_target), shell_quote("copy " + rel_path)),
            "chmod {} {} || fail {}".format(mode, shell_quote(tmp_target), shell_quote("chmod " + rel_path)),
            "mv {} {} || fail {}".format(shell_quote(tmp_target), shell_quote(install_to), shell_quote("install " + rel_path)),
        ])

    lines.extend([
        "cp {} {} 2>/dev/null && VERSION_SAVED=1".format(shell_quote(OTA_VERSION_PATH), shell_quote(OTA_VERSION_PATH + ".bak")),
        "echo {} > {} || fail {}".format(shell_quote(version), shell_quote(OTA_VERSION_PATH), shell_quote("write version")),
        "/usr/bin/python /data/local/config_server.py --sync-avahi >> $LOG 2>&1 || fail {}".format(shell_quote("sync avahi")),
    ])
    lines.append("rm -rf {} 2>/dev/null".format(shell_quote(OTA_STAGING_DIR)))
    lines.extend("start {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.extend(shell_status_heredoc("success", "OTA update applied; services restarted", version))
    lines.append("echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] apply success version={}\" >> $LOG".format(version))
    for svc in deferred_services:
        lines.extend([
            "stop {} >/dev/null 2>&1".format(svc),
            "sleep 1",
            "start {} >/dev/null 2>&1".format(svc),
        ])

    with open(OTA_APPLY_SCRIPT, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(OTA_APPLY_SCRIPT, 0o755)
    os.system("setsid /system/bin/sh {} >/dev/null 2>&1 &".format(shell_quote(OTA_APPLY_SCRIPT)))


def start_ota_rollback():
    backed_up_targets = sorted(t for t in OTA_ALLOWED_TARGETS if os.path.isfile(t + ".bak"))
    immediate_services, deferred_services = ota_restart_services(backed_up_targets)
    current_ver = _safe_version_str(load_current_version())

    lines = [
        "#!/system/bin/sh",
        "LOG={}".format(shell_quote(OTA_LOG_PATH)),
        "STATUS={}".format(shell_quote(OTA_STATUS_PATH)),
        "fail() {",
        "  MSG=\"$1\"",
        "  echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] manual rollback failed: $MSG\" >> $LOG",
        "  cat > $STATUS <<JSON",
        "{\"state\":\"failed\",\"message\":\"Manual rollback failed: $MSG\",\"updated_at\":\"$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')\",\"version\":\"" + current_ver + "\"}",
        "JSON",
    ]
    lines.extend("  start {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.extend([
        "  exit 1",
        "}",
        "echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] manual rollback start\" >> $LOG",
        "cat > $STATUS <<'JSON'",
        make_status_json("applying", "Rolling back to previous OTA backup", load_current_version()),
        "JSON",
    ])
    lines.extend("stop {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.append("sleep 1")
    for install_to in backed_up_targets:
        lines.extend([
            "if [ -f {} ]; then".format(shell_quote(install_to + ".bak")),
            "  cp -p {} {} || fail {}".format(shell_quote(install_to + ".bak"), shell_quote(install_to), shell_quote("restore " + install_to)),
            "fi",
        ])
    lines.extend([
        "if [ -f {} ]; then cp {} {}; fi".format(
            shell_quote(OTA_VERSION_PATH + ".bak"),
            shell_quote(OTA_VERSION_PATH + ".bak"),
            shell_quote(OTA_VERSION_PATH)),
        "ROLLED_BACK_VERSION=$(tr -cd 'a-zA-Z0-9._+-' < {} 2>/dev/null)".format(shell_quote(OTA_VERSION_PATH)),
        "[ -n \"$ROLLED_BACK_VERSION\" ] || ROLLED_BACK_VERSION=\"unknown\"",
        "/usr/bin/python /data/local/config_server.py --sync-avahi >> $LOG 2>&1 || fail {}".format(shell_quote("sync avahi")),
    ])
    lines.extend("start {} >/dev/null 2>&1".format(svc) for svc in immediate_services)
    lines.extend([
        "cat > $STATUS <<JSON",
        "{\"state\":\"rolled_back\",\"message\":\"Manual rollback applied; services restarted\",\"updated_at\":\"$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')\",\"version\":\"$ROLLED_BACK_VERSION\"}",
        "JSON",
        "echo \"[$(TZ=JST-9 date '+%Y-%m-%d %H:%M:%S')] manual rollback success\" >> $LOG",
    ])
    for svc in deferred_services:
        lines.extend([
            "stop {} >/dev/null 2>&1".format(svc),
            "sleep 1",
            "start {} >/dev/null 2>&1".format(svc),
        ])
    with open(OTA_APPLY_SCRIPT, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(OTA_APPLY_SCRIPT, 0o755)
    os.system("setsid /system/bin/sh {} >/dev/null 2>&1 &".format(shell_quote(OTA_APPLY_SCRIPT)))


def html_escape(s):
    return _html_escape("" if s is None else to_native_str(s), quote=True)


def normalize_section_name(value, default="status"):
    name = str(value or "").strip().lower()
    if name in SECTION_NAMES:
        return name
    return default


def form_value(form, name, default=""):
    try:
        value = form.getfirst(name)
    except Exception:
        value = None
    if value in (None, ""):
        return default
    return value


MAX_FORM_BODY_SIZE = 64 * 1024


def parse_content_length(headers, max_bytes, min_bytes=0):
    raw_len = headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except (ValueError, TypeError):
        raise ValueError("Invalid Content-Length header")
    if length < min_bytes or length > max_bytes:
        raise ValueError("Content-Length must be between {} and {} bytes".format(min_bytes, max_bytes))
    return length


def parse_post_params(handler):
    length = parse_content_length(handler.headers, MAX_FORM_BODY_SIZE, min_bytes=0)
    raw = handler.rfile.read(length) if length > 0 else b""
    if not isinstance(raw, str):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Request body must be valid UTF-8")
    return parse_qs(raw, keep_blank_values=True)


def restart_bridge():
    rc = os.system("stop mqtt_ha_bridge >/dev/null 2>&1; sleep 1; start mqtt_ha_bridge >/dev/null 2>&1")
    log("restart_bridge rc={}".format(rc))


def read_wifi_ssid():
    """SSID currently in wpa_supplicant.conf, or "" when unconfigured.

    The stored PSK is deliberately never read back: it would end up in an
    HTML value attribute, and the setup page is served over an AP whose
    passphrase is public.
    """
    try:
        with open(WPA_CONF_PATH) as f:
            text = f.read()
    except Exception:
        return ""
    m = re.search(r'^\s*ssid=(?:"(.*)"|([0-9A-Fa-f]+))\s*$', text, re.MULTILINE)
    if not m:
        return ""
    if m.group(2):
        # wpa_supplicant's own form for SSIDs that are not printable ASCII.
        try:
            ssid = binascii.unhexlify(m.group(2))
        except Exception:
            return m.group(2)
        return ssid if isinstance(ssid, str) else ssid.decode("utf-8", "replace")
    ssid = m.group(1)
    return "" if ssid == PLACEHOLDER_SSID else ssid


def wifi_is_configured():
    return bool(read_wifi_ssid())


def validate_wifi(ssid, psk):
    """Check credentials before they are written into wpa_supplicant.conf.

    wpa_supplicant.conf is line-oriented, so a value containing a newline or a
    quote lets the caller close the network block and append arbitrary
    directives - including ctrl_interface, which would hand over a control
    socket. Stripping quotes alone (as the fork this was modelled on does) does
    not close that: the newline is what matters.
    """
    errors = []
    if not ssid:
        errors.append("SSID must not be empty")
    if any(ch in ssid for ch in ('"', "\\", "\n", "\r")):
        errors.append('SSID must not contain quotes, backslashes or line breaks')
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ssid):
        errors.append("SSID must not contain control characters")
    # wpa_supplicant stores the SSID as at most 32 bytes, not 32 characters.
    ssid_bytes = ssid.encode("utf-8") if isinstance(ssid, type(u"")) else ssid
    if len(ssid_bytes) > 32:
        errors.append("SSID must be 32 bytes or less")

    if psk:
        if any(ch in psk for ch in ('"', "\\", "\n", "\r")):
            errors.append('Password must not contain quotes, backslashes or line breaks')
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in psk):
            errors.append("Password must not contain control characters")
        if not (8 <= len(psk) <= 63):
            errors.append("Password must be between 8 and 63 characters (WPA-PSK)")
    return errors


def write_wifi(ssid, psk):
    """Replace the network block in wpa_supplicant.conf, keeping the rest.

    Not a wholesale rewrite: the file also carries ctrl_interface,
    update_config and p2p_disabled, and dropping p2p_disabled would silently
    bring the factory AP back on the next boot.
    """
    lines = []
    try:
        with open(WPA_CONF_PATH) as f:
            lines = f.read().splitlines()
    except Exception as e:
        log("wpa_supplicant.conf read failed: {}".format(e))

    kept = []
    depth = 0
    for line in lines:
        stripped = line.strip()
        if depth == 0 and stripped.startswith("network=") and stripped.endswith("{"):
            depth = 1
            continue
        if depth:
            if stripped == "}":
                depth = 0
            continue
        kept.append(line)

    if not any(l.strip().startswith("ctrl_interface=") for l in kept):
        kept.insert(0, "ctrl_interface=" + WPA_SOCKETS)
    if not any(l.strip().startswith("update_config=") for l in kept):
        kept.insert(1, "update_config=1")

    while kept and not kept[-1].strip():
        kept.pop()

    if psk:
        block = ['network={',
                 '        ssid="{}"'.format(ssid),
                 '        psk="{}"'.format(psk),
                 '        key_mgmt=WPA-PSK',
                 '}']
    else:
        block = ['network={',
                 '        ssid="{}"'.format(ssid),
                 '        key_mgmt=NONE',
                 '}']

    text = "\n".join(kept + [""] + block) + "\n"

    directory = os.path.dirname(WPA_CONF_PATH)
    fd, tmp_path = tempfile.mkstemp(prefix=".wpa.", suffix=".conf", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp_path, 0o660)
        os.system("chown system:wifi {}".format(shell_quote(tmp_path)))
        os.rename(tmp_path, WPA_CONF_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise
    # Relaxed umask for the same reason as get_wifi_status(): wpa_supplicant
    # runs as another user and must be able to reply on the control socket.
    with _wpa_cli_lock:
        old_umask = os.umask(0)
        try:
            os.system("wpa_cli -p {} -i wlan0 reconfigure >/dev/null 2>&1".format(shell_quote(WPA_SOCKETS)))
        finally:
            os.umask(old_umask)
    log("wifi credentials written for ssid={!r}".format(ssid))


def wpa_escape_ssid(ssid):
    """ssid the way wpa_cli prints it: non-printable bytes become \\xNN."""
    raw = ssid.encode("utf-8") if isinstance(ssid, type(u"")) else ssid
    return "".join(chr(b) if 0x20 <= b <= 0x7E else "\\x{:02x}".format(b)
                   for b in bytearray(raw))


def wait_for_wifi(ssid, timeout=45):
    """Poll wpa_supplicant until it has joined ssid. True if it did.

    An ip_address alone proves nothing: it is the interface's address, which
    outlives the previous association while the new one is still failing.
    """
    expected = wpa_escape_ssid(ssid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = get_wifi_status() or {}
        if (status.get("wpa_state") == "COMPLETED" and status.get("ip_address")
                and status.get("ssid") == expected.strip()):
            return True
        time.sleep(3)
    return False


def apply_p2p_policy():
    """Re-run the boot-time AP decision now that the Wi-Fi config changed."""
    rc = os.system("/system/bin/sh {} >/dev/null 2>&1 &".format(shell_quote(P2P_CONTROL_SCRIPT)))
    log("apply_p2p_policy rc={}".format(rc))


# Probe URLs phones fetch to decide whether a network reaches the internet.
# Answering with a redirect (rather than the 204/expected body) is what makes
# Android and iOS treat this as a captive portal and offer to open the page,
# instead of marking the network dead and quietly using mobile data - which is
# what made the setup page unreachable when this was first tested by hand.
CAPTIVE_PORTAL_PATHS = frozenset([
    "/generate_204", "/gen_204",                      # Android
    "/hotspot-detect.html", "/library/test/success.html",  # iOS / macOS
    "/connecttest.txt", "/ncsi.txt",                  # Windows
    "/success.txt", "/canonical.html",                # Firefox
])

_setup_httpd = None
_setup_httpd_lock = threading.Lock()


def stop_nginx():
    # The OEM's nginx owns 0.0.0.0:80, so the setup portal cannot bind
    # 192.168.100.1:80 until it lets go.
    rc = os.system("stop nginx >/dev/null 2>&1")
    log("stop nginx rc={}".format(rc))


def start_nginx():
    rc = os.system("start nginx >/dev/null 2>&1")
    log("start nginx rc={}".format(rc))


def setup_ap_address_exists():
    """True once p2p-wlan0-0 actually holds SETUP_AP_IP.

    Probed by binding an ephemeral port on that address, which says whether
    the address is assigned without competing for port 80.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((SETUP_AP_IP, 0))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def serve_setup_portal():
    """Run the port-80 setup portal for as long as Wi-Fi stays unconfigured.

    On its own thread because config_server starts well before the OEM has
    brought up p2p-wlan0-0 at boot, and binding an address that does not exist
    yet simply fails.
    """
    global _setup_httpd
    deadline = time.time() + 180
    while time.time() < deadline:
        if wifi_is_configured():
            log("setup portal: Wi-Fi already configured, not starting")
            return
        if setup_ap_address_exists():
            break
        time.sleep(5)
    else:
        log("setup portal: {} never appeared, giving up".format(SETUP_AP_IP))
        return

    stop_nginx()
    time.sleep(1)
    try:
        httpd = ThreadingHTTPServer((SETUP_AP_IP, SETUP_HTTP_PORT), ConfigHandler)
    except Exception as e:
        log("setup portal bind failed: {} - restoring nginx".format(e))
        start_nginx()
        return

    httpd.config = load_config()
    with _setup_httpd_lock:
        _setup_httpd = httpd
    log("setup portal listening on {}:{}".format(SETUP_AP_IP, SETUP_HTTP_PORT))
    try:
        httpd.serve_forever()
    finally:
        log("setup portal stopped")


def stop_setup_portal():
    """Tear the portal down and hand port 80 back to nginx."""
    global _setup_httpd
    with _setup_httpd_lock:
        httpd, _setup_httpd = _setup_httpd, None
    if httpd is None:
        return
    # shutdown() blocks until serve_forever() returns, and this is called from
    # inside a request handler of that very server, so it has to run elsewhere.
    def closer():
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception as e:
            log("setup portal shutdown failed: {}".format(e))
        start_nginx()
    t = threading.Thread(target=closer)
    t.daemon = True
    t.start()


def clear_pan_cache():
    # The bridge re-joins from the cached PAN instead of scanning, so a
    # "Rescan Wi-SUN" that only restarted the bridge would rejoin the exact
    # same PAN and never refresh Channel/PAN ID/LQI.
    try:
        if os.path.exists(PAN_CACHE_PATH):
            os.remove(PAN_CACHE_PATH)
            log("pan cache cleared")
    except Exception as e:
        log("pan cache clear failed: {}".format(e))


def reboot_device():
    rc = os.system("(sleep 1; reboot) >/dev/null 2>&1 &")
    log("reboot_device rc={}".format(rc))


def apply_adb_setting(enabled):
    # Only toggles ADB-over-network (TCP port 5555). persist.sys.usb.config
    # (USB-cable ADB) is left alone on purpose - this device is meant to run
    # on a trusted LAN, and ADB itself needs no further hardening there (see
    # readme); this toggle exists so the network-reachable port can be
    # closed when the user wants to, not because it's on by default.
    port = "5555" if enabled else "-1"
    rc = os.system(
        "setprop service.adb.tcp.port {p}; setprop persist.adb.tcp.port {p}; "
        "stop adbd >/dev/null 2>&1; sleep 1; start adbd >/dev/null 2>&1".format(p=port))
    log("apply_adb_setting enabled={} rc={}".format(enabled, rc))


def sanitize_hostname(value):
    name = re.sub(r"[^A-Za-z0-9-]", "-", to_native_str(value or "")).strip("-")
    return name.lower() or "cubej1"


def _avahi_publish_pid():
    try:
        with open(AVAHI_PUBLISH_PID_PATH) as f:
            return int(f.read().strip())
    except Exception:
        return None


def _avahi_publish_kill_running():
    pid = _avahi_publish_pid()
    if pid is None:
        return
    try:
        with open("/proc/{}/cmdline".format(pid)) as f:
            cmdline = f.read()
    except Exception:
        cmdline = ""
    if "avahi-publish" in cmdline:
        try:
            os.kill(pid, signal.SIGTERM)
            # The daemon refuses a second registration of the same name, so
            # let the old one go first.
            for _ in range(20):
                _reap_avahi_procs()
                if not os.path.exists("/proc/{}".format(pid)):
                    break
                time.sleep(0.1)
        except Exception as e:
            log("avahi-publish-service kill pid={} failed: {}".format(pid, e))
    try:
        os.remove(AVAHI_PUBLISH_PID_PATH)
    except Exception:
        pass


def _remove_legacy_avahi_service():
    if not os.path.exists(AVAHI_LEGACY_SERVICE_PATH):
        return
    try:
        os.remove(AVAHI_LEGACY_SERVICE_PATH)
        log("removed legacy avahi service file")
        time.sleep(2)   # avahi-daemon drops the name once inotify fires
    except Exception as e:
        log("legacy avahi service file remove failed: {}".format(e))


def sync_avahi_publish(cfg):
    # avahi-daemon only reads service files from /etc/avahi/services, which lives on
    # the read-only system partition, so the service is registered live over D-Bus
    # via avahi-publish-service instead of dropping a static .service file.
    device_id = to_native_str(cfg.get("device_id", "cubej1") or "cubej1")
    port = int(cfg.get("web_port", 8080))
    version = load_current_version() or "unknown"
    txt_records = [
        "device_id={}".format(device_id),
        "api=/status.json",
        "path=/",
        "version={}".format(version),
    ]

    _remove_legacy_avahi_service()
    _avahi_publish_kill_running()

    _reap_avahi_procs()
    name = "Cube J1 MQTT {}".format(device_id)
    cmd = ["avahi-publish-service", "--no-fail", "-s", name, AVAHI_SERVICE_TYPE, str(port)] + txt_records
    env = dict(os.environ)
    env["DBUS_SYSTEM_BUS_ADDRESS"] = AVAHI_DBUS_SYSTEM_BUS_ADDRESS
    try:
        # This stays running long after we return, so it must not inherit our stdio:
        # leaving stdin attached keeps any caller's pty/pipe (e.g. "adb shell") from
        # ever seeing EOF, and setsid detaches it from our session entirely.
        devnull = os.open(os.devnull, os.O_RDWR)
        try:
            proc = subprocess.Popen(
                cmd, stdin=devnull, stdout=devnull, stderr=devnull,
                env=env, preexec_fn=os.setsid, close_fds=True)
        finally:
            os.close(devnull)
        with _avahi_proc_lock:
            _avahi_procs.append(proc)
        with open(AVAHI_PUBLISH_PID_PATH, "w") as f:
            f.write(str(proc.pid))
        log("avahi-publish-service started pid={} name={} port={}".format(proc.pid, name, port))
        return True
    except Exception as e:
        log("avahi-publish-service failed to start: {}".format(e))
        return False


_avahi_procs = []
_avahi_proc_lock = threading.Lock()


def _reap_avahi_procs():
    with _avahi_proc_lock:
        alive = []
        for proc in _avahi_procs:
            if proc.poll() is None:
                alive.append(proc)
        _avahi_procs[:] = alive


def sync_avahi(cfg):
    hostname_changed = sync_avahi_hostname(cfg.get("device_id", ""))
    if hostname_changed:
        rc = os.system("stop avahi-daemon >/dev/null 2>&1; sleep 1; start avahi-daemon >/dev/null 2>&1")
        log("avahi-daemon restarted hostname_changed={} rc={}".format(hostname_changed, rc))
    sync_avahi_publish(cfg)


def sync_avahi_hostname(device_id):
    hostname = sanitize_hostname(device_id)
    try:
        with open(AVAHI_CONF_PATH) as f:
            lines = f.readlines()
    except Exception as e:
        log("avahi config read failed: {}".format(e))
        return False

    new_line = "host-name={}\n".format(hostname)
    found = False
    changed = False
    for i, line in enumerate(lines):
        if re.match(r"^#?\s*host-name\s*=", line):
            found = True
            if line != new_line:
                lines[i] = new_line
                changed = True
            break
    if not found:
        lines.insert(0, new_line)
        changed = True

    if not changed:
        return False

    was_ro = _is_root_mounted_ro()
    tmp_path = None
    try:
        # Unconditional (a no-op when already rw): was_ro only decides
        # whether to restore ro, so misreading it can't block the update.
        os.system("mount -o rw,remount / >/dev/null 2>&1")
        directory = os.path.dirname(AVAHI_CONF_PATH)
        fd, tmp_path = tempfile.mkstemp(prefix=".avahi.", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        os.chmod(tmp_path, 0o644)
        os.rename(tmp_path, AVAHI_CONF_PATH)
        tmp_path = None
        log("avahi host-name set to {}".format(hostname))
        return True
    except Exception as e:
        log("avahi config update failed: {}".format(e))
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
        return False
    finally:
        if was_ro:
            os.system("mount -o ro,remount / >/dev/null 2>&1")


class ConfigHandler(BaseHTTPRequestHandler):
    server_version = "CubeJ1Config/1.0"
    timeout = 30

    def log_message(self, fmt, *args):
        log("%s - %s" % (self.client_address[0], fmt % args))

    def _web_port(self):
        cfg = getattr(self.server, "config", None) or load_config()
        return cfg.get("web_port", DEFAULTS.get("web_port", 8080))

    def _send(self, code, body, content_type="text/html; charset=utf-8"):
        if not isinstance(body, bytes):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _unauthorized(self):
        body = b"Authentication required\n"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Cube J1 MQTT Config"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        cfg = self.server.config
        user = to_native_str(cfg.get("web_user", "admin"))
        password = to_native_str(cfg.get("web_pass", "cubej1"))
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:].strip())
            if not isinstance(decoded, str):
                decoded = decoded.decode("utf-8")
        except Exception:
            return False
        expected = "{}:{}".format(user, password)
        return _const_time_eq(decoded, expected)

    def _require_auth(self):
        if not self._authorized():
            self._unauthorized()
            return False
        return True

    def _reject_locked(self):
        if is_locked_mode():
            self._send(403, "Disabled by locked_mode\n", "text/plain; charset=utf-8")
            return True
        return False

    def _via_setup_ap(self):
        """True when this request arrived on the factory setup AP.

        Keyed on the local address the connection landed on, so it holds for
        both the port-80 portal and anyone reaching 8080 over the same AP.
        """
        try:
            return self.connection.getsockname()[0] == SETUP_AP_IP
        except Exception:
            return False

    def _redirect_to_setup(self):
        self.send_response(302)
        self.send_header("Location", "http://{}/".format(SETUP_AP_IP))
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _setup_only(self):
        self._send(403,
                   ("Only Wi-Fi setup is available over the setup access point.\n"
                    "Connect to the home network and use http://<device-ip>:{}/ "
                    "for everything else.\n").format(self._web_port()),
                   "text/plain; charset=utf-8")

    def _handle_setup_get(self, path):
        # Probes are answered before auth: they must be, and a redirect
        # discloses nothing.
        if path in CAPTIVE_PORTAL_PATHS:
            self._redirect_to_setup()
            return
        if path not in ("/", "/index.html"):
            self._setup_only()
            return
        # Authenticated even though the page itself holds no secrets: an
        # unauthenticated form would let anyone in radio range point the device
        # at their own AP, and from there the full Web UI - B-route ID and
        # password, MQTT password - lands on a network they control.
        if not self._require_auth():
            return
        self._send(200, self._render_setup_page())

    def do_GET(self):
        if self._via_setup_ap():
            self._handle_setup_get(self.path.split("?", 1)[0])
            return
        return self._do_get_main()

    def _do_get_main(self):
        path = self.path.split("?", 1)[0]
        if path == "/status.json":
            if not self._require_auth():
                return
            self._send(200, json.dumps(load_status(), indent=2) + "\n",
                       "application/json; charset=utf-8")
            return
        if path == "/ota_status.json":
            if not self._require_auth():
                return
            self._send(200, json.dumps(load_ota_status(), indent=2) + "\n",
                       "application/json; charset=utf-8")
            return
        if path == "/config.json":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            self._send(200, json.dumps(load_config(), indent=2) + "\n",
                       "application/json; charset=utf-8")
            return
        if path == "/mqtt_bridge.log":
            if not self._require_auth():
                return
            self._send(200, tail_log_file(BRIDGE_LOG_PATH, 262144) or "No log yet\n",
                       "text/plain; charset=utf-8")
            return
        if path == "/serial.log":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            self._send(200, tail_log_file(SERIAL_LOG_PATH, 262144) or "No log yet\n",
                       "text/plain; charset=utf-8")
            return
        if path not in ("/", "/index.html"):
            self._send(404, "Not found\n", "text/plain; charset=utf-8")
            return
        if not self._require_auth():
            return
        self._send(200, self._render_form())

    def _parse_post_or_400(self):
        try:
            return parse_post_params(self)
        except ValueError as e:
            self._send(400, "Bad request: {}\n".format(e), "text/plain; charset=utf-8")
            return None

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if self._via_setup_ap():
            if path != "/wifi/save":
                self._setup_only()
                return
            if not self._require_auth():
                return
            self._handle_wifi_save(from_setup_ap=True)
            return
        if path == "/wifi/save":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            self._handle_wifi_save(from_setup_ap=False)
            return
        if path == "/ota/upload":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            self._handle_ota_upload()
            return
        if path == "/ota/rollback":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            params = self._parse_post_or_400()
            if params is None:
                return
            active_section = normalize_section_name(params.get("next_section", ["maintenance"])[0], "maintenance")
            if not _ota_lock.acquire(False):
                self._send(409, self._render_form(errors=["Another OTA operation is already in progress"], message="Rollback busy", active_section=active_section))
                return
            try:
                if ota_script_running():
                    self._send(409, self._render_form(errors=["An OTA update is currently being applied"], message="Rollback busy", active_section=active_section))
                    return
                if not has_ota_backup():
                    self._send(400, self._render_form(errors=["No OTA backup is available to roll back to"], message="Rollback failed", active_section=active_section))
                    return
                start_ota_rollback()
            finally:
                _ota_lock.release()
            self._send(200, self._render_form(message="OTA rollback accepted. Services will restart.", active_section=active_section))
            return
        if path == "/config/import":
            if not self._require_auth():
                return
            if self._reject_locked():
                return
            self._handle_config_import()
            return
        if path == "/reboot":
            if not self._require_auth():
                return
            params = self._parse_post_or_400()
            if params is None:
                return
            active_section = normalize_section_name(params.get("next_section", ["maintenance"])[0], "maintenance")
            reboot_device()
            self._send(200, self._render_form(message="Reboot requested. The device will restart in a few seconds.", active_section=active_section))
            return
        if path == "/wisun/rescan":
            if not self._require_auth():
                return
            params = self._parse_post_or_400()
            if params is None:
                return
            active_section = normalize_section_name(params.get("next_section", ["maintenance"])[0], "maintenance")
            clear_pan_cache()
            restart_bridge()
            self._send(200, self._render_form(
                message="Wi-SUN rescan requested. The MQTT bridge is restarting and will rejoin the meter; "
                        "this takes about 30-60 seconds (scan retries can extend it), during which "
                        "measurements stop. Check the Status panel afterwards for the new Channel/PAN ID/LQI.",
                active_section=active_section))
            return

        if path != "/save":
            self._send(404, "Not found\n", "text/plain; charset=utf-8")
            return
        if not self._require_auth():
            return
        if self._reject_locked():
            return

        params = self._parse_post_or_400()
        if params is None:
            return
        active_section = normalize_section_name(params.get("next_section", ["config"])[0], "config")
        cfg = load_config()
        old_adb_enabled = cfg.get("adb_enabled", DEFAULTS.get("adb_enabled"))

        errors = []
        for key, _, _ in FIELDS:
            cfg[key] = params.get(key, [""])[0]

        errors.extend(validate_config_values(cfg))

        if errors:
            self._send(400, self._render_form(errors=errors, message="Save failed", active_section=active_section))
            return

        try:
            save_config(cfg)
            self.server.config = cfg
            with _setup_httpd_lock:
                if _setup_httpd is not None:
                    _setup_httpd.config = cfg
            sync_avahi(cfg)
            if cfg.get("adb_enabled") != old_adb_enabled:
                apply_adb_setting(cfg.get("adb_enabled"))
            if params.get("restart_bridge", [""])[0] == "1":
                restart_bridge()
            self._send(200, self._render_form(message="Saved", active_section=active_section))
        except Exception as e:
            log("save failed: {}".format(e))
            self._send(500, self._render_form(errors=[str(e)], message="Save failed", active_section=active_section))

    def _handle_wifi_save(self, from_setup_ap):
        params = self._parse_post_or_400()
        if params is None:
            return
        ssid = params.get("wifi_ssid", [""])[0]
        psk = params.get("wifi_psk", [""])[0]

        def fail(errors):
            if from_setup_ap:
                self._send(400, self._render_setup_page(errors=errors))
            else:
                self._send(400, self._render_form(errors=errors,
                                                  message="Wi-Fi save failed",
                                                  active_section="config"))

        errors = validate_wifi(ssid, psk)
        if errors:
            fail(errors)
            return
        try:
            write_wifi(ssid, psk)
        except Exception as e:
            log("wifi save failed: {}".format(e))
            fail([str(e)])
            return

        connected = wait_for_wifi(ssid)
        ip_address = (get_wifi_status() or {}).get("ip_address", "")

        if connected:
            message = ("Connected to {}. The device is now reachable at "
                       "http://{}:{}/ on your home network.").format(
                           ssid, ip_address or "<device-ip>", self._web_port())
        else:
            message = ("Saved, but the device has not associated with {} yet. "
                       "Check the password and the 2.4GHz band, then try again."
                       ).format(ssid)

        # Respond before touching the AP: on a success from the setup AP the
        # next step tears down the very link this reply travels over.
        if from_setup_ap:
            self._send(200, self._render_setup_page(message=message, done=connected))
        else:
            self._send(200, self._render_form(message=message, active_section="config"))

        if connected:
            apply_p2p_policy()
            if from_setup_ap:
                stop_setup_portal()

    def _render_setup_page(self, message=None, errors=None, done=False):
        current = read_wifi_ssid()
        error_html = ""
        if errors:
            error_html = '<div class="error">' + "<br>".join(html_escape(e) for e in errors) + "</div>"
        message_html = '<div class="message">{}</div>'.format(html_escape(message)) if message else ""

        if done:
            form_html = ('<p>Setup is complete. This access point is shutting down, so this '
                         'page will stop responding in a moment - that is expected.</p>')
        else:
            form_html = """<form method="post" action="/wifi/save">
<label><span>Wi-Fi SSID (2.4GHz only)</span><input name="wifi_ssid" type="text" value="{ssid}" autocapitalize="none" autocorrect="off" required></label>
<label><span>Wi-Fi Password (leave empty for an open network)</span><input name="wifi_psk" type="password" autocapitalize="none" autocorrect="off"></label>
<div class="actions"><button type="submit">Connect</button></div>
<p class="muted">Connecting can take up to a minute. The device's LED turns green once it joins.</p>
</form>""".format(ssid=html_escape(current))

        return """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cube J1 Wi-Fi Setup</title>
<style>
* {{ box-sizing: border-box; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; background: #f4f6f8; color: #202124; }}
main {{ max-width: 520px; margin: 0 auto; padding: 24px 18px; }}
h1 {{ font-size: 21px; margin: 0 0 4px; }}
.subtitle {{ color: #5f6368; font-size: 13px; margin-bottom: 18px; }}
.panel {{ background: #fff; border: 1px solid #d8dde3; border-radius: 8px; padding: 18px; }}
label {{ display: grid; gap: 6px; margin: 14px 0; }}
label span {{ color: #5f6368; font-size: 13px; }}
input {{ width: 100%; font-size: 16px; padding: 10px; border: 1px solid #b9c0c8; border-radius: 4px; }}
.actions {{ margin-top: 18px; }}
button {{ font-size: 16px; padding: 11px 20px; width: 100%; border: 1px solid #2f6fed; border-radius: 4px; background: #2f6fed; color: #fff; }}
.muted {{ color: #5f6368; font-size: 13px; line-height: 1.5; }}
.message {{ background: #e6f4ea; border: 1px solid #9ad0a6; border-radius: 6px; padding: 10px; margin-bottom: 12px; }}
.error {{ background: #fce8e6; border: 1px solid #f2a39b; border-radius: 6px; padding: 10px; margin-bottom: 12px; }}
.note {{ margin-top: 16px; }}
</style>
</head>
<body>
<main>
<h1>Cube J1 Wi-Fi Setup</h1>
<div class="subtitle">Connected over the setup access point</div>
{message}{errors}
<div class="panel">
{form}
</div>
<p class="muted note">Only Wi-Fi setup is available here. Meter, MQTT and log
screens stay on the home network at <code>http://&lt;device-ip&gt;:{web_port}/</code>,
because this access point uses a fixed, publicly known passphrase.</p>
</main>
</body>
</html>
""".format(message=message_html, errors=error_html, form=form_html, web_port=self._web_port())

    def _render_wifi_panel(self):
        current = read_wifi_ssid()
        state = html_escape(current) if current else "not configured"
        return """<div class="fieldset">
<h3>Wi-Fi</h3>
<p class="muted">Current network: <strong>{state}</strong>. Changing this reconnects the
device; if the new credentials are wrong it becomes unreachable and the factory
setup access point comes back on the next boot.</p>
<form method="post" action="/wifi/save#config" onsubmit="return confirm('Reconnect the device to this Wi-Fi network now?');">
<label><span>Wi-Fi SSID (2.4GHz only)</span><input name="wifi_ssid" type="text" value="{ssid}" autocapitalize="none"></label>
<label><span>Wi-Fi Password (leave empty for an open network)</span><input name="wifi_psk" type="password" autocapitalize="none"></label>
<div class="actions"><button type="submit" class="secondary">Save Wi-Fi</button></div>
</form>
</div>""".format(state=state, ssid=html_escape(current))

    def _handle_config_import(self):
        try:
            import cgi
        except ImportError:
            self._send(500, self._render_form(
                errors=["This Python runtime does not provide cgi.FieldStorage"],
                message="Config import failed",
                active_section="maintenance"))
            return

        ctype = self.headers.get("Content-Type", "")
        if not ctype.startswith("multipart/form-data"):
            self._send(400, self._render_form(
                errors=["Config import must be multipart/form-data"],
                message="Config import failed",
                active_section="maintenance"))
            return

        try:
            length = parse_content_length(self.headers, MAX_CONFIG_IMPORT_SIZE, min_bytes=1)
        except ValueError as e:
            self._send(400, self._render_form(
                errors=[str(e)],
                message="Config import failed",
                active_section="maintenance"))
            return

        try:
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={
                    "REQUEST_METHOD": "POST",
                    "CONTENT_TYPE": ctype,
                    "CONTENT_LENGTH": str(length),
                })
            if "config" not in form.keys():
                raise ValueError("No config file was uploaded")
            active_section = normalize_section_name(form_value(form, "next_section", "maintenance"), "maintenance")
            item = form["config"]
            if isinstance(item, list):
                item = item[0]
            raw = item.file.read(MAX_CONFIG_IMPORT_SIZE + 1)
            if len(raw) > MAX_CONFIG_IMPORT_SIZE:
                raise ValueError("Config file is too large")
            if not isinstance(raw, str):
                raw = raw.decode("utf-8")

            old_adb_enabled = load_config().get("adb_enabled", DEFAULTS.get("adb_enabled"))

            loaded = json.loads(raw, object_pairs_hook=collections.OrderedDict)
            if not isinstance(loaded, dict):
                raise ValueError("Config JSON must be an object")
            cfg = collections.OrderedDict(DEFAULTS)
            for key, val in loaded.items():
                if key in DEFAULTS:
                    cfg[key] = val

            errors = validate_config_values(cfg)
            if errors:
                self._send(400, self._render_form(errors=errors, message="Config import failed", active_section=active_section))
                return

            save_config(cfg)
            self.server.config = cfg
            with _setup_httpd_lock:
                if _setup_httpd is not None:
                    _setup_httpd.config = cfg
            sync_avahi(cfg)
            if cfg.get("adb_enabled") != old_adb_enabled:
                apply_adb_setting(cfg.get("adb_enabled"))
            restart_bridge()
            self._send(200, self._render_form(message="Config imported", active_section=active_section))
        except Exception as e:
            log("config import failed: {}".format(e))
            self._send(400, self._render_form(errors=[str(e)], message="Config import failed", active_section="maintenance"))

    def _handle_ota_upload(self):
        try:
            import cgi
        except ImportError:
            self._send(500, self._render_form(
                errors=["This Python runtime does not provide cgi.FieldStorage"],
                message="OTA upload failed",
                active_section="maintenance"))
            return

        ctype = self.headers.get("Content-Type", "")
        if not ctype.startswith("multipart/form-data"):
            self._send(400, self._render_form(
                errors=["OTA upload must be multipart/form-data"],
                message="OTA upload failed",
                active_section="maintenance"))
            return

        try:
            length = parse_content_length(self.headers, MAX_OTA_PACKAGE_SIZE, min_bytes=1)
        except ValueError as e:
            self._send(400, self._render_form(
                errors=[str(e)],
                message="OTA upload failed",
                active_section="maintenance"))
            return

        if not _ota_lock.acquire(False):
            self._send(409, self._render_form(
                errors=["Another OTA operation is already in progress"],
                message="OTA upload busy",
                active_section="maintenance"))
            return
        # Everything from here on must stay inside the try: its finally is
        # what releases _ota_lock.
        try:
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={
                    "REQUEST_METHOD": "POST",
                    "CONTENT_TYPE": ctype,
                    "CONTENT_LENGTH": str(length),
                })
            if ota_script_running():
                self._send(409, self._render_form(
                    errors=["An OTA update is currently being applied"],
                    message="OTA upload busy",
                    active_section="maintenance"))
                return
            if "package" not in form.keys():
                raise ValueError("No OTA package was uploaded")
            active_section = normalize_section_name(form_value(form, "next_section", "maintenance"), "maintenance")
            item = form["package"]
            if isinstance(item, list):
                item = item[0]
            if not getattr(item, "file", None):
                raise ValueError("No OTA package file was uploaded")

            directory = os.path.dirname(OTA_UPLOAD_PATH)
            fd, tmp_path = tempfile.mkstemp(prefix=".ota.", suffix=".zip", dir=directory)
            total = 0
            try:
                with os.fdopen(fd, "wb") as f:
                    while True:
                        chunk = item.file.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_OTA_PACKAGE_SIZE:
                            raise ValueError("OTA package is too large")
                        f.write(chunk)
                os.rename(tmp_path, OTA_UPLOAD_PATH)
            except Exception:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
                raise

            try:
                manifest = validate_ota_package(OTA_UPLOAD_PATH)
            except Exception:
                try:
                    os.unlink(OTA_UPLOAD_PATH)
                except Exception:
                    pass
                raise
            stage_ota_package(OTA_UPLOAD_PATH, manifest)
            version = str(manifest.get("version", ""))
            write_ota_status("uploaded", "OTA package uploaded and validated", version)
            start_ota_apply(manifest)
            self._send(200, self._render_form(message="OTA update accepted. Services will restart.", active_section=active_section))
        except Exception as e:
            log("ota upload failed: {}".format(e))
            write_ota_status("failed", "OTA upload failed: {}".format(e))
            self._send(400, self._render_form(errors=[str(e)], message="OTA upload failed", active_section="maintenance"))
        finally:
            _ota_lock.release()

    def _render_form(self, message=None, errors=None, active_section="status"):
        cfg = load_config()
        status = load_status()
        active_section = normalize_section_name(active_section, "status")
        status_html = self._render_status(status, cfg)
        measurements_html = self._render_measurements(status)
        logs_html = self._render_logs()
        ota_html = self._render_ota_panel(load_ota_status())
        config_tools_html = self._render_config_tools()
        config_html = self._render_config_form(cfg)

        error_html = ""
        if errors:
            error_html = '<div class="error">' + "<br>".join([html_escape(e) for e in errors]) + "</div>"
        message_html = '<div class="message">{}</div>'.format(html_escape(message)) if message else ""

        return """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cube J1 MQTT Config</title>
<style>
* {{ box-sizing: border-box; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; background: #f4f6f8; color: #202124; }}
main {{ max-width: 1160px; margin: 0 auto; padding: 24px; }}
h1 {{ font-size: 24px; margin: 0; }}
h2 {{ font-size: 18px; margin: 0 0 14px; }}
h3 {{ font-size: 14px; margin: 18px 0 10px; color: #5f6368; }}
p {{ line-height: 1.5; margin: 10px 0; }}
a {{ color: #1a5fb4; }}
.topbar {{ display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 18px; flex-wrap: wrap; }}
.subtitle {{ color: #5f6368; font-size: 13px; }}
.shell {{ display: grid; grid-template-columns: 190px minmax(0, 1fr); gap: 18px; align-items: start; }}
.nav {{ position: sticky; top: 16px; display: grid; gap: 8px; }}
.nav button {{ width: 100%; text-align: left; border-color: #d8dde3; background: #fff; color: #202124; }}
.nav button.active {{ border-color: #2f6fed; background: #e8f0fe; color: #174ea6; }}
.content {{ min-width: 0; }}
.panel {{ background: #fff; border: 1px solid #d8dde3; border-radius: 8px; padding: 18px; margin-bottom: 16px; }}
.panel[hidden] {{ display: none; }}
.grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
.item {{ min-width: 0; }}
.item span {{ display: block; color: #5f6368; font-size: 12px; margin-bottom: 4px; }}
.item strong {{ font-size: 15px; overflow-wrap: anywhere; }}
.ok {{ color: #137333; }}
.bad {{ color: #a50e0e; }}
.muted {{ color: #5f6368; }}
.pill {{ display: inline-block; border: 1px solid currentColor; border-radius: 999px; padding: 2px 8px; font-size: 13px; }}
.values {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
.code {{ font-family: monospace; font-size: 13px; overflow-wrap: anywhere; }}
.form-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }}
.fieldset {{ border: 1px solid #e1e5ea; border-radius: 8px; padding: 14px; }}
.fieldset h3 {{ margin-top: 0; }}
label {{ display: grid; gap: 6px; margin: 10px 0; }}
label span {{ color: #5f6368; font-size: 13px; }}
input {{ width: 100%; font-size: 16px; padding: 8px; border: 1px solid #b9c0c8; border-radius: 4px; background: #fff; color: #202124; }}
input[type=file] {{ border: 0; padding-left: 0; }}
.actions {{ display: flex; gap: 16px; align-items: center; margin-top: 18px; flex-wrap: wrap; }}
.actions label {{ display: flex; gap: 8px; align-items: center; margin: 0; }}
.actions input[type=checkbox] {{ width: auto; }}
button {{ font-size: 16px; padding: 9px 18px; border: 1px solid #2f6fed; border-radius: 4px; background: #2f6fed; color: #fff; }}
button.secondary {{ border-color: #b9c0c8; background: #fff; color: #202124; }}
button:disabled {{ opacity: .5; }}
.message {{ background: #e6f4ea; border: 1px solid #9ad0a6; border-radius: 6px; padding: 10px; margin-bottom: 12px; }}
.error {{ background: #fce8e6; border: 1px solid #f2a39b; border-radius: 6px; padding: 10px; margin-bottom: 12px; }}
pre {{ background: #202124; color: #f1f3f4; padding: 12px; overflow: auto; font-size: 12px; max-height: 260px; border-radius: 6px; }}
details {{ border-top: 1px solid #e1e5ea; padding-top: 12px; margin-top: 12px; }}
summary {{ cursor: pointer; font-weight: 600; }}
@media (max-width: 760px) {{
    .shell {{ display: block; }}
    .nav {{ position: static; display: flex; gap: 8px; overflow-x: auto; margin-bottom: 12px; padding-bottom: 4px; }}
    .nav button {{ width: auto; flex: 0 0 auto; white-space: nowrap; }}
    .grid, .values, .form-grid {{ grid-template-columns: 1fr; }}
    main {{ padding: 16px; }}
    .panel {{ padding: 14px; }}
}}
</style>
</head>
<body>
<main>
<div class="topbar">
<h1>Cube J1 MQTT Config</h1>
<div class="subtitle">HTTP API / MQTT bridge maintenance</div>
</div>
{message}
{errors}
<div class="shell">
<nav class="nav" aria-label="Sections">
<button type="button" data-target="status">Status</button>
<button type="button" data-target="measurements">Measurements</button>
<button type="button" data-target="config">Config</button>
<button type="button" data-target="maintenance">Maintenance</button>
<button type="button" data-target="logs">Logs</button>
</nav>
<div class="content">
{status}
{measurements}
{config}
<section class="panel" data-section="maintenance">
<h2>Maintenance</h2>
{ota}
{config_tools}
<form method="post" action="/wisun/rescan#maintenance" onsubmit="return confirm('Restart the MQTT bridge and rescan for the meter now? This takes about 30-60 seconds and measurements will stop until it rejoins.');">
<input type="hidden" name="next_section" value="maintenance">
<div class="actions">
<button type="submit" class="secondary">Rescan Wi-SUN</button>
</div>
<p class="muted">Restarts the bridge to re-scan and rejoin the meter, refreshing Channel/PAN ID/LQI on the Status panel. Takes about 30-60 seconds (longer if scan retries are needed); measurements pause during that time. Useful for comparing signal quality at different install locations.</p>
</form>
<form method="post" action="/reboot#maintenance" onsubmit="return confirm('Reboot the device now?');">
<input type="hidden" name="next_section" value="maintenance">
<div class="actions">
<button type="submit" class="secondary">Reboot Device</button>
</div>
</form>
<p class="muted">Changing the web port takes effect after reboot or service restart. Port 80 is reserved by the device's built-in nginx and cannot be used.</p>
</section>
{logs}
</div>
</div>
</main>
<script>
(function() {{
    var sectionNames = ["status", "measurements", "config", "maintenance", "logs"];
    var buttons = Array.prototype.slice.call(document.querySelectorAll(".nav button[data-target]"));
    var sections = Array.prototype.slice.call(document.querySelectorAll("[data-section]"));
    var initialSection = "{initial_section}";
    var activeSection = "";
    var logTimer = null;

    function showSection(name, replace) {{
        if (sectionNames.indexOf(name) < 0) name = "status";
        activeSection = name;
        sections.forEach(function(section) {{
            section.hidden = section.getAttribute("data-section") !== name;
        }});
        buttons.forEach(function(button) {{
            var active = button.getAttribute("data-target") === name;
            button.className = active ? "active" : "";
            button.setAttribute("aria-current", active ? "page" : "false");
        }});
        if (replace) history.replaceState(null, "", "#" + name);
        updateLogPolling();
    }}

    buttons.forEach(function(button) {{
        button.onclick = function() {{
            showSection(button.getAttribute("data-target"), true);
        }};
    }});
    window.onhashchange = function() {{
        showSection(location.hash.replace(/^#/, ""), false);
    }};
    showSection(location.hash.replace(/^#/, "") || initialSection, false);
    if (!location.hash && initialSection && initialSection !== "status") {{
        history.replaceState(null, "", "#" + initialSection);
    }}

    function refreshLog(url, boxId) {{
        if (!document.getElementById(boxId)) return;
        fetch(url).then(function(r) {{
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.text();
        }}).then(function(text) {{
            var box = document.getElementById(boxId);
            if (!box) return;
            if (!text || text.trim() === "No log yet") {{
                box.innerHTML = '<p class="muted">No log yet.</p>';
                return;
            }}
            var pre = box.firstElementChild;
            if (!pre || pre.tagName !== "PRE") {{
                box.innerHTML = "<pre></pre>";
                pre = box.firstElementChild;
            }}
            pre.textContent = text;
            pre.scrollTop = pre.scrollHeight;
        }}).catch(function() {{}});
    }}

    function refreshLogs() {{
        refreshLog("/mqtt_bridge.log", "bridge-log-box");
        if (document.getElementById("serial-log-box")) {{
            refreshLog("/serial.log", "serial-log-box");
        }}
    }}

    function updateLogPolling() {{
        if (activeSection === "logs") {{
            refreshLogs();
            if (!logTimer) {{
                logTimer = setInterval(refreshLogs, 5000);
            }}
        }} else if (logTimer) {{
            clearInterval(logTimer);
            logTimer = null;
        }}
    }}
}})();
</script>
</body>
</html>
""".format(message=message_html, errors=error_html, status=status_html,
           measurements=measurements_html, config=config_html, ota=ota_html,
           config_tools=config_tools_html, logs=logs_html,
           initial_section=html_escape(active_section))

    def _render_config_form(self, cfg):
        if cfg.get("locked_mode"):
            return ('<section class="panel" data-section="config">'
                    '<h2>Config</h2>'
                    '<p class="muted">Configuration viewing/editing is disabled by locked_mode. '
                    'Re-run the USB installer with locked_mode off to change settings.</p>'
                    '</section>')
        labels = dict([(key, (label, input_type)) for key, label, input_type in FIELDS])
        groups = [
            ("B-route", ["br_id", "br_pwd"]),
            ("MQTT", ["mqtt_host", "mqtt_port", "mqtt_user", "mqtt_pass"]),
            ("Device / Web", ["device_id", "serial_port", "poll_interval", "web_port", "web_user", "web_pass", "log_max_bytes", "adb_enabled", "pan_cache_enabled"]),
            ("Wi-SUN Tuning", TUNING_FIELDS),
        ]

        sections = []
        for title, keys in groups:
            rows = []
            for key in keys:
                label, input_type = labels[key]
                if input_type == "checkbox":
                    checked = " checked" if cfg.get(key, DEFAULTS.get(key)) else ""
                    rows.append(
                        '<label><span>{}</span><input name="{}" type="checkbox" value="1"{}></label>'.format(
                            html_escape(label), html_escape(key), checked))
                    continue
                value = html_escape(cfg.get(key, DEFAULTS.get(key, "")))
                rows.append(
                    '<label><span>{}</span><input name="{}" type="{}" value="{}"></label>'.format(
                        html_escape(label), html_escape(key), input_type, value))
            note = ""
            if title == "Wi-SUN Tuning":
                note = ('<p class="muted">Leave these alone unless the meter link is '
                        'unreliable. Longer timeouts and more retries trade responsiveness '
                        'for tolerance of a weak signal.</p>')
            sections.append('<div class="fieldset"><h3>{}</h3>{}{}</div>'.format(
                html_escape(title), note, "\n".join(rows)))

        return """<section class="panel" data-section="config">
<h2>Config</h2>
<form method="post" action="/save#config">
<input type="hidden" name="next_section" value="config">
<div class="form-grid">
{sections}
</div>
<div class="actions">
<button type="submit">Save</button>
<label><input type="checkbox" name="restart_bridge" value="1" checked> Restart MQTT bridge</label>
</div>
</form>
{wifi}
</section>""".format(sections="\n".join(sections), wifi=self._render_wifi_panel())

    def _status_value(self, status, key, default="-"):
        value = status.get(key, default)
        if value in (None, ""):
            return default
        return html_escape(value)

    def _render_ota_panel(self, ota_status):
        if is_locked_mode():
            return ('<div class="fieldset"><h3>OTA Update</h3>'
                    '<p class="muted">OTA updates are disabled by locked_mode.</p></div>')
        current_version = load_current_version() or "-"
        state = ota_status.get("state", "idle")
        state_class = "ok" if state == "success" else ("bad" if state in ("failed", "rolled_back") else "muted")
        version = ota_status.get("version") or "-"
        message = ota_status.get("message") or "-"
        updated = ota_status.get("updated_at") or "-"
        ota_log = load_ota_log()
        log_html = '<p class="muted">No OTA log yet.</p>'
        if ota_log:
            log_html = "<pre>{}</pre>".format(html_escape(ota_log))
        rollback_attrs = "" if has_ota_backup() else ' disabled title="No OTA backup is available to roll back to"'

        return """<div class="fieldset">
<h3>OTA Update</h3>
<div class="grid">
<div class="item"><span>Current version</span><strong>{current_version}</strong></div>
<div class="item"><span>Last package version</span><strong>{version}</strong></div>
<div class="item"><span>State</span><strong class="{state_class}">{state}</strong></div>
<div class="item"><span>Updated</span><strong>{updated}</strong></div>
</div>
<p>{message}</p>
<form method="post" action="/ota/upload#maintenance" enctype="multipart/form-data">
<input type="hidden" name="next_section" value="maintenance">
<label><span>Update package</span><input name="package" type="file" accept=".zip"></label>
<div class="actions">
<button type="submit">Upload OTA</button>
<a href="/ota_status.json">ota_status.json</a>
</div>
</form>
<form method="post" action="/ota/rollback#maintenance">
<input type="hidden" name="next_section" value="maintenance">
<div class="actions">
<button type="submit"{rollback_attrs}>Rollback OTA</button>
</div>
</form>
{log_html}
</div>""".format(
            current_version=html_escape(current_version),
            version=html_escape(version),
            state_class=state_class,
            state=html_escape(state),
            updated=html_escape(updated),
            message=html_escape(message),
            rollback_attrs=rollback_attrs,
            log_html=log_html)

    def _render_config_tools(self):
        if is_locked_mode():
            return ('<div class="fieldset"><h3>Config Backup</h3>'
                    '<p class="muted">Config backup/import is disabled by locked_mode.</p></div>')
        return """<div class="fieldset">
<h3>Config Backup</h3>
<p><a href="/config.json">Download config.json</a></p>
<form method="post" action="/config/import#maintenance" enctype="multipart/form-data">
<input type="hidden" name="next_section" value="maintenance">
<label><span>Import config</span><input name="config" type="file" accept=".json"></label>
<div class="actions">
<button type="submit">Import Config</button>
</div>
</form>
</div>"""

    def _bool_status(self, value):
        if value is True:
            return '<strong class="ok">connected</strong>'
        if value is False:
            return '<strong class="bad">disconnected</strong>'
        return '<strong class="muted">unknown</strong>'

    def _render_measurements(self, status):
        values = status.get("last_values") or {}
        value_rows = []
        labels = [
            ("power_w", "Power", " W"),
            ("energy_forward_kwh", "Forward energy", " kWh"),
            ("energy_reverse_kwh", "Reverse energy", " kWh"),
            ("current_r_a", "Current R", " A"),
            ("current_t_a", "Current T", " A"),
            ("one_minute_energy_forward_kwh", "1-min forward energy", " kWh"),
            ("one_minute_energy_reverse_kwh", "1-min reverse energy", " kWh"),
            ("fixed_time_energy_forward_kwh", "Fixed-time forward energy", " kWh"),
            ("fixed_time_energy_reverse_kwh", "Fixed-time reverse energy", " kWh"),
            ("operation_status", "Operation status", ""),
            ("fault_status", "Fault status", ""),
            ("meter_date", "Meter date", ""),
            ("meter_time", "Meter time", ""),
        ]
        used = set()
        for key, label, unit in labels:
            if key in values:
                used.add(key)
                value_rows.append('<div class="item"><span>{}</span><strong>{}{}</strong></div>'.format(
                    html_escape(label), html_escape(values[key]), html_escape(unit)))
        for key in sorted([k for k in values.keys() if k not in used]):
            value_rows.append('<div class="item"><span>{}</span><strong>{}</strong></div>'.format(
                html_escape(key), html_escape(values[key])))
        if not value_rows:
            value_rows.append('<div class="item"><span>values</span><strong class="muted">none yet</strong></div>')

        return """<section class="panel" data-section="measurements">
<h2>Measurements</h2>
<div class="values">{values}</div>
</section>""".format(values="\n".join(value_rows))

    def _render_logs(self):
        bridge_log = load_bridge_log()
        bridge_log_html = '<p class="muted">No bridge log yet.</p>'
        if bridge_log:
            bridge_log_html = "<pre>{}</pre>".format(html_escape(bridge_log))

        if is_locked_mode():
            serial_section = ("<details><summary>Serial Log /dev/ttyS1</summary>"
                               '<p class="muted">Disabled by locked_mode '
                               "(contains the B-route ID/password in plaintext).</p></details>")
        else:
            serial_log = load_serial_log()
            serial_log_html = '<p class="muted">No serial log yet.</p>'
            if serial_log:
                serial_log_html = "<pre>{}</pre>".format(html_escape(serial_log))
            serial_section = ("<details><summary>Serial Log /dev/ttyS1</summary>"
                               '<div id="serial-log-box">{}</div>'
                               '<p><a href="/serial.log">serial.log (full)</a></p></details>'
                               ).format(serial_log_html)

        return """<section class="panel" data-section="logs">
<h2>Logs</h2>
<details open>
<summary>Bridge Log</summary>
<div id="bridge-log-box">{bridge_log_html}</div>
<p><a href="/mqtt_bridge.log">mqtt_bridge.log (full)</a></p>
</details>
{serial_section}
</section>""".format(
            bridge_log_html=bridge_log_html,
            serial_section=serial_section)

    def _render_status(self, status, cfg):
        gettable = ", ".join(status.get("gettable_epcs") or [])
        polling = ", ".join(status.get("polling_epcs") or [])
        static_epcs = ", ".join(status.get("static_epcs") or [])
        if not gettable:
            gettable = "-"
        if not polling:
            polling = "-"
        if not static_epcs:
            static_epcs = "-"

        last_error = status.get("last_error") or "-"
        error_class = "bad" if last_error != "-" else "muted"
        config_state = "required" if status.get("configuration_required") else "ready"
        config_class = "bad" if status.get("configuration_required") else "ok"
        missing_config = ", ".join(status.get("missing_config") or [])
        if not missing_config:
            missing_config = "-"

        wifi_status = get_wifi_status()
        wifi_ssid = wifi_status.get("ssid") or "-"
        ip_address = wifi_status.get("ip_address") or "-"
        mac_address = wifi_status.get("mac_address") or "-"
        device_id = cfg.get("device_id", status.get("device_id", "cubej1"))
        web_port = cfg.get("web_port", 8080)
        discovery = "_cubej1-mqtt._tcp / {}.local:{}".format(sanitize_hostname(device_id), web_port)
        poll_interval = cfg.get("poll_interval", status.get("poll_interval", 60))
        disk_free = get_disk_free("/data") or "-"
        last_values = status.get("last_values") or {}
        locked_class = "bad" if cfg.get("locked_mode") else "muted"
        locked_state = "locked" if cfg.get("locked_mode") else "off"

        return """<section class="panel" data-section="status">
<h2>Status</h2>
<h3>Smart Meter</h3>
<div class="grid">
<div class="item"><span>Wi-SUN</span>{wisun}</div>
<div class="item"><span>Wi-SUN Channel</span><strong>{wisun_channel}</strong></div>
<div class="item"><span>Wi-SUN PAN ID</span><strong>{wisun_pan_id}</strong></div>
<div class="item"><span>Wi-SUN LQI</span><strong>{wisun_lqi}</strong></div>
<div class="item"><span>PAN source</span><strong>{wisun_pan_source}</strong></div>
<div class="item"><span>Meter IPv6</span><strong>{meter_ipv6}</strong></div>
<div class="item"><span>Installation Place</span><strong>{installation_place}</strong></div>
<div class="item"><span>Maker Code</span><strong>{maker_code}</strong></div>
<div class="item"><span>Serial Number</span><strong>{serial_number}</strong></div>
<div class="item"><span>Identification Number</span><strong>{identification_number}</strong></div>
<div class="item"><span>B-route ID Number</span><strong>{broute_id_number}</strong></div>
<div class="item"><span>Poll interval</span><strong>{poll_interval}s</strong></div>
<div class="item"><span>Last measurement</span><strong>{last_measurement}</strong></div>
</div>
<p class="code">Polling EPCs: {polling}</p>
<p class="code">Static EPCs: {static}</p>
<p class="code">Gettable EPCs: {gettable}</p>
<h3>Device</h3>
<div class="grid">
<div class="item"><span>Configuration</span><strong class="pill {config_class}">{config_state}</strong></div>
<div class="item"><span>Missing config</span><strong>{missing_config}</strong></div>
<div class="item"><span>Wi-Fi SSID</span><strong>{wifi_ssid}</strong></div>
<div class="item"><span>IP Address</span><strong>{ip_address}</strong></div>
<div class="item"><span>MAC Address</span><strong>{mac_address}</strong></div>
<div class="item"><span>MQTT</span>{mqtt}</div>
<div class="item"><span>Device ID</span><strong>{device_id}</strong></div>
<div class="item"><span>Discovery</span><strong>{discovery}</strong></div>
<div class="item"><span>Disk free (/data)</span><strong>{disk_free}</strong></div>
<div class="item"><span>Bridge started</span><strong>{started}</strong></div>
<div class="item"><span>Updated</span><strong>{updated}</strong></div>
<div class="item"><span>Last error</span><strong class="{error_class}">{last_error}</strong></div>
<div class="item"><span>Locked mode</span><strong class="pill {locked_class}">{locked_state}</strong></div>
</div>
<p><a href="/status.json">status.json</a></p>
</section>""".format(
            wifi_ssid=html_escape(wifi_ssid),
            ip_address=html_escape(ip_address),
            mac_address=html_escape(mac_address),
            mqtt=self._bool_status(status.get("mqtt_connected")),
            wisun=self._bool_status(status.get("wisun_connected")),
            wisun_channel=self._status_value(status, "wisun_channel"),
            wisun_pan_id=self._status_value(status, "wisun_pan_id"),
            wisun_lqi=self._status_value(status, "wisun_lqi"),
            wisun_pan_source=self._status_value(status, "wisun_pan_source"),
            installation_place=self._status_value(last_values, "installation_place"),
            maker_code=self._status_value(last_values, "maker_code"),
            serial_number=self._status_value(last_values, "serial_number"),
            identification_number=self._status_value(last_values, "identification_number"),
            broute_id_number=self._status_value(last_values, "broute_id_number"),
            static=html_escape(static_epcs),
            device_id=self._status_value(status, "device_id"),
            discovery=html_escape(discovery),
            meter_ipv6=self._status_value(status, "meter_ipv6"),
            poll_interval=html_escape(poll_interval),
            disk_free=html_escape(disk_free),
            started=self._status_value(status, "bridge_started_at"),
            last_measurement=self._status_value(status, "last_measurement_at"),
            updated=self._status_value(status, "updated_at"),
            config_class=config_class,
            config_state=config_state,
            missing_config=html_escape(missing_config),
            error_class=error_class,
            last_error=html_escape(last_error),
            polling=html_escape(polling),
            gettable=html_escape(gettable),
            locked_class=locked_class,
            locked_state=locked_state)


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    # Each client (browser tab polling logs/status, an OTA upload, a config
    # save, ...) gets its own thread so a slow request can't stall others.
    daemon_threads = True


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--sync-avahi":
        sync_avahi(load_config())
        return
    cfg = load_config()
    port = int(cfg.get("web_port", 8080))
    sync_avahi(cfg)

    # With no home network configured the factory AP is left up as a setup AP
    # (see disable_p2p_ap.sh); serve the Wi-Fi form on port 80 there so a phone
    # only has to open http://192.168.100.1/ - the OEM's nginx answering 404 on
    # that port is otherwise a very convincing dead end.
    if not wifi_is_configured():
        log("no Wi-Fi configured - starting setup portal thread")
        t = threading.Thread(target=serve_setup_portal)
        t.daemon = True
        t.start()

    httpd = ThreadingHTTPServer(("0.0.0.0", port), ConfigHandler)
    httpd.config = cfg
    log("config server start port={}".format(port))
    httpd.serve_forever()


if __name__ == "__main__":
    main()
