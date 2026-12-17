"""Stage 1: calculation engine, database safety, PDF rendering and the results table model."""
import gc
import itertools
import math
import os
import random
import shutil
import sqlite3
import subprocess
from array import array
from datetime import datetime

import pytest

import core
import job_order_pdf
import material_calc
import reports
import slitra_db
from helpers import REPORT_PARAMS, REPORT_SELECTED
from slitra_db import DuplicateName, SlitraDB, SlitraDBError, StockError
from view_models import knife_rows


# ============================================================ calculation engine
def _brute_force(cw, sizes, smin, smax, every):
    ranges = [range(1 if every else 0, int(cw // s) + 1) for s in sizes]
    out = []
    for qs in itertools.product(*ranges):
        used = sum(s * q for s, q in zip(sizes, qs))
        scrap = round(cw - used, 6)
        if smin - 1e-9 <= scrap <= smax + 1e-9:
            out.append((round(scrap, 2), sum(qs), tuple(qs)))
    return sorted(out)


def test_find_combinations_simple_expected():
    res, stopped = core.find_all_combinations(100, [30, 20], 0, 0, True)
    assert stopped is False
    assert [(r["qs"], r["scrap_mm"], r["total_strips"]) for r in res] == [([2, 2], 0.0, 4)]


def test_find_combinations_respects_at_least_once():
    loose, _ = core.find_all_combinations(100, [40, 60], 0, 60, False)
    strict, _ = core.find_all_combinations(100, [40, 60], 0, 60, True)
    assert any(q == 0 for r in loose for q in r["qs"])
    assert strict and all(q >= 1 for r in strict for q in r["qs"])
    assert len(strict) < len(loose)


def test_find_combinations_matches_brute_force_on_random_cases():
    rng = random.Random(1)
    for _ in range(30):
        cw = rng.choice([100.0, 250.5, 1290.0, 1250.0])
        n = rng.randint(1, 3)
        sizes = sorted(set(round(rng.uniform(5, cw / (n + rng.choice([0.0, 0.3]))), 2) for _ in range(n)))
        if not sizes:
            continue
        smax = rng.choice([0.0, 10.0, 30.0, cw * 0.2])
        smin = rng.choice([0.0, 5.0, smax * 0.5]) if smax > 0 else 0.0
        if smin > smax:
            smin = 0.0
        every = rng.random() < 0.5
        expect = _brute_force(cw, sizes, smin, smax, every)
        res, stopped = core.find_all_combinations(cw, sizes, smin, smax, every)
        got = sorted((round(r["scrap_mm"], 2), r["total_strips"], tuple(r["qs"])) for r in res)
        assert stopped is False
        assert got == expect, (cw, sizes, smin, smax, every)


def test_find_combinations_rank_order_is_least_scrap_then_fewest_strips():
    res, _ = core.find_all_combinations(1290, [111, 250.5, 79], 0, 30, True)
    assert len(res) > 5
    keys = [(r["scrap_mm"], r["total_strips"]) for r in res]
    assert keys == sorted(keys)
    assert [r["rank"] for r in res] == list(range(1, len(res) + 1))
    assert res[0]["is_best"] and not any(r["is_best"] for r in res[1:])


def test_find_combinations_decimal_widths_are_exact_to_001mm():
    res, _ = core.find_all_combinations(1000, [333.33, 166.67], 0, 0, True)
    assert [(r["qs"], r["scrap_mm"]) for r in res] == [([2, 2], 0.0)]


def test_find_combinations_scrap_range_is_inclusive():
    res, _ = core.find_all_combinations(100, [30], 10, 10, True)
    assert [(r["qs"], r["scrap_mm"]) for r in res] == [([3], 10.0)]


def test_find_combinations_returns_empty_when_size_exceeds_width():
    res, stopped = core.find_all_combinations(100, [200], 0, 30, True)
    assert res == [] and stopped is False
    assert core.find_all_combinations(100, [], 0, 30, True) == ([], False)


def test_cancel_flag_stops_search_before_work():
    import threading
    flag = threading.Event()
    flag.set()
    res, stopped = core.find_all_combinations(1290, [111, 250.5, 79], 0, 30, True, cancel_flag=flag)
    assert res == [] and stopped is True


def test_lowest_possible_scrap_matches_search():
    res, _ = core.find_all_combinations(1290, [111, 250.5, 79], 0, 30, True)
    expected = res[0]["scrap_mm"] / 1290 * 100.0
    assert core.get_lowest_possible_scrap(1290, [111, 250.5, 79], True) == pytest.approx(expected)
    assert core.get_lowest_possible_scrap(100, [200], True) is None


# ============================================================ database: consignments and coils
def _one_coil(name="HI", weight=100.0, width=1000.0, thickness=2.0):
    return {"thickness_mm": thickness, "width_mm": width, "weight_kg": weight}


def test_add_consignment_creates_codes_ledger_and_remaining(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0), _one_coil(weight=50.0)])
    coils = db.coils(cid)
    assert [c["code"] for c in coils] == ["HI-1", "HI-2"]
    assert [c["remaining_kg"] for c in coils] == [100.0, 50.0]
    assert {r["kind"] for r in db.ledger(consignment_id=cid)} == {"receipt"}
    assert db.consignments()[0]["received_kg"] == 150.0


def test_duplicate_consignment_name_is_rejected_case_insensitively(db):
    db.add_consignment("HI", [_one_coil()])
    with pytest.raises(DuplicateName):
        db.add_consignment("hi", [_one_coil()])


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), float("-inf")])
def test_invalid_coil_weight_raises_slitra_error_not_integrity_error(db, bad):
    with pytest.raises(SlitraDBError):
        db.add_consignment("BAD", [_one_coil(weight=bad)])
    assert db.consignments() == []


