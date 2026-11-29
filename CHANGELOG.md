# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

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
