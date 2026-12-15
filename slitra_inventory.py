#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
slitra_inventory.py - the Inventory window and the "Recall from stock" dialog.

InventoryWindow   Stock (search / filter / sort / reserved / movements / CSV), Receive (quick add, paste weights),
                  Withdraw / Return (pick coils, partial kg, atomic).
StockRecallDialog pick coils from stock to fill the Input Parameters (consignment, material, thickness, width, weights).

Nothing here changes stock except through the SlitraDB methods (all-or-nothing transactions, append-only ledger).
"""
import csv
import os
from datetime import date

from PySide6.QtCore import Qt, QDate
from PySide6.QtGui import QColor, QFont, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLineEdit,
                               QMessageBox, QPushButton, QSpinBox, QTabWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

import core
from material_calc import MATERIAL_TYPES
from slitra_db import SlitraDBError
from slitra_window import (BAD, BLUE, GREEN, INK, LINE, MUTED, OUTLINE_QSS, PANEL_QSS, PRIMARY_QSS, RED,
                           SCRAP_RED, WINDOW_BG, Card, ElidedLabel, MaterialCombo, SectionTitle, fmt_mm,
                           fmt_weight, make_font, mk_label, parse_num, parse_pasted_numbers, parse_weight,
                           style_edit, style_num_edit)

AMBER = "#B26A00"
EDIT_BG = "#FFFBEA"         # the cell you type in
LOW_RATIO = 0.10            # a coil with 10% or less of its received weight left is "Low"

STATES = {                  # state -> (label, colour)
    "new": ("New", GREEN),
    "partial": ("Partial", BLUE),
    "low": ("Low", AMBER),
    "empty": ("Empty", SCRAP_RED),
}

HEADER = ("QHeaderView::section{background:%s;border:none;border-bottom:1px solid %s;"
          "border-right:1px solid #E4E8EE;padding:0 8px;color:%s;}" % (WINDOW_BG, LINE, INK))
TABLE = "QTableWidget{background:#FFFFFF;border:1px solid %s;}" % LINE


def coil_state(remaining, original):
    """new = untouched, partial = some used, low = 10% or less left, empty = nothing left."""
    if remaining <= 0.001:
        return "empty"
    if remaining >= original - 0.0005:
        return "new"
    return "low" if remaining / original <= LOW_RATIO else "partial"


class SortItem(QTableWidgetItem):
    """A table cell that sorts by a number (or any key) instead of by its text."""

    def __init__(self, text, key=None):
        super().__init__(text)
        self._key = text.lower() if key is None else key

    def __lt__(self, other):
        a, b = self._key, getattr(other, "_key", other.text())
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


def cell(text, key=None, bold=False, color=INK, align=Qt.AlignmentFlag.AlignLeft, editable=False):
    it = SortItem(text, key)
    it.setFont(make_font(9, QFont.Weight.DemiBold if bold else QFont.Weight.Normal))
    it.setForeground(QColor(color))
    it.setTextAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    if not editable:
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return it


def styled_table(headers, row_h=28):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(row_h)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.setStyleSheet(TABLE)
    hh = t.horizontalHeader()
    hh.setFixedHeight(30)
    hh.setFont(make_font(9, QFont.Weight.DemiBold))
    hh.setStyleSheet(HEADER)
    return t


def outline_btn(text, w=None, primary=False, tip=None):
    b = QPushButton(text)
    b.setFixedHeight(30)
    if w:
        b.setFixedWidth(w)
    b.setFont(make_font(9, QFont.Weight.Medium))
    b.setStyleSheet(PRIMARY_QSS if primary else OUTLINE_QSS)
    b.setAutoDefault(False)
    if tip:
        b.setToolTip(tip)
    return b


def kg(v):
    return "{:,.3f}".format(v)


# ============================================================================================================
class InventoryWindow(QDialog):
    """Stock, Receive and Withdraw / Return in one window."""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self._auto_cons = ""          # the last consignment code proposed from the material
        self._rows = []               # all coils (unfiltered) from the database
        self._shown = []              # the rows currently in the Stock table
        self.setWindowTitle("Inventory - Coil Stock")
        self.setModal(True)
        self.setStyleSheet("QDialog{background:%s;}" % WINDOW_BG)
        self.setMinimumSize(1100, 700)
        self.resize(1240, 800)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(SectionTitle("Inventory"), 0)
        self.note = ElidedLabel("", Qt.AlignmentFlag.AlignRight)
        head.addWidget(self.note, 1)
        outer.addLayout(head)

        self.tabs = QTabWidget()
        self.tabs.setStyleSheet("""
            QTabWidget::pane { border: 1px solid %s; background: #FFFFFF; border-radius: 6px; }
            QTabBar::tab { background: #F2F4F7; color: %s; padding: 6px 16px; border: 1px solid %s;
                           border-top-left-radius: 4px; border-top-right-radius: 4px; margin-right: 2px; }
            QTabBar::tab:selected { background: #FFFFFF; color: %s; border-bottom: 1px solid #FFFFFF; }
        """ % (LINE, MUTED, LINE, RED))
        self.tab_stock, self.tab_receive, self.tab_withdraw = QWidget(), QWidget(), QWidget()
        self._build_stock_tab()
        self._build_receive_tab()
        self._build_withdraw_tab()
        self.tabs.addTab(self.tab_stock, "  Stock  ")
        self.tabs.addTab(self.tab_receive, "  Receive  ")
        self.tabs.addTab(self.tab_withdraw, "  Withdraw / Return  ")
        outer.addWidget(self.tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        close_btn = outline_btn("Close", 80, primary=True)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        outer.addLayout(btn_row)

        self._refresh_stock()

    def say(self, text, color=MUTED):
        self.note.set_color(color)
        self.note.set_full(text)

    # ======================================================================== STOCK
    def _build_stock_tab(self):
        lay = QVBoxLayout(self.tab_stock)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        cards = QHBoxLayout()
        cards.setSpacing(8)
        self.cards = {}
        for key, title, accent in (("coils", "Coils shown", INK), ("remaining", "Remaining (kg)", GREEN),
                                   ("reserved", "Reserved by planned jobs (kg)", BLUE),
                                   ("available", "Available to plan (kg)", GREEN), ("low", "Low / empty coils", SCRAP_RED)):
            c = Card(title, accent)
            c.setMinimumHeight(54)
            cards.addWidget(c)
            self.cards[key] = c
        lay.addLayout(cards)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search_edit = style_edit(QLineEdit(), 220)
        self.search_edit.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.search_edit.setPlaceholderText("Search coil, consignment, supplier...")
        self.search_edit.setClearButtonEnabled(True)
        self.material_filter = QComboBox()
        self.material_filter.addItem("All materials", "")
        for m in MATERIAL_TYPES:
            self.material_filter.addItem(m, m)
        self.status_filter = QComboBox()
        for text, data in (("All coils", "all"), ("In stock", "instock"), ("New", "new"), ("Partial", "partial"),
                           ("Low", "low"), ("Empty", "empty"), ("Reserved", "reserved")):
            self.status_filter.addItem(text, data)
        self.status_filter.setCurrentIndex(1)                  # the working view: coils that still have stock
        for cb in (self.material_filter, self.status_filter):
            cb.setFixedHeight(26)
            cb.setFont(make_font(9))
        self.archived_chk = QCheckBox("Show archived")
        self.archived_chk.setFont(make_font(9))
        self.refresh_btn = outline_btn("Refresh", 80)
        self.export_btn = outline_btn("Export CSV", 96, tip="Save the coils shown in the table as a CSV file (opens in Excel)")
        bar.addWidget(self.search_edit)
        bar.addWidget(self.material_filter)
        bar.addWidget(self.status_filter)
        bar.addWidget(self.archived_chk)
        bar.addStretch(1)
        bar.addWidget(self.refresh_btn)
        bar.addWidget(self.export_btn)
        lay.addLayout(bar)

        self.stock_headers = ["Coil", "Consignment", "Material", "Thick (mm)", "Width (mm)", "Received (kg)",
                              "Remaining (kg)", "Reserved (kg)", "Available (kg)", "Planned in", "Status", "Received on"]
        self.stock_table = styled_table(self.stock_headers)
        self.stock_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stock_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.stock_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hh = self.stock_table.horizontalHeader()
        hh.setSectionsClickable(True)
        hh.setToolTip("Click a column title to sort")
        hh.setMinimumSectionSize(60)
        # explicit widths: ResizeToContents + two Stretch columns squeezed Consignment and Planned in to nothing
        for c, w in enumerate((92, 130, 74, 84, 84, 106, 110, 96, 106, 0, 76, 96)):
            if w:
                hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
                hh.resizeSection(c, w)
        hh.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)            # Planned in takes the rest
        lay.addWidget(self.stock_table, 3)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.to_withdraw_btn = outline_btn("Withdraw / Return...", 150, tip="Take stock out of the selected coil, or put it back")
        self.archive_btn = outline_btn("Archive consignment", 150,
                                       tip="Hide a consignment whose coils are all empty (nothing is deleted)")
        actions.addWidget(mk_label("Movements of the selected coil", 9.5, INK, QFont.Weight.DemiBold))
        actions.addStretch(1)
        actions.addWidget(self.to_withdraw_btn)
        actions.addWidget(self.archive_btn)
        lay.addLayout(actions)

        self.moves_table = styled_table(["When", "Type", "kg", "Job", "Note"], 24)
        self.moves_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.moves_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        mh = self.moves_table.horizontalHeader()
        mh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.moves_table.setFixedHeight(30 + 5 * 24 + 4)
        lay.addWidget(self.moves_table)

        self.search_edit.textChanged.connect(self._fill_stock)
        self.material_filter.currentIndexChanged.connect(self._fill_stock)
        self.status_filter.currentIndexChanged.connect(self._fill_stock)
        self.archived_chk.toggled.connect(self._refresh_stock)
        self.refresh_btn.clicked.connect(self._refresh_stock)
        self.export_btn.clicked.connect(self._export_csv)
        self.stock_table.itemSelectionChanged.connect(self._stock_selection_changed)
        self.to_withdraw_btn.clicked.connect(self._to_withdraw_tab)
        self.archive_btn.clicked.connect(self._toggle_archive)

    def _refresh_stock(self, *_):
        """Reload from the database (keeps the filters and the selected coil)."""
        self._rows = self.db.stock_rows(include_archived=self.archived_chk.isChecked())
        for r in self._rows:
            r["state"] = coil_state(r["remaining_kg"], r["weight_kg"])
            r["available_kg"] = max(0.0, round(r["remaining_kg"] - r["reserved_kg"], 3))
        self._fill_stock()
        self._refresh_withdraw_consignments()

    def _filtered_rows(self):
        q = self.search_edit.text().strip().lower()
        material = self.material_filter.currentData()
        status = self.status_filter.currentData()
        out = []
        for r in self._rows:
            if q and q not in ("%s %s %s %s" % (r["code"], r["consignment"], r["supplier"], r["notes"])).lower():
                continue
            if material and r["material"] != material:
                continue
            if status == "instock" and r["state"] == "empty":
                continue
            if status in ("new", "partial", "low", "empty") and r["state"] != status:
                continue
            if status == "reserved" and r["reserved_kg"] <= 0:
                continue
            out.append(r)
        return out

    def _selected_coil(self):
        row = self.stock_table.currentRow()
        if row < 0:
            return None
        it = self.stock_table.item(row, 0)
        cid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((r for r in self._shown if r["id"] == cid), None)

    def _fill_stock(self, *_):
        keep = self._selected_coil()
        keep_id = keep["id"] if keep else None
        self._shown = self._filtered_rows()
        t = self.stock_table
        t.setSortingEnabled(False)
        t.setRowCount(len(self._shown))
        right = Qt.AlignmentFlag.AlignRight
        for i, r in enumerate(self._shown):
            label, color = STATES[r["state"]]
            first = cell(r["code"], bold=True)
            first.setData(Qt.ItemDataRole.UserRole, r["id"])
            t.setItem(i, 0, first)
            t.setItem(i, 1, cell(r["consignment"], color=MUTED))
            t.setItem(i, 2, cell(r["material"] or "-", color=MUTED))
            t.setItem(i, 3, cell(fmt_mm(r["thickness_mm"]), r["thickness_mm"], align=right))
            t.setItem(i, 4, cell(fmt_mm(r["width_mm"]), r["width_mm"], align=right))
            t.setItem(i, 5, cell(kg(r["weight_kg"]), r["weight_kg"], align=right))
            t.setItem(i, 6, cell(kg(r["remaining_kg"]), r["remaining_kg"], bold=True, align=right))
            t.setItem(i, 7, cell(kg(r["reserved_kg"]) if r["reserved_kg"] else "-", r["reserved_kg"],
                                 color=BLUE if r["reserved_kg"] else MUTED, align=right))
            t.setItem(i, 8, cell(kg(r["available_kg"]), r["available_kg"], align=right))
            t.setItem(i, 9, cell(r["planned_jobs"] or "-", color=MUTED))
            t.setItem(i, 10, cell(label, bold=True, color=color, align=Qt.AlignmentFlag.AlignCenter))
            t.setItem(i, 11, cell(r["received_on"] or "-", color=MUTED))
        t.setSortingEnabled(True)
        if keep_id is not None:
            for i in range(t.rowCount()):
                if t.item(i, 0).data(Qt.ItemDataRole.UserRole) == keep_id:
                    t.selectRow(i)
                    break
        rows = self._shown
        self.cards["coils"].set_value("{:,}".format(len(rows)))
        self.cards["remaining"].set_value(kg(sum(r["remaining_kg"] for r in rows)))
        self.cards["reserved"].set_value(kg(sum(min(r["reserved_kg"], r["remaining_kg"]) for r in rows)))
        self.cards["available"].set_value(kg(sum(r["available_kg"] for r in rows)))
        self.cards["low"].set_value("{} / {}".format(sum(1 for r in rows if r["state"] == "low"),
                                                     sum(1 for r in rows if r["state"] == "empty")))
        self._stock_selection_changed()

    def _stock_selection_changed(self):
        r = self._selected_coil()
        self.to_withdraw_btn.setEnabled(r is not None)
        m = self.moves_table
        m.setRowCount(0)
        if r is None:
            self.archive_btn.setEnabled(False)
            return
        mates = [x for x in self._rows if x["consignment_id"] == r["consignment_id"]]
        all_empty = all(x["state"] == "empty" for x in mates)
        self.archive_btn.setText("Restore consignment" if r["archived"] else "Archive consignment")
        self.archive_btn.setEnabled(bool(r["archived"]) or all_empty)
        moves = self.db.ledger(coil_id=r["id"], limit=50)
        m.setRowCount(len(moves))
        for i, mv in enumerate(moves):
            amount = mv["kg"]
            m.setItem(i, 0, cell(mv["ts"].replace("T", " "), color=MUTED))
            m.setItem(i, 1, cell(mv["kind"], bold=True))
            m.setItem(i, 2, cell("%+.3f" % amount, amount, bold=True, color=GREEN if amount > 0 else BAD,
                                 align=Qt.AlignmentFlag.AlignRight))
            m.setItem(i, 3, cell(str(mv["job_id"]) if mv["job_id"] else "-", color=MUTED))
            m.setItem(i, 4, cell(mv["note"], color=MUTED))

    def _export_csv(self):
        if not self._shown:
            QMessageBox.information(self, "Nothing To Export", "No coils are shown with the current filters.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Stock", "slitra_stock_%s.csv" % date.today().isoformat(),
                                              "CSV Files (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:      # utf-8-sig: Excel opens it correctly
                w = csv.writer(f)
                w.writerow(["Coil", "Consignment", "Material", "Supplier", "Thickness mm", "Width mm", "Received kg",
                            "Remaining kg", "Reserved kg", "Available kg", "Planned in", "Status", "Received on"])
                for r in self._shown:
                    w.writerow([r["code"], r["consignment"], r["material"], r["supplier"], r["thickness_mm"],
                                r["width_mm"], r["weight_kg"], r["remaining_kg"], r["reserved_kg"], r["available_kg"],
                                r["planned_jobs"], STATES[r["state"]][0], r["received_on"]])
        except OSError as e:
            QMessageBox.critical(self, "Export Failed", str(e))
            return
        self.say("Exported %d coils to %s" % (len(self._shown), os.path.basename(path)))

    def _toggle_archive(self):
        r = self._selected_coil()
        if r is None:
            return
        restoring = bool(r["archived"])
        answer = QMessageBox.question(
            self, "Restore Consignment" if restoring else "Archive Consignment",
            ("Show consignment '%s' again in the stock lists?" if restoring else
             "Hide consignment '%s' from the stock lists?\nNothing is deleted: tick 'Show archived' to see it again.")
            % r["consignment"],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.db.archive_consignment(r["consignment_id"], archived=not restoring)
        self._refresh_stock()

    def _to_withdraw_tab(self):
        r = self._selected_coil()
        if r is not None:
            self.preselect(r["id"], "withdraw" if r["remaining_kg"] > 0.001 else "return")

    # ======================================================================== RECEIVE
    def _build_receive_tab(self):
        lay = QVBoxLayout(self.tab_receive)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        lay.addWidget(SectionTitle("Receive Coils into Stock"))

        info = QFrame()
        info.setObjectName("Panel")
        info.setStyleSheet(PANEL_QSS)
        form = QFormLayout(info)
        form.setContentsMargins(12, 10, 12, 10)
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(10)
        self.consignment_edit = style_edit(QLineEdit(), 220)
        self.consignment_edit.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.consignment_edit.setPlaceholderText("Pick the material to get a code, or type one")
        self.supplier_edit = style_edit(QLineEdit(), 220)
        self.supplier_edit.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.supplier_edit.setPlaceholderText("optional")
        self.material_combo = MaterialCombo(MATERIAL_TYPES)
        self.received_edit = QDateEdit()
        self.received_edit.setCalendarPopup(True)
        self.received_edit.setDate(QDate.currentDate())
        self.received_edit.setDisplayFormat("yyyy-MM-dd")
        self.received_edit.setFont(make_font(9))
        self.received_edit.setFixedWidth(120)
        for label, w in (("Material type:", self.material_combo), ("Consignment:", self.consignment_edit),
                         ("Supplier:", self.supplier_edit), ("Received on:", self.received_edit)):
            form.addRow(mk_label(label), w)
        lay.addWidget(info)

        coils = QFrame()
        coils.setObjectName("Panel")
        coils.setStyleSheet(PANEL_QSS)
        cl = QVBoxLayout(coils)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        quick = QHBoxLayout()
        quick.setSpacing(8)
        quick.addWidget(mk_label("Coils", 10, INK, QFont.Weight.DemiBold))
        quick.addSpacing(16)
        quick.addWidget(mk_label("Add", 9, MUTED))
        self.quick_count = QSpinBox()
        self.quick_count.setRange(1, 500)
        self.quick_count.setFixedWidth(64)
        quick.addWidget(self.quick_count)
        self.quick_thick = style_num_edit(QLineEdit(), 80)
        self.quick_thick.setPlaceholderText("Thick")
        self.quick_width = style_num_edit(QLineEdit(), 80)
        self.quick_width.setPlaceholderText("Width")
        self.quick_weight = style_num_edit(QLineEdit(), 90)
        self.quick_weight.setPlaceholderText("kg (opt.)")
        for w in (self.quick_thick, self.quick_width, self.quick_weight):
            quick.addWidget(w)
        self.quick_btn = outline_btn("Add rows", 80, tip="Add that many rows with this thickness / width / weight")
        self.paste_btn = outline_btn("Paste weights", 110,
                                     tip="Paste a column of weights copied from Excel (uses the thickness and width above for new rows)")
        self.filldown_btn = outline_btn("Fill down", 80, tip="Copy the first row's thickness and width into the empty cells below")
        self.remove_last_btn = outline_btn("Remove last", 96)
        quick.addStretch(1)
        for b in (self.quick_btn, self.paste_btn, self.filldown_btn, self.remove_last_btn):
            quick.addWidget(b)
        cl.addLayout(quick)

        self.coils_table = styled_table(["Coil", "Thickness (mm)", "Width (mm)", "Weight (kg)", "Notes", ""])
        self.coils_table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        self.coils_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.coils_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        for c in (1, 2, 3, 4):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(0, 150)
        hh.resizeSection(5, 40)
        cl.addWidget(self.coils_table, 1)
        self.total_weight_lbl = mk_label("Total weight: 0.000 kg", 9, MUTED)
        cl.addWidget(self.total_weight_lbl)
        lay.addWidget(coils, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.reset_btn = outline_btn("Clear form", 90)
        self.save_btn = outline_btn("Add to Stock", 120, primary=True)
        btns.addWidget(self.reset_btn)
        btns.addWidget(self.save_btn)
        lay.addLayout(btns)

        self.quick_btn.clicked.connect(self._quick_add)
        self.paste_btn.clicked.connect(self._paste_weights)
        self.filldown_btn.clicked.connect(self._fill_down)
        self.remove_last_btn.clicked.connect(self._remove_last_coil_row)
        self.reset_btn.clicked.connect(self._reset_receive_form)
        self.save_btn.clicked.connect(self._save_receive)
        self.consignment_edit.textChanged.connect(self._renumber_coil_names)
        self.material_combo.changed.connect(self._on_receive_material_changed)
        self.coils_table.itemChanged.connect(self._update_total_weight)
        self._add_coil_row()                      # start with one blank row

    def _coil_prefix(self):
        return self.consignment_edit.text().strip() or "CONSIGNMENT"

    def _add_coil_row(self, thick="", width="", weight="", notes=""):
        t = self.coils_table
        r = t.rowCount()
        t.insertRow(r)
        name = QTableWidgetItem("%s-%d" % (self._coil_prefix(), r + 1))    # exactly what the DB will store
        name.setTextAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        name.setFlags(Qt.ItemFlag.ItemIsEnabled)
        name.setForeground(QColor(MUTED))
        t.setItem(r, 0, name)
        for c, val in enumerate([thick, width, weight, notes]):
            item = QTableWidgetItem(val)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if c < 3
                                  else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            t.setItem(r, c + 1, item)
        btn = QPushButton("x")
        btn.setFixedSize(24, 24)
        btn.setFont(make_font(9, QFont.Weight.DemiBold))
        btn.setToolTip("Remove this coil")
        btn.clicked.connect(lambda _checked=False, b=btn: self._delete_row_of(b))
        t.setCellWidget(r, 5, btn)
        self._update_total_weight()

    def _delete_row_of(self, btn):
        """Delete the row this button sits in (found at click time: row numbers shift after a removal)."""
        for r in range(self.coils_table.rowCount()):
            if self.coils_table.cellWidget(r, 5) is btn:
                self.coils_table.removeRow(r)
                break
        self._renumber_coil_names()
        self._update_total_weight()

    def _remove_last_coil_row(self):
        n = self.coils_table.rowCount()
        if n > 0:
            self.coils_table.removeRow(n - 1)
            self._renumber_coil_names()
            self._update_total_weight()

    def _renumber_coil_names(self, _text=None):
        prefix = self._coil_prefix()
        for r in range(self.coils_table.rowCount()):
            item = self.coils_table.item(r, 0)
            if item is not None:
                item.setText("%s-%d" % (prefix, r + 1))

    def _update_total_weight(self, _item=None):
        total, n = 0.0, 0
        for r in range(self.coils_table.rowCount()):
            it = self.coils_table.item(r, 3)
            v = parse_weight(it.text()) if it else None
            if v:
                total += v
                n += 1
        self.total_weight_lbl.setText("{} coil{} with a weight   |   Total weight: {:,.3f} kg".format(n, "" if n == 1 else "s", total))

    def _drop_blank_starter_row(self):
        """A single untouched starter row is replaced instead of being left empty at the top."""
        t = self.coils_table
        if t.rowCount() == 1 and not any(t.item(0, c).text().strip() for c in (1, 2, 3, 4)):
            t.removeRow(0)

    def _quick_add(self):
        t, w, wt = self.quick_thick.text().strip(), self.quick_width.text().strip(), self.quick_weight.text().strip()
        self._drop_blank_starter_row()
        for _ in range(self.quick_count.value()):
            self._add_coil_row(t, w, wt)

    def _paste_weights(self):
        toks = [x for x in parse_pasted_numbers(QGuiApplication.clipboard().text()) if parse_weight(x)]
        if not toks:
            self.say("Nothing to paste: copy a column of weights from Excel first.", BAD)
            return
        t, w = self.quick_thick.text().strip(), self.quick_width.text().strip()
        self._drop_blank_starter_row()
        start = self.coils_table.rowCount()
        for tok in toks:
            self._add_coil_row(t, w, tok)
        self._update_total_weight()
        self.say("Pasted %d weights (rows %d to %d)." % (len(toks), start + 1, start + len(toks)))

    def _fill_down(self):
        t = self.coils_table
        if t.rowCount() < 2:
            return
        for c in (1, 2):
            first = t.item(0, c).text().strip()
            if not first:
                continue
            for r in range(1, t.rowCount()):
                if not t.item(r, c).text().strip():
                    t.item(r, c).setText(first)

    def _on_receive_material_changed(self, material):
        """Propose the consignment code from the material (same rule as the main screen)."""
        current = self.consignment_edit.text().strip()
        if not material:
            if current and current == self._auto_cons:
                self.consignment_edit.clear()
                self._auto_cons = ""
            return
        if not current or current == self._auto_cons:
            try:
                code = self.db.next_consignment_code(material)
            except Exception:
                return
            self._auto_cons = code
            self.consignment_edit.setText(code)

    def _reset_receive_form(self):
        self.consignment_edit.clear()
        self.supplier_edit.clear()
        self.material_combo.set_value(None)
        self._auto_cons = ""
        for ed in (self.quick_thick, self.quick_width, self.quick_weight):
            ed.clear()
        self.coils_table.setRowCount(0)
        self._add_coil_row()

    def _validate_receive(self):
        consignment = self.consignment_edit.text().strip()
        if not consignment:
            raise ValueError("Consignment name is required")
        if not self.material_combo.value():
            raise ValueError("Select the material type")
        coils = []
        for r in range(self.coils_table.rowCount()):
            def txt(c):
                it = self.coils_table.item(r, c)
                return (it.text() if it else "").strip()
            thick, width, weight, notes = txt(1), txt(2), txt(3), txt(4)
            if not thick and not width and not weight:
                continue                    # an empty row is ignored
            if not thick or not width or not weight:
                raise ValueError("Coil %d: thickness, width and weight are all required" % (r + 1))
            thick_f, width_f, weight_f = parse_num(thick), parse_num(width), parse_num(weight)
            if thick_f is None or width_f is None or weight_f is None:
                raise ValueError("Coil %d: thickness, width and weight must be numbers above 0" % (r + 1))
            if not (core.THICKNESS_MIN <= thick_f <= core.THICKNESS_MAX):
                raise ValueError("Coil %d: thickness must be %.2f to %.2f mm" % (r + 1, core.THICKNESS_MIN, core.THICKNESS_MAX))
            coils.append({"thickness_mm": thick_f, "width_mm": width_f, "weight_kg": weight_f, "notes": notes})
        if not coils:
            raise ValueError("Add at least one coil")
        return consignment, coils

    def _save_receive(self):
        try:
            consignment, coils = self._validate_receive()
        except ValueError as e:
            QMessageBox.warning(self, "Invalid Input", str(e))
            return
        try:
            self.db.add_consignment(consignment, coils, supplier=self.supplier_edit.text().strip(),
                                    material=self.material_combo.value(),
                                    received_on=self.received_edit.date().toString("yyyy-MM-dd"))
        except Exception as e:
            QMessageBox.critical(self, "Database Error", str(e))
            return
        total = sum(c["weight_kg"] for c in coils)
        self._reset_receive_form()
        self.search_edit.setText(consignment)
        self.status_filter.setCurrentIndex(0)                   # "All coils": the new ones must be visible
        self._refresh_stock()
        self.say("Received %d coil%s as %s (%s kg)" % (len(coils), "" if len(coils) == 1 else "s", consignment, kg(total)), GREEN)
        self.tabs.setCurrentIndex(0)

    # ======================================================================== WITHDRAW / RETURN
    def _build_withdraw_tab(self):
        lay = QVBoxLayout(self.tab_withdraw)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        lay.addWidget(SectionTitle("Withdraw / Return Stock"))

        top = QFrame()
        top.setObjectName("Panel")
        top.setStyleSheet(PANEL_QSS)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 10, 12, 10)
        tl.setSpacing(10)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Withdraw from stock", "withdraw")
        self.mode_combo.addItem("Return to stock", "return")
        self.w_cons_combo = QComboBox()
        for cb in (self.mode_combo, self.w_cons_combo):
            cb.setFixedHeight(26)
            cb.setFont(make_font(9))
        self.w_cons_combo.setMinimumWidth(300)
        tl.addWidget(mk_label("Action:"))
        tl.addWidget(self.mode_combo)
        tl.addSpacing(12)
        tl.addWidget(mk_label("Consignment:"))
        tl.addWidget(self.w_cons_combo, 1)
        lay.addWidget(top)

        hint = mk_label("Tick the coils and type how many kg. Withdraw takes the weight out of stock (the default is "
                        "everything that is left). Return puts weight back, never above the received weight.", 8.5, MUTED)
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.w_table = styled_table(["", "Coil", "Received (kg)", "Remaining (kg)", "Reserved / planned in", "kg to move"])
        self.w_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.w_table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        hh = self.w_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.resizeSection(0, 34)
        for c in (1, 2, 3, 4, 5):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.w_table, 1)

        form = QHBoxLayout()
        form.setSpacing(8)
        form.addWidget(mk_label("Reason:"))
        self.reason_edit = style_edit(QLineEdit(), 360)
        self.reason_edit.setMaximumWidth(16777215)              # style_edit fixes the width: let it grow
        self.reason_edit.setMinimumWidth(360)
        self.reason_edit.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.reason_edit.setPlaceholderText("Reason / job reference (e.g. sample cut, damaged, returned from line 2)")
        form.addWidget(self.reason_edit, 1)
        lay.addLayout(form)

        self.w_summary = mk_label("", 10, INK, QFont.Weight.DemiBold)
        lay.addWidget(self.w_summary)

        btns = QHBoxLayout()
        self.sel_all_btn = outline_btn("Select all", 90)
        self.sel_none_btn = outline_btn("Select none", 96)
        self.record_btn = outline_btn("Record", 140, primary=True)
        btns.addWidget(self.sel_all_btn)
        btns.addWidget(self.sel_none_btn)
        btns.addStretch(1)
        btns.addWidget(self.record_btn)
        lay.addLayout(btns)

        self._w_coils = []                    # the coils of the chosen consignment (rows of self._rows)
        self._w_building = False
        self.mode_combo.currentIndexChanged.connect(self._fill_withdraw_table)
        self.w_cons_combo.currentIndexChanged.connect(self._fill_withdraw_table)
        self.w_table.itemChanged.connect(self._w_item_changed)
        self.sel_all_btn.clicked.connect(lambda: self._w_select(True))
        self.sel_none_btn.clicked.connect(lambda: self._w_select(False))
        self.record_btn.clicked.connect(self._save_withdraw)

    def _mode(self):
        return self.mode_combo.currentData()

    def _refresh_withdraw_consignments(self):
        """Consignments (not archived) for the Withdraw / Return tab; keeps the chosen one."""
        keep = self.w_cons_combo.currentData()
        self.w_cons_combo.blockSignals(True)
        self.w_cons_combo.clear()
        seen = {}
        for r in self._rows:
            if r["archived"] or r["consignment_id"] in seen:
                continue
            seen[r["consignment_id"]] = r["consignment"]
        for cid, name in seen.items():
            left = sum(x["remaining_kg"] for x in self._rows if x["consignment_id"] == cid)
            self.w_cons_combo.addItem("%s   (%s kg left)" % (name, kg(left)), cid)
        idx = self.w_cons_combo.findData(keep)
        self.w_cons_combo.setCurrentIndex(idx if idx >= 0 else (0 if self.w_cons_combo.count() else -1))
        self.w_cons_combo.blockSignals(False)
        self._fill_withdraw_table()

    def _fill_withdraw_table(self, *_):
        cid = self.w_cons_combo.currentData()
        self._w_coils = [r for r in self._rows if r["consignment_id"] == cid]
        mode = self._mode()
        self._w_building = True
        t = self.w_table
        t.setRowCount(len(self._w_coils))
        for i, r in enumerate(self._w_coils):
            usable = r["remaining_kg"] > 0.001 if mode == "withdraw" else r["remaining_kg"] < r["weight_kg"] - 0.0005
            chk = QTableWidgetItem("")
            chk.setFlags((Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled) if usable else Qt.ItemFlag.NoItemFlags)
            chk.setCheckState(Qt.CheckState.Unchecked)
            t.setItem(i, 0, chk)
            t.setItem(i, 1, cell(r["code"], bold=True, color=INK if usable else MUTED))
            t.setItem(i, 2, cell(kg(r["weight_kg"]), align=Qt.AlignmentFlag.AlignRight, color=MUTED))
            t.setItem(i, 3, cell(kg(r["remaining_kg"]), bold=True, align=Qt.AlignmentFlag.AlignRight))
            reserved = ("%s kg in %s" % (kg(r["reserved_kg"]), r["planned_jobs"])) if r["reserved_kg"] else "-"
            t.setItem(i, 4, cell(reserved, color=BLUE if r["reserved_kg"] else MUTED))
            kg_cell = cell("", align=Qt.AlignmentFlag.AlignRight, editable=usable)
            if usable:
                kg_cell.setBackground(QColor(EDIT_BG))        # the cell you type in
            t.setItem(i, 5, kg_cell)
        self._w_building = False
        self.record_btn.setText("Record withdrawal" if mode == "withdraw" else "Record return")
        self._w_update_summary()

    def _w_default_kg(self, r):
        return r["remaining_kg"] if self._mode() == "withdraw" else round(r["weight_kg"] - r["remaining_kg"], 3)

    def _w_item_changed(self, item):
        if self._w_building:
            return
        row = item.row()
        if item.column() == 0 and 0 <= row < len(self._w_coils):
            self._w_building = True
            kg_item = self.w_table.item(row, 5)
            if item.checkState() == Qt.CheckState.Checked:
                if not kg_item.text().strip():
                    kg_item.setText(fmt_weight(self._w_default_kg(self._w_coils[row])))
            else:
                kg_item.setText("")
            self._w_building = False
        self._w_update_summary()

    def _w_select(self, on):
        for i in range(self.w_table.rowCount()):
            it = self.w_table.item(i, 0)
            if it.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _w_collect(self):
        """{coil_id: kg} of the ticked rows, or ValueError with the first mistake."""
        mode = self._mode()
        out = {}
        for i, r in enumerate(self._w_coils):
            if self.w_table.item(i, 0).checkState() != Qt.CheckState.Checked:
                continue
            v = parse_weight(self.w_table.item(i, 5).text())
            if v is None:
                raise ValueError("%s: type the kg to %s (a number above 0)." % (r["code"], "withdraw" if mode == "withdraw" else "return"))
            if mode == "withdraw" and v > r["remaining_kg"] + 0.0005:
                raise ValueError("%s has only %s kg left, %s kg were asked." % (r["code"], kg(r["remaining_kg"]), kg(v)))
            if mode == "return" and r["remaining_kg"] + v > r["weight_kg"] + 0.0005:
                raise ValueError("%s would hold more than the %s kg it was received with." % (r["code"], kg(r["weight_kg"])))
            out[r["id"]] = v
        if not out:
            raise ValueError("Tick at least one coil.")
        return out

    def _w_update_summary(self):
        total, n = 0.0, 0
        for i in range(self.w_table.rowCount()):
            if self.w_table.item(i, 0).checkState() == Qt.CheckState.Checked:
                v = parse_weight(self.w_table.item(i, 5).text())
                n += 1
                total += v or 0.0
        verb = "withdraw" if self._mode() == "withdraw" else "return"
        self.w_summary.setText("%d coil%s ticked: %s kg to %s" % (n, "" if n == 1 else "s", kg(total), verb) if n else "No coil ticked")

    def preselect(self, coil_id, mode="withdraw"):
        """Jump to the Withdraw / Return tab with this coil ticked."""
        coil = next((r for r in self._rows if r["id"] == coil_id), None)
        if coil is None:
            return
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(self.mode_combo.findData(mode))
        self.mode_combo.blockSignals(False)
        self.w_cons_combo.setCurrentIndex(self.w_cons_combo.findData(coil["consignment_id"]))
        self._fill_withdraw_table()
        for i, r in enumerate(self._w_coils):
            if r["id"] == coil_id:
                self.w_table.item(i, 0).setCheckState(Qt.CheckState.Checked)
        self.tabs.setCurrentIndex(2)

    def _save_withdraw(self):
        try:
            items = self._w_collect()
        except ValueError as e:
            QMessageBox.warning(self, "Invalid Input", str(e))
            return
        mode = self._mode()
        by_id = {r["id"]: r for r in self._w_coils}
        reason = self.reason_edit.text().strip()
        if mode == "withdraw":
            clash = ["%s (%s kg reserved in %s)" % (by_id[i]["code"], kg(by_id[i]["reserved_kg"]), by_id[i]["planned_jobs"])
                     for i, v in items.items()
                     if by_id[i]["reserved_kg"] > 0 and by_id[i]["remaining_kg"] - v < by_id[i]["reserved_kg"] - 0.0005]
            if clash:
                answer = QMessageBox.question(
                    self, "Coils Are Planned",
                    "This would leave less stock than an open job order needs:\n\n" + "\n".join(clash) +
                    "\n\nThat job can then no longer be marked Done.\n\nWithdraw anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return
        try:
            if mode == "withdraw":
                self.db.withdraw_coils(items, note="withdrawal: " + (reason or "stock withdrawal"), kind="adjust")
            else:
                self.db.credit_coils(items, note="return: " + (reason or "returned to stock"), kind="return")
        except SlitraDBError as e:
            QMessageBox.critical(self, "Database Error", str(e))
            return
        total = sum(items.values())
        self.reason_edit.clear()
        self._refresh_stock()
        self.say("%s %d coil%s, %s kg" % ("Withdrew" if mode == "withdraw" else "Returned", len(items),
                                         "" if len(items) == 1 else "s", kg(total)), GREEN)
        self.tabs.setCurrentIndex(0)


# ============================================================================================================
class StockRecallDialog(QDialog):
    """Pick coils that are already in stock to fill the Input Parameters.
    result: selection() -> dict(consignment, material, thickness, width, coils=[dict(id, code, kg)])"""

    THICK_TOL = 0.005
    WIDTH_TOL = 0.5

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Recall from Stock")
        self.setModal(True)
        self.setStyleSheet("QDialog{background:%s;}" % WINDOW_BG)
        self.setMinimumSize(980, 560)
        self.resize(1040, 620)
        self._groups = []                # one dict per consignment that still has stock
        self._visible = []
        self._coils = []                 # coils of the chosen consignment (with stock)
        self._building = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)
        outer.addWidget(SectionTitle("Recall from Stock"))
        hint = mk_label("Choose a consignment, tick its coils and press 'Use these coils'. The consignment, material, "
                        "thickness, width and the weight of every coil are filled in for you.", 8.5, MUTED)
        hint.setWordWrap(True)
        outer.addWidget(hint)

        bar = QHBoxLayout()
        self.search_edit = style_edit(QLineEdit(), 240)
        self.search_edit.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.search_edit.setPlaceholderText("Search consignment, supplier...")
        self.search_edit.setClearButtonEnabled(True)
        bar.addWidget(self.search_edit)
        bar.addStretch(1)
        outer.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.cons_table = styled_table(["Consignment", "Material", "Thick (mm)", "Width (mm)", "Coils", "Remaining (kg)"])
        self.cons_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cons_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cons_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        ch = self.cons_table.horizontalHeader()
        ch.setMinimumSectionSize(48)
        for c, w in ((1, 74), (2, 84), (3, 84), (4, 56), (5, 116)):
            ch.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            ch.resizeSection(c, w)
        ch.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        body.addWidget(self.cons_table, 5)

        self.coil_table = styled_table(["", "Coil", "Remaining (kg)", "Received (kg)", "Planned in"])
        self.coil_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.coil_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        kh = self.coil_table.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        kh.resizeSection(0, 34)
        for c in (1, 2, 3):
            kh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        body.addWidget(self.coil_table, 4)
        outer.addLayout(body, 1)

        self.summary = mk_label("", 10, INK, QFont.Weight.DemiBold)
        self.warning = mk_label("", 9, BAD)
        self.warning.setWordWrap(True)
        outer.addWidget(self.summary)
        outer.addWidget(self.warning)

        btns = QHBoxLayout()
        self.all_btn = outline_btn("Select all", 90)
        self.none_btn = outline_btn("Select none", 96)
        self.cancel_btn = outline_btn("Cancel", 80)
        self.ok_btn = outline_btn("Use these coils", 130, primary=True)
        btns.addWidget(self.all_btn)
        btns.addWidget(self.none_btn)
        btns.addStretch(1)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.ok_btn)
        outer.addLayout(btns)

        self.search_edit.textChanged.connect(self._fill_groups)
        self.cons_table.itemSelectionChanged.connect(self._group_selected)
        self.coil_table.itemChanged.connect(self._coil_ticked)
        self.all_btn.clicked.connect(lambda: self._tick_all(True))
        self.none_btn.clicked.connect(lambda: self._tick_all(False))
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn.clicked.connect(self.accept)

        self._load()

    # -- data
    def _load(self):
        groups = {}
        for r in self.db.stock_rows():
            if r["remaining_kg"] <= 0.001:
                continue
            g = groups.setdefault(r["consignment_id"], dict(id=r["consignment_id"], name=r["consignment"],
                                                            material=r["material"], supplier=r["supplier"],
                                                            received_on=r["received_on"], coils=[]))
            g["coils"].append(r)
        self._groups = list(groups.values())
        self._fill_groups()

    def _fill_groups(self, *_):
        q = self.search_edit.text().strip().lower()
        self._visible = [g for g in self._groups if not q or q in ("%s %s" % (g["name"], g["supplier"])).lower()]
        t = self.cons_table
        t.setSortingEnabled(False)
        t.setRowCount(len(self._visible))
        right = Qt.AlignmentFlag.AlignRight
        for i, g in enumerate(self._visible):
            th = sorted({c["thickness_mm"] for c in g["coils"]})
            wd = sorted({c["width_mm"] for c in g["coils"]})
            th_txt = fmt_mm(th[0]) if len(th) == 1 else "%s-%s" % (fmt_mm(th[0]), fmt_mm(th[-1]))
            wd_txt = fmt_mm(wd[0]) if len(wd) == 1 else "%s-%s" % (fmt_mm(wd[0]), fmt_mm(wd[-1]))
            first = cell(g["name"], bold=True)
            first.setData(Qt.ItemDataRole.UserRole, g["id"])
            first.setToolTip("Supplier: %s\nReceived on: %s" % (g["supplier"] or "-", g["received_on"] or "-"))
            t.setItem(i, 0, first)
            t.setItem(i, 1, cell(g["material"] or "-", color=MUTED))
            t.setItem(i, 2, cell(th_txt, th[0], align=right))
            t.setItem(i, 3, cell(wd_txt, wd[0], align=right))
            t.setItem(i, 4, cell(str(len(g["coils"])), len(g["coils"]), align=right))
            total = sum(c["remaining_kg"] for c in g["coils"])
            t.setItem(i, 5, cell(kg(total), total, bold=True, align=right))
        t.setSortingEnabled(True)
        if self._visible:
            t.selectRow(0)
        else:
            self.coil_table.setRowCount(0)
            self._coils = []
            self._update()

    def _group(self):
        row = self.cons_table.currentRow()
        if row < 0:
            return None
        it = self.cons_table.item(row, 0)
        gid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((g for g in self._groups if g["id"] == gid), None)

    def _group_selected(self):
        g = self._group()
        self._coils = list(g["coils"]) if g else []
        self._building = True
        t = self.coil_table
        t.setRowCount(len(self._coils))
        for i, r in enumerate(self._coils):
            chk = QTableWidgetItem("")
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            # coils that an open job order already plans are not ticked by default
            chk.setCheckState(Qt.CheckState.Unchecked if r["planned_jobs"] else Qt.CheckState.Checked)
            t.setItem(i, 0, chk)
            t.setItem(i, 1, cell(r["code"], bold=True))
            t.setItem(i, 2, cell(kg(r["remaining_kg"]), bold=True, align=Qt.AlignmentFlag.AlignRight))
            t.setItem(i, 3, cell(kg(r["weight_kg"]), color=MUTED, align=Qt.AlignmentFlag.AlignRight))
            t.setItem(i, 4, cell(r["planned_jobs"] or "-", color=AMBER if r["planned_jobs"] else MUTED))
        self._building = False
        self._update()

    def _coil_ticked(self, _item):
        if not self._building:
            self._update()

    def _tick_all(self, on):
        self._building = True
        for i in range(self.coil_table.rowCount()):
            self.coil_table.item(i, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self._building = False
        self._update()

    def _ticked(self):
        return [r for i, r in enumerate(self._coils) if self.coil_table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def _update(self):
        chosen = self._ticked()
        total = sum(r["remaining_kg"] for r in chosen)
        self.summary.setText("%d coil%s ticked, %s kg" % (len(chosen), "" if len(chosen) == 1 else "s", kg(total))
                             if chosen else "No coil ticked")
        problems = []
        note = ""
        if chosen:
            if max(r["thickness_mm"] for r in chosen) - min(r["thickness_mm"] for r in chosen) > self.THICK_TOL:
                problems.append("The ticked coils have different thicknesses.")
            if max(r["width_mm"] for r in chosen) - min(r["width_mm"] for r in chosen) > self.WIDTH_TOL:
                problems.append("The ticked coils have different widths.")
            planned = [r["code"] for r in chosen if r["planned_jobs"]]
            if planned:
                note = "Already planned in an open job order: %s." % ", ".join(planned)
        if problems:
            self.warning.setStyleSheet("color:%s;" % BAD)
            self.warning.setText(" ".join(problems) + " Tick coils that match.")
        else:
            self.warning.setStyleSheet("color:%s;" % (AMBER if note else BAD))
            self.warning.setText(note)
        self.ok_btn.setEnabled(bool(chosen) and not problems)

    def selection(self):
        """What the Input Parameters need (call after the dialog was accepted)."""
        g, chosen = self._group(), self._ticked()
        if g is None or not chosen:
            return None
        return dict(consignment=g["name"], material=g["material"], thickness=chosen[0]["thickness_mm"],
                    width=chosen[0]["width_mm"],
                    coils=[dict(id=r["id"], code=r["code"], kg=r["remaining_kg"]) for r in chosen])
