"""Per-doc replay primitives.

The dispatcher loops over (doctype, name) pairs and calls `sync_doc` for each.
This module's job is to:
1. Fetch the doc from live.
2. Sanitize the dict.
3. Insert with `set_name=name`, preserving live's name.
4. Submit if it was submitted on live.
5. Apply post-submit `db_set` patches for fields that hooks overwrite (India
   Compliance `einvoice_status`, hexplastics `custom_submission_time`, etc.).
6. Log to the Replay Run audit doc.

Each call is wrapped in a savepoint so one bad doc doesn't poison the batch.
"""

from __future__ import annotations

import time

import frappe
from frappe.utils import cint

from .live_client import LiveClient
from .sanitizer import sanitize

# India Compliance custom fields that the validate / status hook may overwrite
# at insert time — restore after submit so live's IRN, e-Waybill etc. are kept.
_INDIA_COMPLIANCE_FIELDS = (
	"irn",
	"einvoice_status",
	"ewaybill",
	"e_waybill_status",
	"gst_transporter_id",
	"vehicle_no",
	"distance",
	"vehicle_type",
	"transport_type",
	"transporter_name",
)

# Hexplastics Sales Invoice on_submit overwrites custom_submission_time via
# db_set with the clone's clock time — patch it back.
_HEXPLASTICS_SI_RESTORE = ("custom_submission_time",)

_INDIA_COMPLIANCE_DOCTYPES = frozenset(
	{"Sales Invoice", "Purchase Invoice", "Delivery Note", "Stock Entry"}
)


def _post_submit_restore(doctype: str, doc, live_dict: dict) -> None:
	fields_to_restore: dict = {}

	if doctype in _INDIA_COMPLIANCE_DOCTYPES:
		for f in _INDIA_COMPLIANCE_FIELDS:
			val = live_dict.get(f)
			if val not in (None, "") and hasattr(doc, f):
				fields_to_restore[f] = val

	if doctype == "Sales Invoice":
		for f in _HEXPLASTICS_SI_RESTORE:
			val = live_dict.get(f)
			if val not in (None, ""):
				fields_to_restore[f] = val

	if fields_to_restore:
		doc.db_set(fields_to_restore, update_modified=False)


def sync_doc(live: LiveClient, doctype: str, name: str, run_log) -> str:
	"""Replay a single doc from live → clone.

	Returns one of: "inserted", "exists", "failed", "submit_failed".

	- "failed" means the insert step itself raised (or live.get_doc raised);
	  the savepoint is rolled back and nothing landed on the clone.
	- "submit_failed" means insert succeeded but submit raised; the savepoint
	  is still rolled back (so the clone has nothing), but the audit row
	  records the distinction so the operator can target a retry.
	- "exists" short-circuits at the existence guard.
	"""
	if frappe.db.exists(doctype, name):
		run_log.add_doc(doctype, name, "insert", "exists")
		return "exists"

	start = time.time()
	try:
		live_dict = live.get_doc(doctype, name)
	except Exception as e:
		run_log.add_doc(doctype, name, "insert", "failed", error=f"live.get_doc failed: {e}")
		return "failed"

	sanitized = sanitize(live_dict)
	docstatus = cint(live_dict.get("docstatus"))
	is_amendment = bool(live_dict.get("amended_from"))

	savepoint = "rpl_" + frappe.generate_hash(length=8)
	frappe.db.savepoint(savepoint)
	try:
		doc = frappe.get_doc(sanitized)
		if hasattr(doc, "set_posting_time"):
			doc.set_posting_time = 1
		doc.flags.ignore_mandatory = True

		# --- insert step ----------------------------------------------------
		try:
			doc.insert(set_name=name, ignore_permissions=True)
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			elapsed_ms = int((time.time() - start) * 1000)
			run_log.add_doc(
				doctype, name, "insert", "failed",
				error=f"insert failed: {e}", elapsed_ms=elapsed_ms,
			)
			return "failed"

		# --- submit step (separate so we can distinguish failures) ----------
		if doc.meta.is_submittable and docstatus == 1:
			try:
				doc.submit()
				_post_submit_restore(doctype, doc, live_dict)
			except Exception as e:
				frappe.db.rollback(save_point=savepoint)
				elapsed_ms = int((time.time() - start) * 1000)
				run_log.add_doc(
					doctype, name, "insert", "submit_failed",
					error=f"submit failed: {e}", elapsed_ms=elapsed_ms,
				)
				return "submit_failed"

		elapsed_ms = int((time.time() - start) * 1000)
		action = "amend" if is_amendment else "insert"
		run_log.add_doc(doctype, name, action, "ok", elapsed_ms=elapsed_ms)
		return "inserted"
	except Exception as e:
		# Defensive catch-all for anything outside the insert/submit blocks
		# (e.g., frappe.get_doc() or sanitize-time issues).
		frappe.db.rollback(save_point=savepoint)
		elapsed_ms = int((time.time() - start) * 1000)
		run_log.add_doc(
			doctype, name, "insert", "failed", error=str(e), elapsed_ms=elapsed_ms
		)
		return "failed"


def log_skipped(run_log, doctype: str, name: str, reason: str) -> None:
	run_log.add_doc(doctype, name, "insert", "skipped", error=reason)
