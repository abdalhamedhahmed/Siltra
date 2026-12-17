# -*- coding: utf-8 -*-
"""
slitra_db.py  --  the Slitra data layer ("the app never forgets").

One SQLite file holds everything: consignments and their coils, the stock ledger (credit / debit),
every calculation, every job order and the event log.  Python standard library only, no Qt.

Safety rules built into the database itself (not just into the screens):
  * Nothing is ever deleted.  Deleting rows from any table is blocked by triggers; use "archived" or an adjustment.
  * The ledger and the event log are append-only: rows can be neither changed nor deleted.
  * The identity of a coil (code, consignment, thickness, width, received weight) can never change.
  * A calculation's inputs can never change (only the formula chosen from it can be recorded).
  * Stock movements, job completion and consignment entry are all-or-nothing transactions.
  * WAL journal + synchronous=FULL: a power cut cannot corrupt the file or lose a committed entry.
  * Automatic backup: at most one per 24 hours, verified, the newest N kept, optional mirror folder (another drive).

Usage:
    db = SlitraDB(r"C:\\Slitra\\data\\slitra.db", mirror_dir=r"D:\\SlitraBackup")
    cid = db.add_consignment("HI", [dict(thickness_mm=2.0, width_mm=1260, weight_kg=10050), ...])   # HI-1, HI-2, ...
"""
import json
import math
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

SCHEMA_VERSION = 2


class SlitraDBError(Exception):
    pass


class StockError(SlitraDBError):
    """Not enough stock on a coil for a debit."""


class DuplicateName(SlitraDBError):
    """A consignment with this name already exists."""


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _table_count(con, table):
    try:
        return con.execute("SELECT count(*) FROM %s" % table).fetchone()[0]
    except sqlite3.Error:
        return 0


def _database_data_score(path):
    """Return (integrity_ok, total user-data rows) for a candidate SQLite database."""
    if not os.path.isfile(path):
        return False, 0
    con = None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True, timeout=3)
        row = con.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            return False, 0
        score = 0
        for table in ("consignments", "coils", "calculations", "jobs", "job_coils", "ledger", "events"):
            score += _table_count(con, table)
        return True, score
    except sqlite3.Error:
        return False, 0
    finally:
        if con is not None:
            con.close()


