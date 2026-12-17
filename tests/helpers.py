"""Helpers shared by the stage 1 and stage 2 test modules."""
import time

REPORT_PARAMS = dict(
    width=1290.0, sizes=[111.0, 250.5, 79.0], weights=[1000.0, 1200.0], coils=2,
    smin=0.0, smax=30.0, every=True, material_type="HR", thickness=2.0,
    consignment="HR-TEST", theoretical_length_m=100.0,
)
REPORT_SELECTED = dict(qs=[2, 3, 4], scrap_mm=0.5, total_width=1289.5, total_strips=9,
                       scrap_pct=0.5 / 1290.0 * 100.0, rank=1, is_best=True)


def fill_inputs(win, *, width=1290, sizes=(111, 250.5, 79), weights=(1000, 1200),
                smin=0, smax=30, every=True, material="HR", thickness=2.0,
                consignment="HR-TEST"):
    """Fill the real input panel through its widgets (signals fire like a user editing)."""
    left = win.left
    left.apply_weights(list(weights))
    left.width_edit.setText(str(width))
    left.sizes_box.setCurrentText(str(len(sizes)))
    for ed in left.size_edits:
        ed.clear()
    for ed, value in zip(left.size_edits, sizes):
        ed.setText(str(value))
    left.smin_edit.setText(str(smin))
    left.smax_edit.setText(str(smax))
    left.every.setChecked(bool(every))
    # Select through the combo's real index change so InputPanel.material_type is updated.
    idx = left.material_combo.findText(material)
    assert idx > 0, "unknown material %r" % (material,)
    left.material_combo.setCurrentIndex(idx)
    left.thickness_edit.setValue(float(thickness))
    left.consignment_edit.setText(consignment)
    return left.get_all_params()


def wait_for_calc(app, ctrl, timeout=30.0):
    """Pump the Qt event loop until the calculation worker has finished and been collected."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if not ctrl.is_calculating and ctrl.calc_thread is None:
            app.processEvents()
            return True
        time.sleep(0.005)
    raise AssertionError("calculation did not finish in %.1fs" % timeout)


def run_calculation(app, win, ctrl, **kwargs):
    params = fill_inputs(win, **kwargs)
    ctrl.on_params_changed(params)
    ctrl.on_calculate()
    wait_for_calc(app, ctrl)
    return params


def select_first_result(app, win):
    win.right.table.select_row(0)
    app.processEvents()
