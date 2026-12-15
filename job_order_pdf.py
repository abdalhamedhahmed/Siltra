"""
job_order_pdf.py - Job Order PDF renderer using ReportLab canvas (design v2).

This module renders the Slitra Job Order PDF exactly as specified in
job_order_pdf_design.py (the design skeleton), but using real app data passed
from reports.build_report_data() instead of the sample data.

Page: A4 portrait, 12mm margins. Two spacing presets: NORMAL / COMPACT.
Font: Segoe UI (Windows) → Liberation Sans → DejaVu Sans → Helvetica.
Statuses: final / draft / cancelled.
"""
import math
import os
import sys

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle

# Ensure 'src' is importable as a top-level package regardless of CWD,
# so we can import app_info for branding.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from material_calc import MATERIAL_DENSITY
from view_models import knife_rows, knife_positions


# ---------------------------------------------------------------- palette (same as the app)
RED = "#D32F2F"
INK = "#1F2933"
MUTED = "#5B6775"
LINE = "#D5DAE1"
PANEL = "#F2F4F7"
GREEN = "#2E7D32"
BAD = "#C62828"
SCRAP_RED = "#E24B4A"
BLUE = "#3E7CB1"
TINT_RED = "#FDECEC"
SIZE_COLORS = ["#EF9F27", "#85B7EB", "#97C459", "#AFA9EC", "#ED93B1", "#5DCAA5", "#F0997B"]

# ---------------------------------------------------------------- page geometry (all in mm, measured from the top)
PAGE_W, PAGE_H = 210.0, 297.0
M = 12.0                      # left / right / top margin
CW = PAGE_W - 2 * M           # content width = 186
FOOTER_TOP = 285.0            # baseline of the footer text
BOTTOM = 280.0                # content must end above this

NORMAL = dict(row=6.0, head=6.4, card=14.5, bar=10.5, after_cards=7.0, after_coils=11.0, after_plan=10.0, knife_gap=5.0, after_bar=4.5,
              notes=14.0, sign=19.0, after_notes=5.0)
COMPACT = dict(row=5.5, head=6.0, card=12.2, bar=9.0, after_cards=6.0, after_coils=7.0, after_plan=7.0, knife_gap=3.5, after_bar=3.0,
               notes=9.0, sign=16.0, after_notes=3.5)


