"""Data and validation for the first-run wizard.

The desktop and the host tests share network discovery, hardware checks,
validation and the sequence of backend operations. The view stays in the
jh7110-oobe executable and is also exercised under Xvfb.
"""
from functools import lru_cache
import ipaddress
import inspect
import json
import os
import pwd
import re
import socket
import stat
import subprocess

# The wizard talks to the privileged backend over this socket.  It is owned by
# root and readable by the greeter account, which is what the wizard runs as.
SOCKET_PATH = "/run/jh7110/oobe.sock"
STATE_DIR = "/var/lib/jh7110"
DONE_FILE = os.path.join(STATE_DIR, "oobe.done")
STATE_FILE = os.path.join(STATE_DIR, "oobe-state.json")
HARDWARE_FILE = os.path.join(STATE_DIR, "hardware.json")

MIN_PASSWORD_LENGTH = 8

# Where the wizard writes a count of runs that ended without finishing the
# setup, so a wizard that cannot start does not restart for ever.  It lives in
# the greeter account's home because that is where the greeter can write.
ATTEMPT_LIMIT = 3

# The account the greeter runs as, which the polkit rule names too.  Its home
# is where the count above ends up, and it is the one home a reset run with
# sudo does not itself have.
GREETER_USER = "lightdm"


class BackendError(Exception):
    """A refusal from the backend, shown to the user as it is."""


# ---------------------------------------------------------------------------
# Talking to the backend
# ---------------------------------------------------------------------------
class Backend:
    """One request per connection, one line of JSON in and out.

    The socket is the only way the wizard can change the machine, and this
    class is the only place the wizard touches it, so the protocol and the
    error handling exist once.
    """

    def __init__(self, socket_path=SOCKET_PATH, timeout=120):
        self.socket_path = socket_path
        self.timeout = timeout

    def call(self, method, **params):
        request = json.dumps({"method": method, "params": params}) + "\n"
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            try:
                connection.settimeout(self.timeout)
                connection.connect(self.socket_path)
            except OSError as error:
                raise BackendError(
                    "the setup service is not running (%s)" % error.strerror
                ) from error
            try:
                connection.sendall(request.encode("utf-8"))
                data = b""
                while b"\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            except OSError as error:
                raise BackendError(
                    "the setup service stopped answering (%s)" % error
                ) from error
        finally:
            connection.close()
        line = data.split(b"\n", 1)[0]
        if not line:
            raise BackendError("the setup service did not answer")
        try:
            response = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            raise BackendError("the setup service answered something unreadable")
        if not isinstance(response, dict):
            raise BackendError("the setup service answered something unreadable")
        if not response.get("ok"):
            raise BackendError(response.get("error") or "the step could not be completed")
        return response.get("result") or {}

    # The methods, spelled once each.  A page calls one of these rather than
    # building a request, so a method name that is not in the backend's table
    # cannot be typed into a page by accident.
    def ping(self):
        return self.call("Ping")

    def get_board(self):
        return self.call("GetBoard")

    def get_state(self):
        return self.call("GetState")

    def set_hostname(self, hostname):
        return self.call("SetHostname", hostname=hostname)

    def create_user(self, username, password, display_name=""):
        return self.call(
            "CreateUser", username=username, password=password, display_name=display_name
        )

    def set_timezone(self, timezone):
        return self.call("SetTimezone", timezone=timezone)

    def set_locale(self, locale, language=""):
        return self.call("SetLocale", locale=locale, language=language)

    def set_keymap(self, keymap):
        return self.call("SetKeymap", keymap=keymap)

    def configure_ssh(self, enabled):
        return self.call("ConfigureSSH", enabled=enabled)

    def save_hardware(self, report):
        return self.call("SaveHardware", report=report)

    def finish(self, network_configured=False):
        return self.call("FinalizeSetup", network_configured=network_configured)


# ---------------------------------------------------------------------------
# What a page checks while the user is typing
# ---------------------------------------------------------------------------
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")
HOSTNAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$")


