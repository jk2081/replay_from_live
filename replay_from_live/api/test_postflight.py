"""Unit tests for postflight helpers that don't need a Frappe bootstrap.

Currently covers `_build_doctype_summary` — pure-Python aggregation over a
run_doc-like object's `docs` list. We stub the run_doc with a minimal class
that supports the two methods the helper uses (`set` and `append`).

Run with: python3 -m pytest replay_from_live/api/test_postflight.py
"""

from __future__ import annotations

import sys
import types
import unittest
from dataclasses import dataclass
from pathlib import Path


# The helper's module pulls in `frappe` and (via live_client.py) `requests`.
# Stub both so the test can import postflight without a live bench or pip env.
if "frappe" not in sys.modules:
	frappe_stub = types.ModuleType("frappe")
	frappe_stub.utils = types.SimpleNamespace(
		flt=float, today=lambda: "2026-05-20", now=lambda: "2026-05-20 00:00:00"
	)
	sys.modules["frappe"] = frappe_stub
	sys.modules["frappe.utils"] = frappe_stub.utils
	frappeclient_stub = types.ModuleType("frappe.frappeclient")
	frappeclient_stub.FrappeClient = object
	sys.modules["frappe.frappeclient"] = frappeclient_stub

if "requests" not in sys.modules:
	requests_stub = types.ModuleType("requests")
	requests_stub.ConnectionError = type("ConnectionError", (Exception,), {})
	requests_stub.Timeout = type("Timeout", (Exception,), {})
	requests_stub.HTTPError = type("HTTPError", (Exception,), {})
	sys.modules["requests"] = requests_stub

# Make the api package importable when running the test file directly.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from replay_from_live.api.postflight import _build_doctype_summary  # noqa: E402


@dataclass
class StubRow:
	ref_doctype: str
	action: str
	status: str


class StubRunDoc:
	"""Minimal stand-in for a Frappe Document with the methods we need."""

	def __init__(self, rows: list[StubRow]):
		self.docs = rows
		self.doctype_summary: list[dict] = []

	def set(self, field: str, value: list) -> None:
		setattr(self, field, list(value))

	def append(self, field: str, row: dict) -> None:
		getattr(self, field).append(dict(row))


def _summary_for(rows: list[StubRow]) -> list[dict]:
	doc = StubRunDoc(rows)
	_build_doctype_summary(doc)
	return doc.doctype_summary


class BuildDoctypeSummaryTests(unittest.TestCase):
	def test_empty_docs_yields_empty_summary(self):
		self.assertEqual(_summary_for([]), [])

	def test_single_doctype_all_inserted(self):
		rows = [
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "ok"),
		]
		summary = _summary_for(rows)
		self.assertEqual(len(summary), 1)
		self.assertEqual(
			summary[0],
			{
				"ref_doctype": "Sales Invoice",
				"inserted": 3,
				"cancelled": 0,
				"amended": 0,
				"skipped": 0,
				"exists_count": 0,
				"failed": 0,
				"submit_failed": 0,
			},
		)

	def test_mixed_actions_and_statuses_across_doctypes(self):
		rows = [
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "cancel", "ok"),
			StubRow("Sales Invoice", "insert", "failed"),
			StubRow("Sales Invoice", "insert", "submit_failed"),
			StubRow("Sales Invoice", "insert", "exists"),
			StubRow("Stock Entry", "insert", "skipped"),
			StubRow("Stock Entry", "amend", "ok"),
			StubRow("Payment Entry", "insert", "ok"),
		]
		summary = _summary_for(rows)

		# Result is sorted by doctype name.
		self.assertEqual(
			[s["ref_doctype"] for s in summary],
			["Payment Entry", "Sales Invoice", "Stock Entry"],
		)

		by_dt = {s["ref_doctype"]: s for s in summary}
		self.assertEqual(by_dt["Sales Invoice"]["inserted"], 2)
		self.assertEqual(by_dt["Sales Invoice"]["cancelled"], 1)
		self.assertEqual(by_dt["Sales Invoice"]["failed"], 1)
		self.assertEqual(by_dt["Sales Invoice"]["submit_failed"], 1)
		self.assertEqual(by_dt["Sales Invoice"]["exists_count"], 1)
		self.assertEqual(by_dt["Sales Invoice"]["amended"], 0)

		self.assertEqual(by_dt["Stock Entry"]["skipped"], 1)
		self.assertEqual(by_dt["Stock Entry"]["amended"], 1)
		self.assertEqual(by_dt["Stock Entry"]["inserted"], 0)
		self.assertEqual(by_dt["Stock Entry"]["submit_failed"], 0)

		self.assertEqual(by_dt["Payment Entry"]["inserted"], 1)
		self.assertEqual(by_dt["Payment Entry"]["submit_failed"], 0)

	def test_submit_failed_status_bucketed_correctly(self):
		"""New status from issue #7: insert succeeded but submit raised."""
		rows = [
			StubRow("Sales Invoice", "insert", "submit_failed"),
			StubRow("Sales Invoice", "insert", "submit_failed"),
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "failed"),
		]
		summary = _summary_for(rows)
		self.assertEqual(len(summary), 1)
		bucket = summary[0]
		self.assertEqual(bucket["submit_failed"], 2)
		self.assertEqual(bucket["failed"], 1)
		self.assertEqual(bucket["inserted"], 1)
		# Cleanly separate buckets — submit_failed is NOT lumped with failed.
		self.assertNotEqual(bucket["submit_failed"], bucket["failed"])

	def test_per_doctype_counts_sum_to_global(self):
		rows = [
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Stock Entry", "insert", "ok"),
			StubRow("Stock Entry", "cancel", "ok"),
			StubRow("Payment Entry", "insert", "failed"),
		]
		summary = _summary_for(rows)
		total_inserted = sum(s["inserted"] for s in summary)
		total_cancelled = sum(s["cancelled"] for s in summary)
		total_failed = sum(s["failed"] for s in summary)
		self.assertEqual(total_inserted, 3)
		self.assertEqual(total_cancelled, 1)
		self.assertEqual(total_failed, 1)

	def test_idempotent_when_called_twice(self):
		rows = [
			StubRow("Sales Invoice", "insert", "ok"),
			StubRow("Sales Invoice", "insert", "ok"),
		]
		doc = StubRunDoc(rows)
		_build_doctype_summary(doc)
		first = list(doc.doctype_summary)
		_build_doctype_summary(doc)
		second = list(doc.doctype_summary)
		self.assertEqual(first, second)
		self.assertEqual(len(second), 1)
		self.assertEqual(second[0]["inserted"], 2)

	def test_unknown_action_with_ok_status_is_ignored(self):
		rows = [StubRow("Sales Invoice", "bogus", "ok")]
		summary = _summary_for(rows)
		# Doctype still bucketed (to capture the row's existence) but no counter incremented.
		self.assertEqual(len(summary), 1)
		bucket = summary[0]
		self.assertEqual(bucket["inserted"], 0)
		self.assertEqual(bucket["cancelled"], 0)
		self.assertEqual(bucket["amended"], 0)


if __name__ == "__main__":
	unittest.main()
