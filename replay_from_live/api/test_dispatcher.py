"""Unit tests for `dispatcher.replay_one` lock-acquire / release behaviour.

Verifies the fix from issue #3: replay_one must honor Replay Settings.lock
the same way run_for_date does, so a single-doc retry can't interleave with
a full replay-yesterday run sharing the same `frappe.flags.in_import`.

Uses module-level sys.modules stubs (same pattern as test_postflight.py)
plus unittest.mock for per-test assertions.
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---- module stubs (must be installed before importing dispatcher) ----------
#
# test_postflight.py installs minimal stubs too; we re-use whatever's already
# there and only fill in the gaps (here `cint`, `flags`, `db`, `get_doc` etc.)
# that dispatcher's transitive imports need.

frappe_stub = sys.modules.get("frappe") or types.ModuleType("frappe")
sys.modules["frappe"] = frappe_stub

utils_ns = getattr(frappe_stub, "utils", None) or types.SimpleNamespace()
defaults = {
	"flt": float,
	"cint": int,
	"today": lambda: "2026-05-20",
	"now": lambda: "2026-05-20 00:00:00",
	"add_days": lambda d, n: d,
	"get_date_str": lambda d: str(d),
}
for k, v in defaults.items():
	if not hasattr(utils_ns, k):
		setattr(utils_ns, k, v)
frappe_stub.utils = utils_ns
sys.modules["frappe.utils"] = utils_ns

if not hasattr(frappe_stub, "flags"):
	frappe_stub.flags = types.SimpleNamespace(
		in_import=False, dont_execute_stock_reposts=False
	)
if not hasattr(frappe_stub, "db"):
	frappe_stub.db = MagicMock()
if not hasattr(frappe_stub, "logger"):
	frappe_stub.logger = MagicMock()
if not hasattr(frappe_stub, "generate_hash"):
	frappe_stub.generate_hash = lambda length=10: "x" * length

# get_doc, new_doc, throw need to be real MagicMocks so tests can reset them
# between runs.
for name in ("get_doc", "new_doc", "throw"):
	current = getattr(frappe_stub, name, None)
	if not isinstance(current, MagicMock):
		setattr(frappe_stub, name, MagicMock())
frappe_stub.throw.side_effect = RuntimeError("frappe.throw was called")

if "frappe.frappeclient" not in sys.modules:
	frappeclient_stub = types.ModuleType("frappe.frappeclient")
	frappeclient_stub.FrappeClient = object
	sys.modules["frappe.frappeclient"] = frappeclient_stub

if "requests" not in sys.modules:
	requests_stub = types.ModuleType("requests")
	requests_stub.ConnectionError = type("ConnectionError", (Exception,), {})
	requests_stub.Timeout = type("Timeout", (Exception,), {})
	requests_stub.HTTPError = type("HTTPError", (Exception,), {})
	sys.modules["requests"] = requests_stub

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import frappe  # noqa: E402  — the stub installed above
from replay_from_live.api import dispatcher  # noqa: E402


class ReplayOneLockTests(unittest.TestCase):
	def setUp(self):
		# Reset shared mocks between tests so assertions are accurate.
		frappe.get_doc.reset_mock()
		frappe.throw.reset_mock()
		frappe.throw.side_effect = RuntimeError("frappe.throw was called")

	# ------------- AC 1: refuses when lock held ----------------------------

	def test_refuses_when_lock_already_held(self):
		settings = MagicMock()
		settings.acquire_lock.return_value = False
		frappe.get_doc.return_value = settings

		with patch.object(dispatcher.handlers, "sync_doc") as sync_mock:
			with self.assertRaises(RuntimeError):
				dispatcher.replay_one("Sales Invoice", "SINV-001")

		settings.acquire_lock.assert_called_once()
		frappe.throw.assert_called_once()
		sync_mock.assert_not_called()
		# release_lock should NOT be called because we never acquired it
		settings.release_lock.assert_not_called()

	# ------------- AC 2: lock acquired+released on success -----------------

	def test_releases_lock_after_successful_sync(self):
		settings = MagicMock()
		settings.acquire_lock.return_value = True
		settings.lock = 1
		frappe.get_doc.return_value = settings

		with patch.object(dispatcher, "_create_run_log") as create_log, \
				patch.object(dispatcher, "LiveClient") as live_cls, \
				patch.object(dispatcher.handlers, "sync_doc", return_value="inserted") as sync_mock:
			create_log.return_value = MagicMock()
			live_cls.return_value = MagicMock()

			result = dispatcher.replay_one("Sales Invoice", "SINV-001", date="2026-05-18")

		self.assertEqual(result, "inserted")
		sync_mock.assert_called_once()
		settings.acquire_lock.assert_called_once()
		settings.release_lock.assert_called_once()
		# Should NOT have called throw on the happy path
		frappe.throw.assert_not_called()

	# ------------- AC 3: lock released even when sync raises ---------------

	def test_releases_lock_after_failed_sync(self):
		settings = MagicMock()
		settings.acquire_lock.return_value = True
		settings.lock = 1
		frappe.get_doc.return_value = settings

		with patch.object(dispatcher, "_create_run_log") as create_log, \
				patch.object(dispatcher, "LiveClient") as live_cls, \
				patch.object(
					dispatcher.handlers,
					"sync_doc",
					side_effect=ValueError("boom"),
				):
			create_log.return_value = MagicMock()
			live_cls.return_value = MagicMock()

			with self.assertRaises(ValueError):
				dispatcher.replay_one("Sales Invoice", "SINV-001", date="2026-05-18")

		settings.acquire_lock.assert_called_once()
		settings.release_lock.assert_called_once()


if __name__ == "__main__":
	unittest.main()