def username_problem(name):
    """None when the name is usable, otherwise the reason to show.

    The rules are the ones jh7110-account enforces on the board; this copy is
    only so the window can answer while the user is still typing, and the
    account tool is what decides in the end.
    """
    if not name:
        return "请填写用户名"
    if len(name) > 32:
        return "用户名不能超过 32 个字符"
    if not USERNAME_RE.match(name):
        return "只能使用小写字母、数字、下划线和连字符，且以字母或下划线开头"
    if name == "root":
        return "root 账户是锁定状态，请换一个名字"
    return None


def password_problem(password, confirmation):
    """None when the password and its repetition are acceptable."""
    if not password:
        return "请设置密码"
    # Counted in characters: a password typed in Chinese is not shorter for
    # being encoded in more bytes, and the board counts characters too.
    if len(password) < MIN_PASSWORD_LENGTH:
        return "密码至少需要 %d 个字符" % MIN_PASSWORD_LENGTH
    if any(ch in password for ch in ("\r", "\n", "\0")):
        return "密码不能包含换行符或空字符"
    if password != confirmation:
        return "两次输入的密码不一致"
    return None


def hostname_problem(name):
    if not name:
        return "请填写设备名称"
    if len(name) > 63:
        return "设备名称不能超过 63 个字符"
    if not HOSTNAME_RE.match(name):
        return "只能使用字母、数字和连字符，且以字母或数字开头和结尾"
    if name.isdigit():
        return "设备名称不能全是数字"
    return None


def display_name_problem(name):
    """A display name is optional; when given it must survive the GECOS field."""
    if not name:
        return None
    if len(name) > 64:
        return "显示名称不能超过 64 个字符"
    if any(character in name for character in (",", ":")):
        return "显示名称不能包含逗号或冒号"
    if any(character in name for character in ("\n", "\r", "\0")):
        return "显示名称不能包含控制字符"
    return None


