import frappe
from frappe.model.document import Document


class ReplayRun(Document):
	def add_doc(
		self,
		ref_doctype: str,
		ref_name: str,
		action: str,
		status: str,
		error: str | None = None,
		elapsed_ms: int = 0,
	) -> None:
		self.append(
			"docs",
			{
				"ref_doctype": ref_doctype,
				"ref_name": ref_name,
				"action": action,
				"status": status,
				"error": (error or "")[:1000],
				"elapsed_ms": elapsed_ms,
			},
		)
		if status == "ok":
			if action == "insert":
				self.inserted = (self.inserted or 0) + 1
			elif action == "cancel":
				self.cancelled = (self.cancelled or 0) + 1
			elif action == "amend":
				self.amended = (self.amended or 0) + 1
		elif status == "exists":
			self.exists_count = (self.exists_count or 0) + 1
		elif status == "skipped":
			self.skipped = (self.skipped or 0) + 1
		elif status == "failed":
			self.failed = (self.failed or 0) + 1
		elif status == "submit_failed":
			self.submit_failed = (self.submit_failed or 0) + 1

	def flush(self) -> None:
		"""Persist incremental progress so a crash leaves an audit trail."""
		self.save(ignore_permissions=True)
		frappe.db.commit()
