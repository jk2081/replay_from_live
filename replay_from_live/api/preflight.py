"""Pre-flight checks. Runs once at the start of each replay.

Any check with status="block" prevents the run from starting. Warnings are
recorded in the Replay Run notes but don't block.

The most important blocks are:
- GST kill switches on (enable_api/enable_e_invoice/enable_e_waybill = 0)
- Frappe scheduler disabled (so hexplastics' 9 AM stock alert and 11:59 AM
  TimeWatch sync don't run and email recipients / hit the external API)
- Live API reachable
- Replay Settings.enabled = 1, lock = 0
"""

from __future__ import annotations

from dataclasses import dataclass

import frappe

from .live_client import LiveClient


@dataclass
class CheckResult:
	name: str
	status: str  # "ok" | "warn" | "block"
	message: str

	def __str__(self) -> str:  # for log lines
		return f"[{self.status.upper()}] {self.name}: {self.message}"


_HEXPLASTICS_WAREHOUSES = ("Production - HEX", "Raw Material - HEX", "Finished Goods - HEX")


def run_all(replay_date: str) -> list[CheckResult]:
	results: list[CheckResult] = []

	results.append(_check_replay_settings())
	results.append(_check_live_api())
	results.extend(_check_gst_kill_switches())
	results.append(_check_gst_credentials())
	results.append(_check_scheduler_disabled())
	results.append(_check_fiscal_year_open(replay_date))
	results.extend(_check_hexplastics_warehouses())

	return results


def has_blockers(results: list[CheckResult]) -> bool:
	return any(r.status == "block" for r in results)


def _check_replay_settings() -> CheckResult:
	try:
		settings = frappe.get_doc("Replay Settings")
	except Exception as e:
		return CheckResult("replay_settings", "block", f"cannot load Replay Settings: {e}")
	if not settings.enabled:
		return CheckResult("replay_settings", "block", "enabled = 0")
	if settings.lock:
		acquired = settings.lock_acquired_at or "?"
		return CheckResult(
			"replay_settings",
			"block",
			f"lock is held (acquired at {acquired}); clear manually if previous run crashed",
		)
	if not (settings.live_url and settings.api_key and settings.get_password("api_secret")):
		return CheckResult("replay_settings", "block", "live_url / api_key / api_secret missing")
	return CheckResult("replay_settings", "ok", "enabled, unlocked, creds present")


def _check_live_api() -> CheckResult:
	try:
		LiveClient().ping()
		return CheckResult("live_api", "ok", "reachable")
	except Exception as e:
		return CheckResult("live_api", "block", f"unreachable: {e}")


def _check_gst_kill_switches() -> list[CheckResult]:
	out: list[CheckResult] = []
	if not frappe.db.exists("DocType", "GST Settings"):
		# India Compliance not installed on clone — unusual, but not a blocker.
		return [CheckResult("gst_settings", "warn", "GST Settings doctype not found (India Compliance not installed?)")]
	for field, label in (
		("enable_api", "enable_api"),
		("enable_e_invoice", "enable_e_invoice"),
		("enable_e_waybill", "enable_e_waybill"),
	):
		val = frappe.db.get_single_value("GST Settings", field)
		if val:
			out.append(CheckResult(f"gst.{label}", "block", f"GST Settings.{field} = 1 — kill switch is OFF"))
		else:
			out.append(CheckResult(f"gst.{label}", "ok", f"GST Settings.{field} = 0"))
	return out


def _check_gst_credentials() -> CheckResult:
	if not frappe.db.exists("DocType", "GST Credential"):
		return CheckResult("gst_credential", "warn", "GST Credential doctype not found")
	count = frappe.db.count("GST Credential")
	if count > 0:
		return CheckResult(
			"gst_credential",
			"warn",
			f"{count} GST Credential row(s) present on clone — recommend DELETE FROM `tabGST Credential`",
		)
	return CheckResult("gst_credential", "ok", "no GST credentials on clone")


def _check_scheduler_disabled() -> CheckResult:
	"""The clone's scheduler must be off so hexplastics' cron tasks don't email
	the client's recipients or hit the TimeWatch API.

	Frappe stores the disabled flag in site config under "pause_scheduler" /
	"maintenance_mode" / "scheduler_disabled" (varies by version). Easiest
	reliable check: `frappe.utils.scheduler.is_scheduler_inactive()`.
	"""
	try:
		from frappe.utils.scheduler import is_scheduler_inactive

		if is_scheduler_inactive():
			return CheckResult("scheduler", "ok", "disabled")
		return CheckResult(
			"scheduler",
			"block",
			"scheduler is ACTIVE — run `bench --site <clone> disable-scheduler`",
		)
	except Exception as e:
		return CheckResult("scheduler", "warn", f"could not determine status: {e}")


def _check_fiscal_year_open(replay_date: str) -> CheckResult:
	"""Replay date must fall inside an enabled Fiscal Year on the clone.

	If not, GL Entry creation will fail mid-batch.
	"""
	row = frappe.db.sql(
		"""
		SELECT name
		FROM `tabFiscal Year`
		WHERE year_start_date <= %s
		  AND year_end_date >= %s
		  AND (disabled = 0 OR disabled IS NULL)
		LIMIT 1
		""",
		(replay_date, replay_date),
	)
	if row:
		return CheckResult("fiscal_year", "ok", f"open for {replay_date}: {row[0][0]}")
	return CheckResult(
		"fiscal_year", "block", f"no enabled Fiscal Year covers {replay_date}"
	)


def _check_hexplastics_warehouses() -> list[CheckResult]:
	out: list[CheckResult] = []
	for wh in _HEXPLASTICS_WAREHOUSES:
		if frappe.db.exists("Warehouse", wh):
			out.append(CheckResult(f"warehouse.{wh}", "ok", "exists"))
		else:
			out.append(
				CheckResult(
					f"warehouse.{wh}",
					"warn",
					"not present on clone — hexplastics tasks/hooks may misbehave when scheduler is re-enabled",
				)
			)
	return out
