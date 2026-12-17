"""Shared pytest fixtures for the Slitra suite.

Qt always runs in offscreen mode, and every controller test uses a temporary database.
"""
import os
import sys
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402

from slitra_db import SlitraDB  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def db(tmp_path):
    database = SlitraDB(str(tmp_path / "slitra.db"), auto_backup=False)
    yield database
    database.close()


@pytest.fixture
def ui(qapp, tmp_path, monkeypatch):
    """Real MainWindow + SlitraController wired to a temporary database."""
    import slitra_controller as sc
    import slitra_window as sw

    monkeypatch.setattr(sc, "get_db_path", lambda: str(tmp_path / "ui.db"))
    monkeypatch.setattr(sc.SlitraController, "_start_update_check", lambda self: None)

    window = sw.MainWindow()
    controller = sc.SlitraController(window)
    window._controller = controller
    qapp.processEvents()
    ctx = types.SimpleNamespace(window=window, controller=controller, app=qapp, db=controller.db)
    try:
        yield ctx
    finally:
        try:
            controller.shutdown()
        except Exception:
            pass
        window.close()
        qapp.processEvents()
