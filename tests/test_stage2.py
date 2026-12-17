"""Stage 2: UI/controller flows — calculation snapshot, export guards, transactional final export."""
import os
import re

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox

import slitra_controller as sc
import slitra_window as sw  # noqa: F401  (ensures the window module is importable offscreen)
from helpers import fill_inputs, run_calculation, select_first_result, wait_for_calc


def _patch_dialogs(monkeypatch, save_path, *, question=QMessageBox.StandardButton.Yes):
    """Replace modal dialogs and record every warning/critical/info message."""
    calls = {"warnings": [], "critical": [], "info": [], "questions": [], "save": []}

    def fake_save(*args, **kwargs):
        calls["save"].append((args, kwargs))
        return (str(save_path), "PDF Files (*.pdf)")

    def fake_warning(_parent, title, text, *args, **kwargs):
        calls["warnings"].append((title, text))
        return QMessageBox.StandardButton.Ok

    def fake_critical(_parent, title, text, *args, **kwargs):
        calls["critical"].append((title, text))
        return QMessageBox.StandardButton.Ok

    def fake_info(_parent, title, text, *args, **kwargs):
        calls["info"].append((title, text))
        return QMessageBox.StandardButton.Ok

    def fake_question(_parent, title, text, *args, **kwargs):
        calls["questions"].append((title, text))
        return question

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_save))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(fake_critical))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(fake_info))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))
    return calls


def _table_counts(db):
    return {
        "consignments": db.db.execute("SELECT count(*) FROM consignments").fetchone()[0],
        "coils": db.db.execute("SELECT count(*) FROM coils").fetchone()[0],
        "ledger": db.db.execute("SELECT count(*) FROM ledger").fetchone()[0],
        "calculations": db.db.execute("SELECT count(*) FROM calculations").fetchone()[0],
        "jobs": db.db.execute("SELECT count(*) FROM jobs").fetchone()[0],
        "events": db.db.execute("SELECT count(*) FROM events").fetchone()[0],
    }


# ============================================================ issue 1: calculation snapshot race
def test_results_belong_to_the_inputs_snapshot_taken_at_calculate(ui):
    win, ctrl, app = ui.window, ui.controller, ui.app
    fill_inputs(win, width=1290, sizes=(111, 250.5, 79), weights=(1000, 1200), smax=30)
    ctrl.on_params_changed(win.left.get_all_params())
    ctrl.on_calculate()
    assert ctrl.is_calculating
    # The user edits the coil width while the worker is still running / its signal is queued.
    win.left.width_edit.setText("1000")
    ctrl.on_params_changed(win.left.get_all_params())
    wait_for_calc(app, ctrl)

    r = win.right.table.results
    assert win.right.cfg["width"] == 1290.0
    assert r.width == 1290.0 and r.n > 0
    scrap, qty = r.plan_src(0)
    used = sum(s * q for s, q in zip(r.sizes, qty))
    assert used <= 1290.0 and scrap == pytest.approx(1290.0 - used, abs=1e-6)
    assert used > 1000.0                         # the old plan does not fit the live width
    assert ctrl._calc_inputs_changed(win.right.cfg, win.left.get_all_params()) is True