def test_invalid_coil_width_and_missing_key_raise_slitra_error(db):
    with pytest.raises(SlitraDBError):
        db.add_consignment("BADW", [_one_coil(width=float("nan"))])
    with pytest.raises(SlitraDBError):
        db.add_consignment("BADK", [{"thickness_mm": 2, "width_mm": 1000}])


# ============================================================ database: stock cap and kinds
def test_credit_cannot_exceed_received_weight(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0)])
    coil = db.coils(cid)[0]
    db.debit(coil["id"], 30, kind="adjust")
    db.credit(coil["id"], 30, kind="return")
    assert db.remaining(coil["id"]) == 100.0
    with pytest.raises(SlitraDBError, match="more than"):
        db.credit(coil["id"], 0.01, kind="adjust")
    assert db.remaining(coil["id"]) == 100.0


def test_credit_and_debit_kinds_are_enforced_per_operation(db):
    cid = db.add_consignment("HI", [_one_coil()])
    coil = db.coils(cid)[0]
    for bad_kind in ("receipt", "job", "bogus"):
        with pytest.raises(SlitraDBError):
            db.credit(coil["id"], 1, kind=bad_kind)
    with pytest.raises(SlitraDBError):
        db.debit(coil["id"], 1, kind="return")
    with pytest.raises(SlitraDBError):
        db.withdraw_coils({coil["id"]: 1}, kind="return")
    with pytest.raises(SlitraDBError):
        db.credit_coils({coil["id"]: 1}, kind="job")
    assert db.remaining(coil["id"]) == 100.0


def test_credit_coils_is_all_or_nothing_when_one_coil_would_exceed_cap(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0), _one_coil(weight=100.0)])
    c1, c2 = db.coils(cid)
    db.debit(c1["id"], 50, kind="adjust")
    ledger_before = len(db.ledger())
    events_before = len(db.events(limit=1000))
    with pytest.raises(SlitraDBError, match="more than"):
        db.credit_coils({c1["id"]: 20, c2["id"]: 1}, kind="return")
    assert db.remaining(c1["id"]) == 50.0
    assert db.remaining(c2["id"]) == 100.0
    assert len(db.ledger()) == ledger_before
    assert len(db.events(limit=1000)) == events_before


def test_credit_coils_within_cap_succeeds(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0)])
    coil = db.coils(cid)[0]
    db.withdraw_coils({coil["id"]: 40}, kind="adjust")
    db.credit_coils({coil["id"]: 25}, kind="return")
    assert db.remaining(coil["id"]) == 85.0
    assert any(r["kind"] == "return" and r["kg"] == 25.0 for r in db.ledger(coil["id"]))