# ---------------------------------------------------------------------------
# NetworkManager
# ---------------------------------------------------------------------------
def run_command(argv, stdin_text=None, timeout=60):
    """Run a program and return (status, stdout, stderr).

    Every caller passes a list.  There is no shell anywhere in this file: the
    values that reach these lists come from a user typing into a wizard, and a
    shell would be the one place where that could turn into a command.
    """
    try:
        result = subprocess.run(
            argv,
            input=stdin_text,
            env=dict(os.environ, LC_ALL="C.UTF-8"),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as error:
        return 127, "", error.strerror or str(error)
    return result.returncode, result.stdout or "", result.stderr or ""


def split_escaped(line):
    """Split one --terse nmcli line on its unescaped colons."""
    fields = []
    current = ""
    escaped = False
    for character in line:
        if escaped:
            current += character
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ":":
            fields.append(current)
            current = ""
        else:
            current += character
    fields.append(current)
    return fields


def network_devices():
    """Read both interface types from one NetworkManager snapshot."""
    status, out, _err = run_command(
        ["nmcli", "--terse", "--fields", "DEVICE,TYPE,STATE", "device", "status"],
        timeout=20,
    )
    if status:
        return [], False
    wireless = []
    wired = False
    for line in out.splitlines():
        fields = split_escaped(line)
        if len(fields) < 3:
            continue
        if fields[1] == "wifi":
            wireless.append(fields[0])
        elif fields[1:3] == ["ethernet", "connected"]:
            wired = True
    return wireless, wired


def wifi_firmware_hint(wired):
    """Explain a supported USB device that NetworkManager cannot yet see."""
    status, out, _err = run_command(["/usr/bin/jh7110-wifi-firmware", "--status"], timeout=5)
    if status:
        return ""
    return usb_firmware_message(out.strip(), wired)


def usb_firmware_message(state, wired):
    hints = {
        "pending": ("检测到 USB 无线网卡。联网后会自动补装固件，稍后请重新插拔网卡并刷新。"
                    if wired else "USB 无线网卡缺少固件。接入网线后会自动补装，也可以跳过，登录后用 U 盘安装。"),
        "installed": "USB 无线网卡固件已就绪。请重新插拔网卡，再点刷新。",
        "unsupported": "这款 USB 无线网卡尚无匹配的固件。可以接入网线或跳过网络设置。",
        "conflict": "无线网卡固件与预期版本不一致，已保留原文件。请先跳过，登录后检查。",
        "manual": "无线网卡缺少固件，自动下载已关闭。可以跳过，登录后手动安装。",
    }
    return hints.get(state, "")


def local_ipv4():
    """Read active LAN addresses without contacting a remote host."""
    status, out, _err = run_command(
        ["nmcli", "--terse", "--escape", "no", "--fields",
         "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,IP4.ADDRESS", "device", "show"],
        timeout=3,
    )
    if status:
        return []
    addresses = []
    kind = state = ""
    for line in out.splitlines():
        name, _, value = line.partition(":")
        value = value.strip()
        if name == "GENERAL.DEVICE":
            kind = state = ""
        elif name == "GENERAL.TYPE":
            kind = value
        elif name == "GENERAL.STATE":
            state = value.partition(" ")[0]
        elif (name.startswith("IP4.ADDRESS[") and kind in ("ethernet", "wifi")
              and state == "100"):
            try:
                address = ipaddress.IPv4Interface(value).ip
            except ValueError:
                continue
            if (address.is_loopback or address.is_link_local or address.is_multicast
                    or address.is_unspecified or address.is_reserved):
                continue
            if str(address) not in addresses:
                addresses.append(str(address))
    return addresses


def wifi_networks():
    """The visible networks, strongest first, with the connected one marked."""
    status, out, _err = run_command(
        [
            "nmcli",
            "--terse",
            "--fields",
            "IN-USE,SSID,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "--rescan",
            "yes",
        ],
        timeout=45,
    )
    if status != 0:
        return []
    by_ssid = {}
    for line in out.splitlines():
        fields = split_escaped(line)
        if len(fields) < 4:
            continue
        in_use, ssid, signal, security = fields[0], fields[1], fields[2], fields[3]
        if not ssid:
            continue
        try:
            strength = int(signal)
        except ValueError:
            strength = 0
        connected = in_use.strip() == "*"
        # nmcli need not list the active access point first. Prefer its
        # security mode and connection status, then the strongest radio.
        old = by_ssid.get(ssid)
        if old and (old["connected"], old["signal"]) >= (connected, strength):
            continue
        by_ssid[ssid] = {
            "ssid": ssid,
            "signal": strength,
            "security": security if security not in ("", "--") else "",
            "connected": connected,
        }
    return sorted(by_ssid.values(), key=lambda network: network["signal"], reverse=True)


def wifi_connect_command(ssid, secured):
    """The command that joins a network, with the secret kept off it.

    `--ask` makes nmcli read the password from standard input.  The alternative
    - `nmcli device wifi connect SSID password PSK` - would put the passphrase
    of the user's network in ps, where every process on the board can read it.
    """
    if not ssid or ssid.startswith("-"):
        raise BackendError("这个网络名称不能在设置向导里连接")
    if secured:
        return ["nmcli", "--ask", "device", "wifi", "connect", ssid]
    return ["nmcli", "device", "wifi", "connect", ssid]


def wifi_connect(ssid, password="", secured=True, timeout=90):
    """Join a network; returns None on success or the reason it failed."""
    try:
        argv = wifi_connect_command(ssid, secured)
    except BackendError as error:
        return str(error)
    stdin_text = (password + "\n") if secured else None
    status, _out, err = run_command(argv, stdin_text=stdin_text, timeout=timeout)
    if status == 0:
        return None
    if status == 124:
        return "连接超时，请确认密码或信号强度"
    message = err.strip().splitlines()
    if message:
        return message[-1]
    return "无法连接到这个网络"


def default_route_present():
    """Whether anything is actually carrying traffic right now."""
    status, out, _err = run_command(
        ["nmcli", "--terse", "--fields", "DEVICE,TYPE,STATE", "device", "status"],
        timeout=20,
    )
    if status != 0:
        return False
    return any(
        len(fields) >= 3 and fields[2] == "connected" and fields[1] in ("wifi", "ethernet")
        for fields in map(split_escaped, out.splitlines())
    )


# ---------------------------------------------------------------------------
# The choices the region page offers
# ---------------------------------------------------------------------------
LOCALE_LABELS = {
    "zh_CN.UTF-8": "简体中文",
    "zh_TW.UTF-8": "繁體中文",
    "en_US.UTF-8": "English (United States)",
    "en_GB.UTF-8": "English (United Kingdom)",
    "ja_JP.UTF-8": "日本語",
    "ko_KR.UTF-8": "한국어",
    "de_DE.UTF-8": "Deutsch",
    "fr_FR.UTF-8": "Français",
    "es_ES.UTF-8": "Español",
    "ru_RU.UTF-8": "Русский",
}

# The zones the page suggests before the user types.  The list of everything
# the system knows is long; these are the ones a board in this project's
# default region is likely to want, and the field accepts any of the others.
COMMON_TIMEZONES = [
    "Asia/Shanghai",
    "Asia/Hong_Kong",
    "Asia/Taipei",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Singapore",
    "UTC",
    "Europe/London",
    "Europe/Berlin",
    "America/New_York",
    "America/Los_Angeles",
]

# Files in /usr/share/zoneinfo that are not zones.
ZONEINFO_FILES = {
    "iso3166.tab",
    "leap-seconds.list",
    "leapseconds",
    "tzdata.zi",
    "zone.tab",
    "zone1970.tab",
    "zonenow.tab",
    "posixrules",
}
ZONEINFO_DIRS = {"posix", "right"}


def available_timezones(zoneinfo="/usr/share/zoneinfo"):
    """Every zone this system knows, as the names a user would type."""
    zones = []
    if not os.path.isdir(zoneinfo):
        return list(COMMON_TIMEZONES)
    for root, directories, files in os.walk(zoneinfo):
        directories[:] = [d for d in directories if d not in ZONEINFO_DIRS]
        for name in files:
            # `+VERSION` is tzdata's build stamp sitting next to the zones, and
            # a zone name is never anything but a place, so the name has to
            # start like one.
            if name in ZONEINFO_FILES or not re.match(r"^[A-Za-z]", name):
                continue
            path = os.path.join(root, name)
            if os.path.isfile(path):
                zones.append(os.path.relpath(path, zoneinfo))
    return sorted(zones) or list(COMMON_TIMEZONES)


def available_keymaps(symbols="/usr/share/X11/xkb/symbols"):
    """The keyboard layouts X knows, by the names /etc/default/keyboard uses."""
    names = []
    if not os.path.isdir(symbols):
        return ["us", "cn", "de", "fr", "gb", "jp", "es", "ru"]
    for name in os.listdir(symbols):
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
            continue
        # Only offer symbol files, never subdirectories or XKB metadata.
        if name in ("compose", "keypad", "pc", "srvr_ctrl"):
            continue
        if os.path.isfile(os.path.join(symbols, name)):
            names.append(name)
    return sorted(names)


@lru_cache(maxsize=1)
def region_choices():
    """Share one scan of the installed data between the page and its checks."""
    return tuple(available_timezones()), tuple(available_keymaps())


def locale_label(locale):
    return LOCALE_LABELS.get(locale, locale)


def locale_choices(supported=None, labels=LOCALE_LABELS):
    """The pairs the region page offers: (locale, label), by label.

    The list is the image's, not this module's.  What the desktop can actually
    speak is the set of locales the image generated - SUPPORTED_LOCALES in
    /etc/jh7110/board.conf, which the backend reads and enforces - and a menu
    offering a language outside it is a choice that fails at the last step of
    the setup: LANG naming a locale the archive does not hold is not a desktop
    in that language, it is the C locale with a menu that says otherwise.  The
    labels below are only how a locale is spelled to a person, so a locale from
    a profile this module has never heard of is still offered, under its own
    name.

    An empty list - an older board.conf without the key - falls back to every
    label, which is what the wizard offered before it asked the board.
    """
    names = [name for name in (supported or []) if name]
    if not names:
        names = list(labels)
    return sorted(((name, labels.get(name, name)) for name in names),
                  key=lambda choice: choice[1])


# ---------------------------------------------------------------------------
# What the board turned out to be
# ---------------------------------------------------------------------------
STATUS_OK = "ok"
STATUS_AVAILABLE = "available"
STATUS_NOT_DETECTED = "not-detected"
STATUS_NOT_VERIFIED = "not-verified"
STATUS_ERROR = "error"
STATUS_UNSUPPORTED = "unsupported"

STATUS_LABELS = {
    STATUS_OK: "正常",
    STATUS_AVAILABLE: "可用",
    STATUS_NOT_DETECTED: "未检测",
    STATUS_NOT_VERIFIED: "未验证",
    STATUS_ERROR: "异常",
    STATUS_UNSUPPORTED: "不支持",
}


def read_text(path):
    try:
        with open(path, "r", errors="replace") as stream:
            return stream.read().strip("\0 \n\t")
    except OSError:
        return ""


def check(name, detail, status):
    return {"name": name, "detail": detail, "status": status}


def check_board(sysfs="/sys", procfs="/proc"):
    model = (
        read_text(os.path.join(sysfs, "firmware/devicetree/base/model"))
        or read_text(os.path.join(procfs, "device-tree/model"))
        or read_text(os.path.join(sysfs, "firmware/devicetree/base/compatible"))
    )
    if model:
        return check("主板", model, STATUS_OK)
    return check("主板", "没有读到设备树型号", STATUS_NOT_VERIFIED)


def check_memory(procfs="/proc"):
    meminfo = read_text(os.path.join(procfs, "meminfo"))
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                kib = int(parts[1])
                return check(
                    "内存", "%.1f GiB" % (kib / 1024.0 / 1024.0), STATUS_OK
                )
    return check("内存", "没有读到内存大小", STATUS_NOT_VERIFIED)


def check_display(sysfs="/sys"):
    """The connectors a display can be attached to, and what is on them."""
    drm = os.path.join(sysfs, "class/drm")
    if not os.path.isdir(drm):
        return check("显示接口", "没有 DRM 设备", STATUS_NOT_DETECTED)
    active = []
    connected = []
    connectors = []
    try:
        entries = sorted(os.listdir(drm))
    except OSError:
        return check("显示接口", "无法读取 DRM 目录", STATUS_ERROR)
    for entry in entries:
        # Connectors are named card0-HDMI-A-1; the bare card0 and renderD128
        # entries are the devices themselves, not something to plug into.
        if "-" not in entry:
            continue
        status = read_text(os.path.join(drm, entry, "status"))
        if not status:
            continue
        connectors.append(entry)
        if status == "connected":
            # The first advertised mode can differ from the current CRTC mode.
            modes = read_text(os.path.join(drm, entry, "modes")).splitlines()
            enabled = read_text(os.path.join(drm, entry, "enabled"))
            if enabled == "enabled" and modes:
                active.append("%s（支持 %s）" % (entry, modes[0]))
            elif enabled == "disabled":
                connected.append("%s 已连接，未启用" % entry)
            else:
                connected.append("%s 已连接，输出状态待确认" % entry)
    if active or connected:
        return check("显示接口", "、".join(active + connected),
                     STATUS_OK if active else STATUS_NOT_VERIFIED)
    if connectors:
        return check("显示接口", "接口存在，但没有接显示器", STATUS_NOT_DETECTED)
    return check("显示接口", "没有找到显示接口", STATUS_NOT_VERIFIED)


def check_gpu(sysfs="/sys", icd_dir="/etc/vulkan/icd.d", vendor_library="/usr/lib/libVK_IMG.so"):
    """Whether the vendor stack is there, and whether it is being used.

    Nothing here proves hardware rendering: that needs a Vulkan device and an
    application, which is jh7110-test-graphics' job.  What this can honestly
    say is that the driver and the ICD are installed - and it says exactly
    that, rather than turning an installed file into a passed test.
    """
    drm = os.path.join(sysfs, "class/drm")
    driver = ""
    try:
        nodes = sorted(os.listdir(drm))
    except OSError:
        nodes = []
    for node in nodes:
        if not re.fullmatch(r"card[0-9]+|renderD[0-9]+", node):
            continue
        try:
            name = os.path.basename(os.readlink(os.path.join(drm, node, "device/driver")))
        except OSError:
            continue
        if name in ("pvrsrvkm", "pvr", "powervr"):
            driver = name
            break

    try:
        manifests = sorted(os.listdir(icd_dir))
    except OSError:
        manifests = []
    icd = False
    for name in manifests:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(icd_dir, name), encoding="utf-8") as stream:
                library = json.load(stream)["ICD"]["library_path"]
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if library in (os.path.basename(vendor_library), vendor_library):
            icd = True
            break
    try:
        installed = os.path.isfile(vendor_library) and os.path.getsize(vendor_library) > 0
    except OSError:
        installed = False
    if not (driver or icd or installed):
        return check("GPU", "没有找到 PowerVR 驱动或 Vulkan ICD", STATUS_NOT_DETECTED)
    parts = ["内核驱动 %s" % driver if driver else "未检测到 PowerVR 设备"]
    if icd and installed:
        parts.append("Vulkan ICD 已安装")
    elif installed:
        parts.append("没有找到匹配的 Vulkan ICD")
    else:
        parts.append("厂商库缺失或为空")
    status = STATUS_AVAILABLE if driver and icd and installed else STATUS_NOT_VERIFIED
    return check("GPU", "，".join(parts), status)


