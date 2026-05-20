"""Discovery: given a date window, ask live what changed.

Three queries per doctype:
1. New docs created in the window (submitted, not amendments)
2. Newly cancelled docs in the window
3. Amended docs (new submission with amended_from set, created in the window)

Plus a separate helper to build the set of "Stock Entries that will be
re-created by hexplastics on_submit hooks on the clone" — those are excluded
from the Stock Entry replay (clone's hooks make them locally).
"""

from __future__ import annotations

from .config import HOOK_CREATED_SE_PARENTS
from .live_client import LiveClient


def day_window(date_str: str) -> tuple[str, str]:
	"""Build [start, end) timestamps for a YYYY-MM-DD date."""
	return f"{date_str} 00:00:00", f"{date_str} 23:59:59.999999"


def list_new(
	live: LiveClient, doctype: str, day_start: str, day_end: str, submittable: bool = True
) -> list[str]:
	filters: list = [["creation", "between", [day_start, day_end]]]
	if submittable:
		filters.append(["docstatus", "=", 1])
		filters.append(["amended_from", "is", "not set"])
	rows = live.get_list(doctype, filters=filters, fields=["name"], order_by="creation asc")
	return [r["name"] for r in rows]


def list_cancelled(
	live: LiveClient, doctype: str, day_start: str, day_end: str
) -> list[dict]:
	rows = live.get_list(
		doctype,
		filters=[["modified", "between", [day_start, day_end]], ["docstatus", "=", 2]],
		fields=["name", "amended_from"],
		order_by="modified asc",
	)
	return rows


def list_amended(
	live: LiveClient, doctype: str, day_start: str, day_end: str
) -> list[dict]:
	rows = live.get_list(
		doctype,
		filters=[
			["creation", "between", [day_start, day_end]],
			["docstatus", "=", 1],
			["amended_from", "is", "set"],
		],
		fields=["name", "amended_from"],
		order_by="creation asc",
	)
	return rows


def get_hook_created_se_names(live: LiveClient, day_start: str, day_end: str) -> set[str]:
	"""SE names whose creation will be redone by hexplastics on_submit hooks on the clone.

	These must be excluded from the Stock Entry sync, otherwise the clone
	ends up with duplicates: one copied from live, plus another created by
	the clone's hook when the parent (PLS, Box Production, etc.) is submitted.

	Pulls from the *parent* doctypes (configured in
	`config.HOOK_CREATED_SE_PARENTS`), not from Stock Entry itself, because
	the parent's field is the authoritative pointer.
	"""
	se_names: set[str] = set()
	for parent_dt, fields in HOOK_CREATED_SE_PARENTS.items():
		rows = live.get_list(
			parent_dt,
			filters=[["creation", "between", [day_start, day_end]]],
			fields=list(fields),
		)
		for row in rows:
			for field in fields:
				value = row.get(field)
				if value:
					se_names.add(value)
	return se_names
