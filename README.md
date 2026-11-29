# TrueNAS SMART self-test scheduler

<p align="center"><img src="docs/cover.svg" width="400" alt=""></p>

[![CI](https://github.com/EmaLau/truenas-smart-selftest/actions/workflows/ci.yml/badge.svg)](https://github.com/EmaLau/truenas-smart-selftest/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

TrueNAS 25.10 ("Goldeye") removed the scheduling of S.M.A.R.T. self-tests from the web UI and the middleware. This script brings it back with three root cron jobs:

| Command | Suggested schedule | What it does |
|---|---|---|
| `short` | every Wednesday 02:00 | short self-test on every disk |
| `daily` | every day 09:00 | on the Nth rotation day of the month (Mon–Fri by default), a **long** test on the Nth HDD; the rotation day after the last HDD, long tests on all SSDs and NVMe drives |
| `check` | 02:30 and 21:00 | reads the results and sends a Telegram alert on failed or aborted tests, a failing health status or growing defect counters; a monthly summary after the last long test |
| `list` | — | prints the rotation for the current month |

Spreading long tests over the month means only one HDD is under a long test at a time.

## Why it is safe to run

- Disks are discovered at every run and **tracked by serial number**: if Linux renames `sdb` to `sdc`, or you replace a disk, nothing needs to change.
- A test is never started on a disk that is already running one.
- The first `check` only saves a baseline: old log entries never trigger alerts.
- A test in progress is judged when it ends, not skipped.
- A `PAUSE` file next to the script suspends everything; `--dry-run` shows what would happen without starting tests, sending messages or writing anything.
- Works with ATA, SCSI/SAS and NVMe drives (`smartctl -j`). Python standard library only, nothing to install.

## Requirements

- TrueNAS SCALE / Community Edition 25.10 (it should work on any Linux with `smartctl` 7+ and Python 3.11+).
- Root access (System → Advanced Settings → Cron Jobs).
- Optional: a Telegram bot for alerts.

## Installation

Keep the script on a data pool, not on the boot pool: TrueNAS updates replace the boot environment.

```bash
git clone https://github.com/EmaLau/truenas-smart-selftest.git /mnt/tank/apps/smart-selftest
cd /mnt/tank/apps/smart-selftest
cp config.example.json config.json   # then edit it, or delete it to use the defaults
sudo python3 smart_selftest.py list
```

Then add three cron jobs as root (System → Advanced Settings → Cron Jobs → Add):

```
0 2 * * 3       python3 /mnt/tank/apps/smart-selftest/smart_selftest.py short
0 9 * * *       python3 /mnt/tank/apps/smart-selftest/smart_selftest.py daily
30 2,21 * * *   python3 /mnt/tank/apps/smart-selftest/smart_selftest.py check
```

`daily` can run every day: on days outside `rotation_weekdays` it does nothing. The times of the short test and of the checks are the cron schedules above; change them there.

To update: `git pull` in the same folder. `state.json` and `config.json` are not tracked by git and stay where they are.

## Configuration

`config.json`, next to the script. Every key is optional; a wrong value stops the script with a message that names the key.

| Key | Default | Description |
|---|---|---|
| `telegram_config` | none | Path to a JSON file with `bot_token` and `allowed_chat_ids` (a list). Without it, alerts are only written to the log. |
| `language` | `"en"` | Language of the alerts: `"en"` or `"it"`. |
| `hdd_priority` | `[]` | Serial numbers to test first in the monthly rotation (e.g. a disk you are watching, then the oldest). The other HDDs follow, sorted by serial. |
| `rotation_weekdays` | `["mon", "tue", "wed", "thu", "fri"]` | Weekdays that count as rotation days for the long tests. |
| `ssd_long_day` | `"after_hdds"` | When SSDs and NVMe drives get their long test: `"after_hdds"` (the rotation day after the last HDD), a rotation day number (`1` = the first), or `"never"`. |
| `summary_hour` | `20` | The monthly summary is sent by the first `check` at or after this hour, on the day of the last long test. |
| `smartctl` | `"/usr/sbin/smartctl"` | Path to `smartctl`. |

The rotation has room for 4 HDDs per weekday in the shortest month: 20 with the default Monday–Friday. `list` warns if a month is too short for your disks, and `daily` sends an alert on the last rotation day if some HDDs got no long test.

Telegram file example:

```json
{"bot_token": "123456:ABC...", "allowed_chat_ids": [123456789]}
```

## Trying it with `--dry-run`

`--dry-run` works with every command. It discovers the disks and reads their S.M.A.R.T. data, but starts no test, sends no message and writes no log or state, so it is safe to run at any time:

```console
$ sudo python3 smart_selftest.py list
HDD long on rotation day 1: sdg HDD0000002 WD WD4001FYYG-01SL3
HDD long on rotation day 2: sdc HDD0000005 WD WD4001FYYG-01SL3
HDD long on rotation day 3: sdd HDD0000001 WD WD4001FYYG-01SL3
SSD/NVMe long on rotation day 4: sdh, sdi, nvme0n1
rotation days: mon, tue, wed, thu, fri; 23 this month; today 2027-03-02 is rotation day #2

$ sudo python3 smart_selftest.py daily --dry-run
2027-03-02T09:00:02 === daily (6 disks) dry-run
2027-03-02T09:00:02 (dry) would start long on sdc HDD0000005

$ sudo python3 smart_selftest.py check --dry-run
2027-03-02T21:30:03 === check (6 disks) dry-run
2027-03-02T21:30:05 ALERT 🟡 sdi (SSD0000002): Short offline test aborted (Interrupted (host reset))
2027-03-02T21:30:05 TELEGRAM (dry): 🧪 SMART tests:
🟡 sdi (SSD0000002): Short offline test aborted (Interrupted (host reset))
2027-03-02T21:30:05 (dry) summary: sdc hdd HDD0000005: ok; sdd hdd HDD0000001: aborted; sdg hdd HDD0000002: ok; sdh ssd SSD0000001: ok; sdi ssd SSD0000002: aborted; nvme0n1 nvme NVME000001: ok
```

`python3 smart_selftest.py --version` prints the version.

## Files

| File | Contents |
|---|---|
| `config.json` | Your settings (optional) |
| `state.json` | Per disk: results already seen, last defect counters, health status |
| `logs/smart-YYYYMM.log` | Monthly log |
| `PAUSE` | If present, nothing runs |

## Tests

Unit tests use real `smartctl -j` outputs from SAS HDDs, SATA SSDs and an NVMe drive, anonymized (see [tests/fixtures](tests/fixtures/README.md)). Nothing touches a real disk. They run on every push, with `ruff`.

```bash
pip install pytest   # or: uvx pytest tests
pytest tests
```

## Not planned

A web interface or long-term charts: use [Scrutiny](https://github.com/AnalogJ/scrutiny) for that. This project only schedules tests and alerts.

## License

[MIT](LICENSE). Changes between versions are in the [changelog](CHANGELOG.md).