def check_storage(sysfs="/sys"):
    devices = []
    block = os.path.join(sysfs, "block")
    try:
        entries = sorted(os.listdir(block))
    except OSError:
        return check("存储", "没有读到块设备", STATUS_NOT_VERIFIED)
    for entry in entries:
        if re.fullmatch(r"mmcblk\d+|nvme\d+n\d+|[sv]d[a-z]+", entry):
            sectors = read_text(os.path.join(block, entry, "size"))
            if sectors.isdigit() and int(sectors) > 0:
                devices.append("%s %.1f GiB" % (entry, int(sectors) * 512 / 1024.0**3))
    if devices:
        return check("存储", "，".join(devices), STATUS_AVAILABLE)
    return check("存储", "没有找到存储设备", STATUS_NOT_DETECTED)


def check_network(sysfs="/sys"):
    interfaces = []
    net = os.path.join(sysfs, "class/net")
    try:
        entries = sorted(os.listdir(net))
    except OSError:
        return check("网络", "没有读到网络接口", STATUS_NOT_VERIFIED)
    for entry in entries:
        if entry == "lo":
            continue
        # An interface with a device link is real hardware; the virtual ones
        # NetworkManager creates are not what this check is about.
        if os.path.exists(os.path.join(net, entry, "device")):
            interfaces.append(entry)
    if interfaces:
        return check("网络", "，".join(interfaces), STATUS_AVAILABLE)
    return check("网络", "没有找到有线或无线接口", STATUS_NOT_DETECTED)