def test_withdraw_coils_is_all_or_nothing_when_one_coil_is_short(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0), _one_coil(weight=50.0)])
    c1, c2 = db.coils(cid)
    with pytest.raises(StockError):
        db.withdraw_coils({c1["id"]: 20, c2["id"]: 60}, kind="adjust")
    assert db.remaining(c1["id"]) == 100.0
    assert db.remaining(c2["id"]) == 50.0


def test_withdraw_coils_success_debits_every_coil(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0), _one_coil(weight=50.0)])
    c1, c2 = db.coils(cid)
    db.withdraw_coils({c1["id"]: 20, c2["id"]: 50}, kind="adjust")
    assert db.remaining(c1["id"]) == 80.0
    assert db.remaining(c2["id"]) == 0.0
    assert db.coils(cid, only_available=True) == [db.coils(cid)[0]]


# ============================================================ database: jobs and calculations
@pytest.mark.parametrize("bad", [0, -5, float("nan"), float("inf")])
def test_create_job_rejects_non_positive_or_non_finite_weights(db, bad):
    cid = db.add_consignment("HI", [_one_coil()])
    coil = db.coils(cid)[0]
    calc = db.save_calculation({"x": 1}, 3)
    with pytest.raises(SlitraDBError):
        db.create_job(calc, "Formula F1", {"a": 1}, {coil["id"]: bad})
    assert db.jobs() == []


def test_create_job_unknown_calculation_raises_slitra_error(db):
    cid = db.add_consignment("HI", [_one_coil()])
    coil = db.coils(cid)[0]
    with pytest.raises(SlitraDBError, match="unknown calculation"):
        db.create_job(999, "Formula F1", {"a": 1}, {coil["id"]: 10})


def test_save_calculation_rejects_nan_seconds_and_lowest_scrap(db):
    with pytest.raises(SlitraDBError):
        db.save_calculation({"x": 1}, 2, lowest_scrap_mm=float("nan"))
    with pytest.raises(SlitraDBError):
        db.save_calculation({"x": 1}, 2, seconds=float("inf"))


def test_next_job_code_ignores_malformed_and_uses_highest_numeric_suffix(db):
    year = datetime.now().year
    for code in ("JO-%d-ABC" % year, "JO-%d-0002" % year, "JO-%d-0010" % year, "JO-%d-xx-3" % year):
        db.db.execute(
            "INSERT INTO jobs(code,created_at,status,calc_id,formula,plan_json) VALUES(?,?,?,?,?,?)",
            (code, "2026-01-01T00:00:00", "cancelled", None, "F1", "{}"))
    assert db.next_job_code() == "JO-%d-0011" % year


def test_schema_creation_is_atomic_when_a_statement_fails(tmp_path, monkeypatch):
    broken = slitra_db.SCHEMA + "\nCREATE TABLE broken(;"
    monkeypatch.setattr(slitra_db, "SCHEMA", broken)
    path = tmp_path / "broken.db"
    with pytest.raises(sqlite3.Error):
        SlitraDB(str(path), auto_backup=False)
    gc.collect()
    con = sqlite3.connect(str(path))
    try:
        assert con.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 0
        assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        con.close()
    # With the real schema the same file is a valid empty database.
    monkeypatch.undo()
    ok = SlitraDB(str(path), auto_backup=False)
    try:
        assert ok.schema_version == slitra_db.SCHEMA_VERSION
        assert ok.db.execute("SELECT count(*) FROM meta").fetchone()[0] == 1
    finally:
        ok.close()


