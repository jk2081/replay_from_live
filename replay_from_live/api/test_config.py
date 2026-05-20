"""Parity tests for the per-doctype config registries.

When `config.py` was extracted (issue #5), the previously-hardcoded
constants were:

- `handlers.py` `_INDIA_COMPLIANCE_FIELDS` — 10-field tuple of GST fields
- `handlers.py` `_HEXPLASTICS_SI_RESTORE` — `("custom_submission_time",)`
- `handlers.py` `_INDIA_COMPLIANCE_DOCTYPES` — {SI, PI, DN, SE}
- `discovery.py` `_HOOK_PARENTS_WITH_SINGLE_SE` — PLS + Recycle Machine
- `discovery.py` inlined — Box Production (2 fields) + Box Dispatch
- `sanitizer.py` `_DOCTYPE_EXTRA_STRIP` — same 4 doctypes as the parents

This test pins each registry to those literal values so a future cleanup
or rename can't silently drift. If you intentionally change a registry,
update the corresponding assertion in the same commit.
"""

from __future__ import annotations

import unittest

from replay_from_live.api import config


class IndiaComplianceFieldsParity(unittest.TestCase):
	def test_matches_original_handlers_list(self):
		self.assertEqual(
			config.INDIA_COMPLIANCE_FIELDS,
			(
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
			),
		)


class PostSubmitRestoreParity(unittest.TestCase):
	def test_doctypes_match_original_handler_filter(self):
		self.assertEqual(
			set(config.POST_SUBMIT_RESTORE.keys()),
			{"Sales Invoice", "Purchase Invoice", "Delivery Note", "Stock Entry"},
		)

	def test_sales_invoice_includes_india_compliance_plus_hexplastics_field(self):
		si_fields = config.POST_SUBMIT_RESTORE["Sales Invoice"]
		for f in config.INDIA_COMPLIANCE_FIELDS:
			self.assertIn(f, si_fields)
		self.assertIn("custom_submission_time", si_fields)

	def test_non_sales_doctypes_are_india_compliance_only(self):
		for dt in ("Purchase Invoice", "Delivery Note", "Stock Entry"):
			self.assertEqual(
				config.POST_SUBMIT_RESTORE[dt],
				config.INDIA_COMPLIANCE_FIELDS,
				f"Expected {dt} to carry only the India Compliance fields",
			)


class HookCreatedSEParentsParity(unittest.TestCase):
	def test_matches_original_inlined_blocks(self):
		self.assertEqual(
			config.HOOK_CREATED_SE_PARENTS,
			{
				"Production Log Sheet": ("stock_entry_no",),
				"Recycle Machine Daily Production": ("stock_entry_no",),
				"Box Production": ("stock_entry_id", "box_stock_entry_id"),
				"Box Dispatch": ("stock_entry_id",),
			},
		)

	def test_pls_excluded_legacy_plb(self):
		# Production Log Book is dormant on live (zero new submissions); MUST NOT
		# appear here, or the SE exclusion query would wastefully scan it.
		self.assertNotIn("Production Log Book", config.HOOK_CREATED_SE_PARENTS)


class SanitizerStripDerivedFromParents(unittest.TestCase):
	def test_keys_match_parents(self):
		self.assertEqual(
			set(config.SANITIZER_DOCTYPE_STRIP.keys()),
			set(config.HOOK_CREATED_SE_PARENTS.keys()),
		)

	def test_values_are_frozensets_of_parent_fields(self):
		for dt, fields in config.HOOK_CREATED_SE_PARENTS.items():
			self.assertEqual(config.SANITIZER_DOCTYPE_STRIP[dt], frozenset(fields))
			self.assertIsInstance(config.SANITIZER_DOCTYPE_STRIP[dt], frozenset)


if __name__ == "__main__":
	unittest.main()