def check_usb(sysfs="/sys"):
    usb = os.path.join(sysfs, "bus/usb/devices")
    try:
        entries = [entry for entry in os.listdir(usb) if ":" not in entry and "-" in entry]
    except OSError:
        return check("USB", "没有读到 USB 设备", STATUS_NOT_DETECTED)
    if entries:
        return check("USB", "%d 个设备" % len(entries), STATUS_OK)
    return check("USB", "没有接 USB 设备", STATUS_NOT_DETECTED)


def check_audio(procfs="/proc"):
    cards = read_text(os.path.join(procfs, "asound/cards"))
    # ALSA also exposes this file when the only line is "--- no soundcards ---".
    names = re.findall(r"^\s*\d+\s+\[[^\]\n]+\]\s*:\s*(.+)$", cards, re.MULTILINE)
    if names:
        return check("音频", "，".join(names), STATUS_AVAILABLE)
    return check("音频", "没有找到声卡", STATUS_NOT_DETECTED)


def check_firmware(sysfs="/sys"):
    mtd = read_text(os.path.join(sysfs, "class/mtd/mtd0/name"))
    if mtd:
        return check("SPI 固件", mtd, STATUS_OK)
    return check("SPI 固件", "没有读到 SPI 存储", STATUS_NOT_VERIFIED)


