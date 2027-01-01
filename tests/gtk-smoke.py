#!/usr/bin/env python3
"""Exercise the shipped GTK layout on a display without contacting the board."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
overlay = Path(__file__).resolve().parents[1] / "rootfs/overlay/usr"
os.environ["JH7110_LIB"] = str(overlay / "lib/jh7110")
loader = SourceFileLoader("wizard_preview", str(overlay / "bin/jh7110-oobe"))
module = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(module)
problem = module.load_gtk()
if problem:
    raise SystemExit(problem)
Gtk, Gdk = module.Gtk, module.Gdk
Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
module.Wizard.connect_backend = lambda self: None
module.oobe.clear_attempts = lambda: None
module.log = lambda message: None
module.Wizard.start_hardware_check = lambda self: None
module.oobe.network_devices = lambda: ([], True)
module.oobe.wifi_firmware_hint = lambda wired: module.oobe.usb_firmware_message("pending", wired)
module.oobe.wifi_networks = lambda: []
module.oobe.local_ipv4 = lambda: ["192.168.1.36"]
board_id = os.environ.get("BOARD", "visionfive2")
if board_id not in ("visionfive2", "mars"):
    raise SystemExit("expected BOARD=visionfive2 or BOARD=mars")
fields = ("board_id", "board_name", "default_hostname", "default_user", "locale", "timezone",
          "supported_locales")
profile = subprocess.check_output([
    "bash", "-ec", 'source "board/$1/profile.conf"; '
    'printf "%s\\n" "$BOARD_ID" "$BOARD_NAME" "$DEFAULT_HOSTNAME" "$DEFAULT_USER" '
    '"$DEFAULT_LOCALE" "$TIMEZONE" "$SUPPORTED_LOCALES"', "preview", board_id,
], cwd=overlay.parents[2], text=True).splitlines()
board = dict(zip(fields, profile))
board["supported_locales"] = board["supported_locales"].split()
wizard = module.Wizard()
wizard.window.show_all()
wizard.backend_ready((board, {}), None)
screen = Gdk.Screen.get_default()
width, height = screen.get_width(), screen.get_height()
out = os.environ.get("GTK_PREVIEW_DIR")


def capture(widget, name):
    # GTK queues size negotiation until the next frame clock tick.
    for _ in range(12):
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.015)
    window = widget.get_window()
    w, h = window.get_width(), window.get_height()
    assert w <= width and h <= height, (name, w, h, width, height)
    if out:
        dest = Path(out) / f"{name}-{width}x{height}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        Gdk.pixbuf_get_from_window(window, 0, 0, w, h).savev(str(dest), "png", [], [])
    return w, h


def render(name):
    w, h = capture(wizard.window, name)
    scroller = wizard.stack.get_visible_child()
    v = scroller.get_vadjustment()
    print(name, w, h, int(v.get_upper() - v.get_page_size()), flush=True)
    assert (w, h) == (width, height), f"{name} does not fill the display"
    assert scroller.get_allocated_width() <= 1024, f"{name} panel stretches beyond its limit"
    if name in ("welcome", "user", "confirmed") and width >= 800 and height >= 480:
        assert v.get_upper() <= v.get_page_size() + 1, f"{name} requires scrolling"


render("welcome")
assert not wizard.retry_button.get_visible()
assert not wizard.back_button.get_visible()
assert not wizard.welcome_error.get_visible()
for step in ("network", "hostname", "user"):
    wizard.on_next(None)
    assert wizard.current == step
    render(step)
    if step == "network":
        assert "重新插拔" in wizard.network_hint.get_text()
assert not wizard.user_error.get_visible()
wizard.password_entry.set_text("example-input")
wizard.password_entry.emit("activate")
assert wizard.window.get_focus() is wizard.confirm_entry
wizard.confirm_entry.set_text("different")
assert "不一致" in wizard.confirmation_hint.get_text()
render("mismatch")
wizard.confirm_entry.set_text("example-input")
render("confirmed")
wizard.password_toggle.clicked()
wizard.on_next(None)
assert not wizard.password_entry.get_visibility()
assert not wizard.confirm_entry.get_visibility()
assert wizard.session.display_name == wizard.session.username
for step in ("region", "ssh", "updates", "hardware", "confirm"):
    assert wizard.current == step, wizard.current
    if step == "region":
        zone = wizard.timezone_combo.get_child()
        zone.set_text("Asia/Shangha")
        wizard.on_next(None)
        assert wizard.current == "region" and "时区" in wizard.status.get_text()
        zone.set_text(board["timezone"])
        wizard.set_status("")
    if step == "hardware":
        wizard.hardware_ready({
            "checks": [{"name": "GPU", "detail": "Render node " * 40, "status": "not-verified"},
                       {"name": "主板", "detail": board["board_name"], "status": "ok"}],
            "summary": {"ok": 1, "not-verified": 1},
        }, None)
        assert "未验证 1" in wizard.hardware_status.get_text()
    render(step)
    if step == "hardware":
        long_detail = wizard.hardware_grid.get_child_at(1, 0)
        short_detail = wizard.hardware_grid.get_child_at(1, 1)
        assert long_detail.emit("query-tooltip", 0, 0, False, Gtk.Tooltip())
        assert not short_detail.emit("query-tooltip", 0, 0, False, Gtk.Tooltip())
    if step == "confirm":
        detail = wizard.confirm_grid.get_child_at(1, 0)
        assert not detail.emit("query-tooltip", 0, 0, False, Gtk.Tooltip())
    if step != "confirm":
        wizard.on_next(None)
wizard.on_back(None)
assert wizard.next_button.get_label() == "下一步"
wizard.on_next(None)
assert wizard.current == "confirm"
wizard.session.created_username = wizard.session.username
wizard.session.apply_all = lambda _: (False, "地区设置", "读取配置失败")
wizard.on_next(None)
render("retry")
assert wizard.next_button.get_label() == "重试"
assert not wizard.username_entry.get_sensitive()
assert wizard.username_entry.get_text() == wizard.session.created_username
wizard.session.apply_all = lambda _: (True, "", "")
wizard.on_next(None)
render("finish")
assert wizard.next_button.get_label() == "前往登录"
assert wizard.finish_done
assert not wizard.password_entry.get_text() and not wizard.confirm_entry.get_text()
wizard.window.hide()

# A fresh process must select GTK and GDK before importing either. The
# wizard already selected both in this process, masking missing declarations.
if (width, height) == (800, 480):
    subprocess.run([sys.executable, "-B", "-c", '''
import runpy, sys, warnings, gi
warnings.simplefilter("error", gi.PyGIWarning)
window = runpy.run_path(sys.argv[1])["window"]()
window.show_all()
''', str(overlay / "bin/jh7110-welcome")], check=True)

# Menu entry and terminal output use the same translations and board name.
loader = SourceFileLoader("welcome_preview", str(overlay / "bin/jh7110-welcome"))
welcome = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(welcome)
with tempfile.TemporaryDirectory() as etc:
    os.environ["JH7110_ETC"] = etc
    conf = Path(etc) / "jh7110/board.conf"
    conf.parent.mkdir()
    conf.write_text(f"BOARD_NAME='{board['board_name']}'\n")
    assert welcome.board_name() == board["board_name"]
    for lang in ("zh_CN", "en_US"):
        os.environ["LC_MESSAGES"] = lang + ".UTF-8"
        os.environ.pop("LC_ALL", None)
        dialog = welcome.window()
        dialog.show_all()
        capture(dialog, "board-" + lang)
        dialog.hide()
