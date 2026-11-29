# Troubleshooting

Start with `sudo python3 smart_selftest.py status`: it shows what the script sees for every disk. `--dry-run` with any command shows what it would do, without changing anything. The log of the month is in `logs/smart-YYYYMM.log`.

## A disk is missing from `list` or `status`

The script takes the disks from `lsblk` and keeps those for which `smartctl -i` reports a serial number.

- **Disks behind a USB enclosure or adapter.** Many USB bridges do not pass S.M.A.R.T. commands through. Try `sudo smartctl -i -d sat /dev/sdX`: if a device type makes it work, the bridge is fine but needs that option: add it to `config.json` as `"device_types": {"SERIAL": "sat"}`, with the serial that `lsblk -d -o NAME,SERIAL` shows for that disk (often the bridge's, not the disk's) or the one `smartctl -i -d sat` shows. Other types worth a try: `usbjmicron`, `usbcypress`, `usbprolific`, `usbsunplus`. If no `-d` option works, the bridge cannot be used for self-tests: keep the disk out of the rotation, nothing else is needed.
- **Disks behind a hardware RAID controller** (`megaraid`, `cciss`, …) are not supported: the disks are hidden behind the controller. An HBA in IT mode, as TrueNAS recommends, shows them as normal disks.
- **Virtual disks** (a VM, zvols, `loop` and `sr` devices) have no S.M.A.R.T. data and are skipped on purpose.

## "❓ … never appeared in the self-test log"

`smartctl -t` said it started the test, but after 24 hours (short) or 48 hours (long) there is no new entry of that kind in the disk's self-test log. Seen on real disks:

- **The disk accepted the command and dropped the test.** Some SSDs abort a self-test when the host sends other commands, or when they go into a power-saving state, without writing an entry. Run the test by hand and watch it: `sudo smartctl -t long /dev/sdX`, then `sudo smartctl -c /dev/sdX` (the "Self-test execution status" line) every few minutes, and `sudo smartctl -l selftest /dev/sdX` at the end.
- **The log is full of older entries and the disk does not add new ones**, or it records only some kinds of tests. Compare `-l selftest` before and after a short test you start by hand.
- **The disk was replaced or reset** between the start and the check: the old pending test is dropped with this alert. Nothing to do.

If a disk keeps doing it, test it with the tools of its manufacturer, or watch its other attributes in a tool like Scrutiny: the self-test cannot be relied on for that disk.

## `install` reports another job

`WARNING: job N ('…') also runs 'check'` means a cron job made by hand runs the same command as one of the jobs `install` created, so the command runs twice: delete it in System → Advanced Settings → Cron Jobs. A job that is already disabled never runs, so it gets only a `note:` line; delete it when you like.

## "Interrupted (host reset)" or "aborted" tests

A test is aborted when the disk is reset or powered off while testing (reboots, updates, a controller reset) or when something sends the abort command. One now and then is normal; the script retries an interrupted long test once in the same month (`retry_interrupted`).

If the same disk is interrupted at almost every test while the others complete theirs, look at the link rather than the disk: a loose SATA cable, a bad backplane slot or port, or a power-saving setting that resets the link. `dmesg | grep -i -E "ata[0-9]+|reset"` around the time of the test usually shows the resets.

## "⏰ no completed long test"

The disk has had no successful long test for more than `max_days_without_long` days (or none in its log). Common causes:

- The script was installed after the disk's turn in the rotation this month: the next month fixes it.
- The month has fewer rotation days than disks: `list` prints a warning, add weekdays to `rotation_weekdays`.
- The long tests keep being aborted: see the two sections above.
- An SSD with `ssd_long_day` pointing to a day that does not exist in short months: use `"after_hdds"`.

Set `max_days_without_long` to `0` to turn the alert off.

## No alert arrives

- Without `telegram_config` or `notify`, alerts are only written to the log (`ALERT (no notification channel configured)`).
- A channel that fails is logged as `TELEGRAM FAILED`, `NTFY FAILED`, `EMAIL FAILED` or `WEBHOOK FAILED` with the error; the others still send.
- Alerts about a condition (threshold, temperature, no long test) are sent once when the condition starts. They come back only after the condition has ended and started again.
- A `PAUSE` file next to the script stops every command except `list` and `status`.

## The cron jobs run twice

`install` warns about jobs made by hand that run the same command (`WARNING: job 12 (...) also runs 'short'`). Delete those in System → Advanced Settings → Cron Jobs; `install` never touches jobs it did not create.