HARDWARE_CHECKS = (
    check_board,
    check_memory,
    check_display,
    check_gpu,
    check_storage,
    check_network,
    check_usb,
    check_audio,
    check_firmware,
)


def hardware_report(**paths):
    """Run every check; one that raises is reported and never stops the rest.

    The page this feeds is the last thing before the summary, and a board whose
    USB check failed to read a directory still has an account to create and a
    desktop to start.  Nothing here may raise.
    """
    results = []
    for function in HARDWARE_CHECKS:
        # Each check reads the one tree it is about; a caller testing a single
        # check against a sandbox passes only that tree, and the rest of the
        # checks are handed nothing they did not ask for.
        accepted = inspect.signature(function).parameters
        try:
            results.append(
                function(**{key: value for key, value in paths.items() if key in accepted})
            )
        except Exception as error:  # noqa: BLE001 - see the docstring
            results.append(
                check(function.__name__.replace("check_", ""), str(error), STATUS_ERROR)
            )
    return {
        "version": 1,
        "checks": results,
        "summary": {
            status: sum(1 for result in results if result["status"] == status)
            for status in STATUS_LABELS
        },
    }


# ---------------------------------------------------------------------------
# The order the settings are applied in
# ---------------------------------------------------------------------------
class SetupSession:
    """What the pages collect, and the order it is handed to the backend.

    Two rules shape this class.  The password passes through it and is never
    stored in it - `apply_account` takes it, uses it and drops it - and the
    settings are applied in an order where every step leaves the board in a
    state the next one can build on: the name first, because the account's
    prompt shows it; the account next, because without it there is no way in;
    the region and ssh afterwards, because they are preferences rather than
    access.
    """

    def __init__(self, backend, board=None, state=None):
        self.backend = backend
        self.board = board or backend.get_board()
        state = state or {}
        self.hostname = state.get("hostname") or self.board.get("default_hostname") or ""
        self.created_username = state.get("username", "")
        self.username = self.created_username or self.board.get("default_user") or ""
        self.display_name = state.get("display_name", "") if self.created_username else ""
        self.timezone = state.get("timezone") or self.board.get("timezone") or "UTC"
        self.locale = state.get("locale") or self.board.get("locale") or "en_US.UTF-8"
        self.keymap = state.get("keymap") or "us"
        self.ssh_enabled = state.get("ssh_enabled", True)
        self.network_configured = False
        self.hardware = {}
        self.applied = []

    def region_problem(self):
        zones, layouts = region_choices()
        if self.timezone not in zones:
            return "请选择有效的时区，例如 Asia/Shanghai"
        if self.keymap and self.keymap not in layouts:
            return "请选择有效的键盘布局，例如 us 或 cn"
        if self.locale not in dict(locale_choices(self.board.get("supported_locales"))):
            return "请选择设备支持的语言和区域"
        return None

    def apply_hostname(self):
        result = self.backend.set_hostname(self.hostname)
        self.applied.append("hostname")
        return result

    def apply_account(self, password):
        try:
            result = self.backend.create_user(
                self.username, password, display_name=self.display_name
            )
        except BackendError:
            # The tool or socket may have failed after useradd. Recover the
            # login before the user navigates back to the account page.
            try:
                self.created_username = self.backend.get_state().get("username") or self.created_username
            except BackendError:
                pass
            if self.created_username:
                self.username = self.created_username
            raise
        finally:
            del password
        self.created_username = self.username
        self.applied.append("account")
        return result

    def apply_region(self):
        result = self.backend.set_timezone(self.timezone)
        self.backend.set_locale(self.locale)
        if self.keymap:
            self.backend.set_keymap(self.keymap)
        self.applied.append("region")
        return result

    def apply_ssh(self):
        result = self.backend.configure_ssh(self.ssh_enabled)
        self.applied.append("ssh")
        return result

    def apply_hardware(self):
        if not self.hardware:
            return {}
        result = self.backend.save_hardware(self.hardware)
        self.applied.append("hardware")
        return result

    def apply_all(self, password):
        """Run every step, in order.

        A failure stops the sequence and says which step it was: the wizard
        shows that step again, and everything already applied stays applied -
        every method is idempotent, so the retry is safe.
        """
        problem = self.region_problem()
        if problem:
            return False, "地区设置", problem
        if self.created_username and self.username != self.created_username:
            return False, "用户账户", "请使用已经创建的账户 %s" % self.created_username
        steps = (
            ("设备名称", self.apply_hostname, None),
            ("用户账户", self.apply_account, password),
            ("地区设置", self.apply_region, None),
            ("SSH", self.apply_ssh, None),
            ("硬件报告", self.apply_hardware, None),
        )
        for label, function, argument in steps:
            try:
                if argument is None:
                    function()
                else:
                    function(argument)
            except BackendError as error:
                return False, label, str(error)
        try:
            self.backend.finish(network_configured=self.network_configured)
        except BackendError as error:
            return False, "完成设置", str(error)
        return True, "", ""


