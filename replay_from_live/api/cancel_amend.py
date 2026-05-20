"""Cancel-cascade logic for the doctypes that need it.

Most doctypes can be cancelled by simply calling `.cancel()` on the clone's
copy, because either (a) they have no submitted child docs linking to them,
or (b) their custom `on_cancel` already cascades to the child SE.

The exceptions (no on_cancel, parent of a submitted SE) need a manual
SE-first cascade:
- Production Log Sheet (no on_cancel; child SE linked via `production_log_sheet`)
- Box Dispatch (no on_cancel; child SE linked via `Box Dispatch.stock_entry_id`)

Box Production and Recycle Machine Daily Production both have their own
on_cancel that handles the cascade, so they're not special-cased here.

PLB is intentionally NOT handled (user confirmed zero live submissions).
"""

from __future__ import annotations

import time

import frappe


def _cancel_linked_stock_entry_for_pls(pls_name: str) -> str | None:
	"""Find and cancel the SE created by this PLS's on_submit, if any."""
	se_name = frappe.db.get_value(
		"Stock Entry",
		{"production_log_sheet": pls_name, "docstatus": 1},
		"name",
	)
	if not se_name:
		return None
	frappe.get_doc("Stock Entry", se_name).cancel()
	return se_name


def _cancel_linked_stock_entry_for_box_dispatch(bd_name: str) -> str | None:
	se_name = frappe.db.get_value("Box Dispatch", bd_name, "stock_entry_id")
	if not se_name or not frappe.db.exists("Stock Entry", se_name):
		return None
	se = frappe.get_doc("Stock Entry", se_name)
	if se.docstatus != 1:
		return None
	se.cancel()
	return se_name


def cancel_doc(doctype: str, name: str, run_log) -> str:
	"""Cancel a previously-synced doc on the clone.

	Returns one of: "ok", "exists" (already cancelled), "missing" (never synced),
	"failed".
	"""
	if not frappe.db.exists(doctype, name):
		run_log.add_doc(doctype, name, "cancel", "skipped", error="not present on clone")
		return "missing"

	current_status = frappe.db.get_value(doctype, name, "docstatus")
	if current_status == 2:
		run_log.add_doc(doctype, name, "cancel", "exists")
		return "exists"
	if current_status != 1:
		run_log.add_doc(
			doctype,
			name,
			"cancel",
			"skipped",
			error=f"docstatus={current_status}, expected 1",
		)
		return "skipped"

	start = time.time()
	savepoint = "rpl_can_" + frappe.generate_hash(length=8)
	frappe.db.savepoint(savepoint)
	try:
		# SE-first cascade for parents whose on_cancel doesn't handle it.
		if doctype == "Production Log Sheet":
			_cancel_linked_stock_entry_for_pls(name)
		elif doctype == "Box Dispatch":
			_cancel_linked_stock_entry_for_box_dispatch(name)

		doc = frappe.get_doc(doctype, name)
		doc.flags.ignore_links = True
		doc.cancel()

		elapsed_ms = int((time.time() - start) * 1000)
		run_log.add_doc(doctype, name, "cancel", "ok", elapsed_ms=elapsed_ms)
		return "ok"
	except Exception as e:
		frappe.db.rollback(save_point=savepoint)
		elapsed_ms = int((time.time() - start) * 1000)
		run_log.add_doc(
			doctype, name, "cancel", "failed", error=str(e), elapsed_ms=elapsed_ms
		)
		return "failed"
