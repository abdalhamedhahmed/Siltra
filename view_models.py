#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
slitra/view_models.py - View model builders for Slitra

Pure functions that build view models from calculation data.
No UI dependencies - only standard library and typing.
"""

from typing import Dict, Any, List

CLEARANCE_PER_SIDE = 0.150          # mm, per side (OptiStack spec)
SHIM_STACK = "0.100 + 0.050"


def fmt_mm(v) -> str:
    """Millimetres without noise: 1250.0 -> '1250', 12.5 -> '12.5', 0.1+0.2 -> '0.3'."""
    s = ("%.2f" % float(v)).rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def knife_rows(sizes, qty, scrap=0.0, clearance=CLEARANCE_PER_SIDE, shim=SHIM_STACK) -> List[Dict[str, Any]]:
    """The ONE source of knife positions (screen, PDF knife box, PDF knife sheet).

    One row per strip: position = plain cumulative width from the left edge.
    The clearance is only shown in its own column - it never moves the position
    (adding it per strip would push the last knife past the coil edge).
    When scrap > 0 an extra 'Edge' row marks the coil edge (scrap = its width).
    """
    rows, pos, no = [], 0.0, 1
    for s, q in zip(sizes, qty):
        for _ in range(int(q)):
            pos += s
            rows.append(dict(knife=no, position=round(pos, 3), strip_width=s,
                             clearance=clearance, shim_stack=shim))
            no += 1
    if scrap and scrap > 0 and rows:
        rows.append(dict(knife="Edge", position=round(pos + scrap, 3), strip_width=scrap,
                         clearance=0, shim_stack="-"))
    return rows


def knife_positions(rows) -> List[float]:
    """Positions of the numbered knives only (no 'Edge' row)."""
    return [r["position"] for r in rows if r["knife"] != "Edge"]


def plan_vm(cfg: Dict[str, Any], scrap: float, qty: List[int]) -> Dict[str, Any]:
    """
    Everything the 'Selected Combination' area needs for ONE plan (any row of the results).
    Uses the material-weight calculation engine when the theoretical length is known
    (cfg['theoretical_length_m'] is the AVERAGE length PER COIL).
    """
    width, sizes, avg, coils = cfg["width"], cfg["sizes"], cfg["avg"], cfg["coils"]
    material_type = cfg.get("material_type", "")
    thickness_mm = cfg.get("thickness", 0.0)
    theoretical_length_m = cfg.get("theoretical_length_m", 0.0)

    knives = knife_positions(knife_rows(sizes, qty, scrap))

    wps = total_w = scrap_per_coil = scrap_total = None
    if theoretical_length_m > 0 and thickness_mm > 0:
        try:
            import material_calc
            if material_type not in material_calc.MATERIAL_DENSITY:
                raise ValueError("unknown material")
            wps = material_calc.CoilWeightCalculator.compute_strip_weights(
                material_type, theoretical_length_m, sizes, thickness_mm)
            total_qty = [q * coils for q in qty]
            total_w = [wps[i] * total_qty[i] for i in range(len(sizes))]
            scrap_per_coil = material_calc.CoilWeightCalculator.compute_scrap_weight(
                material_type, theoretical_length_m, scrap, thickness_mm)
            scrap_total = scrap_per_coil * coils
        except Exception:
            wps = None
    if wps is None:
        wps = [avg * s_ / width for s_ in sizes]
        total_qty = [q * coils for q in qty]
        total_w = [t * w for t, w in zip(total_qty, wps)]
        scrap_per_coil = scrap / width * avg
        scrap_total = scrap_per_coil * coils

    return dict(
        width=width,
        sizes=sizes,
        qty=list(qty),
        scrap=scrap,
        used=width - scrap,
        pct=scrap / width * 100,
        strips=sum(qty),
        knives=knives,
        wps=wps,
        total_qty=total_qty,
        total_w=total_w,
        scrap_per=scrap_per_coil,
        scrap_total=scrap_total,
        coils=coils,
        avg=avg,
        weight_ok=abs(sum(total_w) + scrap_total - coils * avg) < 0.05,
        material_type=material_type,
        thickness_mm=thickness_mm,
        theoretical_length_m=theoretical_length_m,
    )


def plan_text(vm: Dict[str, Any]) -> str:
    """Text representation of a plan view model, e.g. '2x111 + 3x250.5'."""
    return " + ".join("%dx%s" % (q, fmt_mm(sz)) for sz, q in zip(vm["sizes"], vm["qty"]) if q) or "-"