# ---------------------------------------------------------------------------
# Running the setup again
# ---------------------------------------------------------------------------
def greeter_attempts_file(greeter_home=None):
    """The count of unfinished runs, where the next login will read it.

    The greeter runs as the greeter account and counts there, so this is that
    account's home.  `None` when this host has no such account and none was
    given, in which case there is no second file to remove.
    """
    if greeter_home is None:
        try:
            greeter_home = pwd.getpwnam(GREETER_USER).pw_dir
        except KeyError:
            return None
    return os.path.join(greeter_home, ".jh7110-oobe-attempts")


def attempts_files(home, greeter_home=None):
    """Every file the count of unfinished runs can be in.

    A reset is normally run by a person with `sudo`, whose home is root's, so
    the file in its own home is not the one that stops the setup from running
    again.  Leaving the greeter's count alone would keep the board at the
    limit, and the next login would go to the console recovery instead of the
    wizard this was run to get back.

    JH7110_ATTEMPTS_FILE moves the greeter's file (the greeter reads the same
    name), so when it is set it is the only file there is.
    """
    override = os.environ.get("JH7110_ATTEMPTS_FILE")
    if override:
        return [override]
    files = [os.path.join(home, ".jh7110-oobe-attempts")]
    greeter_file = greeter_attempts_file(greeter_home)
    if greeter_file is not None and greeter_file not in files:
        files.append(greeter_file)
    return files