def test_export_is_refused_when_live_inputs_changed_after_calculation(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    run_calculation(app, win, ctrl, width=1290)
    select_first_result(app, win)
    target = tmp_path / "must_not_exist.pdf"
    calls = _patch_dialogs(monkeypatch, target)

    win.left.width_edit.setText("1000")
    ctrl.on_params_changed(win.left.get_all_params())
    ctrl.on_export_pdf()

    assert calls["warnings"] and calls["warnings"][0][0] == "Inputs Changed"
    assert calls["save"] == []                   # refused before even asking for a filename
    assert not target.exists()
    assert ctrl.db.jobs() == [] and ctrl.db.calculations() == []


def test_validation_rejects_nan_and_infinite_weights(ui, monkeypatch):
    win, ctrl = ui.window, ui.controller
    params = fill_inputs(win)
    calls = _patch_dialogs(monkeypatch, "")
    params["weights"] = [float("nan"), 1200.0]
    assert ctrl._validate_params(params) is False
    assert calls["warnings"] and calls["warnings"][-1][0] == "Invalid Input"
    params = fill_inputs(win)
    params["weights"] = [1000.0, float("inf")]
    assert ctrl._validate_params(params) is False


# ============================================================ draft export
def test_draft_export_writes_pdf_without_touching_database(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    run_calculation(app, win, ctrl)
    select_first_result(app, win)
    target = tmp_path / "draft.pdf"
    calls = _patch_dialogs(monkeypatch, target)
    before = _table_counts(ctrl.db)

    ctrl.on_export_pdf()

    assert target.exists() and target.read_bytes().startswith(b"%PDF")
    assert _table_counts(ctrl.db) == before
    assert calls["info"] and calls["info"][0][0] == "Draft Exported"
    assert calls["critical"] == []


# ============================================================ final export: new consignment
def test_final_export_new_consignment_is_committed_with_pdf(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    run_calculation(app, win, ctrl, consignment="HR-NEW", weights=(1000, 1200))
    select_first_result(app, win)
    win.topbar.phase_combo.setCurrentText(sc.PHASE_FINAL)
    target = tmp_path / "final.pdf"
    calls = _patch_dialogs(monkeypatch, target)

    ctrl.on_export_pdf()

    assert calls["critical"] == [], calls["critical"]
    assert target.exists() and target.read_bytes().startswith(b"%PDF")
    assert list(tmp_path.glob(".slitra_export_*")) == []

    cid = ctrl.db.find_consignment("HR-NEW")
    assert cid is not None
    coils = ctrl.db.coils(cid)
    assert [c["code"] for c in coils] == ["HR-NEW-1", "HR-NEW-2"]
    assert [c["remaining_kg"] for c in coils] == [1000.0, 1200.0]   # planned, not debited

    calcs = ctrl.db.calculations()
    assert len(calcs) == 1
    assert calcs[0]["selected_formula"] == "Formula F1"
    assert calcs[0]["consignment_id"] == cid
    jobs = ctrl.db.jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert re.fullmatch(r"JO-\d{4}-\d{4,}", job["code"])
    assert job["status"] == "planned"
    assert [c["code"] for c in job["coils"]] == ["HR-NEW-1", "HR-NEW-2"]
    assert [c["kg"] for c in job["coils"]] == [1000.0, 1200.0]
    assert calls["info"] and "Job Number" in calls["info"][0][1]


def test_final_export_render_failure_leaves_no_database_rows(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    run_calculation(app, win, ctrl, consignment="HR-FAIL")
    select_first_result(app, win)
    win.topbar.phase_combo.setCurrentText(sc.PHASE_FINAL)
    target = tmp_path / "failed.pdf"
    calls = _patch_dialogs(monkeypatch, target)
    before = _table_counts(ctrl.db)

    def broken_export(*args, **kwargs):
        raise RuntimeError("render boom")

    monkeypatch.setattr(sc.reports, "export_pdf", broken_export)
    ctrl.on_export_pdf()

    assert calls["critical"] and "render boom" in calls["critical"][0][1]
    assert not target.exists()
    assert list(tmp_path.glob(".slitra_export_*")) == []
    assert _table_counts(ctrl.db) == before
    assert ctrl.db.find_consignment("HR-FAIL") is None
    assert ctrl.db.calculations() == [] and ctrl.db.jobs() == []


def test_final_export_publish_failure_rolls_back_consignment_calc_and_job(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    run_calculation(app, win, ctrl, consignment="HR-ROLLBACK")
    select_first_result(app, win)
    win.topbar.phase_combo.setCurrentText(sc.PHASE_FINAL)
    target = tmp_path / "rollback.pdf"
    calls = _patch_dialogs(monkeypatch, target)
    before = _table_counts(ctrl.db)

    original_replace = os.replace

    def failing_replace(src, dst):
        if os.path.abspath(str(dst)) == os.path.abspath(str(target)):
            raise OSError("simulated move failure")
        return original_replace(src, dst)

    monkeypatch.setattr(sc.os, "replace", failing_replace)
    ctrl.on_export_pdf()

    assert calls["critical"] and "simulated move failure" in calls["critical"][0][1]
    assert not target.exists()
    assert list(tmp_path.glob(".slitra_export_*")) == []
    assert _table_counts(ctrl.db) == before
    assert ctrl.db.find_consignment("HR-ROLLBACK") is None
    assert ctrl.db.calculations() == [] and ctrl.db.jobs() == []


# ============================================================ final export: existing consignment
def test_final_export_existing_consignment_plans_then_done_debits_stock(ui, tmp_path, monkeypatch):
    win, ctrl, app = ui.window, ui.controller, ui.app
    cid = ctrl.db.add_consignment(
        "HR-STOCK",
        [dict(thickness_mm=2.0, width_mm=1290.0, weight_kg=1000.0),
         dict(thickness_mm=2.0, width_mm=1290.0, weight_kg=1200.0)],
        material="HR", received_on="2026-01-01")
    coils = ctrl.db.coils(cid)

    run_calculation(app, win, ctrl, consignment="HR-STOCK", weights=(1000, 1200))
    select_first_result(app, win)
    win.topbar.phase_combo.setCurrentText(sc.PHASE_FINAL)
    target = tmp_path / "existing.pdf"
    calls = _patch_dialogs(monkeypatch, target, question=QMessageBox.StandardButton.Yes)

    ctrl.on_export_pdf()

    assert calls["critical"] == [], calls["critical"]
    assert calls["questions"] and calls["questions"][0][0] == "Consignment Already Exists"
    assert target.exists()
    assert len(ctrl.db.consignments()) == 1
    assert len(ctrl.db.coils(cid)) == 2
    job = ctrl.db.jobs()[0]
    assert [c["code"] for c in job["coils"]] == [c["code"] for c in coils]
    assert [c["remaining_kg"] for c in ctrl.db.coils(cid)] == [1000.0, 1200.0]

    # Mark Done through the controller: stock is debited atomically.
    ctrl.on_complete_job(job["id"])
    assert ctrl.db.jobs()[0]["status"] == "done"
    assert [c["remaining_kg"] for c in ctrl.db.coils(cid)] == [0.0, 0.0]
