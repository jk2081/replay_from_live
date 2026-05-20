"""Post-flight: after the per-doctype loop completes, recompute GL entries
for the stock vouchers we touched today, spot-check a few outstanding
balances against live, then advance the watermark and release the lock.

The GL repost is the safety net: during the replay we set
`frappe.flags.dont_execute_stock_reposts = True` so that Repost Item Valuation
jobs don't fire inline. Postflight clears that flag and calls ERPNext's
`repost_gle_for_stock_vouchers` to reconcile any out-of-order posting that
the day's inserts introduced.
"""

from __future__ import annotations

import frappe
from frappe.utils import flt

from .live_client import LiveClient

_STOCK_VOUCHER_DOCTYPES = frozenset(
	{
		"Stock Entry",
		"Delivery Note",
		"Purchase Receipt",
		"Sales Invoice",
		"Purchase Invoice",
		"Stock Reconciliation",
	}
)


def repost_gl_for_stock_vouchers(run_doc) -> tuple[bool, str]:
	"""Repost GL entries for every stock voucher this run inserted.

	Returns (success, message). Failures are non-fatal — we log and continue.
	"""
	try:
		from erpnext.accounts.utils import repost_gle_for_stock_vouchers
	except Exception as e:
		return False, f"could not import repost_gle_for_stock_vouchers: {e}"

	vouchers: list[tuple[str, str]] = []
	for row in run_doc.docs:
		if (
			row.ref_doctype in _STOCK_VOUCHER_DOCTYPES
			and row.action in ("insert", "amend")
			and row.status == "ok"
		):
			vouchers.append((row.ref_doctype, row.ref_name))

	if not vouchers:
		return True, "no stock vouchers to repost"

	# Group by company for the per-company API call.
	by_company: dict[str, list[tuple[str, str]]] = {}
	for vt, vn in vouchers:
		company = frappe.db.get_value(vt, vn, "company")
		if not company:
			continue
		by_company.setdefault(company, []).append((vt, vn))

	frappe.flags.dont_execute_stock_reposts = False
	posted = 0
	for company, vlist in by_company.items():
		voucher_nos = list({vn for _, vn in vlist})
		earliest_rows = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": ["in", voucher_nos]},
			fields=["posting_date"],
			order_by="posting_date asc",
			limit=1,
		)
		earliest_date = (
			earliest_rows[0].posting_date if earliest_rows else frappe.utils.today()
		)
		try:
			repost_gle_for_stock_vouchers(vlist, posting_date=earliest_date, company=company)
			posted += len(vlist)
		except Exception as e:
			return False, f"repost failed for {company}: {e}"

	return True, f"reposted GL for {posted} stock vouchers across {len(by_company)} company/ies"


def spot_check_outstanding(
	live: LiveClient, run_doc, max_samples: int = 5, tolerance: float = 0.01
) -> list[str]:
	"""Compare outstanding_amount for a handful of parties touched today.

	Returns a list of warning messages (empty if everything matches within
	tolerance).
	"""
	warnings: list[str] = []
	touched_customers: set[str] = set()
	touched_suppliers: set[str] = set()

	for row in run_doc.docs:
		if row.status != "ok" or row.action not in ("insert", "amend"):
			continue
		if row.ref_doctype == "Sales Invoice":
			cust = frappe.db.get_value("Sales Invoice", row.ref_name, "customer")
			if cust:
				touched_customers.add(cust)
		elif row.ref_doctype == "Purchase Invoice":
			supp = frappe.db.get_value("Purchase Invoice", row.ref_name, "supplier")
			if supp:
				touched_suppliers.add(supp)

	for party in list(touched_customers)[:max_samples]:
		warnings.extend(_compare_party_outstanding(live, "Customer", party, tolerance))
	for party in list(touched_suppliers)[:max_samples]:
		warnings.extend(_compare_party_outstanding(live, "Supplier", party, tolerance))

	return warnings


def _compare_party_outstanding(
	live: LiveClient, doctype: str, name: str, tolerance: float
) -> list[str]:
	try:
		live_val = flt(live.get_value(doctype, "outstanding_amount", name) or 0)
	except Exception as e:
		frappe.logger("replay").warning(
			f"spot-check skipped for {doctype} {name}: live.get_value failed: {e}"
		)
		return []
	clone_val = flt(frappe.db.get_value(doctype, name, "outstanding_amount") or 0)
	if abs(live_val - clone_val) > tolerance:
		return [
			f"{doctype} {name} outstanding: live={live_val:.2f} clone={clone_val:.2f} delta={live_val - clone_val:.2f}"
		]
	return []


def _build_doctype_summary(run_doc) -> None:
	"""Aggregate the flat `docs` child rows into a per-doctype rollup.

	Idempotent: clears `doctype_summary` first so calling twice on the same
	run_doc doesn't double-count.
	"""
	by_dt: dict[str, dict[str, int]] = {}
	for row in run_doc.docs:
		dt = row.ref_doctype
		bucket = by_dt.setdefault(
			dt,
			{
				"inserted": 0,
				"cancelled": 0,
				"amended": 0,
				"skipped": 0,
				"exists_count": 0,
				"failed": 0,
				"submit_failed": 0,
			},
		)
		if row.status == "ok":
			key = {
				"insert": "inserted",
				"cancel": "cancelled",
				"amend": "amended",
			}.get(row.action)
			if key:
				bucket[key] += 1
		elif row.status == "exists":
			bucket["exists_count"] += 1
		elif row.status == "skipped":
			bucket["skipped"] += 1
		elif row.status == "failed":
			bucket["failed"] += 1
		elif row.status == "submit_failed":
			bucket["submit_failed"] += 1

	run_doc.set("doctype_summary", [])
	for dt in sorted(by_dt):
		run_doc.append("doctype_summary", {"ref_doctype": dt, **by_dt[dt]})


def finalize(run_doc, replay_date: str, balance_warnings: list[str]) -> None:
	"""Persist the run doc as submitted, advance the watermark, release the lock."""
	from frappe.utils import now

	run_doc.ended_at = now()
	run_doc.postflight_ok = 1
	_build_doctype_summary(run_doc)
	run_doc.save(ignore_permissions=True)
	if run_doc.docstatus == 0:
		run_doc.submit()

	settings = frappe.get_doc("Replay Settings")
	settings.advance_watermark(replay_date)
	settings.release_lock()

	logger = frappe.logger("replay")
	logger.info(
		f"Replay {replay_date} complete — inserted={run_doc.inserted} "
		f"cancelled={run_doc.cancelled} amended={run_doc.amended} "
		f"failed={run_doc.failed} submit_failed={run_doc.submit_failed} "
		f"exists={run_doc.exists_count} skipped={run_doc.skipped}"
	)
	for w in balance_warnings:
		logger.warning(f"balance check: {w}")
