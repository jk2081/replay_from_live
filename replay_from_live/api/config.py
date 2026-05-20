"""Per-doctype configuration registries.

Centralizes the doctype-specific knowledge that was previously inlined
across `handlers`, `discovery`, `sanitizer`, and `dispatcher`. Adding a new
hexplastics doctype or a new India Compliance integration field should
require editing ONLY this file.

If you change anything here, also update `test_config.py` — those tests
pin each registry to its previous hardcoded value so silent drift during
refactors gets caught.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# India Compliance fields
# ---------------------------------------------------------------------------
# The validate hook at
# india-compliance/india_compliance/gst_india/overrides/sales_invoice.py:96-100
# forces `einvoice_status = "Not Applicable"` when GST is off on the clone.
# These fields need to be `db_set()` back to live's values after submit so
# the synced IRN, e-Way Bill, transport data, etc. survive.

INDIA_COMPLIANCE_FIELDS: tuple[str, ...] = (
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


# ---------------------------------------------------------------------------
# POST_SUBMIT_RESTORE
# ---------------------------------------------------------------------------
# Per-doctype list of fields to restore via `doc.db_set(...)` after the
# clone's submit hooks have run. Used by `handlers._post_submit_restore`.

POST_SUBMIT_RESTORE: dict[str, tuple[str, ...]] = {
	# Sales Invoice carries the India Compliance fields AND the hexplastics
	# `custom_submission_time` that hexplastics.events.sales_invoice.on_submit
	# overwrites with the clone's clock-time.
	"Sales Invoice": INDIA_COMPLIANCE_FIELDS + ("custom_submission_time",),
	"Purchase Invoice": INDIA_COMPLIANCE_FIELDS,
	"Delivery Note": INDIA_COMPLIANCE_FIELDS,
	"Stock Entry": INDIA_COMPLIANCE_FIELDS,
}


# ---------------------------------------------------------------------------
# HOOK_CREATED_SE_PARENTS
# ---------------------------------------------------------------------------
# Hexplastics doctypes whose `on_submit` hook creates one or more Stock
# Entries on live. The value is the tuple of field names on the parent
# that hold the auto-created SE name(s).
#
# Used by `discovery.get_hook_created_se_names` to build the set of SEs
# excluded from the Stock Entry sync — the clone's own hook will recreate
# them locally when the parent gets synced and submitted.
#
# Production Log Book is intentionally NOT here — user confirmed zero
# live submissions since cutover prep began.

HOOK_CREATED_SE_PARENTS: dict[str, tuple[str, ...]] = {
	"Production Log Sheet": ("stock_entry_no",),
	"Recycle Machine Daily Production": ("stock_entry_no",),
	"Box Production": ("stock_entry_id", "box_stock_entry_id"),
	"Box Dispatch": ("stock_entry_id",),
}


# ---------------------------------------------------------------------------
# SANITIZER_DOCTYPE_STRIP
# ---------------------------------------------------------------------------
# Per-doctype fields the sanitizer drops from the live dict before insert,
# because the clone's submit hook will set them fresh. Derived from
# HOOK_CREATED_SE_PARENTS so the two stay in sync automatically.

SANITIZER_DOCTYPE_STRIP: dict[str, frozenset[str]] = {
	dt: frozenset(fields) for dt, fields in HOOK_CREATED_SE_PARENTS.items()
}
