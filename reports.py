"""
Report data + PDF export for the Slitra Job Order.

build_report_data() collects everything the PDF prints (one dict, no widgets).
export_pdf() hands it to job_order_pdf.JobOrderPDF. reportlab is imported only
inside export_pdf, so importing this module stays cheap.
"""

import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app_info import FACTORY_NAME, APP_VERSION
from view_models import knife_rows


def build_report_data(
    selected: Dict[str, Any],
    params: Dict[str, Any],
    job_number: str = "",
    order_phase: str = "Initial Job Order",
    coil_codes: Optional[List[str]] = None,
    notes: str = "",
    true_n: int = 0,
    stopped_early: bool = False,
) -> Dict[str, Any]:
    """
    selected: dict(qs, scrap_mm, rank, ...) - the chosen combination (built from the results model)
    params:   dict(width, sizes, weights, coils, smin, smax, every, material_type, thickness,
                   consignment, theoretical_length_m)
    """
    n = int(params["coils"])
    weights = [float(w) for w in params["weights"][:n]]
    sizes = list(params["sizes"])
    qs = list(selected["qs"])
    scrap_mm = float(selected.get("scrap_mm", 0.0))
    consignment = params.get("consignment", "")
    if not coil_codes:
        coil_codes = ["%s-%d" % (consignment or "Coil", i + 1) for i in range(n)]

    return {
        "selected_combination": dict(selected),
        "true_N": true_n,
        "stopped_early": stopped_early,
        "coil_params": {
            "coil_width": params["width"],
            "num_coils": n,
            "strip_sizes": sizes,
            "min_scrap": params.get("smin", 0.0),
            "max_scrap": params.get("smax", 0.0),
            "at_least_once": params.get("every", True),
        },
        "knife_positions": knife_rows(sizes, qs, scrap_mm),
        "job_number": job_number,
        "order_phase": order_phase,
        "consignment": consignment,
        "material": params.get("material_type", ""),
        "thickness": params.get("thickness", 0.0),
        "coil_weights": weights,
        "coil_codes": list(coil_codes),
        "notes": notes,
    }


def export_pdf(
    report_data: Dict[str, Any],
    filepath: str,
    title: str = None,
    version: str = None,
) -> bool:
    """
    Write the Job Order PDF (design v2, canvas-based). Returns True on success and
    RAISES on failure (the caller shows the message and rolls back what it created).
    """
    if title is None:
        title = "%s - Job Order" % FACTORY_NAME
    from job_order_pdf import JobOrderPDF, get_resource_path

    selected = report_data["selected_combination"]
    coil_params = report_data["coil_params"]

    data = {
        "app_version": version or APP_VERSION,
        "issued": datetime.now(),
        "logo_path": get_resource_path("logo.png"),
        "job_number": report_data.get("job_number", ""),
        "consignment": report_data.get("consignment", ""),
        "material": report_data["material"],
        "thickness": report_data["thickness"],
        "coil_width": coil_params["coil_width"],
        "coil_codes": report_data.get("coil_codes", []),
        "coil_weights": report_data["coil_weights"],
        "formula": "F%d" % selected.get("rank", 1),
        "sizes": coil_params["strip_sizes"],
        "qty": selected["qs"],
        "scrap_mm": selected.get("scrap_mm", 0),
        "notes": report_data.get("notes", ""),
    }

    phase = report_data.get("order_phase", "Initial Job Order")
    if phase == "Final Job Order":
        status = "final"
    elif phase == "Cancelled":
        status = "cancelled"
    else:
        status = "draft"

    JobOrderPDF.render(filepath, data, status)
    return True
