"""bench commands for the replay app.

Usage:
  bench --site <clone>  replay-yesterday
  bench --site <clone>  replay-date 2026-05-18
  bench --site <clone>  replay-one --doctype "Sales Invoice" --name "SINV-2026-00451"

When --site is given, bench provides exactly one site in `context.sites`; we
iterate to be defensive (and to allow running on multiple sites in one
invocation if someone passes --site twice).
"""

from __future__ import annotations

import click
from frappe.commands import pass_context


def _run_in_site(context, fn, *args, **kwargs):
	import frappe

	if not context.sites:
		raise click.UsageError("Please provide a site using --site <sitename>.")
	results = []
	for site in context.sites:
		try:
			frappe.init(site=site)
			frappe.connect()
			results.append(fn(*args, **kwargs))
		finally:
			frappe.destroy()
	return results


@click.command("replay-yesterday")
@pass_context
def cmd_replay_yesterday(context):
	"""Replay yesterday's live transactions onto the clone."""
	from replay_from_live.api.dispatcher import run_for_yesterday

	names = _run_in_site(context, run_for_yesterday)
	for n in names:
		click.echo(f"Replay Run created: {n}")


@click.command("replay-date")
@click.argument("date")
@pass_context
def cmd_replay_date(context, date):
	"""Replay a specific date's live transactions (YYYY-MM-DD)."""
	from replay_from_live.api.dispatcher import run_for_date

	names = _run_in_site(context, run_for_date, date)
	for n in names:
		click.echo(f"Replay Run created: {n}")


@click.command("replay-one")
@click.option("--doctype", required=True, help="DocType, e.g. 'Sales Invoice'")
@click.option("--name", "doc_name", required=True, help="Live doc name to retry")
@click.option("--date", default=None, help="Original replay date (used to tag the audit row)")
@pass_context
def cmd_replay_one(context, doctype, doc_name, date):
	"""Retry a single failed doc from a previous run."""
	from replay_from_live.api.dispatcher import replay_one

	results = _run_in_site(context, replay_one, doctype, doc_name, date)
	for r in results:
		click.echo(f"Result: {r}")


commands = [cmd_replay_yesterday, cmd_replay_date, cmd_replay_one]
