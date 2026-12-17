"""In-app update: version parsing, manifest validation, verified download, installer launch and UI flow."""
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_info
import slitra_update
from slitra_controller import _UpdateSignal
from slitra_update import (
    UpdateCancelled,
    UpdateError,
    UpdateInfo,
    check_for_update,
    download_installer,
    installer_args,
    launch_installer,
    parse_version,
    update_from_manifest,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAYLOAD = b"MZ" + b"fake-installer-" * 20000          # > DOWNLOAD_CHUNK


def _manifest(version="4.2.1", payload=PAYLOAD, **overrides):
    data = {
        "version": version,
        "installer_url": "https://github.com/example/Slitra/releases/download/v%s/SlitraSetup-%s.exe"
                         % (version, version),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "notes": "Bug fixes and improvements.",
        "published_at": "2026-12-17T00:00:00Z",
    }
    data.update(overrides)
    return data


def _info(base_url=None, payload=PAYLOAD, version="4.2.1", **overrides):
    url = (base_url + "/setup.exe") if base_url else (
        "https://github.com/example/Slitra/releases/download/v%s/SlitraSetup-%s.exe" % (version, version))
    fields = dict(
        version=version,
        installer_url=url,
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        notes="",
    )
    fields.update(overrides)
    return UpdateInfo(**fields)


def _wait_until(app, condition, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not met in %.1fs" % timeout)


@pytest.fixture
def http_server():
    routes = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            spec = routes.get(self.path)
            if spec is None:
                self.send_response(404)
                self.end_headers()
                return
            status, body = spec if isinstance(spec, tuple) else (200, spec)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        yield base, routes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ============================================================ version parsing
@pytest.mark.parametrize("raw,expected", [
    ("4.2.1", (4, 2, 1)), ("v4.2", (4, 2, 0)), ("V4", (4, 0, 0)),
    (" 4.10.1 ", (4, 10, 1)), ("4.2.1.1", (4, 2, 1, 1)),
])
def test_parse_version_accepts_numeric_versions(raw, expected):
    assert parse_version(raw) == expected


@pytest.mark.parametrize("raw", ["", "v", "4.2-beta", "4..2", "abc", None, 4.2, "4.2.x"])
def test_parse_version_rejects_junk(raw):
    assert parse_version(raw) is None


def test_version_comparison_is_numeric_not_lexicographic():
    assert slitra_update.is_newer("4.10.0", "4.9.9") is True
    assert slitra_update.is_newer("4.2", "4.2.1") is False
    assert slitra_update.is_newer("v4.2.1", "4.1.9") is True
    assert slitra_update.is_newer("garbage", "4.1.1") is False


# ============================================================ manifest validation
def test_manifest_returns_update_info_only_when_newer():
    data = _manifest("v4.2.1", notes="  Faster exports  ")
    info = update_from_manifest("4.1.1", data)
    assert isinstance(info, UpdateInfo)
    assert info.version == "4.2.1"
    assert info.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert info.size_bytes == len(PAYLOAD)
    assert info.notes == "Faster exports"
    assert update_from_manifest("4.2.1", data) is None
    assert update_from_manifest("4.3.0", data) is None


@pytest.mark.parametrize("bad", [
    {"sha256": "not-a-sha"},
    {"sha256": "a" * 63},
    {"installer_url": "http://example.com/SlitraSetup.exe"},
    {"installer_url": "file:///C:/SlitraSetup.exe"},
    {"installer_url": ""},
    {"size_bytes": 0},
    {"size_bytes": -1},
    {"size_bytes": True},
    {"size_bytes": 10 ** 12},
    {"version": "not-a-version"},
])
def test_manifest_rejects_bad_fields(bad):
    with pytest.raises(UpdateError):
        update_from_manifest("4.0.0", _manifest(payload=PAYLOAD, **bad))


def test_manifest_rejects_non_dict():
    with pytest.raises(UpdateError):
        update_from_manifest("4.0.0", ["not", "a", "dict"])


def test_check_for_update_reads_manifest_over_loopback(http_server):
    base, routes = http_server
    routes["/update.json"] = json.dumps(_manifest("4.2.1")).encode("utf-8")
    info = check_for_update("4.1.1", base + "/update.json")
    assert info is not None and info.version == "4.2.1"
    assert check_for_update("4.2.1", base + "/update.json") is None


def test_check_for_update_swallows_nothing_and_wraps_failures(http_server):
    base, routes = http_server
    with pytest.raises(UpdateError):
        check_for_update("4.1.1", "http://example.com/update.json")   # non-loopback HTTP rejected
    routes["/missing"] = (404, b"")
    with pytest.raises(UpdateError):
        check_for_update("4.1.1", base + "/missing")
    routes["/bad.json"] = b"not json"
    with pytest.raises(UpdateError):
        check_for_update("4.1.1", base + "/bad.json")


# ============================================================ download and verify
def test_download_verifies_hash_reports_progress_and_cleans_old(http_server, tmp_path):
    base, routes = http_server
    routes["/setup.exe"] = PAYLOAD
    old = tmp_path / "SlitraSetup-4.1.0.exe"
    old.write_bytes(b"old installer")
    seen = []
    info = _info(base)
    path = download_installer(info, dest_dir=str(tmp_path), progress=lambda d, t: seen.append((d, t)))
    assert path == str(tmp_path / "SlitraSetup-4.2.1.exe")
    assert open(path, "rb").read() == PAYLOAD
    assert seen and seen[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert all(total == len(PAYLOAD) for _done, total in seen)
    assert len(seen) > 1                               # streamed in chunks
    assert not (tmp_path / "SlitraSetup-4.2.1.exe.part").exists()
    assert not old.exists()                            # older installer cleaned up


def test_download_rejects_bad_hash_and_removes_partial(http_server, tmp_path):
    base, routes = http_server
    routes["/setup.exe"] = PAYLOAD
    info = _info(base, sha256=hashlib.sha256(b"other").hexdigest())
    with pytest.raises(UpdateError, match="integrity"):
        download_installer(info, dest_dir=str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_download_rejects_truncated_and_oversized_files(http_server, tmp_path):
    base, routes = http_server
    routes["/setup.exe"] = PAYLOAD[:1000]
    with pytest.raises(UpdateError, match="incomplete"):
        download_installer(_info(base), dest_dir=str(tmp_path))
    assert list(tmp_path.iterdir()) == []

    routes["/setup.exe"] = PAYLOAD
    small = _info(base, size_bytes=10)
    with pytest.raises(UpdateError, match="larger"):
        download_installer(small, dest_dir=str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_download_rejects_unsecure_installer_url(tmp_path):
    info = _info(installer_url="http://example.com/SlitraSetup.exe")
    with pytest.raises(UpdateError, match="not secure"):
        download_installer(info, dest_dir=str(tmp_path))


def test_download_cancellation_stops_and_removes_partial(http_server, tmp_path):
    base, routes = http_server
    routes["/setup.exe"] = PAYLOAD
    cancel = threading.Event()
    info = _info(base)

    def on_progress(_done, _total):
        cancel.set()

    with pytest.raises(UpdateCancelled):
        download_installer(info, dest_dir=str(tmp_path), progress=on_progress, cancel_event=cancel)
    assert list(tmp_path.iterdir()) == []


# ============================================================ installer launch
def test_installer_switches_are_silent_and_relaunch():
    args = installer_args()
    for flag in ("/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH=1"):
        assert flag in args


def test_launch_installer_uses_runas_and_handles_failures(tmp_path, monkeypatch):
    exe = tmp_path / "SlitraSetup-4.2.1.exe"
    exe.write_bytes(b"MZ")
    seen = {}

    def fake_runas(path, params):
        seen["path"], seen["params"] = path, params
        return 42

    monkeypatch.setattr(slitra_update, "_shell_execute_runas", fake_runas)
    launch_installer(str(exe))
    assert seen == {"path": str(exe), "params": installer_args()}

    monkeypatch.setattr(slitra_update, "_shell_execute_runas", lambda _p, _a: 5)
    with pytest.raises(UpdateError, match="could not start"):
        launch_installer(str(exe))

    with pytest.raises(UpdateError, match="could not be found"):
        launch_installer(str(tmp_path / "missing.exe"))


# ============================================================ progress dialog
def test_update_progress_dialog_states(qapp):
    from slitra_window import UpdateProgressDialog

    dlg = UpdateProgressDialog(None, "9.9.9")
    assert "Downloading Slitra 9.9.9" in dlg.title_label.text()
    dlg.set_progress(5 * 1048576, 10 * 1048576)
    assert dlg.progress.maximum() == 100 and dlg.progress.value() == 50
    assert "5.0 / 10.0 MB" in dlg.detail_label.text()
    dlg.set_progress(3 * 1048576, 0)                   # unknown total -> busy bar
    assert dlg.progress.maximum() == 0

    dlg.show()
    assert dlg.close() is False                        # cannot dismiss with X while updating
    dlg.set_installing()
    assert "Installing Slitra 9.9.9" in dlg.title_label.text()
    assert dlg.progress.maximum() == 0                 # busy bar during install
    assert not dlg.cancel_btn.isEnabled()
    dlg.finish_close()
    assert not dlg.isVisible()


def test_update_progress_dialog_cancel_button(qapp):
    from slitra_window import UpdateProgressDialog

    dlg = UpdateProgressDialog(None, "9.9.9")
    seen = []
    dlg.cancel_requested.connect(lambda: seen.append(True))
    dlg.cancel_btn.click()
    assert seen == [True]
    assert not dlg.cancel_btn.isEnabled()
    assert dlg.cancel_btn.text() == "Cancelling..."
    dlg.finish_close()


# ============================================================ controller flow
def _fake_info(version="9.9.9"):
    return UpdateInfo(
        version=version,
        installer_url="https://github.com/example/Slitra/releases/download/v%s/SlitraSetup-%s.exe" % (version, version),
        sha256="a" * 64,
        size_bytes=1024 * 1024,
        notes="A newer Slitra is ready.",
    )


def test_update_notification_prompt_offers_update_now_and_later(ui):
    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    msg, update_btn = ctrl._create_update_prompt(info)
    labels = [btn.text() for btn in msg.buttons()]
    assert "Update Now" in labels and "Later" in labels
    assert msg.defaultButton() is update_btn
    assert "Slitra 9.9.9 is available" in msg.text()
    assert "A newer Slitra is ready." in msg.informativeText()
    assert "1.0 MB" in msg.informativeText()
    assert "reopen automatically" in msg.informativeText()
    msg.deleteLater()
    app.processEvents()


def test_update_notification_click_update_starts_update(ui, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    prompted = []
    ctrl._begin_update = lambda i: prompted.append(i)

    monkeypatch.setattr(ctrl, "_ask_update", lambda i: True)      # user clicks "Update Now"
    ctrl._show_update_available(info)
    assert prompted == [info]

    # The same version is not notified or asked about twice in one session.
    monkeypatch.setattr(ctrl, "_ask_update",
                        lambda i: (_ for _ in ()).throw(AssertionError("asked again")))
    ctrl._show_update_available(info)
    assert prompted == [info]

    # A newer version prompts again; clicking "Later" does not start the update.
    info2 = _fake_info("9.9.10")
    monkeypatch.setattr(ctrl, "_ask_update", lambda i: False)
    ctrl._show_update_available(info2)
    assert prompted == [info]


def test_fetch_latest_version_reports_newer_release_and_ignores_errors(ui, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    ctrl._update_signal = _UpdateSignal()
    seen = []
    ctrl._update_signal.available.connect(ctrl._show_update_available)
    monkeypatch.setattr(ctrl, "_ask_update", lambda info: seen.append(info) or False)

    info = _fake_info()
    monkeypatch.setattr(slitra_update, "check_for_update", lambda current, url: info)
    ctrl._fetch_latest_version()
    _wait_until(app, lambda: seen == [info])

    monkeypatch.setattr(slitra_update, "check_for_update",
                        lambda current, url: (_ for _ in ()).throw(UpdateError("offline")))
    ctrl._fetch_latest_version()                       # must not raise or notify
    app.processEvents()
    assert seen == [info]


def test_update_flow_shows_progress_then_installs_and_closes(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    path = str(tmp_path / "SlitraSetup-9.9.9.exe")
    half = threading.Event()
    resumed = threading.Event()

    def fake_download(info_arg, progress=None, cancel_event=None, dest_dir=None):
        assert info_arg is info
        progress(512 * 1024, info.size_bytes)
        half.set()
        assert resumed.wait(5)
        progress(info.size_bytes, info.size_bytes)
        return path

    launched = []

    def fake_launch(p):
        dlg = ctrl._update_dialog
        assert p == path
        assert dlg is not None
        assert "Installing Slitra 9.9.9" in dlg.title_label.text()
        assert dlg.progress.maximum() == 0             # busy bar during install
        assert not dlg.cancel_btn.isEnabled()
        launched.append(p)

    closed = []
    monkeypatch.setattr(slitra_update, "download_installer", fake_download)
    monkeypatch.setattr(slitra_update, "launch_installer", fake_launch)
    monkeypatch.setattr(ctrl, "_close_for_update", lambda: closed.append(True))

    ctrl._begin_update(info)
    assert ctrl._updating is True
    assert ctrl._update_dialog is not None
    assert half.wait(5)
    # The download progress bar updates while the bytes arrive.
    dlg = ctrl._update_dialog
    _wait_until(app, lambda: dlg.progress.value() == 50)
    assert "0.5 / 1.0 MB" in dlg.detail_label.text()

    resumed.set()
    _wait_until(app, lambda: closed == [True])
    assert launched == [path]
    assert ctrl._update_dialog is None


def test_update_download_failure_shows_error_and_allows_retry(ui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    critical = []

    def fake_download(*_a, **_k):
        raise UpdateError("Could not download the update.")

    monkeypatch.setattr(slitra_update, "download_installer", fake_download)
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *a, **k: critical.append(a) or QMessageBox.StandardButton.Ok))

    ctrl._begin_update(info)
    _wait_until(app, lambda: not ctrl._updating)
    assert ctrl._update_dialog is None
    assert critical and critical[-1][1] == "Update Failed"
    assert "Could not download the update." in critical[-1][2]

    # A failed update leaves the app usable and a retry can be started again.
    ctrl._begin_update(info)
    assert ctrl._updating is True
    _wait_until(app, lambda: not ctrl._updating)
    assert len(critical) == 2


def test_update_installer_launch_failure_shows_error(ui, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    critical = []
    monkeypatch.setattr(slitra_update, "download_installer",
                        lambda *a, **k: str(tmp_path / "SlitraSetup-9.9.9.exe"))
    monkeypatch.setattr(slitra_update, "launch_installer",
                        lambda _p: (_ for _ in ()).throw(UpdateError("Windows could not start the installer (error 5).")))
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *a, **k: critical.append(a) or QMessageBox.StandardButton.Ok))
    closed = []
    monkeypatch.setattr(ctrl, "_close_for_update", lambda: closed.append(True))

    ctrl._begin_update(info)
    _wait_until(app, lambda: not ctrl._updating)
    assert critical and "error 5" in critical[-1][2]
    assert closed == []                                # app stays open when the installer fails
    assert ctrl._update_dialog is None


def test_update_cancel_button_cancels_download(ui, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    info = _fake_info()
    started = threading.Event()

    def fake_download(_info, progress=None, cancel_event=None, dest_dir=None):
        started.set()
        if cancel_event.wait(5):
            raise UpdateCancelled("Update cancelled.")
        raise AssertionError("cancel was never requested")

    monkeypatch.setattr(slitra_update, "download_installer", fake_download)
    ctrl._begin_update(info)
    assert started.wait(5)
    dlg = ctrl._update_dialog
    dlg.cancel_btn.click()
    _wait_until(app, lambda: not ctrl._updating)
    assert ctrl._update_dialog is None
    assert "Update cancelled" in win.statusline.left.text()


# ============================================================ repository consistency
def test_release_version_is_synchronized():
    version = app_info.APP_VERSION
    with open(os.path.join(ROOT, "latest_version.txt"), encoding="utf-8") as fh:
        assert fh.read().strip() == version
    with open(os.path.join(ROOT, "installer.iss"), encoding="utf-8") as fh:
        script = fh.read()
    assert '#define MyAppVersion "%s"' % version in script


def test_installer_relaunches_silently_as_original_user():
    with open(os.path.join(ROOT, "installer.iss"), encoding="utf-8") as fh:
        script = fh.read()
    assert "{8F4C2E9A-7B31-4D5F-A6C0-1E9D4B8A7301}" in script
    assert "IsSilentRelaunch" in script
    assert "RELAUNCH" in script
    assert "runasoriginaluser" in script


def test_installer_never_renames_or_deletes_existing_data_folder():
    with open(os.path.join(ROOT, "installer.iss"), encoding="utf-8") as fh:
        script = fh.read()
    assert "data_old_" not in script
    assert "RenameFile(DataDir" not in script
    assert "Always back up a live database before replacing application files" in script
    assert "Data folders are never" in script
    assert "renamed, moved or recreated" in script
    assert "BackupDatabase(DataDir, BackupDir, Stamp)" in script


def test_release_version_is_4_2_1_everywhere():
    assert app_info.APP_VERSION == "4.2.1"
    with open(os.path.join(ROOT, "latest_version.txt"), encoding="utf-8") as fh:
        assert fh.read().strip() == "4.2.1"
    with open(os.path.join(ROOT, "installer.iss"), encoding="utf-8") as fh:
        assert '#define MyAppVersion "4.2.1"' in fh.read()

