# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## 1.2.1 — 2026-11-29

No change is needed to an existing `config.json` or `state.json`.

- **`device_types`**: a `smartctl -d` type for each disk that needs one, by serial number, for disks behind USB bridges that answer only with an explicit type (e.g. `{"SERIAL": "sat"}`). The serial can be the one `lsblk` shows, since some bridges hide the disk's own serial until they get the right type.
- `install` no longer warns about disabled cron jobs made by hand for the same command: they never run, so it prints only a note.
- 150 unit tests.

## 1.2.0 — 2026-11-29

Installation and dashboards. No change is needed to an existing `config.json` or `state.json`.

- **`install` command**: creates the three cron jobs through the TrueNAS middleware (`cronjob.create`), with `--dry-run` and `--disabled`; running it again updates its own jobs instead of adding copies, and jobs made by hand for the same command are reported, never touched. `uninstall` removes them. Schedules in the new `schedule` setting.
- **Tests that never reach the log**: `short` and `daily` remember the tests they start, and `check` alerts when one has no entry in the self-test log after 24 hours (short) or 48 hours (long). Prompted by a real SSD whose long test was started but never appeared in its log.
- **JSON status**: `status --json`, and `status_file` to have every `check` write it atomically, for dashboards and bots. Described by `docs/status.schema.json`, with an example in `docs/status.example.json`; both are checked in CI.
- **Richer monthly report**: how many disks had their last long test ok, aborted or none; temperature and power-on hours for each disk; defect counters that changed during the month.
- **Baseline per disk**: a disk seen for the first time never alerts about its old log entries, also when it is added later.
- Ages of one day are shown as "yesterday".
- README: "Why" section, examples of `config.json`, monthly report and `list`; new [troubleshooting](docs/troubleshooting.md) page.
- 143 unit tests.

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
