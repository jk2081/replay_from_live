"""Strip non-replayable fields from a live doc dict before inserting on the clone.

What we keep:
- All business fields (posting_date, totals, items, taxes, party, etc.)
- All custom fields (Hexplastics + India Compliance + ERPNext core customs)
- `name`, `amended_from`, `naming_series`, `docstatus`
- Child table rows (with their own scrubbed metadata)

What we strip:
- Audit metadata that should reflect the clone insert, not live's history
  (`owner`, `creation`, `modified`, `modified_by`).
- Internal Frappe state that has no meaning across sites (`__onload`,
  `__islocal`, `__unsaved`, `_user_tags`, `_comments`, `_assign`, `_liked_by`).
- Child row plumbing (`parent`, `parenttype`, `parentfield`, child `name`)
  — Frappe regenerates these at insert time.
- A small per-doctype blocklist of fields that the clone's hooks will
  recompute or that are write-once on submit (e.g., PLS `stock_entry_no`).

Per-doctype post-submit `db_set` patches (live's IRN, einvoice_status,
custom_submission_time, etc.) are NOT handled here — see `handlers.py`. The
sanitizer only shapes the dict for the initial insert.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

# Top-level fields stripped from every doc dict before insert.
_TOPLEVEL_STRIP = frozenset(
	{
		"owner",
		"creation",
		"modified",
		"modified_by",
		"__onload",
		"__islocal",
		"__unsaved",
		"_user_tags",
		"_comments",
		"_assign",
		"_liked_by",
		"_seen",
		"idx",
	}
)

# Child row fields stripped from every child row. `idx` is kept so order
# matches live.
_CHILD_STRIP = frozenset(
	{
		"owner",
		"creation",
		"modified",
		"modified_by",
		"parent",
		"parenttype",
		"parentfield",
		"name",
		"docstatus",
		"__onload",
		"__islocal",
		"__unsaved",
		"_user_tags",
		"_comments",
		"_assign",
		"_liked_by",
		"_seen",
	}
)

# Per-doctype extra fields to drop before insert.
_DOCTYPE_EXTRA_STRIP: dict[str, frozenset[str]] = {
	# PLS: clone's on_submit overwrites stock_entry_no via db_set after creating
	# a fresh local SE; stripping it avoids a transient incorrect value.
	"Production Log Sheet": frozenset({"stock_entry_no"}),
	# Same idea for the other hexplastics doctypes whose on_submit creates SEs.
	"Box Production": frozenset({"stock_entry_id", "box_stock_entry_id"}),
	"Box Dispatch": frozenset({"stock_entry_id"}),
	"Recycle Machine Daily Production": frozenset({"stock_entry_no"}),
}


def sanitize(live_doc: dict[str, Any]) -> dict[str, Any]:
	doc = deepcopy(live_doc)
	doctype = doc.get("doctype", "")

	for k in _TOPLEVEL_STRIP:
		doc.pop(k, None)
	for k in _DOCTYPE_EXTRA_STRIP.get(doctype, frozenset()):
		doc.pop(k, None)

	for value in doc.values():
		if isinstance(value, list):
			for row in value:
				if isinstance(row, dict) and "doctype" in row:
					for k in _CHILD_STRIP:
						row.pop(k, None)

	return doc
