from . import __version__ as app_version  # noqa: F401

app_name = "replay_from_live"
app_title = "Replay From Live"
app_publisher = "Jai Kejriwal"
app_description = "Daily one-way replay of yesterday's live ERPNext transactions onto a cloned site."
app_email = "jai.kejriwal@gmail.com"
app_license = "MIT"

# Intentionally empty: no doc_events, no scheduler_events.
# This app only runs on demand via `bench replay-yesterday` / `bench replay-date <date>`.
