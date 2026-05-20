# Replay From Live

Daily, one-way transactional replay from a live ERPNext site to a cloned site.

This is a **temporary** Frappe app, intended for cutover preparation. While
the team fixes historical data on a clone (opening balance imports, stock
valuation corrections, etc.), the live site keeps moving forward. This app
runs nightly on the clone, fetches the previous day's new and amended
transactions from live via the FrappeClient REST API, and replays them onto
the clone — preserving doc names, posting dates, GL/SLE side effects, IRN and
e-Way Bill data, and custom-field values. Once the clone replaces live
(cutover), uninstall the app with `bench remove-app replay_from_live`.

---

## ⚠️ Clone-only. Never install on a live site.

This app makes destructive assumptions about the site it runs on:

- It expects the **GST Network kill switches** to be off (any IRN/eWB
  generation would be a duplicate filing).
- It expects the **Frappe scheduler to be disabled** (so the hexplastics
  cron jobs don't email the client or hit the TimeWatch attendance API).
- It will `insert(set_name=...)` with names taken straight from live, which
  is fine on an empty/clone target but catastrophic on a real site.

`replay_from_live`'s preflight refuses to run unless these conditions are
satisfied, but don't rely on that as your only guard rail. Just don't
install it on a production site.

---

## Requirements

- Frappe v15+, ERPNext on `develop`
- `india-compliance` app installed (matching the live site's version)
- `hexplastics` app installed (matching the live site's version)
- Bench / SSH access on both sites
- The clone can reach the live site over HTTPS
- An API key + secret on a live user with read access to all in-scope
  doctypes (Sales/Purchase/Manufacturing/Masters/etc.)

## Installation (on the clone)

```bash
bench get-app /path/to/replay_from_live   # or a GitHub URL once published
bench --site clone.local install-app replay_from_live
bench --site clone.local migrate
```

## Pre-flight setup on the clone

Run these once, before the first replay. The app's preflight will block
runs until all three are satisfied.

```bash
# 1. Disable the Frappe scheduler (prevents hexplastics 9 AM email + TimeWatch API call)
bench --site clone.local disable-scheduler

# 2. Turn off the GST Network integration
bench --site clone.local execute frappe.db.set_value \
  --args '["GST Settings", null, {"enable_api": 0, "enable_e_invoice": 0, "enable_e_waybill": 0}]'

# 3. Belt-and-braces: clear any leftover GST credentials so accidental calls fail at auth
bench --site clone.local mariadb -e 'DELETE FROM `tabGST Credential`'
```

## Configuration

Open `Replay Settings` in the clone UI (it's a Single doctype — only one
record). Fill in:

| Field | What |
|---|---|
| Live URL | Base URL of the live site, e.g. `https://live.hexplastics.com` (no trailing slash) |
| API Key | From a live user with read-all permission on in-scope doctypes |
| API Secret | (Password field) |
| Enabled | Tick this. Preflight refuses to run if it's 0. |
| Last Synced Date | Read-only. Auto-advanced by each successful run. |
| Lock | Read-only. Held during a run; cleared on completion. Clear manually only if a previous run crashed. |

## Usage

Three bench commands. All require `--site <clone>` so bench knows where to
connect.

```bash
# The nightly path — replays whatever was created/modified yesterday on live.
bench --site clone.local replay-yesterday

# Backfill a specific date (YYYY-MM-DD).
bench --site clone.local replay-date 2026-05-18

# Retry one doc after fixing a dependency that caused it to fail earlier.
bench --site clone.local replay-one \
  --doctype "Sales Invoice" \
  --name "SINV-2026-00451" \
  --date 2026-05-18
```

Every run prints the name of the `Replay Run` audit doc it created.

## Audit trail

Each run creates a submittable `Replay Run` doc on the clone. Open
`/app/replay-run` in the UI to browse. Each run has:

- Summary counters: inserted / cancelled / amended / skipped / exists / failed
- Pre-flight OK and Post-flight OK flags
- A child table (`Replay Run Doc`) with one row per touched document,
  showing the action attempted, status, elapsed time, and error if any.

When debugging a failed run, the child table is the first place to look.

## Cron (once you've verified a manual run)

```cron
30 2 * * * /home/frappe/frappe-bench/env/bin/bench --site clone.local replay-yesterday >> /var/log/replay.log 2>&1
```

Pick a time after live's day has fully closed but before clone users log in.

## Removing after cutover

Once the clone is promoted to live, the app has served its purpose:

```bash
bench --site clone.local uninstall-app replay_from_live
bench remove-app replay_from_live
```

This is a clean removal — the app holds no business data, only its own
audit trail (`Replay Run`) and the Single settings doctype.

## License

MIT.
