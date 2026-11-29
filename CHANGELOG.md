# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## 1.1.0 — 2026-11-29

More useful alerts. No change is needed to an existing `config.json` or `state.json`.

- **Age of the last test**: the monthly summary shows how long ago each disk's last long test ran (e.g. "ok, 12 days ago"), counted in power-on hours; ATA logs that keep only 16 bits of the hours are handled.
- **No recent long test**: new alert when a disk has no completed long test for `max_days_without_long` days (default 45, `0` to turn off), or none at all in its log.
- **Thresholds and temperature**: `thresholds` alerts when a defect counter goes above a value, `max_temperature` when a disk is too hot. Like the new alert above, they are sent once when the condition starts.
- **Interrupted long tests are retried** once a month, on the next rotation day without an HDD long test, one HDD at a time (`retry_interrupted`, on by default).
- **More notification channels**: ntfy, e-mail (SMTP with STARTTLS, password in a separate file) and a generic JSON webhook, next to Telegram. A failing channel does not stop the others.
- **`status` command**: a table with every disk's health, temperature, last short and long test with their age, next scheduled long test and defect counters.
- `state.json` is written atomically.
- 119 unit tests, all built on the real `smartctl -j` outputs.

## 1.0.0 — 2026-11-29

First public release.

- `short`, `daily`, `check` and `list` commands for three root cron jobs; disks discovered at every run and tracked by serial number.
- Alerts on failed or aborted tests, a failing health status and growing defect counters (SCSI grown defects and uncorrected reads, ATA attributes 5, 197 and 198, NVMe media errors); monthly summary after the last long test.
- Alerts in English by default; `language: "it"` for Italian.
- Configurable rotation in `config.json`: `rotation_weekdays`, `ssd_long_day`, `summary_hour`, besides `hdd_priority`, `telegram_config` and `smartctl`. Wrong values stop the script with a clear message.
- Warning in `list`, and an alert from `daily`, when a month has fewer rotation days than HDDs.
- `--dry-run` for every command, documented with an example; `--version`.
- Unit tests on real, anonymized `smartctl -j` outputs (SAS HDDs, SATA SSDs, NVMe); CI with pytest on Python 3.11 and 3.13 and `ruff`.
- MIT license.
