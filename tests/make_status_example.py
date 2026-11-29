"""Write docs/status.example.json from the sample smartctl outputs.

    python3 tests/make_status_example.py [output path]

The unit tests check that the committed example is what this script produces.
"""

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import smart_selftest as s

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DISKS = [
    ({"dev": "sda", "serial": "HDD0000001", "kind": "hdd", "model": "WD WD4001FYYG-01SL3"}, "scsi_hdd_running", {}),
    (
        {"dev": "sdb", "serial": "HDD0000002", "kind": "hdd", "model": "WD WD4001FYYG-01SL3"},
        "scsi_hdd_defects",
        {"alerted": {"threshold:grown_defects": True}},
    ),
    ({"dev": "sdc", "serial": "SSD0000001", "kind": "ssd", "model": "CT120BX500SSD1"}, "ata_ssd_ok", {}),
    ({"dev": "sdd", "serial": "SSD0000002", "kind": "ssd", "model": "KingFast"}, "ata_ssd_interrupted", {}),
    ({"dev": "nvme0n1", "serial": "NVME000001", "kind": "nvme", "model": "CT500P3SSD8"}, "nvme_ok", {}),
]
TODAY = dt.date(2027, 3, 2)
NOW = dt.datetime(2027, 3, 2, 21, 30, 5)


def example():
    s.apply_config({})
    disks = [d for d, _, _ in DISKS]
    records = []
    for d, fixture, state in DISKS:
        j = json.loads((FIXTURES / f"{fixture}.json").read_text())
        records.append(s.disk_record(d, j, disks, TODAY, state))
    return s.status_document(records, TODAY, NOW)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "status.example.json"
    out.write_text(json.dumps(example(), indent=1, ensure_ascii=False) + "\n")
    print(out)