# ---------------------------------------------------------------- fonts
def _register_fonts():
    candidates = [
        ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for reg, bold in candidates:
        if os.path.exists(reg) and os.path.exists(bold):
            pdfmetrics.registerFont(TTFont("UI", reg))
            pdfmetrics.registerFont(TTFont("UI-Bold", bold))
            return "UI", "UI-Bold"
    return "Helvetica", "Helvetica-Bold"


FONT, FONT_B = _register_fonts()


# ---------------------------------------------------------------- number formats (no ".0" noise)
def f_int(v):
    return "{:,.0f}".format(v)


def f_kg(v):
    return "{:,.2f}".format(v)


def f_m(v):
    return "{:,.1f}".format(v)


def f_mm(v):
    return ("{:.2f}".format(v)).rstrip("0").rstrip(".") if abs(v - round(v)) > 1e-9 else "{:.0f}".format(v)


# ---------------------------------------------------------------- the numbers (same rules as the app)
def derive(d):
    """Everything the PDF prints, computed from the job inputs."""
    n = len(d["coil_weights"])
    if n == 0:
        raise ValueError("the job order has no coils")
    total_w = math.fsum(d["coil_weights"])
    avg = total_w / n
    width, th = d["coil_width"], d["thickness"]
    if not width or width <= 0:
        raise ValueError("the coil width must be above 0")
    if not th or th <= 0:
        raise ValueError("the thickness must be above 0")
    if d["material"] not in MATERIAL_DENSITY:
        raise ValueError("unknown material: %r" % (d["material"],))
    dens = MATERIAL_DENSITY[d["material"]]
    lengths = [w * 1000.0 / (width * th * dens) for w in d["coil_weights"]]
    sizes, qty = d["sizes"], d["qty"]
    used = sum(s * q for s, q in zip(sizes, qty))
    scrap = d["scrap_mm"]
    wps = [avg * s / width for s in sizes]
    total_qty = [q * n for q in qty]
    total_wt = [t * w for t, w in zip(total_qty, wps)]
    scrap_per = scrap / width * avg
    krows = knife_rows(sizes, qty, scrap)
    knives = knife_positions(krows)
    return dict(n=n, total_w=total_w, avg=avg, lengths=lengths, total_len=math.fsum(lengths), avg_len=math.fsum(lengths) / n,
                used=used, scrap=scrap, pct=scrap / width * 100.0, strips=sum(qty), wps=wps, total_qty=total_qty,
                total_wt=total_wt, scrap_per=scrap_per, scrap_total=scrap_per * n, knives=knives, knife_rows=krows,
                weight_ok=abs(math.fsum(total_wt) + scrap_per * n - total_w) < 0.05)


# ---------------------------------------------------------------- drawing helpers (y measured from the top, in mm)
class Pen:
    def __init__(self, c):
        self.c = c

    def y(self, top):
        return (PAGE_H - top) * mm

    def text(self, x, top, s, size=8.5, bold=False, color=INK, align="l"):
        c = self.c
        c.setFillColor(HexColor(color))
        c.setFont(FONT_B if bold else FONT, size)
        if align == "r":
            c.drawRightString(x * mm, self.y(top), s)
        elif align == "c":
            c.drawCentredString(x * mm, self.y(top), s)
        else:
            c.drawString(x * mm, self.y(top), s)

    def width(self, s, size=8.5, bold=False):
        return pdfmetrics.stringWidth(s, FONT_B if bold else FONT, size) / mm

    def rect(self, x, top, w, h, fill=None, stroke=None, lw=0.6, r=0.0, dash=None):
        c = self.c
        c.saveState()
        if fill:
            c.setFillColor(HexColor(fill))
        if stroke:
            c.setStrokeColor(HexColor(stroke))
            c.setLineWidth(lw)
        if dash:
            c.setDash(*dash)
        if r:
            c.roundRect(x * mm, self.y(top + h), w * mm, h * mm, r * mm, stroke=1 if stroke else 0, fill=1 if fill else 0)
        else:
            c.rect(x * mm, self.y(top + h), w * mm, h * mm, stroke=1 if stroke else 0, fill=1 if fill else 0)
        c.restoreState()

    def line(self, x1, top1, x2, top2, color=LINE, lw=0.5):
        c = self.c
        c.saveState()
        c.setStrokeColor(HexColor(color))
        c.setLineWidth(lw)
        c.line(x1 * mm, self.y(top1), x2 * mm, self.y(top2))
        c.restoreState()

    def fit(self, s, max_w, size=8.5, bold=False):
        """Shorten with an ellipsis if the text is wider than max_w (mm)."""
        if self.width(s, size, bold) <= max_w:
            return s
        while len(s) > 1 and self.width(s + "...", size, bold) > max_w:
            s = s[:-1]
        return s + "..."


class NumberedCanvas(canvas.Canvas):
    """Canvas that knows the total page count, so every footer can say 'Page 1 of 2'."""
    ctx = {}

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for i, state in enumerate(self._pages, start=1):
            self.__dict__.update(state)
            draw_footer(self, i, total, NumberedCanvas.ctx)
            super().showPage()
        super().save()


def draw_footer(c, page, total, ctx):
    p = Pen(c)
    p.line(M, FOOTER_TOP - 4.2, PAGE_W - M, FOOTER_TOP - 4.2, LINE, 0.5)
    p.text(M, FOOTER_TOP, "Slitra %s  |  ZAT AL-EMAD FACTORY" % ctx["app_version"], 7.5, False, MUTED)
    mid = ctx["job_number"] or "Draft: no job number"
    p.text(PAGE_W / 2, FOOTER_TOP, mid, 7.5, True, MUTED, "c")
    p.text(PAGE_W - M, FOOTER_TOP, "Page %d of %d" % (page, total), 7.5, False, MUTED, "r")
    if ctx["status"] == "final":
        p.text(PAGE_W / 2, FOOTER_TOP + 3.6, "Final job order: this document is locked and cannot be edited.", 6.5, False, MUTED, "c")
    elif ctx["status"] == "draft":
        p.text(PAGE_W / 2, FOOTER_TOP + 3.6, "Draft: not valid for production until it is made a Final Job Order.", 6.5, False, MUTED, "c")


def watermark(p, text, sub, color):
    c = p.c
    c.saveState()
    c.translate(PAGE_W / 2 * mm, PAGE_H / 2 * mm)
    c.rotate(38)
    c.setFillColor(HexColor(color))
    c.setFont(FONT_B, 96)
    c.drawCentredString(0, 0, text)
    c.setFont(FONT_B, 20)
    c.drawCentredString(0, -16 * mm, sub)
    c.restoreState()


# ---------------------------------------------------------------- the document
class JobOrderPDF:
    def __init__(self, path, data, status="final", compact=False):
        self.d, self.status = data, status
        self.k = COMPACT if compact else NORMAL
        self.x = derive(data)
        NumberedCanvas.ctx = dict(app_version=data["app_version"], job_number=data["job_number"] if status != "draft" else None, status=status)
        self.c = NumberedCanvas(path, pagesize=A4)
        self.c.setTitle("Job Order %s" % (data["job_number"] or "(draft)"))
        self.c.setAuthor("Slitra %s" % data["app_version"])
        self.c.setSubject("ZAT AL-EMAD FACTORY - coil slitting job order")
        self.p = Pen(self.c)
        self.page = 0
        self.top = 0.0

    # -- pages
    def new_page(self, first=False, label="continued"):
        if self.page:
            self.c.showPage()
        self.page += 1
        p, d = self.p, self.d
        if self.status == "draft":
            watermark(p, "DRAFT", "NOT FOR PRODUCTION", "#E9ECF0")
        elif self.status == "cancelled":
            watermark(p, "CANCELLED", "THIS JOB ORDER IS VOID", "#F7D6D6")
        if first:
            self.header()
        else:
            p.text(M, M + 4, "Job Order %s" % (d["job_number"] or "(draft)"), 10, True, INK)
            p.text(PAGE_W - M, M + 4, label, 8, False, MUTED, "r")
            p.line(M, M + 7, PAGE_W - M, M + 7, RED, 0.9)
            self.top = M + 12

    def ensure(self, h):
        if self.top + h > BOTTOM:
            self.new_page()

    # -- header (page 1)
    def header(self):
        p, d = self.p, self.d
        top = M
        # logo: the real file (logo.png) next to the program; a grey stand-in when it is missing
        logo = d.get("logo_path")
        if logo and os.path.exists(logo):
            self.c.drawImage(logo, M * mm, p.y(top + 22), 22 * mm, 22 * mm, preserveAspectRatio=True, mask="auto")
        else:
            p.rect(M, top, 22, 22, fill=PANEL, stroke=LINE, r=2)
            p.text(M + 11, top + 12.3, "logo.png", 7, False, MUTED, "c")
        tx = M + 27
        p.text(tx, top + 5.2, "ZAT AL-EMAD FACTORY", 9, True, MUTED)
        p.rect(tx, top + 8.2, 1.4, 8.4, fill=RED)
        p.text(tx + 4, top + 15.4, "JOB ORDER", 22, True, INK)
        p.text(tx, top + 21.2, "Coil slitting plan  |  Issued %s" % self.d["issued"].strftime("%Y-%m-%d  %H:%M"), 8, False, MUTED)
        # job number box (right)
        bw, bh = 64.0, 22.0
        bx = PAGE_W - M - bw
        if self.status == "final":
            p.rect(bx, top, bw, bh, fill=TINT_RED, stroke=RED, lw=1.1, r=2)
            p.text(bx + bw / 2, top + 5.6, "JOB NUMBER", 7, True, MUTED, "c")
            p.text(bx + bw / 2, top + 14.0, d["job_number"], 19, True, RED, "c")
            self.pill(bx + bw / 2, top + 16.9, "FINAL  -  LOCKED", RED, "#FFFFFF")
        elif self.status == "cancelled":
            p.rect(bx, top, bw, bh, fill="#FFFFFF", stroke=BAD, lw=1.1, r=2)
            p.text(bx + bw / 2, top + 5.6, "JOB NUMBER", 7, True, MUTED, "c")
            p.text(bx + bw / 2, top + 14.0, d["job_number"], 19, True, MUTED, "c")
            self.pill(bx + bw / 2, top + 16.9, "CANCELLED", BAD, "#FFFFFF")
        else:
            p.rect(bx, top, bw, bh, fill=PANEL, stroke="#AEB7C2", lw=0.9, r=2, dash=(2, 1.6))
            p.text(bx + bw / 2, top + 5.6, "JOB NUMBER", 7, True, MUTED, "c")
            p.text(bx + bw / 2, top + 13.2, "Not assigned yet", 12, True, MUTED, "c")
            self.pill(bx + bw / 2, top + 16.9, "DRAFT  -  INITIAL JOB ORDER", "#6B7280", "#FFFFFF")
        p.line(M, top + 25.0, PAGE_W - M, top + 25.0, RED, 1.1)
        self.top = top + 28.5

    def pill(self, cx, top, s, fill, fg):
        p = self.p
        w = p.width(s, 6.8, True) + 6
        p.rect(cx - w / 2, top, w, 4.0, fill=fill, r=2)
        p.text(cx, top + 2.95, s, 6.8, True, fg, "c")

    # -- building blocks
    def section(self, title, right_text=None, right_color=GREEN):
        self.ensure(12)
        p = self.p
        p.rect(M, self.top - 3.6, 1.3, 5.0, fill=RED)
        p.text(M + 3.4, self.top, title, 10.5, True, INK)
        if right_text:
            w = p.width(right_text, 7, True) + 7
            p.rect(PAGE_W - M - w, self.top - 3.6, w, 5.0, fill=right_color, r=1.2)
            p.text(PAGE_W - M - w / 2, self.top - 0.2, right_text, 7, True, "#FFFFFF", "c")
        self.top += 4.2

    def card(self, x, top, w, h, label, value, accent=BLUE, value_size=12):
        p = self.p
        p.rect(x, top, w, h, stroke=LINE, lw=0.6, r=1.2)
        p.rect(x, top + 0.6, 1.3, h - 1.2, fill=accent)
        p.text(x + 4, top + 4.2, label, 7, False, MUTED)
        p.text(x + 4, top + h - 3.2, p.fit(value, w - 6, value_size, True), value_size, True, INK)

    def table(self, x, cols, header, rows, aligns, styles=None, swatch_col=None, row_h=None, no_head=False, font=8.5):
        """cols = column widths in mm. rows = list of lists of strings. styles = per-row dict(bold, fill, color)."""
        p = self.p
        row_h = row_h or self.k["row"]
        HEAD_H = 0.0 if no_head else self.k["head"]
        tw = sum(cols)
        if not no_head:
            p.rect(x, self.top, tw, HEAD_H, fill=PANEL, stroke=LINE, lw=0.6)
            cx = x
            for w, h, a in zip(cols, header, aligns):
                self.cell(cx, self.top, w, HEAD_H, h, a, 7.5, True, MUTED)
                cx += w
            self.top += HEAD_H
        for i, row in enumerate(rows):
            st = (styles or {}).get(i, {})
            if st.get("fill"):
                p.rect(x, self.top, tw, row_h, fill=st["fill"])
            p.line(x, self.top + row_h, x + tw, self.top + row_h, LINE, 0.5)
            cx = x
            for j, (w, s, a) in enumerate(zip(cols, row, aligns)):
                if swatch_col is not None and j == swatch_col:
                    if st.get("swatch"):
                        p.rect(cx + w / 2 - 2.2, self.top + row_h / 2 - 2.2, 4.4, 4.4, fill=st["swatch"], r=0.8)
                else:
                    self.cell(cx, self.top, w, row_h, s, a, font, st.get("bold", False), st.get("color", INK))
                cx += w
            self.top += row_h
        # outer border
        p.rect(x, self.top - row_h * len(rows) - HEAD_H, tw, row_h * len(rows) + HEAD_H, stroke=LINE, lw=0.6)

    def cell(self, x, top, w, h, s, align, size, bold, color):
        p = self.p
        s = p.fit(s, w - 3.4, size, bold)
        base = top + h / 2 + size * 0.1763
        if align == "r":
            p.text(x + w - 1.8, base, s, size, bold, color, "r")
        elif align == "c":
            p.text(x + w / 2, base, s, size, bold, color, "c")
        else:
            p.text(x + 1.8, base, s, size, bold, color)

    # -- sections
    def job_cards(self):
        d, x = self.d, self.x
        gap, h = 3.5, self.k["card"]
        w = (CW - 3 * gap) / 4
        cells = [
            [("CONSIGNMENT", d["consignment"]), ("MATERIAL TYPE", d["material"]),
             ("THICKNESS (mm)", f_mm(d["thickness"])), ("COIL WIDTH (mm)", f_mm(d["coil_width"]))],
            [("NUMBER OF COILS", str(x["n"])), ("TOTAL COIL WEIGHT (kg)", f_kg(x["total_w"])),
             ("AVG LENGTH PER COIL (m)" if x["n"] > 1 else "THEORETICAL LENGTH (m)", f_m(x["avg_len"])),
             ("TOTAL LENGTH (m)" if x["n"] > 1 else "DENSITY (g/cm3)", f_m(x["total_len"]) if x["n"] > 1 else "%.2f" % MATERIAL_DENSITY[d["material"]])],
        ]
        self.ensure(2 * h + gap + 4)
        for r, row in enumerate(cells):
            for k, (label, value) in enumerate(row):
                self.card(M + k * (w + gap), self.top, w, h, label, value, accent=[BLUE, BLUE, BLUE, BLUE][k] if r == 0 else "#7A8794")
            self.top += h + (gap if r == 0 else 0)
        self.top += self.k["after_cards"]

    def coils(self):
        d, x = self.d, self.x
        n = x["n"]
        self.section("Coils")
        codes = d.get("coil_codes") or []
        rows = [[str(i + 1), codes[i] if i < len(codes) else "%s-%d" % (d.get("consignment") or "Coil", i + 1),
                 f_kg(d["coil_weights"][i]), f_m(x["lengths"][i])] for i in range(n)]
        total_row = ["", "Total: %d coil%s" % (n, "" if n == 1 else "s"), f_kg(x["total_w"]), f_m(x["total_len"])]
        two = n > 8
        if not two:
            self.ensure(self.k["head"] + self.k["row"] * (n + 1) + 6)
            self.table(M, [14, 78, 46, 48], ["No.", "Coil code", "Weight (kg)", "Theoretical length (m)"], rows + [total_row],
                       ["c", "l", "r", "r"], {n: {"bold": True, "fill": PANEL}})
        else:
            half_w = (CW - 6) / 2
            cols = [10, 36, 24, half_w - 70]
            hdr = ["No.", "Coil code", "Weight (kg)", "Length (m)"]
            al = ["c", "l", "r", "r"]
            i = 0
            while i < n:
                avail = int((BOTTOM - self.top - self.k["head"] - 14) / self.k["row"])
                if avail < 3:
                    self.new_page()
                    self.section("Coils (continued)")
                    avail = int((BOTTOM - self.top - self.k["head"] - 14) / self.k["row"])
                take = min(avail * 2, n - i)
                left_n = math.ceil(take / 2)
                top0 = self.top
                self.table(M, cols, hdr, rows[i:i + left_n], al)
                bottom = self.top
                if take - left_n > 0:
                    self.top = top0
                    self.table(M + half_w + 6, cols, hdr, rows[i + left_n:i + take], al)
                self.top = max(bottom, self.top)
                i += take
        if two:      # two-column layout: one full-width total bar under both tables
            self.ensure(self.k["row"] + 4)
            self.top += 1.5
            self.table(M, [14, 78, 46, 48], [], [total_row], ["c", "l", "r", "r"], {0: {"bold": True, "fill": PANEL}}, row_h=self.k["row"], no_head=True)
        self.top += self.k["after_coils"]

    def plan(self):
        d, x = self.d, self.x
        p = self.p
        self.ensure(70)
        self.section("Cutting plan  -  Formula %s" % d["formula"], "WEIGHT CHECK OK" if x["weight_ok"] else "WEIGHT CHECK FAILED",
                     GREEN if x["weight_ok"] else BAD)
        # four number cards (same accents as the app)
        gap, h = 3.5, self.k["card"]
        w = (CW - 3 * gap) / 4
        cards = [("USED WIDTH (mm)", f_mm(x["used"]), GREEN), ("SCRAP (mm)  |  %", "%s  |  %.2f%%" % (f_mm(x["scrap"]), x["pct"]), SCRAP_RED),
                 ("SCRAP PER COIL (kg)", f_kg(x["scrap_per"]), BLUE), ("SCRAP TOTAL (kg)", f_kg(x["scrap_total"]), BLUE)]
        for k, (label, value, accent) in enumerate(cards):
            self.card(M + k * (w + gap), self.top, w, h, label, value, accent)
        self.top += h + 4
        # strip bar to scale: strips in cutting order, scrap at the right end
        p.text(M, self.top + 2.2, "Coil width %s mm  (bar drawn to scale)" % f_mm(d["coil_width"]), 7.5, False, MUTED)
        p.text(PAGE_W - M, self.top + 2.2, "%d strips per coil" % x["strips"], 7.5, True, INK, "r")
        self.top += 4.2
        bar_h = self.k["bar"]
        scale = CW / d["coil_width"]
        pos = M
        for si, (s, q) in enumerate(zip(d["sizes"], d["qty"])):
            for _ in range(q):
                bw = s * scale
                p.rect(pos, self.top, bw, bar_h, fill=SIZE_COLORS[si % len(SIZE_COLORS)], stroke="#FFFFFF", lw=0.8)
                label = f_mm(s)
                if p.width(label, 7.5, True) + 1.5 < bw:
                    p.text(pos + bw / 2, self.top + bar_h / 2 + 1.3, label, 7.5, True, INK, "c")
                pos += bw
        sw = max(d["scrap_mm"] * scale, 1.6) if d["scrap_mm"] > 0 else 0
        if sw:
            p.rect(PAGE_W - M - sw, self.top, sw, bar_h, fill=SCRAP_RED, stroke="#FFFFFF", lw=0.8)
        p.rect(M, self.top, CW, bar_h, stroke="#AEB7C2", lw=0.6)
        self.top += bar_h + 4.2
        # legend (wraps onto more lines when there are many sizes)
        lx = M
        items = [("%s mm  x %d" % (f_mm(sz), q), SIZE_COLORS[si % len(SIZE_COLORS)]) for si, (sz, q) in enumerate(zip(d["sizes"], d["qty"]))]
        if d["scrap_mm"] > 0:
            items.append(("Scrap %s mm" % f_mm(d["scrap_mm"]), SCRAP_RED))
        for t, col in items:
            iw = 5 + p.width(t, 8) + 6
            if lx + iw - 6 > PAGE_W - M and lx > M:
                lx = M
                self.top += 4.6
            p.rect(lx, self.top - 2.6, 3.4, 3.4, fill=col, r=0.7)
            p.text(lx + 5, self.top, t, 8, False, INK)
            lx += iw
        self.top += self.k["knife_gap"] + 2.0
        # knife positions (wraps over as many lines as needed)
        knives = "  |  ".join(f_mm(k) for k in x["knives"])
        style = ParagraphStyle("k", fontName=FONT, fontSize=8.5, leading=11, textColor=HexColor(INK))
        para = Paragraph(knives, style)
        _w, ph = para.wrap((CW - 8) * mm, 100 * mm)
        box_h = ph / mm + 8.2
        self.ensure(box_h + 4)
        p.rect(M, self.top, CW, box_h, fill=PANEL, stroke=LINE, lw=0.6, r=1.2)
        p.text(M + 4, self.top + 4.4, "KNIFE POSITIONS (mm), from the left edge", 7, True, MUTED)
        if x["knife_rows"]:
            p.text(PAGE_W - M - 4, self.top + 4.4, "Clearance and shim stack: see the knife setup sheet (next page)", 7, False, MUTED, "r")
        para.drawOn(self.c, (M + 4) * mm, p.y(self.top + 5.6 + ph / mm))
        self.top += box_h + self.k["after_bar"]
        # strip table
        n = x["n"]
        rows, styles = [], {}
        for i, (s, q) in enumerate(zip(d["sizes"], d["qty"])):
            rows.append(["", f_mm(s), str(q), str(x["total_qty"][i]), f_kg(x["wps"][i]), f_kg(x["total_wt"][i])])
            styles[i] = {"swatch": SIZE_COLORS[i % len(SIZE_COLORS)]}
        if d["scrap_mm"] > 0:
            rows.append(["", f_mm(d["scrap_mm"]) + "  (scrap)", "-", "-", f_kg(x["scrap_per"]), f_kg(x["scrap_total"])])
            styles[len(rows) - 1] = {"swatch": SCRAP_RED, "color": BAD}
        rows.append(["", "Total", str(x["strips"]), str(x["strips"] * n), "", f_kg(math.fsum(x["total_wt"]) + x["scrap_total"])])
        styles[len(rows) - 1] = {"bold": True, "fill": PANEL}
        page_before = self.page
        self.ensure(self.k["head"] + self.k["row"] * len(rows) + 4)
        if self.page != page_before:         # the strip table moved to a new page: say what it belongs to
            self.section("Cutting plan  -  Formula %s  (continued)" % d["formula"])
        self.table(M, [10, 40, 30, 30, 36, 40], ["", "Strip width (mm)", "Qty per coil", "Total qty", "Weight / strip (kg)", "Total weight (kg)"],
                   rows, ["c", "r", "r", "r", "r", "r"], styles, swatch_col=0)
        if self.k is NORMAL:
            p.text(M, self.top + 4.0, "Strip weight = average coil weight x strip width / coil width.  Total weight includes scrap and equals the total coil weight.",
                   6.8, False, MUTED)
        self.top += self.k["after_plan"]

    def signoff(self):
        d, p = self.d, self.p
        notes = (d.get("notes") or "").strip()
        h_notes, h_sign = self.k["notes"], self.k["sign"]
        self.ensure(h_notes + h_sign + 14)
        self.section("Notes")
        p.rect(M, self.top, CW, h_notes, stroke=LINE, lw=0.6, r=1.2)
        if notes:
            style = ParagraphStyle("n", fontName=FONT, fontSize=8.5, leading=11, textColor=HexColor(INK))
            para = Paragraph(notes.replace("\n", "<br/>"), style)
            _w, ph = para.wrap((CW - 8) * mm, h_notes * mm)
            para.drawOn(self.c, (M + 4) * mm, p.y(self.top + 3 + ph / mm))
        else:
            for k in (1, 2, 3):
                p.line(M + 4, self.top + h_notes * k / 4.0, M + CW - 4, self.top + h_notes * k / 4.0, LINE, 0.4)
        self.top += h_notes + self.k["after_notes"]
        gap = 5.0
        w = (CW - 2 * gap) / 3
        for k, title in enumerate(("Prepared by", "Approved by", "Machine operator")):
            x0 = M + k * (w + gap)
            p.rect(x0, self.top, w, h_sign, stroke=LINE, lw=0.6, r=1.2)
            p.text(x0 + 4, self.top + 4.2, title.upper(), 7, True, MUTED)
            p.line(x0 + 4, self.top + h_sign - 6.2, x0 + w - 4, self.top + h_sign - 6.2, "#AEB7C2", 0.6)
            p.text(x0 + 4, self.top + h_sign - 2.4, "Name and signature", 6.5, False, MUTED)
            p.text(x0 + w - 4, self.top + h_sign - 2.4, "Date", 6.5, False, MUTED, "r")
        self.top += h_sign

    def knife_sheet(self):
        """Operator sheet: big type, one row per knife, then who set and who checked. Starts on its own page."""
        d, x, p = self.d, self.x, self.p
        rows_all = x["knife_rows"]
        if not rows_all:
            return
        cols = [20, 34, 38, 34, 60]
        head = ["Knife", "Position (mm)", "Strip width (mm)", "Clearance (mm)", "Shim stack"]
        al = ["c", "r", "r", "c", "l"]
        row_h, font = 7.2, 9.8
        first = True
        i = 0
        while i < len(rows_all) or first:
            self.new_page(label="Knife setup" if first else "Knife setup (continued)")
            if first:
                self.section("Knife setup  -  Formula %s" % d["formula"])
                info = "Material %s   |   Thickness %s mm   |   Coil width %s mm   |   %d strips per coil   |   Used width %s mm   |   Scrap %s mm" % (
                    d["material"], f_mm(d["thickness"]), f_mm(d["coil_width"]), x["strips"], f_mm(x["used"]), f_mm(d["scrap_mm"]))
                p.text(M, self.top + 1.0, info, 8.5, False, MUTED)
                self.top += 6.0
            else:
                self.section("Knife setup  -  Formula %s  (continued)" % d["formula"])
            reserve = 46.0 if len(rows_all) - i <= int((BOTTOM - self.top - self.k["head"] - 46.0) / row_h) else 8.0
            take = max(3, int((BOTTOM - self.top - self.k["head"] - reserve) / row_h))
            chunk = rows_all[i:i + take]
            rows = [[str(r["knife"]), f_mm(r["position"]), f_mm(r["strip_width"]),
                     f_mm(r["clearance"]) if r["clearance"] else "-", r["shim_stack"]] for r in chunk]
            self.table(M, cols, head, rows, al, row_h=row_h, font=font)
            i += len(chunk)
            first = False
        # setup sign-off
        self.top += 8
        self.ensure(26)
        gap = 5.0
        w = (CW - gap) / 2
        for k, title in enumerate(("Knives set by", "Checked by")):
            x0 = M + k * (w + gap)
            p.rect(x0, self.top, w, 20.0, stroke=LINE, lw=0.6, r=1.2)
            p.text(x0 + 4, self.top + 4.2, title.upper(), 7, True, MUTED)
            p.line(x0 + 4, self.top + 13.8, x0 + w - 4, self.top + 13.8, "#AEB7C2", 0.6)
            p.text(x0 + 4, self.top + 17.6, "Name and signature", 6.5, False, MUTED)
            p.text(x0 + w - 4, self.top + 17.6, "Date and time", 6.5, False, MUTED, "r")
        self.top += 20.0

    @staticmethod
    def render(path, data, status="final"):
        """Build the PDF with NORMAL spacing; if that needs more pages than COMPACT spacing, use COMPACT. Returns the page count."""
        import io
        pages = {}
        for compact in (False, True):
            doc = JobOrderPDF(io.BytesIO(), data, status, compact)
            doc.build()
            pages[compact] = doc.page
        doc = JobOrderPDF(path, data, status, compact=pages[False] > pages[True])
        doc.build()
        return doc.page

    def build(self):
        self.new_page(first=True)
        self.job_cards()
        self.coils()
        self.plan()
        self.signoff()
        self.knife_sheet()
        self.c.showPage()          # flush the last page so NumberedCanvas knows the total
        self.c.save()


# ---------------------------------------------------------------- helper for resources (dev + PyInstaller)
def get_resource_path(filename):
    """Get absolute path to resource, works for dev and for PyInstaller."""
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, filename)
