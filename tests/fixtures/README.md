# Sample `smartctl -j -a` outputs

Real outputs collected on 2026-11-29 from a TrueNAS 25.10 box (smartmontools 7.4), for the unit tests in [test_smart_selftest.py](../test_smart_selftest.py).
Serial numbers are replaced with fake ones (`HDD0000001`, `SSD0000001`, …); WWN, logical unit IDs and NVMe EUI-64 are zeroed; `smartctl.platform_info` is removed. Everything else is untouched.

| File | Drive | What it shows |
|---|---|---|
| `scsi_hdd_ok.json` | SAS HDD | healthy, short tests completed |
| `scsi_hdd_defects.json` | SAS HDD | SMART still OK, but 56 grown defects and 39 uncorrected read errors |
| `scsi_hdd_running.json` | SAS HDD (same as `ok`) | short test in progress (`result.value` 15) |
| `ata_ssd_ok.json` | SATA SSD | healthy, attributes 5, 197 and 198 present |
| `ata_ssd_running.json` | SATA SSD (same as `ok`) | short test in progress, 80% remaining |
| `ata_ssd_interrupted.json` | SATA SSD | latest short test "Interrupted (host reset)" |
| `ata_ssd_extended.json` | SATA SSD | an extended (long) test in the log; only attribute 5 among the defect counters |
| `nvme_ok.json` | NVMe SSD | healthy, short tests completed |

Missing, to add when available: an NVMe drive with a test in progress, and a test that actually failed.