def recover_from_legacy_data_folder(db_path):
    """Recover a database accidentally moved to a data_old_* folder.

    This does not delete or rename either folder, and never replaces a live database
    that already contains user data.
    """
    db_path = os.path.abspath(db_path)
    data_dir = os.path.dirname(db_path)
    data_root = os.path.dirname(data_dir)

    if os.path.basename(data_dir).lower() != "data" or not os.path.isdir(data_root):
        return False

    live_ok, live_score = _database_data_score(db_path)
    if live_ok and live_score > 0:
        return False

    candidates = []
    try:
        names = os.listdir(data_root)
    except OSError:
        return False

    for name in names:
        if not name.lower().startswith("data_old_"):
            continue
        candidate = os.path.join(data_root, name, "slitra.db")
        ok, score = _database_data_score(candidate)
        if ok and score > 0:
            candidates.append((os.path.getmtime(candidate), score, candidate))

    if not candidates:
        return False

    candidates.sort(reverse=True)
    _mtime, _score, candidate = candidates[0]
    os.makedirs(data_dir, exist_ok=True)

    backup_dir = os.path.join(data_dir, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    if os.path.isfile(db_path):
        empty_backup = os.path.join(backup_dir, "pre_recovery_empty_%s.db" % stamp)
        shutil.copy2(db_path, empty_backup)

    temp_path = os.path.join(data_dir, ".slitra_recovery_%s.db" % stamp)
    source = destination = None
    try:
        source = sqlite3.connect("file:%s?mode=ro" % candidate.replace("\\", "/"), uri=True, timeout=10)
        destination = sqlite3.connect(temp_path, timeout=10)
        source.backup(destination)
        destination.close()
        destination = None
        source.close()
        source = None

        ok, score = _database_data_score(temp_path)
        if not ok or score <= 0:
            raise SlitraDBError("recovered database failed integrity or data verification")
        os.replace(temp_path, db_path)
        return True
    except BaseException:
        try:
            if os.path.isfile(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        raise
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()


def _r3(x):
    """Round a finite number to 3 decimals; reject NaN/inf/text instead of poisoning SQLite."""
    try:
        value = float(x)
    except (TypeError, ValueError):
        raise SlitraDBError("not a number: %r" % (x,))
    if not math.isfinite(value):
        raise SlitraDBError("number must be finite: %r" % (x,))
    return round(value + 0.0, 3)


SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE consignments(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    supplier TEXT NOT NULL DEFAULT '',
    material TEXT NOT NULL DEFAULT '',
    received_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE coils(
    id INTEGER PRIMARY KEY,
    consignment_id INTEGER NOT NULL REFERENCES consignments(id),
    seq INTEGER NOT NULL,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
    thickness_mm REAL NOT NULL,
    width_mm REAL NOT NULL,
    weight_kg REAL NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(consignment_id, seq)
);

CREATE TABLE calculations(
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    combos INTEGER NOT NULL,
    lowest_scrap_mm REAL,
    seconds REAL,
    consignment_id INTEGER REFERENCES consignments(id),
    selected_formula TEXT,
    selected_json TEXT
);

CREATE TABLE jobs(
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('planned','done','cancelled')),
    calc_id INTEGER REFERENCES calculations(id),
    formula TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    done_at TEXT
);

CREATE TABLE job_coils(
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    coil_id INTEGER NOT NULL REFERENCES coils(id),
    kg REAL NOT NULL CHECK(kg > 0),
    PRIMARY KEY(job_id, coil_id)
);

CREATE TABLE ledger(
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    coil_id INTEGER NOT NULL REFERENCES coils(id),
    kind TEXT NOT NULL CHECK(kind IN ('receipt','job','adjust','return')),
    kg REAL NOT NULL CHECK(kg <> 0),
    job_id INTEGER REFERENCES jobs(id),
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ledger_coil ON ledger(coil_id);

CREATE TABLE events(
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX events_kind ON events(kind);

-- nothing is ever deleted
CREATE TRIGGER no_delete_consignments BEFORE DELETE ON consignments BEGIN SELECT RAISE(ABORT, 'nothing is ever deleted: archive it'); END;
CREATE TRIGGER no_delete_coils        BEFORE DELETE ON coils        BEGIN SELECT RAISE(ABORT, 'nothing is ever deleted'); END;
CREATE TRIGGER no_delete_calculations BEFORE DELETE ON calculations BEGIN SELECT RAISE(ABORT, 'nothing is ever deleted'); END;
CREATE TRIGGER no_delete_jobs         BEFORE DELETE ON jobs         BEGIN SELECT RAISE(ABORT, 'nothing is ever deleted: cancel it'); END;
CREATE TRIGGER no_delete_job_coils    BEFORE DELETE ON job_coils    BEGIN SELECT RAISE(ABORT, 'nothing is ever deleted'); END;
CREATE TRIGGER no_delete_ledger       BEFORE DELETE ON ledger       BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
CREATE TRIGGER no_delete_events       BEFORE DELETE ON events       BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;

-- append-only
CREATE TRIGGER no_update_ledger BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
CREATE TRIGGER no_update_events BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;
CREATE TRIGGER no_update_job_coils BEFORE UPDATE ON job_coils BEGIN SELECT RAISE(ABORT, 'job coils cannot change'); END;

-- identities never change
CREATE TRIGGER coil_identity BEFORE UPDATE ON coils
WHEN NEW.consignment_id IS NOT OLD.consignment_id OR NEW.seq IS NOT OLD.seq OR NEW.code IS NOT OLD.code
  OR NEW.thickness_mm IS NOT OLD.thickness_mm OR NEW.width_mm IS NOT OLD.width_mm
  OR NEW.weight_kg IS NOT OLD.weight_kg OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'a coil''s identity never changes: use an adjustment'); END;

CREATE TRIGGER consignment_identity BEFORE UPDATE ON consignments
WHEN NEW.name IS NOT OLD.name OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'a consignment name never changes'); END;

CREATE TRIGGER calc_inputs_fixed BEFORE UPDATE ON calculations
WHEN NEW.ts IS NOT OLD.ts OR NEW.inputs_json IS NOT OLD.inputs_json OR NEW.combos IS NOT OLD.combos
  OR NEW.lowest_scrap_mm IS NOT OLD.lowest_scrap_mm OR NEW.seconds IS NOT OLD.seconds
  OR NEW.consignment_id IS NOT OLD.consignment_id
BEGIN SELECT RAISE(ABORT, 'a calculation''s inputs never change'); END;

CREATE TRIGGER job_fixed BEFORE UPDATE ON jobs
WHEN NEW.code IS NOT OLD.code OR NEW.created_at IS NOT OLD.created_at OR NEW.calc_id IS NOT OLD.calc_id
  OR NEW.formula IS NOT OLD.formula OR NEW.plan_json IS NOT OLD.plan_json
  OR (OLD.status <> 'planned' AND (NEW.status IS NOT OLD.status OR NEW.notes IS NOT OLD.notes
                                   OR NEW.done_at IS NOT OLD.done_at))
BEGIN SELECT RAISE(ABORT, 'a job can only go from planned to done or cancelled'); END;
"""


class SlitraDB:
    def __init__(self, path, auto_backup=True, backup_dir=None, mirror_dir=None, keep_backups=30):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.backup_dir = backup_dir or os.path.join(os.path.dirname(self.path), "backups")
        self.mirror_dir = mirror_dir
        self.keep_backups = keep_backups

        # Compatibility recovery for the 4.2.0 installer bug. It checks for a real old database,
        # verifies integrity and does not replace a live database that already contains data.
        recover_from_legacy_data_folder(self.path)

        self.db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=10000")
        try:
            self._migrate()
        except BaseException:
            self.db.close()
            raise
        self._auto = auto_backup
        if auto_backup:
            self._auto_backup()

    # ------------------------------------------------------------------ plumbing
    def _migrate(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            existing = self.db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            if existing:
                raise SlitraDBError("this file is not an empty or Slitra database")
            # Schema, meta row and user_version are committed together: a crash can never leave
            # tables behind with user_version=0 (which used to make the next start refuse the file).
            script = (
                "BEGIN IMMEDIATE;\n" + SCHEMA +
                "\nINSERT INTO meta VALUES('created_at', '%s');\n" % _now().replace("'", "''") +
                "PRAGMA user_version=%d;\nCOMMIT;" % SCHEMA_VERSION
            )
            try:
                self.db.executescript(script)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            self.log("db", "database created (schema %d)" % SCHEMA_VERSION)
        elif version > SCHEMA_VERSION:
            raise SlitraDBError("this database is newer (%d) than this program (%d)" % (version, SCHEMA_VERSION))

        # Transactional, forward-only schema migration framework. Add a method such as
        # _migrate_1_to_2(db) for future releases; it may add tables/columns and backfill rows,
        # but it must never recreate or clear the live database.
        elif version < SCHEMA_VERSION:
            try:
                self.db.execute("BEGIN IMMEDIATE")

                if version < 2:
                    # v1 -> v2 is the safe 4.2.1 compatibility repair. There is no schema
                    # structural change, but existing databases are marked through the same
                    # transaction framework used by future migrations.
                    pass

                self.db.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
                self.db.execute("COMMIT")
                self.log("db", "database migrated from schema %d to %d" % (version, SCHEMA_VERSION))
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    @property
    def schema_version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    @contextmanager
    def _tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def close(self):
        if self._auto:
            try:
                self._auto_backup()
            except Exception:
                pass
        self.db.close()

    # ------------------------------------------------------------------ backups
    def integrity_check(self, path=None):
        con = self.db if path is None else sqlite3.connect(path)
        try:
            return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            if path is not None:
                con.close()

    def backup_now(self, reason="manual"):
        """Copy the whole database with SQLite's online backup, verify it, prune old ones, mirror it."""
        os.makedirs(self.backup_dir, exist_ok=True)
        name = "slitra_%s_%s.db" % (datetime.now().strftime("%Y%m%d_%H%M%S"), reason)
        dest = os.path.join(self.backup_dir, name)
        n = 1
        while os.path.exists(dest):
            n += 1
            dest = os.path.join(self.backup_dir, name.replace(".db", "_%d.db" % n))
        target = sqlite3.connect(dest)
        ok = False
        try:
            try:
                self.db.backup(target)
            finally:
                target.close()
            if not self.integrity_check(dest):
                raise SlitraDBError("the backup failed its integrity check and was discarded")
            ok = True
        finally:
            if not ok:
                # Never leave a partial/unverified file behind: last_backup_age_hours() would
                # count it as a fresh backup and suppress auto-backups for 24 hours.
                try:
                    os.remove(dest)
                except OSError:
                    pass
        if self.mirror_dir:
            try:
                os.makedirs(self.mirror_dir, exist_ok=True)
                shutil.copy2(dest, os.path.join(self.mirror_dir, os.path.basename(dest)))
            except OSError as e:
                self.log("backup", "could not copy the backup to the mirror folder: %s" % e, level="warning")
        files = sorted(f for f in os.listdir(self.backup_dir) if f.startswith("slitra_") and f.endswith(".db"))
        keep = max(1, int(self.keep_backups))            # always keep at least the backup just written
        for old in files[:-keep]:
            os.remove(os.path.join(self.backup_dir, old))
        self.log("backup", "backup written: %s" % os.path.basename(dest), {"reason": reason})
        return dest

    def last_backup_age_hours(self):
        if not os.path.isdir(self.backup_dir):
            return None
        files = [os.path.join(self.backup_dir, f) for f in os.listdir(self.backup_dir) if f.startswith("slitra_")]
        if not files:
            return None
        return (time.time() - max(os.path.getmtime(f) for f in files)) / 3600.0

    def _auto_backup(self):
        age = self.last_backup_age_hours()
        if age is None or age >= 24:
            self.backup_now("auto")

    # ------------------------------------------------------------------ consignments and coils
    @staticmethod
    def _check_coil(c):
        for k in ("thickness_mm", "width_mm", "weight_kg"):
            try:
                value = float(c[k])
            except (KeyError, TypeError, ValueError):
                raise SlitraDBError("every coil needs a thickness, a width and a weight above 0 (%s)" % k)
            if not math.isfinite(value) or value <= 0:
                raise SlitraDBError("every coil needs a thickness, a width and a weight above 0 (%s)" % k)

    def add_consignment(self, name, coils, supplier="", material="", received_on="", notes=""):
        """New consignment with its coils NAME-1, NAME-2, ...; every coil is credited to stock. One transaction."""
        name = (name or "").strip()
        if not name:
            raise SlitraDBError("the consignment needs a name")
        if not coils:
            raise SlitraDBError("a consignment needs at least one coil")
        for c in coils:
            self._check_coil(c)
        with self._tx():
            try:
                cur = self.db.execute(
                    "INSERT INTO consignments(name,supplier,material,received_on,notes,created_at) VALUES(?,?,?,?,?,?)",
                    (name, supplier, material, received_on, notes, _now()))
            except sqlite3.IntegrityError:
                raise DuplicateName("a consignment named '%s' already exists" % name)
            cid = cur.lastrowid
            self._insert_coils(cid, name, 0, coils)
            self.log("inventory", "consignment %s received with %d coils" % (name, len(coils)), {"consignment": name})
        return cid

    def add_coils(self, consignment_id, coils):
        """More coils for an existing consignment (credit). Numbering continues. Returns the new codes."""
        for c in coils:
            self._check_coil(c)
        row = self.db.execute("SELECT name FROM consignments WHERE id=?", (consignment_id,)).fetchone()
        if row is None:
            raise SlitraDBError("unknown consignment")
        with self._tx():
            last = self.db.execute("SELECT COALESCE(MAX(seq),0) FROM coils WHERE consignment_id=?", (consignment_id,)).fetchone()[0]
            codes = self._insert_coils(consignment_id, row["name"], last, coils)
            self.log("inventory", "%d coils added to %s" % (len(codes), row["name"]), {"codes": codes})
        return codes

    def _insert_coils(self, cid, name, last_seq, coils):
        codes, ts = [], _now()
        for i, c in enumerate(coils, start=1):
            seq = last_seq + i
            code = "%s-%d" % (name, seq)
            cur = self.db.execute(
                "INSERT INTO coils(consignment_id,seq,code,thickness_mm,width_mm,weight_kg,notes,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (cid, seq, code, float(c["thickness_mm"]), float(c["width_mm"]), _r3(c["weight_kg"]), c.get("notes", ""), ts))
            self.db.execute("INSERT INTO ledger(ts,coil_id,kind,kg,note) VALUES(?,?,?,?,?)",
                            (ts, cur.lastrowid, "receipt", _r3(c["weight_kg"]), "received with %s" % name))
            codes.append(code)
        return codes

    def consignments(self, include_archived=False):
        q = """
        SELECT g.id, g.name, g.supplier, g.material, g.received_on, g.notes, g.archived,
               COUNT(c.id) AS coils,
               COALESCE(SUM(c.weight_kg),0) AS received_kg,
               COALESCE(SUM(s.kg),0) AS remaining_kg,
               COALESCE(SUM(CASE WHEN s.kg > 0.0005 THEN 1 ELSE 0 END),0) AS remaining_coils
        FROM consignments g
        LEFT JOIN coils c ON c.consignment_id = g.id
        LEFT JOIN (SELECT coil_id, SUM(kg) AS kg FROM ledger GROUP BY coil_id) s ON s.coil_id = c.id
        %s GROUP BY g.id ORDER BY g.id DESC""" % ("" if include_archived else "WHERE g.archived = 0")
        out = []
        for r in self.db.execute(q):
            d = dict(r)
            d["received_kg"] = _r3(d["received_kg"])
            d["remaining_kg"] = _r3(d["remaining_kg"])
            d["avg_received_kg"] = _r3(d["received_kg"] / d["coils"]) if d["coils"] else 0.0       # the average, kept separate
            d["avg_remaining_kg"] = _r3(d["remaining_kg"] / d["remaining_coils"]) if d["remaining_coils"] else 0.0
            out.append(d)
        return out

    def coils(self, consignment_id, only_available=False):
        q = """SELECT c.id, c.code, c.seq, c.thickness_mm, c.width_mm, c.weight_kg, c.notes,
                      COALESCE((SELECT SUM(kg) FROM ledger WHERE coil_id=c.id),0) AS remaining_kg
               FROM coils c WHERE c.consignment_id=? ORDER BY c.seq"""
        rows = [dict(r) for r in self.db.execute(q, (consignment_id,))]
        for r in rows:
            r["remaining_kg"] = _r3(r["remaining_kg"])
        return [r for r in rows if r["remaining_kg"] > 0.0005] if only_available else rows

    def coil_by_code(self, code):
        r = self.db.execute("SELECT id FROM coils WHERE code=?", (code,)).fetchone()
        return None if r is None else r["id"]

    def find_consignment(self, name):
        """Id of the consignment with this name (case-insensitive), or None."""
        r = self.db.execute("SELECT id FROM consignments WHERE name=?", ((name or "").strip(),)).fetchone()
        return None if r is None else r["id"]

    def planned_jobs_for_coils(self, coil_ids):
        """{coil_id: job code} for coils that sit in a job that is still 'planned' (not done / cancelled)."""
        ids = list(coil_ids)
        if not ids:
            return {}
        q = ("SELECT jc.coil_id, j.code FROM job_coils jc JOIN jobs j ON j.id = jc.job_id "
             "WHERE j.status='planned' AND jc.coil_id IN (%s) ORDER BY j.id" % ",".join("?" * len(ids)))
        return {r["coil_id"]: r["code"] for r in self.db.execute(q, ids)}

    def remaining(self, coil_id):
        return _r3(self.db.execute("SELECT COALESCE(SUM(kg),0) FROM ledger WHERE coil_id=?", (coil_id,)).fetchone()[0])

    def stock_status(self):
        """Return all coils with remaining stock, grouped by consignment.
        Each entry: code, consignment, thickness_mm, width_mm, weight_kg, remaining_kg, status.
        status is 'full', 'low', or 'empty' based on remaining weight ratio."""
        rows = self.db.execute(
            "SELECT c.id, c.code, g.name as consignment, c.thickness_mm, c.width_mm, c.weight_kg"
            " FROM coils c JOIN consignments g ON g.id=c.consignment_id"
            " ORDER BY g.name, c.seq"
        ).fetchall()
        out = []
        for r in rows:
            remaining = self.remaining(r["id"])
            ratio = remaining / r["weight_kg"] if r["weight_kg"] > 0 else 0
            if remaining <= 0.001:
                status = "empty"
            elif ratio <= 0.10:
                status = "low"
            else:
                status = "full"
            out.append({
                "id": r["id"],
                "code": r["code"],
                "consignment": r["consignment"],
                "thickness_mm": r["thickness_mm"],
                "width_mm": r["width_mm"],
                "weight_kg": r["weight_kg"],
                "remaining_kg": remaining,
                "status": status,
            })
        return out

    def stock_rows(self, include_archived=False):
        """One row per coil for the Inventory screens: received / remaining kg, reserved kg (planned jobs, not yet
        taken out of stock) and the codes of those jobs. Archived consignments are left out unless asked for."""
        q = """SELECT c.id, c.code, c.seq, c.consignment_id, g.name AS consignment, g.material, g.supplier,
                      g.received_on, g.archived, c.thickness_mm, c.width_mm, c.weight_kg, c.notes,
                      COALESCE(s.kg, 0) AS remaining_kg
               FROM coils c JOIN consignments g ON g.id = c.consignment_id
               LEFT JOIN (SELECT coil_id, SUM(kg) AS kg FROM ledger GROUP BY coil_id) s ON s.coil_id = c.id
               %s ORDER BY g.id DESC, c.seq""" % ("" if include_archived else "WHERE g.archived = 0")
        planned = {}
        for r in self.db.execute("SELECT jc.coil_id, j.code, jc.kg FROM job_coils jc JOIN jobs j ON j.id = jc.job_id "
                                 "WHERE j.status = 'planned' ORDER BY j.id"):
            planned.setdefault(r["coil_id"], []).append((r["code"], r["kg"]))
        out = []
        for r in self.db.execute(q):
            d = dict(r)
            d["remaining_kg"] = _r3(d["remaining_kg"])
            jobs = planned.get(d["id"], [])
            d["reserved_kg"] = _r3(sum(kg for _c, kg in jobs))
            d["planned_jobs"] = ", ".join(code for code, _kg in jobs)
            out.append(d)
        return out

    CREDIT_KINDS = ("return", "adjust")
    DEBIT_KINDS = ("job", "adjust")

    def credit_coils(self, coil_kgs, note="", kind="return"):
        """Put stock back on several coils at once (coil_id -> kg), all or nothing. A coil can never hold more than
        the weight it was received with."""
        if kind not in self.CREDIT_KINDS:
            raise SlitraDBError("unknown credit kind: %r" % (kind,))
        items = [(cid, _r3(kg)) for cid, kg in coil_kgs.items()]
        if not items:
            raise SlitraDBError("nothing to return")
        for _cid, kg in items:
            if kg <= 0:
                raise SlitraDBError("a return must be above 0 kg")
        with self._tx():
            for cid, kg in items:
                self._credit_inside(cid, kg, note, kind, None)
            self.log("inventory", "credit of %d coil(s): %.3f kg" % (len(items), sum(k for _c, k in items)), {"note": note})

    def archive_consignment(self, consignment_id, archived=True):
        with self._tx():
            self.db.execute("UPDATE consignments SET archived=? WHERE id=?", (1 if archived else 0, consignment_id))
            self.log("inventory", "consignment %d %s" % (consignment_id, "archived" if archived else "restored"))

    def next_consignment_code(self, material):
        """Return next available consignment name for material.
        Format: {MATERIAL}-{YY}{MM}{DD}-{SEQ}
        Example: HR-261116-001, CR-261116-002
        This gives: material type, date, and sequence — sortable, unique, informative.
        """
        base = (material or "").strip().upper()
        if not base:
            return "UNKNOWN"
        today = datetime.now().strftime("%y%m%d")  # YYMMDD
        prefix = f"{base}-{today}"
        # highest numeric suffix among the names that follow the pattern (a hand-typed name like
        # "HR-261121-ABC" is ignored), then +1; never hand out a name that already exists
        rows = self.db.execute("SELECT name FROM consignments WHERE name LIKE ?", (prefix + "-%",)).fetchall()
        nums = [int(r["name"][len(prefix) + 1:]) for r in rows if r["name"][len(prefix) + 1:].isdigit()]
        seq = max(nums) + 1 if nums else 1
        while self.find_consignment("%s-%03d" % (prefix, seq)) is not None:
            seq += 1
        return "%s-%03d" % (prefix, seq)

    def recent_consignments(self, limit=10):
        """Return list of recent consignment names (most recent first)."""
        rows = self.db.execute(
            "SELECT name FROM consignments ORDER BY id DESC LIMIT ?",
            (limit,)
        ).fetchall()
        return [r["name"] for r in rows]

    # ------------------------------------------------------------------ stock movements
    def credit(self, coil_id, kg, note="", kind="adjust", job_id=None):
        if kind not in self.CREDIT_KINDS:
            raise SlitraDBError("unknown credit kind: %r" % (kind,))
        kg = _r3(kg)
        if kg <= 0:
            raise SlitraDBError("a credit must be above 0 kg")
        with self._tx():
            self._credit_inside(coil_id, kg, note, kind, job_id)
            self.log("inventory", "credit %.3f kg to coil %d" % (kg, coil_id), {"note": note})

    def debit(self, coil_id, kg, note="", kind="adjust", job_id=None):
        if kind not in self.DEBIT_KINDS:
            raise SlitraDBError("unknown debit kind: %r" % (kind,))
        kg = _r3(kg)
        if kg <= 0:
            raise SlitraDBError("a debit must be above 0 kg")
        with self._tx():
            self._require_coil(coil_id)
            self._debit_inside(coil_id, kg, note, kind, job_id)
            self.log("inventory", "debit %.3f kg from coil %d" % (kg, coil_id), {"note": note})

    def withdraw_coils(self, coil_kgs, note="", kind="adjust"):
        """Take stock out of several coils at once (coil_id -> kg), all or nothing."""
        if kind not in self.DEBIT_KINDS:
            raise SlitraDBError("unknown withdrawal kind: %r" % (kind,))
        items = [(cid, _r3(kg)) for cid, kg in coil_kgs.items()]
        if not items:
            raise SlitraDBError("nothing to withdraw")
        for _cid, kg in items:
            if kg <= 0:
                raise SlitraDBError("a withdrawal must be above 0 kg")
        with self._tx():
            for cid, kg in items:
                self._require_coil(cid)
                self._debit_inside(cid, kg, note, kind, None)
            self.log("inventory", "withdrawal of %d coil(s): %.3f kg" % (len(items), sum(k for _c, k in items)), {"note": note})

    def _require_coil(self, coil_id):
        if self.db.execute("SELECT 1 FROM coils WHERE id=?", (coil_id,)).fetchone() is None:
            raise SlitraDBError("unknown coil")

    def _credit_inside(self, coil_id, kg, note, kind, job_id):
        """Single guarded credit path: no coil may ever exceed the weight it was received with."""
        if kind not in self.CREDIT_KINDS:
            raise SlitraDBError("unknown credit kind: %r" % (kind,))
        self._require_coil(coil_id)
        row = self.db.execute("SELECT code, weight_kg FROM coils WHERE id=?", (coil_id,)).fetchone()
        if self.remaining(coil_id) + kg > row["weight_kg"] + 0.0005:
            raise SlitraDBError("%s would hold more than the %.3f kg it was received with" % (row["code"], row["weight_kg"]))
        self.db.execute("INSERT INTO ledger(ts,coil_id,kind,kg,job_id,note) VALUES(?,?,?,?,?,?)",
                        (_now(), coil_id, kind, kg, job_id, note))

    def _debit_inside(self, coil_id, kg, note, kind, job_id):
        if kind not in self.DEBIT_KINDS:
            raise SlitraDBError("unknown debit kind: %r" % (kind,))
        left = self.remaining(coil_id)
        if kg > left + 0.0005:
            code = self.db.execute("SELECT code FROM coils WHERE id=?", (coil_id,)).fetchone()["code"]
            raise StockError("%s has only %.3f kg left, %.3f kg were asked" % (code, left, kg))
        self.db.execute("INSERT INTO ledger(ts,coil_id,kind,kg,job_id,note) VALUES(?,?,?,?,?,?)",
                        (_now(), coil_id, kind, -kg, job_id, note))

    def ledger(self, coil_id=None, consignment_id=None, limit=None):
        q = ("SELECT l.id, l.ts, c.code, l.kind, l.kg, l.job_id, l.note FROM ledger l JOIN coils c ON c.id=l.coil_id "
             "WHERE 1=1")
        args = []
        if coil_id is not None:
            q += " AND l.coil_id=?"
            args.append(coil_id)
        if consignment_id is not None:
            q += " AND c.consignment_id=?"
            args.append(consignment_id)
        q += " ORDER BY l.id DESC" + (" LIMIT %d" % int(limit) if limit else "")
        return [dict(r) for r in self.db.execute(q, args)]

    # ------------------------------------------------------------------ calculations (every one is kept)
    @staticmethod
    def _json_text(value, label):
        try:
            return json.dumps(value, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError) as e:
            raise SlitraDBError("%s is not valid JSON: %s" % (label, e))

    def _insert_calculation_inside(self, inputs, combos, lowest_scrap_mm, seconds, consignment_id):
        try:
            combos = int(combos)
        except (TypeError, ValueError):
            raise SlitraDBError("combos must be a whole number")
        if combos < 0:
            raise SlitraDBError("combos cannot be negative")
        lowest = None if lowest_scrap_mm is None else _r3(lowest_scrap_mm)
        secs = None
        if seconds is not None:
            try:
                secs = float(seconds)
            except (TypeError, ValueError):
                raise SlitraDBError("seconds must be a number")
            if not math.isfinite(secs) or secs < 0:
                raise SlitraDBError("seconds must be a finite number >= 0")
        cur = self.db.execute(
            "INSERT INTO calculations(ts,inputs_json,combos,lowest_scrap_mm,seconds,consignment_id) VALUES(?,?,?,?,?,?)",
            (_now(), self._json_text(inputs, "inputs"), combos, lowest, secs, consignment_id))
        self.log("calculation", "calculation %d: %s combinations" % (cur.lastrowid, "{:,}".format(combos)), {"calc": cur.lastrowid})
        return cur.lastrowid

    def save_calculation(self, inputs, combos, lowest_scrap_mm=None, seconds=None, consignment_id=None):
        with self._tx():
            return self._insert_calculation_inside(inputs, combos, lowest_scrap_mm, seconds, consignment_id)

    def set_selected_formula(self, calc_id, formula, plan):
        with self._tx():
            cur = self.db.execute("UPDATE calculations SET selected_formula=?, selected_json=? WHERE id=?",
                                  (formula, self._json_text(plan, "plan"), calc_id))
            if cur.rowcount != 1:
                raise SlitraDBError("unknown calculation")

    def calculations(self, limit=50, search=""):
        q = "SELECT * FROM calculations"
        args = []
        if search:
            q += " WHERE inputs_json LIKE ? OR selected_formula LIKE ?"
            args += ["%" + search + "%"] * 2
        q += " ORDER BY id DESC LIMIT %d" % int(limit)
        out = []
        for r in self.db.execute(q, args):
            d = dict(r)
            d["inputs"] = json.loads(d.pop("inputs_json"))
            d["selected"] = json.loads(d["selected_json"]) if d.get("selected_json") else None
            out.append(d)
        return out

    # ------------------------------------------------------------------ job orders
    def next_job_code(self):
        """The next job number (JO-YYYY-NNNN) without creating anything. Hand-typed non-numeric
        codes that happen to match JO-YYYY-* are ignored instead of breaking job creation."""
        year = datetime.now().year
        rows = self.db.execute("SELECT code FROM jobs WHERE code LIKE ?", ("JO-%d-%%" % year,)).fetchall()
        nums = []
        for row in rows:
            suffix = row["code"].rsplit("-", 1)[1]
            if suffix.isdigit():
                nums.append(int(suffix))
        return "JO-%d-%04d" % (year, max(nums, default=0) + 1)

    @staticmethod
    def _coil_kg_items(coil_kgs):
        if not coil_kgs or not isinstance(coil_kgs, dict):
            raise SlitraDBError("a job needs at least one coil")
        items = []
        for coil_id, kg in coil_kgs.items():
            value = _r3(kg)
            if value <= 0:
                raise SlitraDBError("job coil weights must be above 0 kg")
            items.append((coil_id, value))
        return items

    def _plan_text(self, formula, plan):
        if not isinstance(formula, str) or not formula.strip():
            raise SlitraDBError("a job needs a formula name")
        return self._json_text(plan, "plan")

    def create_job(self, calc_id, formula, plan, coil_kgs, notes=""):
        """A planned job order: the chosen formula and the coils (id -> kg) it will use. Stock is NOT touched yet."""
        items = self._coil_kg_items(coil_kgs)
        plan_json = self._plan_text(formula, plan)
        with self._tx():
            if self.db.execute("SELECT 1 FROM calculations WHERE id=?", (calc_id,)).fetchone() is None:
                raise SlitraDBError("unknown calculation")
            code = self.next_job_code()
            cur = self.db.execute(
                "INSERT INTO jobs(code,created_at,status,calc_id,formula,plan_json,notes) VALUES(?,?,?,?,?,?,?)",
                (code, _now(), "planned", calc_id, formula, plan_json, notes))
            jid = cur.lastrowid
            for coil_id, kg in items:
                self._require_coil(coil_id)
                self.db.execute("INSERT INTO job_coils(job_id,coil_id,kg) VALUES(?,?,?)", (jid, coil_id, kg))
            self.log("job", "job %s planned with formula %s" % (code, formula), {"job": code})
        return jid, code

    def create_final_job(self, *, inputs, combos, lowest_scrap_mm, seconds, formula, plan,
                         coil_kgs=None, notes="", consignment_id=None, new_consignment=None,
                         expected_job_code=None, publish=None):
        """Create the consignment (if new), calculation, planned job, selected formula and their logs
        in ONE transaction. ``publish(job_code, coil_codes)`` runs inside that transaction, just
        before COMMIT: if it raises (for example PDF export fails), every database write is rolled
        back. Returns ``(job_id, job_code, consignment_id, coil_codes)``.

        * existing consignment: pass ``consignment_id`` and ``coil_kgs={coil_id: kg}``.
        * new consignment: pass ``new_consignment=dict(name=..., coils=[...], supplier=..., material=...,
          received_on=..., notes=...)``; all of its coils are used.
        """
        plan_json = self._plan_text(formula, plan)
        existing_items = None
        if new_consignment is None:
            if consignment_id is None:
                raise SlitraDBError("a final job needs a consignment")
            existing_items = self._coil_kg_items(coil_kgs)
        else:
            name = (new_consignment.get("name") or "").strip()
            coils = new_consignment.get("coils") or []
            if not name:
                raise SlitraDBError("the consignment needs a name")
            if not coils:
                raise SlitraDBError("a consignment needs at least one coil")
            for c in coils:
                self._check_coil(c)

        with self._tx():
            if new_consignment is not None:
                try:
                    cur = self.db.execute(
                        "INSERT INTO consignments(name,supplier,material,received_on,notes,created_at) VALUES(?,?,?,?,?,?)",
                        (name, new_consignment.get("supplier", ""), new_consignment.get("material", ""),
                         new_consignment.get("received_on", ""), new_consignment.get("notes", ""), _now()))
                except sqlite3.IntegrityError:
                    raise DuplicateName("a consignment named '%s' already exists" % name)
                cid = cur.lastrowid
                self._insert_coils(cid, name, 0, coils)
                rows = self.db.execute("SELECT id, code FROM coils WHERE consignment_id=? ORDER BY seq", (cid,)).fetchall()
                pairs = [(r["id"], r["code"], _r3(c["weight_kg"])) for r, c in zip(rows, coils)]
                self.log("inventory", "consignment %s received with %d coils" % (name, len(coils)), {"consignment": name})
            else:
                cid = consignment_id
                if self.db.execute("SELECT 1 FROM consignments WHERE id=?", (cid,)).fetchone() is None:
                    raise SlitraDBError("unknown consignment")
                pairs = []
                for coil_id, kg in existing_items:
                    row = self.db.execute("SELECT code, consignment_id FROM coils WHERE id=?", (coil_id,)).fetchone()
                    if row is None:
                        raise SlitraDBError("unknown coil")
                    if row["consignment_id"] != cid:
                        raise SlitraDBError("coil %s does not belong to this consignment" % row["code"])
                    pairs.append((coil_id, row["code"], kg))

            calc_id = self._insert_calculation_inside(inputs, combos, lowest_scrap_mm, seconds, cid)
            code = self.next_job_code()
            if expected_job_code is not None and code != expected_job_code:
                raise SlitraDBError("the next job number changed to %s while exporting; please export again" % code)
            cur = self.db.execute(
                "INSERT INTO jobs(code,created_at,status,calc_id,formula,plan_json,notes) VALUES(?,?,?,?,?,?,?)",
                (code, _now(), "planned", calc_id, formula, plan_json, notes))
            jid = cur.lastrowid
            for coil_id, _coil_code, kg in pairs:
                self.db.execute("INSERT INTO job_coils(job_id,coil_id,kg) VALUES(?,?,?)", (jid, coil_id, kg))
            self.db.execute("UPDATE calculations SET selected_formula=?, selected_json=? WHERE id=?",
                            (formula, plan_json, calc_id))
            self.log("job", "job %s planned with formula %s" % (code, formula), {"job": code})
            coil_codes = [coil_code for _id, coil_code, _kg in pairs]
            if publish is not None:
                publish(code, coil_codes)       # raises -> _tx rolls back consignment/calculation/job
        return jid, code, cid, coil_codes

    def complete_job(self, job_id):
        """The job is done: every coil is debited by the weight it used, all or nothing."""
        with self._tx():
            job = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise SlitraDBError("unknown job")
            if job["status"] != "planned":
                raise SlitraDBError("job %s is already %s" % (job["code"], job["status"]))
            for r in self.db.execute("SELECT coil_id, kg FROM job_coils WHERE job_id=?", (job_id,)).fetchall():
                self._debit_inside(r["coil_id"], r["kg"], "job %s" % job["code"], "job", job_id)
            self.db.execute("UPDATE jobs SET status='done', done_at=? WHERE id=?", (_now(), job_id))
            self.log("job", "job %s completed: stock debited" % job["code"], {"job": job["code"]})

    def cancel_job(self, job_id):
        with self._tx():
            job = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise SlitraDBError("unknown job")
            if job["status"] != "planned":
                raise SlitraDBError("only a planned job can be cancelled (job %s is %s); use an adjustment" % (job["code"], job["status"]))
            self.db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (job_id,))
            self.log("job", "job %s cancelled" % job["code"], {"job": job["code"]})

    def jobs(self, status=None, limit=None):
        q = "SELECT * FROM jobs" + (" WHERE status=?" if status else "") + " ORDER BY id DESC" + (" LIMIT %d" % int(limit) if limit else "")
        out = []
        for r in self.db.execute(q, (status,) if status else ()):
            d = dict(r)
            d["plan"] = json.loads(d.pop("plan_json"))
            d["coils"] = [dict(x) for x in self.db.execute(
                "SELECT c.code, j.kg FROM job_coils j JOIN coils c ON c.id=j.coil_id WHERE j.job_id=? ORDER BY c.seq", (d["id"],))]
            out.append(d)
        return out

    # ------------------------------------------------------------------ the log
    def log(self, kind, message, data=None, level="info"):
        self.db.execute("INSERT INTO events(ts,level,kind,message,data_json) VALUES(?,?,?,?,?)",
                        (_now(), level, kind, message, json.dumps(data, ensure_ascii=False) if data is not None else ""))

    def events(self, limit=200, kind=None):
        q = "SELECT * FROM events" + (" WHERE kind=?" if kind else "") + " ORDER BY id DESC LIMIT %d" % int(limit)
        return [dict(r) for r in self.db.execute(q, (kind,) if kind else ())]

    # ------------------------------------------------------------------ nothing is locked in
    def export_json(self, path):
        """Everything as one readable JSON file (so the data can always leave the program)."""
        dump = {"schema_version": self.schema_version, "exported_at": _now()}
        for t in ("consignments", "coils", "ledger", "calculations", "jobs", "job_coils", "events"):
            dump[t] = [dict(r) for r in self.db.execute("SELECT * FROM %s ORDER BY 1" % t)]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dump, f, ensure_ascii=False, indent=1)
        return path
