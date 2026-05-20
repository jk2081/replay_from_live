import frappe
from frappe.model.document import Document


class ReplaySettings(Document):
	def acquire_lock(self) -> bool:
		"""Claim the lock. Returns True if claimed, False if already held.

		Not strictly atomic — but the only writer in normal operation is the
		nightly cron, and cron's serial-instance behavior plus this guard is
		sufficient. The lock primarily protects against a crashed-mid-run
		state, not high-contention concurrent writes.
		"""
		if frappe.db.get_single_value("Replay Settings", "lock"):
			return False
		frappe.db.set_single_value("Replay Settings", "lock", 1)
		frappe.db.set_single_value("Replay Settings", "lock_acquired_at", frappe.utils.now())
		frappe.db.commit()
		return True

	def release_lock(self) -> None:
		frappe.db.set_single_value("Replay Settings", "lock", 0)
		frappe.db.set_single_value("Replay Settings", "lock_acquired_at", None)
		frappe.db.commit()

	def advance_watermark(self, date) -> None:
		frappe.db.set_single_value("Replay Settings", "last_synced_date", date)
		frappe.db.commit()

	def get_live_credentials(self) -> tuple[str, str, str]:
		live_url = (self.live_url or "").rstrip("/")
		api_key = self.api_key
		api_secret = self.get_password("api_secret")
		if not (live_url and api_key and api_secret):
			frappe.throw("Replay Settings is missing live_url, api_key, or api_secret.")
		return live_url, api_key, api_secret