def reset_paths(state_dir=STATE_DIR, home=None, greeter_home=None):
    paths = [
        os.path.join(state_dir, "oobe.done"),
        os.path.join(state_dir, "oobe-state.json"),
    ]
    # A test or recovery run pointed at another state tree must not change
    # the running machine's greeter or the invoking user's home.
    if os.path.abspath(state_dir) != STATE_DIR:
        if home is None and greeter_home is None:
            return paths
        home = home or greeter_home
        greeter_home = greeter_home or home
    return paths + attempts_files(home or os.path.expanduser("~"), greeter_home)


def reset(state_dir=STATE_DIR, home=None, greeter_home=None):
    """Let the next boot run the setup again.

    The done file and the state are what stop it; removing those, and the
    greeter's count of unfinished runs, is the whole operation, and the
    account that exists stays.  A caller running the setup again therefore
    repairs the account it finds rather than creating a second one.
    """
    removed = []
    for path in reset_paths(state_dir, home, greeter_home):
        try:
            os.unlink(path)
            removed.append(path)
        except FileNotFoundError:
            continue
    return removed


def setup_attempts(home=os.path.expanduser("~")):
    try:
        with open(os.path.join(home, ".jh7110-oobe-attempts")) as stream:
            return int(stream.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def record_attempt(home=os.path.expanduser("~")):
    """Count a run that ended without a finished setup, and return the count."""
    attempts = setup_attempts(home) + 1
    try:
        with open(os.path.join(home, ".jh7110-oobe-attempts"), "w") as stream:
            stream.write("%d\n" % attempts)
    except OSError:
        pass
    return attempts


def clear_attempts(home=os.path.expanduser("~")):
    try:
        os.unlink(os.path.join(home, ".jh7110-oobe-attempts"))
    except FileNotFoundError:
        pass
    except OSError:
        pass


def setup_finished(state_dir=STATE_DIR):
    return os.path.exists(os.path.join(state_dir, "oobe.done"))


def oobe_socket_ready(path=SOCKET_PATH):
    """Whether the backend socket is there and usable, without calling it."""
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISSOCK(info.st_mode)
