# TrueNAS SMART self-test scheduler

<p align="center"><img src="docs/cover.svg" width="400" alt=""></p>

[![CI](https://github.com/EmaLau/truenas-smart-selftest/actions/workflows/ci.yml/badge.svg)](https://github.com/EmaLau/truenas-smart-selftest/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

TrueNAS 25.10 ("Goldeye") removed the scheduling of S.M.A.R.T. self-tests from the web UI and the middleware. This script brings it back with three root cron jobs:

| Command | Suggested schedule | What it does |
|---|---|---|
| `short` | every Wednesday 02:00 | short self-test on every disk |
| `daily` | every day 09:00 | on the Nth rotation day of the month (Mon–Fri by default), a **long** test on the Nth HDD; the rotation day after the last HDD, long tests on all SSDs and NVMe drives; interrupted long tests are retried on a free rotation day |
| `check` | 02:30 and 21:00 | reads the results and alerts (Telegram, ntfy, e-mail or a webhook) on [problems](#alerts); a monthly summary after the last long test, with the age of each disk's last long test |
| `list` | — | prints the rotation for the current month |
| `status` | — | prints a table with every disk: health, temperature, last short and long test with their age, next long test, defect counters; `--json` for the same data as JSON |
| `install` | — | creates the three cron jobs above through the TrueNAS middleware; `uninstall` removes them |

## Why

- **Nothing runs the tests on 25.10.** The UI no longer schedules them, and a disk that is never asked to test itself never reports the slow failures (unreadable sectors far from the data you read every day) that a long test finds.
- **Long tests at the same time hurt.** A long test reads the whole surface, which takes hours on a 4 TB disk. Running all of them on the same night puts every disk of the pool under load together; one disk a day does not.
- **The log on the disk is not an alert.** A failed test or a growing defect counter sits in `smartctl -a` until somebody looks. The script looks twice a day and tells you, once.
- **A disk without a recent long test is a problem too.** Tests get skipped by reboots, pauses and disks that silently ignore the command: the script notices when a disk has gone too long without one, or when a test it started never shows up in the log.

## Why it is safe to run

- Disks are discovered at every run and **tracked by serial number**: if Linux renames `sdb` to `sdc`, or you replace a disk, nothing needs to change.
- A test is never started on a disk that is already running one.
- The first `check` of every disk only saves a baseline: old log entries never trigger alerts, also for a disk added later.
- A test in progress is judged when it ends, not skipped.
- Alerts about a condition (a counter over its threshold, a hot disk, no recent long test) are sent once when it starts, not at every check.
- A `PAUSE` file next to the script suspends everything; `--dry-run` shows what would happen without starting tests, sending messages or writing anything.
- Works with ATA, SCSI/SAS and NVMe drives (`smartctl -j`). Python standard library only, nothing to install.

## Requirements

- TrueNAS SCALE / Community Edition 25.10 (it should work on any Linux with `smartctl` 7+ and Python 3.11+).
- Root access (System → Advanced Settings → Cron Jobs).
- Optional: a Telegram bot, an ntfy topic, an SMTP server or a webhook for alerts.

## Installation

Keep the script on a data pool, not on the boot pool: TrueNAS updates replace the boot environment.

```bash
git clone https://github.com/EmaLau/truenas-smart-selftest.git /mnt/tank/apps/smart-selftest
cd /mnt/tank/apps/smart-selftest
cp config.example.json config.json   # then edit it, or delete it to use the defaults
sudo python3 smart_selftest.py list
```

Then create the three cron jobs:

```console
$ sudo python3 smart_selftest.py install --dry-run    # shows what it would create
$ sudo python3 smart_selftest.py install
create job (truenas-smart-selftest: short): 0 2 * * 3  /usr/bin/python3 /mnt/tank/apps/smart-selftest/smart_selftest.py short
  midclt call cronjob.create ...
create job (truenas-smart-selftest: daily): 0 9 * * *  /usr/bin/python3 /mnt/tank/apps/smart-selftest/smart_selftest.py daily
  midclt call cronjob.create ...
create job (truenas-smart-selftest: check): 30 2,21 * * *  /usr/bin/python3 /mnt/tank/apps/smart-selftest/smart_selftest.py check
  midclt call cronjob.create ...
3 change(s)
```

`install` uses the TrueNAS middleware, so the jobs appear in System → Advanced Settings → Cron Jobs like jobs made in the UI. It recognises its own jobs by their description: running it again (after moving the folder or changing `schedule`) updates them instead of adding copies. Jobs made by hand that run the same command are reported, never touched: delete them, or the command runs twice. `--disabled` creates the jobs switched off, to review them first; `uninstall` removes them.

On another Linux, or to do it by hand, add the same three lines to root's crontab:

```
0 2 * * 3       python3 /mnt/tank/apps/smart-selftest/smart_selftest.py short
0 9 * * *       python3 /mnt/tank/apps/smart-selftest/smart_selftest.py daily
30 2,21 * * *   python3 /mnt/tank/apps/smart-selftest/smart_selftest.py check
```

`daily` can run every day: on days outside `rotation_weekdays` it does nothing.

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
| `max_days_without_long` | `45` | Alert when a disk has no completed long test for this many power-on days (or none in its log, once the disk is older than that). `0` turns it off. Disks without a scheduled long test (`ssd_long_day: "never"`) are skipped. |
| `thresholds` | `{}` | Alert when a defect counter goes **above** a value, besides the alert when it grows. Counters: `grown_defects`, `read_uncorrected` (SCSI), `ata_5`, `ata_197`, `ata_198` (ATA), `media_errors` (NVMe). Example: `{"grown_defects": 100}`. |
| `max_temperature` | none | Alert when a disk is hotter than this, in °C, at a check. |
| `retry_interrupted` | `true` | Retry a long test that was aborted (by a reboot, a reset or a host command) once, on the next rotation day without an HDD long test. At most one retry per disk per month, and one HDD at a time. |
| `notify` | `{}` | More alert channels, next to Telegram: see below. |
| `status_file` | none | Path of a JSON file that every `check` rewrites with the state of every disk, for dashboards and bots. Format: [docs/status.schema.json](docs/status.schema.json), example: [docs/status.example.json](docs/status.example.json). |
| `schedule` | see below | Cron schedules used by `install`: `{"short": "0 2 * * 3", "daily": "0 9 * * *", "check": "30 2,21 * * *"}`. Give only the ones you want to change. |
| `device_types` | `{}` | `smartctl -d` type for disks that `smartctl` cannot reach on its own, usually behind a USB bridge: `{"SERIAL": "sat"}`. The serial can be the one `lsblk -o NAME,SERIAL` shows (often the bridge's) or the one `smartctl` shows. See [troubleshooting](docs/troubleshooting.md). |
| `smartctl` | `"/usr/sbin/smartctl"` | Path to `smartctl`. |

The rotation has room for 4 HDDs per weekday in the shortest month: 20 with the default Monday–Friday. `list` warns if a month is too short for your disks, and `daily` sends an alert on the last rotation day if some HDDs got no long test.

### Notification channels

Every alert goes to all the configured channels; a channel that fails is logged and the others still get the message. Without any channel, alerts are only written to the log.

```json
{
  "telegram_config": "/mnt/tank/apps/telegram.json",
  "notify": {
    "ntfy": {"url": "https://ntfy.sh/your-private-topic", "token": "tk_optional"},
    "webhook": {"url": "https://discord.com/api/webhooks/...", "field": "content"},
    "email": {
      "host": "smtp.example.com", "port": 587, "starttls": true,
      "username": "nas@example.com", "password_file": "/mnt/tank/apps/smtp-password",
      "from": "nas@example.com", "to": ["me@example.com"]
    }
  }
}
```

- **Telegram**: the file in `telegram_config` holds `{"bot_token": "123456:ABC...", "allowed_chat_ids": [123456789]}`.
- **ntfy**: a POST with the text as body; `token` is optional, for protected topics.
- **webhook**: a JSON POST with the text in `field` (default `text`, which Slack and Mattermost use; Discord wants `content`).
- **email**: `port` defaults to 587 and `starttls` to `true`; the password is read from `password_file` so it never sits in `config.json`.

Keep `config.json` and these files readable only by root (`chmod 600`).

### Examples

Alerts on ntfy only, in Italian:

```json
{"language": "it", "notify": {"ntfy": {"url": "https://ntfy.sh/your-private-topic"}}}
```

E-mail only, long tests on weekends, a status file for a dashboard:

```json
{
  "rotation_weekdays": ["sat", "sun"],
  "status_file": "/mnt/tank/apps/dashboard/smart-status.json",
  "schedule": {"daily": "0 1 * * 6,0"},
  "notify": {
    "email": {
      "host": "smtp.example.com", "username": "nas@example.com",
      "password_file": "/mnt/tank/apps/smtp-password",
      "from": "nas@example.com", "to": ["me@example.com"]
    }
  }
}
```

With two rotation days a week, the rotation has room for 8 HDDs; `list` tells you if a month is too short.

## Alerts

| Alert | When |
|---|---|
| 🔴 test FAILED | a new failed entry in a disk's self-test log |
| 🟡 test aborted | a new aborted or interrupted entry; for a long test, with the retry note when `retry_interrupted` is on |
| 🔴 health status FAILED | the overall SMART health turns from passed to failed |
| 🟠 counter grew | a defect counter is higher than at the previous check |
| 🔴 above the threshold | a counter goes over its value in `thresholds` |
| 🌡️ temperature | a disk is hotter than `max_temperature` |
| ⏰ no completed long test | for more than `max_days_without_long` days |
| ⚠️ could not start / not reached | `smartctl -t` failed, or the month had fewer rotation days than HDDs |
| ❓ never appeared in the log | `smartctl -t` said it started a test, but no matching entry reached the self-test log within 24 hours (short) or 48 hours (long) |

The first `check` of a disk never alerts about old log entries, but it does report conditions that are already true, such as a disk without a long test.

### Monthly report

The evening of the last long test of the month:

```
📋 SMART tests of 03/2027 completed:
Last long test: 5 ok, 1 aborted or failed, 0 none
sdg hdd HDD0000002: ok, 2 days ago · 31°C · 33530 h
sdc hdd HDD0000005: ok, yesterday · 30°C · 54660 h
sdd hdd HDD0000001: ok, today · 33°C · 51200 h
sdh ssd SSD0000001: ok, today · 23°C · 20360 h
sdi ssd SSD0000002: aborted, today · 40°C · 10930 h
nvme0n1 nvme NVME000001: ok, today · 31°C · 10590 h
Counters changed this month:
sdg (HDD0000002): grown_defects 56 → 58
```

When something does not work as expected, see [troubleshooting](docs/troubleshooting.md).

## Trying it with `--dry-run`

`list` shows the rotation of the current month:

```console
$ sudo python3 smart_selftest.py list
HDD long on rotation day 1: sdg HDD0000002 WD WD4001FYYG-01SL3
HDD long on rotation day 2: sdc HDD0000005 WD WD4001FYYG-01SL3
HDD long on rotation day 3: sdd HDD0000001 WD WD4001FYYG-01SL3
SSD/NVMe long on rotation day 4: sdh, sdi, nvme0n1
rotation days: mon, tue, wed, thu, fri; 23 this month; today 2027-03-02 is rotation day #2
```

`--dry-run` works with every command. It discovers the disks and reads their S.M.A.R.T. data, but starts no test, sends no message and writes no log or state, so it is safe to run at any time:

```console
$ sudo python3 smart_selftest.py daily --dry-run
2027-03-02T09:00:02 === daily (6 disks) dry-run
2027-03-02T09:00:02 (dry) would start long on sdc HDD0000005

$ sudo python3 smart_selftest.py check --dry-run
2027-03-02T21:30:03 === check (6 disks) dry-run
2027-03-02T21:30:05 ALERT 🟡 sdi (SSD0000002): Short offline test aborted (Interrupted (host reset))
2027-03-02T21:30:05 NOTIFY (dry): 🧪 SMART tests:
🟡 sdi (SSD0000002): Short offline test aborted (Interrupted (host reset))
2027-03-02T21:30:05 (dry) summary: sdc hdd HDD0000005: ok; sdd hdd HDD0000001: aborted; sdg hdd HDD0000002: ok; sdh ssd SSD0000001: ok; sdi ssd SSD0000002: aborted; nvme0n1 nvme NVME000001: ok
```

And `status`, to see every disk at a glance:

```console
$ sudo python3 smart_selftest.py status
DEV      KIND  SERIAL      HEALTH  TEMP  LAST SHORT           LAST LONG             NEXT LONG   COUNTERS
sdg      hdd   HDD0000002  ok      31°C  ok, 4 days ago       ok, 18 days ago       2027-04-01  grown_defects=56 read_uncorrected=39
sdc      hdd   HDD0000005  ok      30°C  ok, 4 days ago       aborted, 73 days ago  2027-03-02  grown_defects=0 read_uncorrected=0
sdd      hdd   HDD0000001  ok      33°C  ok, today            ok, 25 days ago       2027-03-03  grown_defects=0 read_uncorrected=0
sdh      ssd   SSD0000001  ok      23°C  ok, 4 days ago       ok, 16 days ago       2027-03-04  ata_5=0 ata_197=0
sdi      ssd   SSD0000002  ok      40°C  aborted, 4 days ago  aborted, 16 days ago  2027-03-04  ata_5=0 ata_197=0 ata_198=0
nvme0n1  nvme  NVME000001  ok      31°C  ok, 4 days ago       ok, 15 days ago       2027-03-04  media_errors=0
```

Ages are counted in power-on hours, which is the clock the disks themselves use for their logs. `status --json` prints the same data in the format of the [status file](docs/status.schema.json).

`python3 smart_selftest.py --version` prints the version.

## Files

| File | Contents |
|---|---|
| `config.json` | Your settings (optional) |
| `state.json` | Per disk: results already seen, defect counters (last and at the start of the month), health status, alerts already sent, pending retries, tests started and not yet in the log |
| `status_file` | If set: the JSON status of every disk, rewritten by each `check` |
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
