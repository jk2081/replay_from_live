"""Main loop: orchestrate the day's replay end-to-end.

Sequence:
1. Acquire the lock; refuse to start if already held.
2. Run preflight checks; abort if any return "block".
3. Create the Replay Run audit doc.
4. Set replay flags (`frappe.flags.in_import = True`,
   `frappe.flags.dont_execute_stock_reposts = True`).
5. For each doctype in DOCTYPE_ORDER:
   a. Process cancellations on live (cancel matching docs on clone, with
      cascade for PLS / Box Dispatch).
   b. Build Stock-Entry exclusion set, then process new docs.
   c. Process amendments (clone's parent must already be cancelled).
   d. Save+commit the run_log periodically so a crash leaves an audit trail.
6. Postflight: clear stock-repost flag, repost GL for stock vouchers,
   spot-check outstanding balances, advance watermark, release lock.

The same flow is used by `replay-yesterday` and `replay-date <date>`.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, get_date_str, now, today

from . import cancel_amend, discovery, handlers, postflight, preflight
from .live_client import LiveClient

# (Doctype, is_submittable). Order matters — dependencies first.
DOCTYPE_ORDER: list[tuple[str, bool]] = [
	# Hexplastics masters (referenced by Item or by transactions later)
	("Item Sub Group", False),
	("BOM Grade", False),
	("Frame Colour", False),
	("Frame Material Type", False),
	("Frame Mesh", False),
	("Frame Size", False),
	("Frame Master", True),  # submittable per JSON, but we sync masters via insert path too
	("Box Dispatch Location", False),
	("Machine Master", False),
	# Core ERPNext masters
	("Item", False),
	("Customer", False),
	("Supplier", False),
	("Address", False),
	("Contact", False),
	("Warehouse", False),
	("Account", False),
	# India Compliance log doctypes (carry the IRN/eWB content that's not regenerable)
	("e-Invoice Log", False),
	("e-Waybill Log", False),
	# BOMs before transactions that reference them
	("BOM", True),
	# Orders before delivery / receipt / invoice
	("Sales Order", True),
	("Purchase Order", True),
	("Delivery Note", True),
	("Purchase Receipt", True),
	("Sales Invoice", True),
	("Purchase Invoice", True),
	("Work Order", True),
	# Hexplastics transactions that create Stock Entries via on_submit hook
	("Production Log Sheet", True),
	("Box Production", True),
	("Box Dispatch", True),
	("Recycle Machine Daily Production", True),
	# Hexplastics transactions with no SE side-effects
	("Hourly Production", True),
	("Material Mixing", True),
	("Daily Rejection Data", True),
	("Weight Bridge Entry", True),
	("Daily Gate Entry", True),
	# Standalone Stock Entries (filtered to exclude hook-created ones)
	("Stock Entry", True),
	# Accounting / stock adjustments
	("Journal Entry", True),
	("Stock Reconciliation", True),
	# Payments LAST so outstanding-amount validation has invoices to settle
	("Payment Entry", True),
]


def run_for_date(date: str) -> str:
	"""Replay everything created/modified on `date` (YYYY-MM-DD) from live → clone.

	Returns the name of the Replay Run doc created.
	"""
	settings = frappe.get_doc("Replay Settings")
	if not settings.acquire_lock():
		frappe.throw(
			"Replay Settings.lock is already held — another run may be active or "
			"a previous run crashed without releasing. Clear it manually if safe."
		)

	try:
		return _run_locked(date, settings)
	finally:
		# Make extra sure the lock is released even if we crashed before finalize().
		try:
			settings.reload()
			if settings.lock:
				settings.release_lock()
		except Exception as e:
			frappe.logger("replay").warning(
				f"run_for_date lock release failed (lock may still be held): {e}"
			)


def run_for_yesterday() -> str:
	return run_for_date(get_date_str(add_days(today(), -1)))


def replay_one(doctype: str, name: str, date: str | None = None) -> str:
	"""Retry a single failed doc — useful after fixing a dependency.

	Acquires `Replay Settings.lock` the same way `run_for_date()` does, so a
	`replay-one` can't interleave with a full `replay-yesterday` run sharing
	the same `frappe.flags.in_import` globals.
	"""
	settings = frappe.get_doc("Replay Settings")
	if not settings.acquire_lock():
		frappe.throw(
			"Replay Settings.lock is already held — another replay run is in "
			"progress. Wait for it to finish, or clear the lock manually if you "
			"are certain a previous run crashed."
		)

	try:
		date = date or get_date_str(today())
		run_log = _create_run_log(date)
		live = LiveClient()
		_set_replay_flags()
		try:
			result = handlers.sync_doc(live, doctype, name, run_log)
			run_log.save(ignore_permissions=True)
			frappe.db.commit()
			return result
		finally:
			_clear_replay_flags()
	finally:
		try:
			settings.reload()
			if settings.lock:
				settings.release_lock()
		except Exception:
			pass


# ---------------------------------------------------------------------- helpers


def _run_locked(date: str, settings) -> str:
	pre = preflight.run_all(date)
	for r in pre:
		frappe.logger("replay").info(str(r))

	run_log = _create_run_log(date)
	if preflight.has_blockers(pre):
		messages = "\n".join(str(r) for r in pre if r.status == "block")
		run_log.preflight_ok = 0
		run_log.append(
			"docs",
			{
				"ref_doctype": "Replay From Live",
				"ref_name": "preflight",
				"action": "insert",
				"status": "failed",
				"error": ("preflight blocked:\n" + messages)[:1000],
			},
		)
		run_log.save(ignore_permissions=True)
		frappe.db.commit()
		settings.release_lock()
		frappe.throw(f"Preflight blocked. See Replay Run {run_log.name}.\n{messages}")

	run_log.preflight_ok = 1
	run_log.save(ignore_permissions=True)
	frappe.db.commit()

	live = LiveClient()
	day_start, day_end = discovery.day_window(date)
	hook_created_se_names = discovery.get_hook_created_se_names(live, day_start, day_end)

	_set_replay_flags()
	try:
		for doctype, is_submittable in DOCTYPE_ORDER:
			_replay_one_doctype(
				live=live,
				doctype=doctype,
				is_submittable=is_submittable,
				day_start=day_start,
				day_end=day_end,
				hook_created_se_names=hook_created_se_names,
				run_log=run_log,
			)
			run_log.flush()

		# Post-flight
		_clear_replay_flags()
		ok, msg = postflight.repost_gl_for_stock_vouchers(run_log)
		frappe.logger("replay").info(f"postflight GL repost: ok={ok} msg={msg}")
		balance_warnings = postflight.spot_check_outstanding(live, run_log)
		postflight.finalize(run_log, date, balance_warnings)
		return run_log.name

	except Exception:
		# Don't lose the audit trail. The lock release happens in the outer
		# `finally` of run_for_date().
		try:
			run_log.save(ignore_permissions=True)
			frappe.db.commit()
		except Exception as e:
			frappe.logger("replay").warning(
				f"_run_locked secondary audit save failed; audit trail may be partial: {e}"
			)
		_clear_replay_flags()
		raise


def _create_run_log(date: str):
	doc = frappe.new_doc("Replay Run")
	doc.replay_date = date
	doc.started_at = now()
	doc.insert(ignore_permissions=True)
	frappe.db.commit()
	return doc


def _set_replay_flags() -> None:
	frappe.flags.in_import = True
	frappe.flags.dont_execute_stock_reposts = True


def _clear_replay_flags() -> None:
	frappe.flags.in_import = False
	frappe.flags.dont_execute_stock_reposts = False


def _is_hook_created_se(doctype: str, name: str, hook_created: set[str]) -> bool:
	"""True if this is a Stock Entry that a hexplastics parent will recreate locally."""
	return doctype == "Stock Entry" and name in hook_created


_HOOK_CREATED_SKIP_REASON = "hook-created by hexplastics parent (PLS/Box/Recycle)"


def _replay_one_doctype(
	*,
	live: LiveClient,
	doctype: str,
	is_submittable: bool,
	day_start: str,
	day_end: str,
	hook_created_se_names: set[str],
	run_log,
) -> None:
	# 1. Cancellations (only for submittable doctypes)
	if is_submittable:
		for cancelled in discovery.list_cancelled(live, doctype, day_start, day_end):
			cancel_amend.cancel_doc(doctype, cancelled["name"], run_log)

	# 2. New docs (non-amendments)
	for name in discovery.list_new(live, doctype, day_start, day_end, submittable=is_submittable):
		if _is_hook_created_se(doctype, name, hook_created_se_names):
			handlers.log_skipped(run_log, doctype, name, _HOOK_CREATED_SKIP_REASON)
			continue
		handlers.sync_doc(live, doctype, name, run_log)

	# 3. Amendments (only for submittable doctypes — masters don't amend)
	if is_submittable:
		for amended in discovery.list_amended(live, doctype, day_start, day_end):
			name = amended["name"]
			if _is_hook_created_se(doctype, name, hook_created_se_names):
				handlers.log_skipped(run_log, doctype, name, _HOOK_CREATED_SKIP_REASON)
				continue
			handlers.sync_doc(live, doctype, name, run_log)