def test_no_delete_and_append_only_triggers_are_enforced(db):
    cid = db.add_consignment("HI", [_one_coil()])
    coil = db.coils(cid)[0]
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("DELETE FROM ledger")
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("UPDATE ledger SET kg=1 WHERE coil_id=?", (coil["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("DELETE FROM consignments")
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("UPDATE coils SET weight_kg=999 WHERE id=?", (coil["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("DELETE FROM events")


def test_log_is_atomic_with_add_consignment(db, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("log write failed")
    monkeypatch.setattr(db, "log", boom)
    with pytest.raises(RuntimeError):
        db.add_consignment("HI", [_one_coil()])
    assert db.consignments() == []
    assert db.db.execute("SELECT count(*) FROM coils").fetchone()[0] == 0
    assert db.db.execute("SELECT count(*) FROM ledger").fetchone()[0] == 0


def test_completed_job_debits_stock_once_and_locks_notes(db):
    cid = db.add_consignment("HI", [_one_coil(weight=100.0)])
    coil = db.coils(cid)[0]
    calc = db.save_calculation({"x": 1}, 1)
    job_id, code = db.create_job(calc, "Formula F1", {"a": 1}, {coil["id"]: 30})
    assert db.remaining(coil["id"]) == 100.0          # planning never debits
    db.complete_job(job_id)
    assert db.remaining(coil["id"]) == 70.0
    assert db.jobs()[0]["status"] == "done"
    with pytest.raises(SlitraDBError):
        db.complete_job(job_id)
    assert db.remaining(coil["id"]) == 70.0
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("UPDATE jobs SET notes='changed' WHERE id=?", (job_id,))
    with pytest.raises(sqlite3.IntegrityError):
        db.db.execute("UPDATE jobs SET status='planned' WHERE id=?", (job_id,))


def test_final_job_rolls_back_consignment_calculation_and_job_if_publish_fails(db):
    before_events = len(db.events(limit=1000))

    def failing_publish(_code, _codes):
        raise RuntimeError("PDF publish failed")

    with pytest.raises(RuntimeError, match="PDF publish failed"):
        db.create_final_job(
            inputs={"x": 1}, combos=3, lowest_scrap_mm=0.5, seconds=0.1,
            formula="Formula F1", plan={"a": 1},
            new_consignment=dict(name="NEW", material="HR", received_on="2026-01-01", coils=[_one_coil()]),
            publish=failing_publish,
        )
    assert db.find_consignment("NEW") is None
    assert db.calculations() == []
    assert db.jobs() == []
    assert db.db.execute("SELECT count(*) FROM coils").fetchone()[0] == 0
    assert len(db.events(limit=1000)) == before_events


def test_final_job_creates_new_consignment_calculation_and_job_atomically(db):
    published = []
    expected = db.next_job_code()
    job_id, code, cid, codes = db.create_final_job(
        inputs={"x": 1}, combos=3, lowest_scrap_mm=0.5, seconds=0.1,
        formula="Formula F1", plan={"a": 1},
        new_consignment=dict(name="NEW", material="HR", received_on="2026-01-01", coils=[_one_coil()]),
        expected_job_code=expected, publish=lambda c, cs: published.append((c, cs)),
    )
    assert code == expected == published[0][0]
    assert codes == published[0][1] == ["NEW-1"]
    assert db.find_consignment("NEW") == cid
    calc = db.calculations()[0]
    assert calc["selected_formula"] == "Formula F1"
    assert calc["consignment_id"] == cid
    job = db.jobs()[0]
    assert job["id"] == job_id and job["code"] == code and job["status"] == "planned"
    assert [c["code"] for c in job["coils"]] == ["NEW-1"]
    assert db.coils(cid)[0]["remaining_kg"] == 100.0


def test_final_job_on_existing_consignment_uses_given_coils(db):
    cid = db.add_consignment("OLD", [_one_coil(weight=100.0), _one_coil(weight=80.0)])
    coils = db.coils(cid)
    published = []
    job_id, code, out_cid, codes = db.create_final_job(
        inputs={"x": 1}, combos=1, lowest_scrap_mm=0.0, seconds=0.1,
        formula="Formula F2", plan={"a": 2}, consignment_id=cid,
        coil_kgs={coils[1]["id"]: 30.0},
        publish=lambda c, cs: published.append((c, cs)),
    )
    assert out_cid == cid and codes == published[0][1] == [coils[1]["code"]]
    assert db.jobs()[0]["id"] == job_id
    assert db.remaining(coils[1]["id"]) == 80.0            # still only planned
    other_cid = db.add_consignment("OTHER", [_one_coil()])
    with pytest.raises(SlitraDBError, match="does not belong"):
        db.create_final_job(
            inputs={"x": 1}, combos=1, lowest_scrap_mm=0.0, seconds=0.1,
            formula="Formula F1", plan={"a": 1}, consignment_id=other_cid,
            coil_kgs={coils[1]["id"]: 10.0},
        )


# ============================================================ database: backups and legacy recovery
def test_schema_v1_migrates_to_v2_without_losing_rows(db):
    cid = db.add_consignment("KEEP", [_one_coil(weight=123.456)])
    coil = db.coils(cid)[0]
    calc = db.save_calculation({"width": 1290}, 1)
    db.close()

    con = sqlite3.connect(db.path)
    con.execute("PRAGMA user_version=1")
    con.commit()
    con.close()

    reopened = SlitraDB(db.path, auto_backup=False)
    try:
        assert reopened.schema_version == slitra_db.SCHEMA_VERSION == 2
        assert reopened.find_consignment("KEEP") == cid
        assert reopened.remaining(coil["id"]) == pytest.approx(123.456)
        assert reopened.calculations()[0]["id"] == calc
    finally:
        reopened.close()


def test_recovery_restores_database_from_data_old_without_losing_rows(tmp_path):
    root = tmp_path / "Slitra"
    live_dir = root / "data"
    old_dir = root / "data_old_20261217_120000"
    live_dir.mkdir(parents=True)
    old_dir.mkdir()

    old = SlitraDB(str(old_dir / "slitra.db"), auto_backup=False)
    cid = old.add_consignment("RECOVER", [_one_coil(weight=321.0)])
    coil = old.coils(cid)[0]
    old.close()

    assert slitra_db.recover_from_legacy_data_folder(str(live_dir / "slitra.db")) is True

    recovered = SlitraDB(str(live_dir / "slitra.db"), auto_backup=False)
    try:
        assert recovered.find_consignment("RECOVER") == cid
        assert recovered.remaining(coil["id"]) == pytest.approx(321.0)
        assert (live_dir / "backups").is_dir()
    finally:
        recovered.close()


def test_recovery_never_replaces_a_live_database_with_data(tmp_path):
    root = tmp_path / "Slitra"
    live_dir = root / "data"
    old_dir = root / "data_old_20261217_120000"
    live_dir.mkdir(parents=True)
    old_dir.mkdir()

    live = SlitraDB(str(live_dir / "slitra.db"), auto_backup=False)
    live_id = live.add_consignment("LIVE", [_one_coil(weight=250.0)])
    live.close()

    old = SlitraDB(str(old_dir / "slitra.db"), auto_backup=False)
    old.add_consignment("OLD", [_one_coil(weight=100.0)])
    old.close()

    assert slitra_db.recover_from_legacy_data_folder(str(live_dir / "slitra.db")) is False

    reopened = SlitraDB(str(live_dir / "slitra.db"), auto_backup=False)
    try:
        assert reopened.find_consignment("LIVE") == live_id
        assert reopened.find_consignment("OLD") is None
    finally:
        reopened.close()


def test_failed_backup_leaves_no_partial_file(db, monkeypatch):
    monkeypatch.setattr(db, "integrity_check", lambda path=None: False)
    with pytest.raises(SlitraDBError, match="integrity"):
        db.backup_now("test")
    leftovers = [f for f in os.listdir(db.backup_dir) if f.endswith(".db")] if os.path.isdir(db.backup_dir) else []
    assert leftovers == []
    assert db.last_backup_age_hours() is None


def test_keep_backups_zero_still_keeps_the_newest_backup(tmp_path):
    database = SlitraDB(str(tmp_path / "keep.db"), auto_backup=False, keep_backups=0)
    try:
        for _ in range(3):
            database.backup_now("test")
        files = [f for f in os.listdir(database.backup_dir) if f.endswith(".db")]
        assert len(files) == 1
    finally:
        database.close()


# ============================================================ material math and PDF
def test_material_density_and_theoretical_length():
    assert set(material_calc.MATERIAL_DENSITY) == {"HR", "CR", "GI", "GL", "PPCR", "CRBA"}
    assert all(v == 7.85 for v in material_calc.MATERIAL_DENSITY.values())
    length = material_calc.theoretical_length(1000, 1000, 2, "HR")
    assert length == pytest.approx(1000 * 1000 / (1000 * 2 * 7.85))
    with pytest.raises(ValueError):
        material_calc.theoretical_length(1000, 0, 2, "HR")


def test_build_report_data_contains_knives_and_coil_codes():
    rd = reports.build_report_data(REPORT_SELECTED, REPORT_PARAMS, job_number="JO-2026-0042",
                                   order_phase="Final Job Order", coil_codes=["HR-1", "HR-2"],
                                   true_n=8, stopped_early=True)
    assert rd["job_number"] == "JO-2026-0042"
    assert rd["order_phase"] == "Final Job Order"
    assert rd["coil_codes"] == ["HR-1", "HR-2"]
    assert rd["knife_positions"] == knife_rows(REPORT_PARAMS["sizes"], REPORT_SELECTED["qs"], 0.5)
    assert rd["true_N"] == 8 and rd["stopped_early"] is True


def test_export_pdf_creates_a_valid_pdf_file(tmp_path):
    rd = reports.build_report_data(REPORT_SELECTED, REPORT_PARAMS, job_number="JO-2026-0042",
                                   order_phase="Final Job Order", coil_codes=["HR-1", "HR-2"])
    path = tmp_path / "job.pdf"
    assert reports.export_pdf(rd, str(path), version="4.2.1") is True
    data = path.read_bytes()
    assert data.startswith(b"%PDF") and data.rstrip().endswith(b"%%EOF")
    assert len(data) > 10000


def test_export_draft_pdf_without_job_number(tmp_path):
    rd = reports.build_report_data(REPORT_SELECTED, REPORT_PARAMS, order_phase="Initial Job Order",
                                   coil_codes=["HR-1", "HR-2"])
    path = tmp_path / "draft.pdf"
    reports.export_pdf(rd, str(path), version="4.2.1")
    assert path.exists() and path.stat().st_size > 10000


_POPPLER = bool(shutil.which("pdftotext") and shutil.which("pdfinfo"))
needs_poppler = pytest.mark.skipif(not _POPPLER, reason="Poppler pdftotext/pdfinfo not on PATH")


@pytest.fixture
def final_pdf(tmp_path):
    rd = reports.build_report_data(REPORT_SELECTED, REPORT_PARAMS, job_number="JO-2026-0042",
                                   order_phase="Final Job Order", coil_codes=["HR-1", "HR-2"])
    path = tmp_path / "final.pdf"
    reports.export_pdf(rd, str(path), version="4.2.1")
    return path


@needs_poppler
def test_pdf_passes_pdfinfo(final_pdf):
    out = subprocess.run(["pdfinfo", str(final_pdf)], capture_output=True, text=True, check=True)
    assert "Pages:" in out.stdout and "PDF version" in out.stdout


@needs_poppler
def test_pdf_text_contains_job_number_consignment_and_phase(final_pdf):
    out = subprocess.run(["pdftotext", "-layout", str(final_pdf), "-"], capture_output=True, text=True, check=True)
    text = out.stdout
    assert "JO-2026-0042" in text
    assert "HR-TEST" in text
    assert "final job order" in text.lower()


@needs_poppler
def test_pdf_text_contains_coil_codes_and_formula(final_pdf):
    out = subprocess.run(["pdftotext", "-layout", str(final_pdf), "-"], capture_output=True, text=True, check=True)
    text = out.stdout
    assert "HR-1" in text and "HR-2" in text
    assert "F1" in text


# ============================================================ results table model
@pytest.fixture
def model(qapp):
    from slitra_window import ResultsModel
    m = ResultsModel()
    rows = [(10.0, (1, 2)), (20.0, (2, 1)), (30.0, (1, 3)), (5.0, (3, 2)), (15.0, (2, 2))]
    m.load(100, [10, 20], rows)
    return m


def test_results_model_load_and_display(model):
    assert model.n == model.shown == 5
    assert model.visible is None
    assert model.plan_src(0) == (10.0, (1, 2))
    assert model.row_plan(0) == (10.0, (1, 2), 1)
    assert model.data(model.index(0, 0)) == "F1"
    assert model.data(model.index(0, 1)) == "1"
    assert model.data(model.index(0, 2)) == "2"


def test_results_model_filter_shows_only_matching_rows(model):
    assert model.apply_filter({"qty": [(2, None), (None, None)], "strips": (None, None), "scrap": (0, 25)}) == 3
    assert model.shown == 3
    assert model.visible == [1, 3, 4]
    assert model.order == [1, 3, 4]
    assert [model.data(model.index(r, 0)) for r in range(model.shown)] == ["F2", "F4", "F5"]


def test_results_model_clear_filter_restores_all_rows(model):
    model.apply_filter({"qty": [(None, None), (None, None)], "strips": (None, 3), "scrap": (None, None)})
    assert model.shown == 2
    assert model.clear_filter() == 5
    assert model.visible is None and model.shown == 5 and model.order == list(range(5))


def test_results_model_sort_unfiltered_by_quantity_desc(model):
    model.sort_by(1)                           # first click on a qty column: largest first
    assert model.shown == 5
    assert [model.qty[0][i] for i in model.order] == [3, 2, 2, 1, 1]


def test_results_model_sort_while_filtered_keeps_only_filtered_rows(model):
    # Regression for the filter + sort bug: sorting must not widen the table back to all rows.
    model.apply_filter({"qty": [(2, None), (None, None)], "strips": (None, None), "scrap": (0, 25)})
    assert model.shown == 3 and model.visible == [1, 3, 4]
    model.sort_by(1)
    assert model.shown == 3
    assert model.visible == [1, 3, 4]
    assert set(model.order) == {1, 3, 4}
    assert [model.qty[0][i] for i in model.order] == [3, 2, 2]
    # Click again: reverses inside the same filtered set.
    model.sort_by(1)
    assert model.shown == 3 and set(model.order) == {1, 3, 4}
    assert [model.qty[0][i] for i in model.order] == [2, 2, 3]


def test_results_model_sort_scrap_column_while_filtered(model):
    model.apply_filter({"qty": [(None, None), (None, None)], "strips": (None, None), "scrap": (None, 20)})
    assert set(model.order) == {0, 1, 3, 4}
    model.sort_by(4)                           # Scrap mm: least scrap first on first click
    assert model.shown == 4 and set(model.order) == {0, 1, 3, 4}
    assert [model.scrap[i] for i in model.order] == [5.0, 10.0, 15.0, 20.0]


def test_results_model_sort_formula_column_while_filtered(model):
    model.apply_filter({"qty": [(None, None), (None, None)], "strips": (None, None), "scrap": (None, 20)})
    model.sort_by(0)
    assert model.order == [0, 1, 3, 4]
    assert model.shown == 4
    model.sort_by(0)
    assert model.order == [4, 3, 1, 0]
    assert model.shown == 4


def test_results_model_clear_filter_resets_sort_state(model):
    model.apply_filter({"qty": [(None, None), (2, None)], "strips": (None, None), "scrap": (None, None)})
    model.sort_by(6)                           # Total strips
    assert model.sort_col == 6 and model.shown == 4
    model.clear_filter()
    assert model.sort_col is None and model.shown == 5 and model.order == list(range(5))


def test_results_view_selection_and_keys_clamp_to_shown_rows(qapp, model):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from slitra_window import ResultsView
    view = ResultsView()
    view.results = model
    view.setModel(model)
    model.apply_filter({"qty": [(2, None), (None, None)], "strips": (None, None), "scrap": (0, 25)})
    assert model.shown == 3
    view.select_row(99)
    assert view.currentIndex().row() == 2       # clamped to shown-1, not n-1 (4)
    view.select_row(-5)
    assert view.currentIndex().row() == 0
    view.select_row(0)
    view.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
    assert view.currentIndex().row() == 2
    view.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier))
    assert view.currentIndex().row() == 1


def test_results_model_pin_signal_stays_inside_visible_rows(qapp, model, monkeypatch):
    from PySide6.QtCore import QAbstractItemModel
    seen = []
    model.dataChanged.connect(lambda tl, br, *_: seen.append((tl.row(), br.row())))
    model.apply_filter({"qty": [(2, None), (None, None)], "strips": (None, None), "scrap": (0, 25)})
    model.set_pinned(1, True)
    assert seen and seen[-1] == (0, 2)          # shown-1, not n-1
    assert 1 in model.pinned
    model.sort_by(1)
    assert model.shown == 3 and 1 in model.pinned


