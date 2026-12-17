#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
slitra_controller.py - Controller for Slitra v4.2.1 (ZAT AL-EMAD FACTORY)

This module contains ALL calculation, export, and business logic.
The window (slitra_window.py) is a pure UI - it emits signals and displays view models.
The controller connects to the window's signals and drives the application.

Architecture:
- slitra_window.py: Pure UI, emits signals (calculate_requested, params_changed, etc.)
- slitra_controller.py: All logic, connects to window signals, builds view models
- core.py: Core calculation engine (find_all_combinations, etc.)
- reports.py: Report data + PDF export (build_report_data, export_pdf)
- app_info.py: Application metadata

Rules this controller keeps:
- The Results table (window.right) is the single truth for WHICH combination is selected.
- Export only runs when a formula is selected AND the calculation inputs are unchanged.
- A job order only PLANS: stock is debited by db.complete_job() ("Mark Done"), never by an export.
- "Initial Job Order" = draft PDF, the database is not touched. "Final Job Order" = saved + job number.
"""

import sys
import os
import re
import copy
import json
import math
import tempfile
import threading
import time
from datetime import date
from typing import Dict, Any, List, Optional

# Make src/ importable as a top-level package regardless of CWD.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QObject, Signal, Slot, QThread, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

# Local imports
from app_info import (
    APP_NAME, APP_VERSION, UPDATE_CHECK_INTERVAL_HOURS, UPDATE_MANIFEST_URL,
    DEFAULT_MAX_SCRAP,
)
import core
import reports
import view_models
import slitra_update
from material_calc import MATERIAL_DENSITY
from state import MemoryStore
from slitra_db import SlitraDB, SlitraDBError

PHASE_FINAL = "Final Job Order"

# The keys that decide WHICH combinations exist. If any of them changed after Calculate, the
# results on screen no longer match the inputs and export is refused.
CALC_KEYS = ("width", "sizes", "weights", "coils", "smin", "smax", "every")


def get_db_path():
    """Return the path to the SQLite database file.

    When running as a compiled EXE (PyInstaller/cx_Freeze), uses
    %PROGRAMDATA%\\Slitra\\data\\slitra.db so the MSI installer can
    create the data directory and the app can read/write it without
    requiring admin rights on the Program Files folder.

    When running from source, falls back to the hardcoded path
    C:\\Slitra\\data\\slitra.db for backward compatibility.
    """
    if getattr(sys, 'frozen', False):
        base = os.environ.get('PROGRAMDATA', r'C:\ProgramData')
        db_dir = os.path.join(base, 'Slitra', 'data')
        os.makedirs(db_dir, exist_ok=True)
        return os.path.join(db_dir, 'slitra.db')
    # Development mode: keep original hardcoded path
    return r"C:\Slitra\data\slitra.db"


class CalculationWorker(QObject):
    """Worker thread for the combination search."""
    progress = Signal(int)              # combinations found so far
    # `object`, NOT `list`: PySide deep-copies a `list` argument into Qt variants element by element,
    # which for up to 1,000,000 result dicts is slow, memory-hungry and crashes the app (segfault).
    finished = Signal(object, bool, int)  # results, stopped_early, total_combinations (success only)
    failed = Signal(str)                # error text (instead of finished)

    def __init__(self, params: Dict[str, Any]):
        super().__init__()
        self.params = params
        self.cancel_flag = threading.Event()

    def run(self):
        try:
            # The search stops by itself at core.MAX_COMBINATIONS_LIMIT (1,000,000):
            # in that case stopped_early is True and the results are only the combinations found so far.
            results, stopped_early = core.find_all_combinations(
                coil_width=self.params['width'],
                strip_sizes=self.params['sizes'],
                min_scrap_mm=self.params['smin'],
                max_scrap_mm=self.params['smax'],
                at_least_once=self.params['every'],
                progress_callback=self.progress.emit,
                cancel_flag=self.cancel_flag
            )
        except Exception as e:
            self.failed.emit(str(e))
            return
        self.finished.emit(results, stopped_early, len(results))

    def cancel(self):
        self.cancel_flag.set()


class _UpdateSignal(QObject):
    """Carries the 'newer version found' result from the checker thread to the GUI thread."""
    available = Signal(object)


class _UpdateDownloadSignal(QObject):
    """Carries download progress/result from the update worker thread to the GUI thread."""
    progress = Signal(int, int)     # downloaded bytes, total bytes
    finished = Signal(str)          # verified installer path
    failed = Signal(str)            # user-presentable error message
    cancelled = Signal()


def _safe_emit(signal, *args):
    """Emit from a worker thread safely; ignore if the QObject was already destroyed."""
    try:
        signal.emit(*args)
    except RuntimeError:
        pass


class SlitraController(QObject):
    """Main controller - connects window signals to business logic."""

    def __init__(self, window):
        super().__init__()
        self.window = window

        # State
        self.current_params = {}
        self.all_combinations = []   # kept empty: the results live in the Results model (compact arrays)
        self.current_vm = None
        self.calc_thread = None
        self.calc_worker = None
        self._calc_params = None          # frozen snapshot that belongs to the running calculation
        self.is_calculating = False
        self._cancel_requested = False
        self._calc_started = 0.0
        self.last_calc_seconds = 0.0
        self.last_stopped_early = False
        self._auto_consignment = ""      # the last consignment code the controller proposed
        self._shut_down = False
        self._update_notified = ""
        self._update_timer = None
        self._updating = False
        self._update_cancel = None
        self._update_dialog = None
        self._update_thread = None
        self._download_signal = None
        self.memory = MemoryStore()

        # Database - Job Order persistence
        self.db = SlitraDB(get_db_path())

        # Connect window signals
        self._connect_signals()

        # Inject memory store into results panel
        self.window.right.set_memory_store(self.memory)

        # Connect history restore and suggestion signals
        self.window.right.inputsRestore.connect(self.on_inputs_restore)
        self.window.right.suggestion.connect(self.on_suggestion)

        # Initial state
        self.window.show_empty()
        self.window.set_status("Ready")

        # Auto-update check (runs once at startup, then periodically)
        self._start_update_check()

    # ============================================================
    # IN-APP UPDATE
    # The network and disk work runs on plain worker threads; only the GUI thread touches widgets.
    # ============================================================
    def _start_update_check(self):
        self._update_signal = _UpdateSignal()
        self._update_signal.available.connect(self._show_update_available)
        QTimer.singleShot(3000, self._check_for_updates)
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._check_for_updates)
        self._update_timer.start(UPDATE_CHECK_INTERVAL_HOURS * 60 * 60 * 1000)  # ms

    def _check_for_updates(self):
        if self._shut_down or self._updating:
            return
        threading.Thread(target=self._fetch_latest_version, daemon=True,
                         name="SlitraUpdateCheck").start()

    def _fetch_latest_version(self):
        """Runs on a worker thread: read the release manifest and report a newer version."""
        try:
            info = slitra_update.check_for_update(APP_VERSION, UPDATE_MANIFEST_URL)
        except Exception:
            return      # offline or no manifest published yet: never disturb the user
        if info is not None and not self._shut_down:
            try:
                self._update_signal.available.emit(info)
            except RuntimeError:
                pass

    @Slot(object)
    def _show_update_available(self, info):
        """In-app notification for a newer release, offered once per version per session."""
        if info is None or self._shut_down or self._updating:
            return
        if info.version == self._update_notified:
            return
        self._update_notified = info.version
        if self._ask_update(info):
            self._begin_update(info)

    def _create_update_prompt(self, info):
        """Build the in-app update notification; returns (message_box, update_button)."""
        msg = QMessageBox(self.window)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle("Update Available")
        msg.setText("Slitra %s is available (you have %s)." % (info.version, APP_VERSION))
        lines = []
        if info.notes:
            lines.append(info.notes)
        lines.append("Size: %.1f MB" % (info.size_bytes / 1048576.0))
        lines.append("Slitra will download the update, install it, and reopen automatically.")
        msg.setInformativeText("\n".join(lines))
        update_btn = msg.addButton("Update Now", QMessageBox.ButtonRole.AcceptRole)
        later_btn = msg.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(update_btn)
        msg.setEscapeButton(later_btn)
        return msg, update_btn

    def _ask_update(self, info) -> bool:
        """Non-destructive prompt: Update Now starts the in-app download, Later dismisses it."""
        msg, update_btn = self._create_update_prompt(info)
        msg.exec()
        return msg.clickedButton() is update_btn

    def _begin_update(self, info):
        """Show the progress dialog and start downloading the verified installer."""
        if self._shut_down or self._updating:
            return
        from slitra_window import UpdateProgressDialog

        self._updating = True
        dlg = UpdateProgressDialog(self.window, info.version)
        dlg.cancel_requested.connect(self._cancel_update)
        dlg.show()
        self._update_dialog = dlg

        cancel = threading.Event()
        self._update_cancel = cancel
        sig = _UpdateDownloadSignal()
        sig.progress.connect(self._on_update_progress)
        sig.finished.connect(self._on_update_downloaded)
        sig.failed.connect(self._on_update_failed)
        sig.cancelled.connect(self._on_update_cancelled)
        self._download_signal = sig

        def work():
            try:
                path = slitra_update.download_installer(
                    info,
                    progress=lambda done, total: _safe_emit(sig.progress, done, total),
                    cancel_event=cancel,
                )
            except slitra_update.UpdateCancelled:
                _safe_emit(sig.cancelled)
            except Exception as exc:
                _safe_emit(sig.failed, str(exc) or exc.__class__.__name__)
            else:
                _safe_emit(sig.finished, path)

        self._update_thread = threading.Thread(target=work, daemon=True,
                                               name="SlitraUpdateDownload")
        self._update_thread.start()

    def _cancel_update(self):
        if self._update_cancel is not None:
            self._update_cancel.set()

    def _finish_update_ui(self):
        dlg = self._update_dialog
        self._update_dialog = None
        self._update_cancel = None
        self._update_thread = None
        if dlg is not None:
            try:
                dlg.finish_close()
            except RuntimeError:
                pass

    @Slot(int, int)
    def _on_update_progress(self, downloaded, total):
        dlg = self._update_dialog
        if dlg is not None:
            try:
                dlg.set_progress(downloaded, total)
            except RuntimeError:
                pass

    @Slot(str)
    def _on_update_downloaded(self, path):
        if self._shut_down or not self._updating:
            return
        cancel = self._update_cancel
        if cancel is not None and cancel.is_set():
            self._on_update_cancelled()
            return

        dlg = self._update_dialog
        if dlg is not None:
            try:
                dlg.set_installing()
                QApplication.processEvents()
            except RuntimeError:
                pass

        try:
            slitra_update.launch_installer(path)
        except Exception as exc:
            self._on_update_failed(str(exc) or exc.__class__.__name__)
            return

        # Windows accepted the installer launch. Close the progress dialog; the installer
        # closes this instance (/CLOSEAPPLICATIONS) and starts the new Slitra.exe afterwards.
        self._finish_update_ui()
        self._close_for_update()

    def _close_for_update(self):
        """Close the app so the installer can replace its files; installer.iss reopens it."""
        self.window.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    @Slot(str)
    def _on_update_failed(self, message):
        self._finish_update_ui()
        self._updating = False
        if self._shut_down:
            return
        QMessageBox.critical(
            self.window, "Update Failed",
            "The update could not be installed.\n\n%s\n\n"
            "Slitra will keep working normally. Please try again later." % message)

    @Slot()
    def _on_update_cancelled(self):
        self._finish_update_ui()
        self._updating = False
        if not self._shut_down:
            try:
                self.window.set_status("Update cancelled")
            except RuntimeError:
                pass

    def _connect_signals(self):
        """Connect all window signals to controller slots."""
        w = self.window
        # Main actions
        w.calculate_requested.connect(self.on_calculate)
        w.clear_requested.connect(self.on_clear)
        w.cancel_requested.connect(self.on_cancel)
        w.export_job_order_requested.connect(self.on_export_pdf)
        w.save_preset_requested.connect(self.on_save_preset)
        w.load_preset_requested.connect(self.on_load_preset)

        # Live parameter updates
        w.params_changed.connect(self.on_params_changed)

        # TopBar
        w.job_phase_changed.connect(self.on_job_phase_changed)

        # InputPanel: only the material needs the controller (consignment code); the length is the panel's own
        w.left.material_changed.connect(self.on_material_changed)
        w.left.consignment_focused.connect(self.on_consignment_focused)
        w.left.recall_stock_requested.connect(self.on_recall_stock)

        # Job orders / inventory
        w.show_job_orders_requested.connect(self.on_show_job_orders)
        w.job_load_requested.connect(self.on_job_load_requested)
        w.complete_job_requested.connect(self.on_complete_job)
        w.cancel_job_requested.connect(self.on_cancel_job)
        w.inventory_requested.connect(self.on_show_inventory)

    # ============================================================
    # SIGNAL HANDLERS
    # ============================================================
    @Slot(dict)
    def on_params_changed(self, params: Dict[str, Any]):
        """Handle live parameter changes from input panel."""
        self.current_params = params

    @Slot(str)
    def on_material_changed(self, material: str):
        """Propose the consignment code for the chosen material (the field is never overwritten once typed by hand)."""
        left = self.window.left
        current = left.consignment_edit.text().strip()
        if not material:
            if current and current == self._auto_consignment:
                left.set_consignment("")
            self._auto_consignment = ""
            return
        if not current or current == self._auto_consignment:
            try:
                code = self.db.next_consignment_code(material)
            except Exception:
                return
            self._auto_consignment = code
            left.set_consignment(code)

    @Slot()
    def on_consignment_focused(self):
        """Load recent consignments when consignment field gets focus."""
        try:
            recent = self.db.recent_consignments(limit=10)
            if recent:
                self.window.left.set_recent_consignments(recent)
        except Exception:
            pass  # Silently ignore DB errors

    @Slot(str)
    def on_job_phase_changed(self, phase: str):
        """The phase is read from the combo at export time; here we only tell the user what it means."""
        if phase == PHASE_FINAL:
            self.window.set_status("Final Job Order: the next export saves the job order and assigns a job number")
        else:
            self.window.set_status("Initial Job Order: the next export is a draft PDF, nothing is saved")

    @Slot()
    def on_calculate(self):
        """Calculate combinations for current parameters."""
        if self.is_calculating:
            return

        # Always read fresh params from the UI. The worker and the eventual view model both use
        # THIS frozen snapshot; live edits made while the worker runs only update current_params
        # and make the export guard refuse to export until the user presses Calculate again.
        params = copy.deepcopy(self.window.left.get_all_params())
        self.current_params = params
        self._calc_params = copy.deepcopy(params)

        if not self._validate_params(params):
            self._calc_params = None
            return

        self.is_calculating = True
        self._cancel_requested = False
        self._calc_started = time.time()
        self.window.set_status("Calculating...")

        self.calc_worker = CalculationWorker(self._calc_params)
        self.calc_thread = QThread()
        self.calc_worker.moveToThread(self.calc_thread)

        self.calc_worker.progress.connect(self.on_calc_progress)
        self.calc_worker.finished.connect(self.on_calc_finished)
        self.calc_worker.failed.connect(self.on_calc_error)
        self.calc_thread.started.connect(self.calc_worker.run)
        self.calc_thread.finished.connect(self.calc_thread.deleteLater)

        self.calc_thread.start()

    @Slot(int)
    def on_calc_progress(self, count: int):
        self.window.set_status(f"Calculating... {count:,} combinations found")

    def _end_calc_thread(self):
        self.is_calculating = False
        if self.calc_thread is not None:
            self.calc_thread.quit()
            self.calc_thread.wait()
        self.calc_thread = None
        self.calc_worker = None

    @Slot(object, bool, int)
    def on_calc_finished(self, results: list, stopped_early: bool, total_combinations: int):
        """Handle calculation completion."""
        if self.calc_thread is None:        # already cleaned up (error path)
            return
        cancelled = self._cancel_requested
        calc_params = self._calc_params or copy.deepcopy(self.current_params)
        self._end_calc_thread()
        self._calc_params = None

        if cancelled:
            # a cancelled search is incomplete: never show it as if it were the answer
            self.window.set_status("Calculation cancelled - previous results unchanged")
            return

        self.last_stopped_early = stopped_early
        self.last_calc_seconds = time.time() - self._calc_started

        if not results:
            # keep the user's inputs; the Results table explains why and offers a fix
            self.all_combinations = []
            self.current_vm = None
            self.window.right.apply(None, calc_params)
            self.window.set_status("No valid combinations found for these parameters")
            return

        vm = self._build_view_model(results, calc_params)
        self.window.show_results(vm)                   # nothing is selected: "SELECT A FORMULA"
        # the results now live in the Results model (compact arrays): do not keep a second copy of
        # up to 1,000,000 dicts / tuples alive in the controller
        vm['rows'] = None
        self.current_vm = vm
        self.all_combinations = []
        n_found = len(results)
        results = None

        if stopped_early:
            self.window.set_status("Search stopped at the %s-combination limit: showing the %s found (more exist)"
                                   % (f"{core.MAX_COMBINATIONS_LIMIT:,}", f"{n_found:,}"))
        else:
            self.window.set_status(f"Showing all {n_found:,} combinations")

    @Slot(str)
    def on_calc_error(self, error: str):
        """Handle calculation error."""
        self._end_calc_thread()
        self._calc_params = None
        self.window.set_status(f"Error: {error}")
        QMessageBox.critical(self.window, "Calculation Error", error)

    @Slot()
    def on_clear(self):
        """Clear all inputs and results."""
        if self.calc_worker:
            self._cancel_requested = True
            self.calc_worker.cancel()
        self.window.left.set_state(None)
        self.window.show_empty()
        self.window.topbar.phase_combo.setCurrentIndex(0)
        self.window.topbar.set_job(None)
        self.current_params = {}
        self.all_combinations = []
        self.current_vm = None
        self._auto_consignment = ""
        self.window.set_status("Cleared")

    @Slot()
    def on_cancel(self):
        """Cancel current calculation."""
        if self.calc_worker:
            self._cancel_requested = True
            self.calc_worker.cancel()
            self.window.set_status("Cancelling...")

    # ============================================================
    # EXPORT
    # ============================================================
    def _selected_combo(self) -> Optional[Dict[str, Any]]:
        """The combination the user selected, read from the Results model (never from a stale list)."""
        panel = self.window.right
        res = panel.table.results
        src = panel.cur_src
        if src is None or not (0 <= src < res.n):
            return None
        scrap, qty = res.plan_src(src)
        scrap = float(scrap)
        qs = [int(q) for q in qty]
        return {
            'qs': qs,
            'scrap_mm': scrap,
            'total_width': res.width - scrap,
            'scrap_pct': scrap / res.width * 100 if res.width else 0.0,
            'total_strips': sum(qs),
            'rank': src + 1,
            'is_best': src == 0,
        }

    @staticmethod
    def _calc_inputs_changed(cfg: Dict[str, Any], live: Dict[str, Any]) -> bool:
        return any(cfg.get(k) != live.get(k) for k in CALC_KEYS)

    @staticmethod
    def _export_problem(params: Dict[str, Any]) -> str:
        """First reason the order cannot be exported, or ''."""
        if not (params.get('consignment') or '').strip():
            return "Consignment name is required for export."
        if params.get('material_type') not in MATERIAL_DENSITY:
            return "Select the material type before exporting."
        t = params.get('thickness') or 0.0
        if not (core.THICKNESS_MIN <= t <= core.THICKNESS_MAX):
            return "Enter the thickness (%.2f to %.2f mm) before exporting." % (core.THICKNESS_MIN, core.THICKNESS_MAX)
        if not (params.get('theoretical_length_m') or 0.0) > 0:
            return "The theoretical length is not known yet. Check the weights, width, thickness and material."
        return ""

    @Slot()
    def on_export_pdf(self):
        """Export the SELECTED formula as a Job Order PDF.

        Initial Job Order -> draft PDF, no database access, no job number.
        Final Job Order   -> consignment/coils/job are saved, the PDF carries the job number.
        """
        panel = self.window.right
        combo = self._selected_combo()
        if combo is None:
            QMessageBox.warning(self.window, "No Formula Selected",
                                "Click a formula in the Results table first, then export.")
            return

        cfg = panel.cfg
        live = self.window.left.get_all_params()
        if cfg is None or self._calc_inputs_changed(cfg, live):
            QMessageBox.warning(self.window, "Inputs Changed",
                                "Inputs changed after the last calculation. Press Calculate again.")
            return

        # the calculation's own numbers + the live descriptive fields
        params = dict(cfg)
        params.update(consignment=live['consignment'], material_type=live['material_type'],
                      thickness=live['thickness'], theoretical_length_m=live['theoretical_length_m'])
        problem = self._export_problem(params)
        if problem:
            QMessageBox.warning(self.window, "Cannot Export", problem)
            return

        final = self.window.topbar.phase_combo.currentText() == PHASE_FINAL
        consignment = params['consignment'].strip()

        if final:
            default_name = "%s.pdf" % self.db.next_job_code()
        else:
            default_name = "Draft_%s.pdf" % re.sub(r'[^A-Za-z0-9._-]+', '_', consignment)
        filepath, _ = QFileDialog.getSaveFileName(self.window, "Export Job Order", default_name, "PDF Files (*.pdf)")
        if not filepath:
            return

        self.window.set_status("Exporting Job Order...")
        QApplication.processEvents()

        job_number, coil_codes = "", []
        tmp_path = None
        try:
            if final:
                prepared = self._prepare_final_coils(params)
                if prepared is None:           # cancelled / refused: nothing was saved yet
                    self.window.set_status("Export cancelled")
                    return
                used = prepared['coils']
                coil_codes = [c['code'] for c in used]
                expected_job_code = self.db.next_job_code()
                report_data = self._report_data(combo, params, expected_job_code, PHASE_FINAL,
                                                coil_codes, panel)
                # Render the PDF to a private temp file first. Nothing is written to the database
                # until the PDF is known to be good; the temp file is atomically moved into place
                # inside the database transaction (publish callback), so a failed export rolls
                # back the consignment, calculation and job together.
                fd, tmp_path = tempfile.mkstemp(prefix=".slitra_export_", suffix=".pdf",
                                                dir=os.path.dirname(os.path.abspath(filepath)))
                os.close(fd)
                reports.export_pdf(report_data, tmp_path, version=APP_VERSION)

                def publish(code, codes):
                    if code != expected_job_code or list(codes) != coil_codes:
                        raise SlitraDBError("job data changed while exporting; please export again")
                    os.replace(tmp_path, filepath)

                res = panel.table.results
                kwargs = dict(
                    inputs=params, combos=res.n,
                    lowest_scrap_mm=float(res.scrap[0]) if res.n else None,
                    seconds=round(self.last_calc_seconds, 3),
                    formula="Formula F%d" % combo['rank'],
                    plan=self._job_plan(params, combo),
                    notes=f"Consignment: {consignment}",
                    expected_job_code=expected_job_code, publish=publish,
                )
                if prepared['new']:
                    kwargs['new_consignment'] = prepared['new_consignment']
                else:
                    kwargs['consignment_id'] = prepared['consignment_id']
                    kwargs['coil_kgs'] = {c['id']: c['kg'] for c in used}
                _job_id, job_number, _cid, coil_codes = self.db.create_final_job(**kwargs)
            else:
                coil_codes = ["%s-%d" % (consignment, i + 1) for i in range(params['coils'])]
                report_data = self._report_data(combo, params, "", "Initial Job Order",
                                                coil_codes, panel)
                reports.export_pdf(report_data, filepath, version=APP_VERSION)
        except Exception as e:
            self.window.set_status(f"Export error: {e}")
            QMessageBox.critical(self.window, "Export Error", str(e))
            return
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        if final:
            self.window.topbar.set_job(job_number)
            self.window.set_status(f"Job Order exported: {os.path.basename(filepath)} (Job: {job_number})")
            QMessageBox.information(self.window, "Export Complete",
                                    f"Job Order saved to:\n{filepath}\n\nJob Number: {job_number}")
        else:
            self.window.set_status(f"Draft exported: {os.path.basename(filepath)} (nothing saved)")
            QMessageBox.information(self.window, "Draft Exported",
                                    f"Draft saved to:\n{filepath}\n\n"
                                    "Initial Job Order: no job number, nothing was saved. "
                                    "Switch to Final Job Order to save it and get a job number.")

    def _report_data(self, combo, params, job_number, phase, coil_codes, panel):
        return reports.build_report_data(
            combo, params,
            job_number=job_number,
            order_phase=phase,
            coil_codes=coil_codes,
            true_n=panel.table.results.n,
            stopped_early=self.last_stopped_early,
        )

    @staticmethod
    def _job_plan(params: Dict[str, Any], combo: Dict[str, Any]) -> Dict[str, Any]:
        return {
            'width': params['width'],
            'sizes': params['sizes'],
            'quantities': combo['qs'],
            'scrap_mm': combo['scrap_mm'],
            'total_strips': combo['total_strips'],
            'total_width': combo['total_width'],
            'material_type': params['material_type'],
            'thickness': params['thickness'],
            'theoretical_length_m': params['theoretical_length_m'],
            'min_scrap': params['smin'],
            'max_scrap': params['smax'],
            'at_least_once': params['every'],
            'coils': params['coils'],
        }

    def _prepare_final_coils(self, params: Dict[str, Any]):
        """Decide which database coils this job order will use. NO database write happens here.

        Returns a dict:
          new=True  -> new_consignment for db.create_final_job(); coils are the future NAME-1..N
          new=False -> consignment_id + existing coils {id, code, kg}
        or None when the user cancels / the choice is refused.

        New consignment name -> will be created atomically with the job from the entered weights.
        Existing name        -> its available coils are used (not the ones already in another planned job when
                                possible), the job kg are the ENTERED weights, and the user confirms.
        Stock is never debited here."""
        win = self.window
        name = params['consignment'].strip()
        n = int(params['coils'])
        weights = [float(w) for w in params['weights'][:n]]
        width, thickness = float(params['width']), float(params['thickness'])

        cid = self.db.find_consignment(name)
        if cid is None:
            specs = [dict(thickness_mm=thickness, width_mm=width, weight_kg=w, notes="Created from Job Order export")
                     for w in weights]
            return {
                'new': True,
                'consignment_id': None,
                'coils': [dict(id=None, code="%s-%d" % (name, i + 1), kg=w) for i, w in enumerate(weights)],
                'new_consignment': dict(
                    name=name, coils=specs, supplier="", material=params['material_type'],
                    received_on=date.today().isoformat(), notes="Created from Job Order export"),
            }

        avail = self.db.coils(cid, only_available=True)
        planned = self.db.planned_jobs_for_coils([c['id'] for c in avail])
        bound = win.left.stock_binding()          # coils the user recalled from stock with "From stock..."
        if bound is not None and bound['consignment'].lower() == name.lower():
            bound_ids = list(bound['ids'])
            if len(bound_ids) != n or len(set(bound_ids)) != len(bound_ids):
                QMessageBox.critical(win, "Coils Changed",
                                     "This job needs %d coil(s), but %d were recalled from stock.\n"
                                     "Use 'From stock...' again." % (n, len(bound_ids)))
                return None
            by_id = {c['id']: c for c in avail}
            gone = [code for i, code in zip(bound_ids, bound['codes']) if i not in by_id]
            if gone:
                QMessageBox.critical(win, "Coil No Longer In Stock",
                                     "These recalled coils have no stock left: %s.\nUse 'From stock...' again." % ", ".join(gone))
                return None
            used = [by_id[i] for i in bound_ids]
        else:
            if len(avail) < n:
                QMessageBox.critical(win, "Not Enough Coils",
                                     "Consignment '%s' has only %d coil(s) available in stock, but this job needs %d."
                                     % (name, len(avail), n))
                return None
            free = [c for c in avail if c['id'] not in planned]
            used = free[:n] if len(free) >= n else (free + [c for c in avail if c['id'] in planned])[:n]

        too_heavy = ["%s (%.3f kg left, %.3f kg entered)" % (c['code'], c['remaining_kg'], w)
                     for c, w in zip(used, weights) if w > c['remaining_kg'] + 0.0005]
        if too_heavy:
            QMessageBox.critical(win, "Weight Above Stock",
                                 "These coils have less stock than the weight entered:\n\n" + "\n".join(too_heavy))
            return None

        warnings = []
        clash = ["%s (in %s)" % (c['code'], planned[c['id']]) for c in used if c['id'] in planned]
        if clash:
            warnings.append("Already planned in another open job order: " + ", ".join(clash))
        off = ["%s (%s x %s mm)" % (c['code'], view_models.fmt_mm(c['thickness_mm']), view_models.fmt_mm(c['width_mm']))
               for c in used if abs(c['thickness_mm'] - thickness) > 0.005 or abs(c['width_mm'] - width) > 0.5]
        if off:
            warnings.append("Thickness / width differ from the inputs: " + ", ".join(off))

        text = ("Consignment '%s' is already in stock.\nThis job order will use its coils: %s.\n"
                "The kg of the job are the weights you entered." % (name, ", ".join(c['code'] for c in used)))
        if warnings:
            text += "\n\nWarning:\n- " + "\n- ".join(warnings)
        text += "\n\nStock is only taken out when you mark the job as Done.\n\nContinue?"
        default = QMessageBox.StandardButton.No if warnings else QMessageBox.StandardButton.Yes
        answer = QMessageBox.question(win, "Consignment Already Exists", text,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, default)
        if answer != QMessageBox.StandardButton.Yes:
            return None
        return {
            'new': False,
            'consignment_id': cid,
            'coils': [dict(id=c['id'], code=c['code'], kg=w) for c, w in zip(used, weights)],
            'new_consignment': None,
        }

    # ============================================================
    # PRESETS
    # ============================================================
    @Slot()
    def on_save_preset(self):
        """Save current parameters as a preset."""
        params = self.window.left.get_all_params()
        if not params.get('sizes'):
            QMessageBox.warning(self.window, "No Data", "No strip sizes to save")
            return

        filepath, _ = QFileDialog.getSaveFileName(
            self.window, "Save Preset", f"{APP_NAME}_preset.json", "JSON Files (*.json)"
        )
        if not filepath:
            return

        try:
            preset = {
                'version': APP_VERSION,
                'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
                'params': params,
            }
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(preset, f, indent=2)
            self.window.set_status(f"Preset saved: {os.path.basename(filepath)}")
        except Exception as e:
            QMessageBox.critical(self.window, "Save Error", str(e))

    @Slot()
    def on_load_preset(self):
        """Load parameters from a preset file."""
        filepath, _ = QFileDialog.getOpenFileName(
            self.window, "Load Preset", "", "JSON Files (*.json)"
        )
        if not filepath:
            return

        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                preset = json.load(f)

            params = preset.get('params', {})
            missing = [k for k in ("weights", "sizes", "width", "smin", "smax", "every") if k not in params]
            if missing:
                raise ValueError("Invalid preset file (missing: %s)" % ", ".join(missing))

            self.window.left.set_state(params)
            self.current_params = self.window.left.get_all_params()
            self.window.set_status(f"Preset loaded: {os.path.basename(filepath)}")
        except Exception as e:
            QMessageBox.critical(self.window, "Load Error", str(e))

    @Slot(dict)
    def on_inputs_restore(self, cfg: dict):
        """Restore input panel state from a history entry (no search needed)."""
        self.window.left.set_state(cfg)
        self.current_params = self.window.left.get_all_params()
        self.window.set_status("History restored")

    @Slot(str, float)
    def on_suggestion(self, key: str, value: float):
        """Apply a one-click suggestion from explain_no_plan (set scrap min/max)."""
        text = view_models.fmt_mm(value)
        if key == "scrap_max":
            self.window.left.smax_edit.setText(text)
        elif key == "scrap_min":
            self.window.left.smin_edit.setText(text)
        self.current_params = self.window.left.get_all_params()
        self.window.set_status("Suggestion applied: %s -> %s mm. Press Calculate." % (key, text))

    # ============================================================
    # JOB ORDERS / INVENTORY
    # ============================================================
    @Slot()
    def on_show_job_orders(self):
        """Show the job orders list dialog."""
        try:
            jobs = self.db.jobs(limit=100)
        except Exception as e:
            QMessageBox.critical(self.window, "Error", f"Failed to load job orders: {e}")
            return
        self.window.show_job_orders(jobs)

    def _job_by_id(self, job_id: int) -> Optional[Dict[str, Any]]:
        return next((j for j in self.db.jobs() if j['id'] == job_id), None)

    @Slot(int)
    def on_complete_job(self, job_id: int):
        """Mark a planned job as done: the weight of its coils is taken out of stock."""
        job = self._job_by_id(job_id)
        if job is None:
            return
        total = sum(c['kg'] for c in job['coils'])
        answer = QMessageBox.question(
            self.window, "Mark Job Done",
            "Mark %s as DONE?\n\n%d coil(s), %.3f kg in total will be taken out of stock.\nThis cannot be undone."
            % (job['code'], len(job['coils']), total),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.complete_job(job_id)
        except SlitraDBError as e:           # includes StockError (not enough stock left)
            QMessageBox.critical(self.window, "Cannot Complete Job", str(e))
            return
        self.window.refresh_job_orders(self.db.jobs(limit=100))
        self.window.set_status("Job %s marked done: stock updated" % job['code'])

    @Slot(int)
    def on_cancel_job(self, job_id: int):
        """Cancel a planned job (stock is not touched)."""
        job = self._job_by_id(job_id)
        if job is None:
            return
        answer = QMessageBox.question(
            self.window, "Cancel Job", "Cancel %s?\n\nStock is not changed." % job['code'],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.cancel_job(job_id)
        except SlitraDBError as e:
            QMessageBox.critical(self.window, "Cannot Cancel Job", str(e))
            return
        self.window.refresh_job_orders(self.db.jobs(limit=100))
        self.window.set_status("Job %s cancelled" % job['code'])

    @Slot(dict)
    def on_job_load_requested(self, job: dict):
        """Load a past job's parameters into the input panel."""
        try:
            plan = job.get("plan", {})
            if not plan:
                QMessageBox.warning(self.window, "Cannot Load", "This job has no saved plan data.")
                return

            cfg = {
                "weights": [c.get("kg", 0) for c in job.get("coils", [])],
                "width": plan.get("width", 0),
                "sizes": plan.get("sizes", []),
                "smin": plan.get("min_scrap", 0),
                "smax": plan.get("max_scrap", DEFAULT_MAX_SCRAP),
                "every": plan.get("at_least_once", True),
                "consignment": "",
                "material_type": plan.get("material_type", ""),
                "thickness": plan.get("thickness", 0.0),
            }
            if job.get("coils"):
                coil_code = job["coils"][0].get("code", "")
                if coil_code and "-" in coil_code:
                    cfg["consignment"] = coil_code.rsplit("-", 1)[0]

            self.window.left.set_state(cfg)
            self.current_params = self.window.left.get_all_params()
            self.window.set_status(f"Loaded job {job['code']} ({job.get('formula', '')})")
        except Exception as e:
            QMessageBox.critical(self.window, "Error", f"Failed to load job: {e}")

    @Slot()
    def on_recall_stock(self):
        """Fill the Input Parameters from coils that are already in stock."""
        try:
            from slitra_inventory import StockRecallDialog
            if not any(r["remaining_kg"] > 0.001 for r in self.db.stock_rows()):
                QMessageBox.information(self.window, "Stock Is Empty",
                                        "There are no coils with stock yet. Receive them first in the Inventory window.")
                return
            dlg = StockRecallDialog(self.db, self.window)
            if dlg.exec() != StockRecallDialog.DialogCode.Accepted:
                return
            sel = dlg.selection()
        except Exception as e:
            QMessageBox.critical(self.window, "Error", f"Failed to open the stock list: {e}")
            return
        if sel is None:
            return
        self._auto_consignment = ""          # the name now belongs to the stock coils, not to an auto code
        self.window.left.apply_stock_selection(sel)
        self.window.set_status("Recalled %d coil(s) of %s from stock. Press Calculate." % (len(sel["coils"]), sel["consignment"]))

    @Slot()
    def on_show_inventory(self):
        """Show the Inventory window (Receive / Stock / Withdraw tabs)."""
        try:
            from slitra_inventory import InventoryWindow
            dlg = InventoryWindow(self.db, self.window)
            dlg.exec()
            self.window.set_status("Inventory window closed")
        except Exception as e:
            QMessageBox.critical(self.window, "Error", f"Failed to open Inventory window: {e}")

    # ============================================================
    # HELPER METHODS
    # ============================================================
    def _validate_params(self, params: Dict[str, Any]) -> bool:
        """Validate calculation parameters."""
        left = self.window.left
        if left.get_sizes_count() == 0:
            QMessageBox.warning(self.window, "Missing Input", "Please enter at least one strip size")
            return False

        bad = left.bad_size_rows()
        if bad:
            QMessageBox.warning(self.window, "Invalid Strip Size",
                                "Strip size %s is empty or not a number above 0."
                                % ", ".join(str(i) for i in bad))
            return False

        def finite(x):
            try:
                return math.isfinite(float(x))
            except (TypeError, ValueError):
                return False

        width = params.get('width', 0)
        if not finite(width) or width <= 0:
            QMessageBox.warning(self.window, "Missing Input", "Please enter a valid coil width")
            return False

        avg = params.get('avg', 0)
        if not finite(avg) or avg <= 0:
            QMessageBox.warning(self.window, "Missing Input", "Please enter a valid average coil weight")
            return False

        # material type and thickness only feed the theoretical length, so they do not block Calculate

        weights = params.get('weights', [])
        coils = params.get('coils', 1)
        if len(weights) < coils:
            QMessageBox.warning(self.window, "Missing Input", f"Please enter weights for all {coils} coils")
            return False

        if any(not finite(w) or w <= 0 for w in weights[:coils]):
            QMessageBox.warning(self.window, "Invalid Input", "All coil weights must be finite numbers above 0")
            return False

        smin, smax = params.get('smin', 0), params.get('smax', 30)
        if not finite(smin) or not finite(smax):
            QMessageBox.warning(self.window, "Invalid Input", "Scrap limits must be finite numbers")
            return False

        if smax < smin:
            QMessageBox.warning(self.window, "Invalid Input", "Max scrap must be >= min scrap")
            return False

        if smax >= width:
            QMessageBox.warning(self.window, "Invalid Input",
                                "Max scrap must be less than the coil width (%s mm)." % view_models.fmt_mm(width))
            return False

        sizes = params['sizes']
        if any(not finite(s) or s <= 0 for s in sizes):
            QMessageBox.warning(self.window, "Invalid Strip Size", "All strip sizes must be finite numbers above 0")
            return False
        if len(set(sizes)) != len(sizes):
            dup = sorted({view_models.fmt_mm(x) for x in sizes if sizes.count(x) > 1})
            QMessageBox.warning(self.window, "Duplicate Strip Size",
                                "The strip size %s is entered more than once. Each size must be different "
                                "(ask for more strips of it by using the quantity instead)." % ", ".join(dup))
            return False

        return True

    def _build_view_model(self, results: List[Dict[str, Any]], params: Dict[str, Any]) -> Dict[str, Any]:
        """View model for the Results panel (the first combination's numbers + all the rows).

        ``params`` MUST be the snapshot the worker calculated with, never the live input panel.
        """
        p = params
        best = results[0]
        cfg = {
            'width': p['width'],
            'sizes': list(p['sizes']),
            'avg': p['avg'],
            'coils': p['coils'],
            'weights': list(p['weights']),
            'smin': p['smin'],
            'smax': p['smax'],
            'every': p['every'],
            # descriptive fields travel with the calculation so history restore and plan_vm see them
            'material_type': p.get('material_type', ''),
            'thickness': p.get('thickness', 0.0),
            'theoretical_length_m': p.get('theoretical_length_m', 0.0),
            'consignment': p.get('consignment', ''),
        }
        vm = view_models.plan_vm(cfg, best['scrap_mm'], best['qs'])
        vm.update({
            'rows': [(c['scrap_mm'], tuple(c['qs'])) for c in results],
            'total': len(results),
            'cfg': cfg,
            'capped': self.last_stopped_early,
            'details': None,
        })
        return vm

    def shutdown(self):
        """Stop a running search, stop timers and close the database (runs the closing backup). Safe to call twice."""
        if self._shut_down:
            return
        self._shut_down = True
        if self.calc_worker is not None:
            self._cancel_requested = True
            self.calc_worker.cancel()
        if self.calc_thread is not None:
            self.calc_thread.quit()
            self.calc_thread.wait(3000)
        if self._update_timer is not None:
            self._update_timer.stop()
            self._update_timer = None
        if self._update_cancel is not None:
            self._update_cancel.set()
        self._finish_update_ui()
        self._download_signal = None
        self._updating = False
        try:
            self.db.close()
        except Exception:
            pass


def create_app_and_window():
    """Factory function to create QApplication, window, and controller."""
    from slitra_window import MainWindow, apply_light_palette

    app = QApplication(sys.argv)
    apply_light_palette(app)

    window = MainWindow()
    controller = SlitraController(window)
    window._controller = controller
    app.aboutToQuit.connect(controller.shutdown)

    return app, window, controller


def main():
    """Main entry point for the full application."""
    app, window, controller = create_app_and_window()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
