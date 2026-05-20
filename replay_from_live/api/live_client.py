"""Thin FrappeClient wrapper for talking to the live ERPNext site.

Reads credentials from the Single doctype `Replay Settings`. Adds a small
retry layer around network errors and 5xx responses, since a single nightly
run pulls thousands of docs and one transient hiccup shouldn't fail the
whole batch.
"""

from __future__ import annotations

import time
from typing import Any

import frappe
import requests
from frappe.frappeclient import FrappeClient


class LiveClient:
	def __init__(self, max_retries: int = 3, backoff_seconds: float = 2.0):
		settings = frappe.get_doc("Replay Settings")
		live_url, api_key, api_secret = settings.get_live_credentials()
		self._url = live_url
		self._client = FrappeClient(url=live_url, api_key=api_key, api_secret=api_secret)
		self._max_retries = max_retries
		self._backoff = backoff_seconds

	@property
	def url(self) -> str:
		return self._url

	def _retry(self, op_name: str, fn, *args, **kwargs):
		last_err: Exception | None = None
		for attempt in range(1, self._max_retries + 1):
			try:
				return fn(*args, **kwargs)
			except (requests.ConnectionError, requests.Timeout) as e:
				last_err = e
			except requests.HTTPError as e:
				code = getattr(getattr(e, "response", None), "status_code", 0)
				if code < 500:
					raise
				last_err = e
			except Exception as e:
				# FrappeClient wraps server errors in generic Exceptions.
				msg = str(e).lower()
				if "connection" in msg or "timeout" in msg or "500" in msg or "503" in msg:
					last_err = e
				else:
					raise
			if attempt < self._max_retries:
				time.sleep(self._backoff * attempt)
		raise RuntimeError(
			f"LiveClient.{op_name} exhausted {self._max_retries} retries: {last_err}"
		)

	def get_list(
		self,
		doctype: str,
		filters: list | dict | None = None,
		fields: list[str] | None = None,
		order_by: str = "creation asc",
		limit_page_length: int = 0,
	) -> list[dict]:
		fields = fields or ["name"]
		return self._retry(
			"get_list",
			self._client.get_list,
			doctype,
			filters=filters,
			fields=fields,
			order_by=order_by,
			limit_page_length=limit_page_length,
		)

	def get_doc(self, doctype: str, name: str) -> dict[str, Any]:
		return self._retry("get_doc", self._client.get_doc, doctype, name)

	def get_value(
		self,
		doctype: str,
		fieldname: str | list[str],
		filters: dict | str,
	):
		"""Match FrappeClient.get_value signature: (doctype, fieldname, filters)."""
		return self._retry(
			"get_value",
			self._client.get_value,
			doctype,
			fieldname,
			filters,
		)

	def ping(self) -> bool:
		"""Cheap connectivity check used by preflight."""
		self._retry("ping", self._client.get_list, "DocType", fields=["name"], limit_page_length=1)
		return True
