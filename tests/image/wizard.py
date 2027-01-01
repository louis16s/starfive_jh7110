#!/usr/bin/python3
"""Operate the installed GTK wizard as the actual LightDM greeter user."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import pwd
import sys
import time

REAL = "/usr/bin/jh7110-oobe"
if sys.argv[1:]:
    os.execv(REAL, [REAL, *sys.argv[1:]])
assert pwd.getpwuid(os.getuid()).pw_name == "lightdm"
loader = SourceFileLoader("wizard_live", REAL)
ui = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(ui)
assert not ui.load_gtk()
Gtk = ui.Gtk
Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
wizard = ui.Wizard()
wizard.window.show_all()


def wait(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        if predicate():
            return
        time.sleep(0.04)
    raise RuntimeError(f"wizard timed out at {wizard.current}")


wait(lambda: wizard.session and not wizard.busy)
assert wizard.session.username == "jh7110"
assert wizard.board["board_id"] == Path("/run/ci/board").read_text().strip()
assert wizard.board["locale"] == "zh_CN.UTF-8"
assert wizard.board["timezone"] == "Asia/Shanghai"
for method, params in (("ConfigureSSH", {"permit_root_login": True}),
                       ("SetHostname", {"hostname": "-bad-"}), ("FinalizeSetup", {})):
    try:
        wizard.backend.call(method, **params)
    except ui.oobe.BackendError:
        continue
    raise AssertionError(method)
if wizard.board["board_id"] == "mars":
    assert wizard.session.created_username == "jh7110"
    assert not wizard.username_entry.get_sensitive()
for step in ("network", "hostname", "user", "region", "ssh", "updates", "hardware", "confirm", "finish"):
    wait(lambda: not wizard.busy and wizard.next_button.get_sensitive())
    wizard.on_next(None)
    wait(lambda: wizard.current == step)
    if step == "network":
        wait(lambda: not wizard.scanning)
        assert "没有检测到无线网卡" in wizard.network_hint.get_text()
    if step == "hostname":
        wizard.hostname_entry.set_text("jh7110-login")
    if step == "user":
        password = Path("/run/ci/login").read_text().strip()
        wizard.password_entry.set_text(password)
        wizard.confirm_entry.set_text(password + "x")
        wizard.on_next(None)
        assert wizard.current == "user"
        wizard.confirm_entry.set_text(password)
wait(lambda: wizard.finish_done, 150)
assert not wizard.password_entry.get_text() and not wizard.confirm_entry.get_text()
assert wizard.backend.get_state()["finalized"]
Path("/run/ci/result/gui").touch()
