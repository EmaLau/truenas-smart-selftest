"""Unit tests for smart_selftest.py, using real smartctl -j outputs in fixtures/."""

import copy
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import smart_selftest as s

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def disk(dev, serial, kind="hdd"):
    return {"dev": dev, "serial": serial, "kind": kind, "model": ""}


@pytest.fixture(autouse=True)
def default_config():
    """Every test starts from the defaults, whatever config.json the developer has."""
    s.apply_config({})
    yield
    s.apply_config({})


# --- rotation_index ---------------------------------------------------------


@pytest.mark.parametrize(
    "day, expected",
    [
        (dt.date(2027, 3, 1), 1),  # Monday the 1st
        (dt.date(2027, 3, 5), 5),  # Friday
        (dt.date(2027, 3, 6), 0),  # Saturday
        (dt.date(2027, 3, 7), 0),  # Sunday
        (dt.date(2027, 3, 8), 6),  # the Monday after
        (dt.date(2027, 3, 31), 23),  # last day of the month
        (dt.date(2026, 11, 2), 1),  # month starting on a Sunday
        (dt.date(2026, 11, 30), 21),
    ],
)
def test_rotation_index(day, expected):
    assert s.rotation_index(day) == expected


def test_rotation_index_counts_every_weekday_once():
    days = [dt.date(2027, 3, n) for n in range(1, 32)]
    indexes = [s.rotation_index(d) for d in days if d.weekday() < 5]
    assert indexes == list(range(1, len(indexes) + 1))


# --- hdd_order -------------------------------------------------------------

DISKS = [
    disk("sda", "HDD0000003"),
    disk("sdb", "HDD0000001"),
    disk("sdc", "SSD0000001", "ssd"),
    disk("sdd", "HDD0000002"),
    disk("nvme0", "NVME000001", "nvme"),
]


def test_hdd_order_sorts_by_serial_and_skips_ssds(monkeypatch):
    monkeypatch.setattr(s, "HDD_PRIORITY", [])
    assert [d["serial"] for d in s.hdd_order(DISKS)] == ["HDD0000001", "HDD0000002", "HDD0000003"]


def test_hdd_order_puts_priority_serials_first(monkeypatch):
    monkeypatch.setattr(s, "HDD_PRIORITY", ["HDD0000003", "UNKNOWN", "HDD0000002"])
    assert [d["serial"] for d in s.hdd_order(DISKS)] == ["HDD0000003", "HDD0000002", "HDD0000001"]


def test_hdd_order_does_not_depend_on_device_names(monkeypatch):
    monkeypatch.setattr(s, "HDD_PRIORITY", [])
    renamed = [dict(d, dev=f"sd{'zyxwv'[i]}") for i, d in enumerate(DISKS)]
    assert [d["serial"] for d in s.hdd_order(renamed)] == [d["serial"] for d in s.hdd_order(DISKS)]


# --- latest_results --------------------------------------------------------


@pytest.mark.parametrize(
    "fixture, first",
    [
        ("scsi_hdd_ok", ("Background short", "Completed", "ok")),
        ("scsi_hdd_defects", ("Background short", "Completed", "ok")),
        ("scsi_hdd_running", ("Background short", "Self test in progress ...", "running")),
        ("ata_ssd_ok", ("Short offline", "Completed without error", "ok")),
        ("ata_ssd_interrupted", ("Short offline", "Interrupted (host reset)", "aborted")),
        ("ata_ssd_extended", ("Short offline", "Completed without error", "ok")),
        ("nvme_ok", ("Short", "Completed without error", "ok")),
    ],
)
def test_latest_results_newest_first(fixture, first):
    rows = s.latest_results("sdx", load(fixture))
    assert rows, "no self-test log entries parsed"
    assert rows[0][1:] == first


@pytest.mark.parametrize(
    "fixture", ["scsi_hdd_ok", "scsi_hdd_defects", "ata_ssd_ok", "ata_ssd_interrupted", "ata_ssd_extended", "nvme_ok"]
)
def test_latest_results_signatures_are_unique(fixture):
    sigs = [r[0] for r in s.latest_results("sdx", load(fixture))]
    assert len(sigs) == len(set(sigs))


def test_latest_results_finds_the_long_test():
    rows = s.latest_results("sdx", load("ata_ssd_extended"))
    assert ("Extended offline", "Completed without error", "ok") in [r[1:] for r in rows]


def test_latest_results_running_row_has_no_hours_yet():
    """The running SCSI entry has no power-on hours: its signature changes when it completes."""
    sig = s.latest_results("sdx", load("scsi_hdd_running"))[0][0]
    assert sig == "Background short|15|None"


def test_latest_results_scsi_failure():
    j = load("scsi_hdd_ok")
    j["scsi_self_test_0"]["result"] = {"value": 7, "string": "Failed in read element"}
    assert s.latest_results("sdx", j)[0][3] == "failed"


def test_latest_results_nvme_failure_and_abort():
    j = load("nvme_ok")
    table = j["nvme_self_test_log"]["table"]
    table[0]["self_test_result"] = {"value": 7, "string": "Completed: unknown failed segment"}
    table[1]["self_test_result"] = {"value": 1, "string": "Aborted: Self-test command"}
    verdicts = [r[3] for r in s.latest_results("sdx", j)]
    assert verdicts[:2] == ["failed", "aborted"]


def test_latest_results_empty_output():
    assert s.latest_results("sdx", {}) == []


# --- counters --------------------------------------------------------------


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("scsi_hdd_ok", {"grown_defects": 0, "read_uncorrected": 0}),
        ("scsi_hdd_defects", {"grown_defects": 56, "read_uncorrected": 39}),
        ("ata_ssd_ok", {"ata_5": 0, "ata_197": 0, "ata_198": 0}),
        ("ata_ssd_extended", {"ata_5": 0}),
        ("nvme_ok", {"media_errors": 0}),
    ],
)
def test_counters(fixture, expected):
    assert s.counters(load(fixture)) == expected


# --- in_progress -----------------------------------------------------------


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("scsi_hdd_ok", False),
        ("scsi_hdd_running", True),
        ("ata_ssd_ok", False),
        ("ata_ssd_running", True),
        ("nvme_ok", False),
    ],
)
def test_in_progress(fixture, expected):
    assert s.in_progress("sdx", load(fixture)) is expected


def test_in_progress_nvme_running():
    j = load("nvme_ok")
    j["nvme_self_test_log"]["current_self_test_operation"] = {"value": 1, "string": "Short self-test in progress"}
    assert s.in_progress("nvme0", j) is True


# --- cmd_daily -------------------------------------------------------------


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(s, "HDD_PRIORITY", [])
    monkeypatch.setattr(s, "start", lambda d, kind: calls.append((d["serial"], kind)))
    monkeypatch.setattr(s, "log", lambda msg: None)
    monkeypatch.setattr(s, "telegram", lambda text: calls.append(("telegram", text)))
    return calls


@pytest.mark.parametrize(
    "day, expected",
    [
        (dt.date(2027, 3, 1), [("HDD0000001", "long")]),
        (dt.date(2027, 3, 3), [("HDD0000003", "long")]),
        (dt.date(2027, 3, 4), [("SSD0000001", "long"), ("NVME000001", "long")]),
        (dt.date(2027, 3, 5), []),
        (dt.date(2027, 3, 6), []),
    ],
)
def test_cmd_daily(started, day, expected):
    s.cmd_daily(DISKS, day)
    assert started == expected


# --- cmd_check -------------------------------------------------------------


class Check:
    """Runs cmd_check against fixtures, with state in a temporary directory."""

    def __init__(self, monkeypatch, tmp_path):
        self.outputs = {}
        self.alerts = []
        monkeypatch.setattr(s, "STATE", tmp_path / "state.json")
        monkeypatch.setattr(s, "DRY", False)
        monkeypatch.setattr(s, "HDD_PRIORITY", [])
        monkeypatch.setattr(s, "log", lambda msg: None)
        monkeypatch.setattr(s, "telegram", self.alerts.append)
        monkeypatch.setattr(s, "smart", lambda dev, *args: self.outputs.get(dev, {}))
        self.state_file = tmp_path / "state.json"

    def run(self, disks, today=dt.date(2027, 3, 1)):
        self.alerts.clear()
        s.cmd_check(disks, today)
        return self.alerts

    @property
    def state(self):
        return json.loads(self.state_file.read_text())


@pytest.fixture
def check(monkeypatch, tmp_path):
    return Check(monkeypatch, tmp_path)


CHECK_DISKS = [disk("sda", "HDD0000001"), disk("sdb", "SSD0000002", "ssd")]


def test_check_first_run_only_saves_a_baseline(check):
    check.outputs = {"sda": load("scsi_hdd_defects"), "sdb": load("ata_ssd_interrupted")}
    assert check.run(CHECK_DISKS) == []
    assert check.state["HDD0000001"]["counters"] == {"grown_defects": 56, "read_uncorrected": 39}
    assert check.state["SSD0000002"]["seen"]


def test_check_nothing_new_means_no_alert(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    assert check.run(CHECK_DISKS) == []


def test_check_alerts_on_interrupted_test(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    check.outputs["sdb"] = load("ata_ssd_interrupted")
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1
    assert "sdb (SSD0000002)" in alerts[0]
    assert "Short offline test aborted (Interrupted (host reset))" in alerts[0]


def test_check_alerts_on_failed_test(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    failed = load("scsi_hdd_ok")
    failed["scsi_self_test_0"]["result"] = {"value": 7, "string": "Failed in read element"}
    failed["scsi_self_test_0"]["power_on_time"]["hours"] += 1
    check.outputs["sda"] = failed
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1 and "FAILED (Failed in read element)" in alerts[0]


def test_check_alerts_when_defect_counters_grow(check):
    check.outputs = {"sda": load("scsi_hdd_defects"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    worse = load("scsi_hdd_defects")
    worse["scsi_grown_defect_list"] = 60
    check.outputs["sda"] = worse
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1 and "grown_defects grew from 56 to 60" in alerts[0]
    assert check.state["HDD0000001"]["counters"]["grown_defects"] == 60


def test_check_running_test_is_not_marked_as_seen(check):
    """A test in progress must be judged when it ends, not skipped forever."""
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    check.outputs["sda"] = load("scsi_hdd_running")
    assert check.run(CHECK_DISKS) == []
    assert "Background short|15|None" not in check.state["HDD0000001"]["seen"]
    # The same test completes with an error: it must be reported.
    done = copy.deepcopy(check.outputs["sda"])
    done["scsi_self_test_0"]["result"] = {"value": 7, "string": "Failed in read element"}
    done["scsi_self_test_0"]["power_on_time"] = {"hours": 54510}
    del done["scsi_self_test_0"]["self_test_in_progress"]
    check.outputs["sda"] = done
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1 and "FAILED" in alerts[0]


def test_check_health_failure_alerts_once(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    check.outputs["sda"] = load("scsi_hdd_ok")
    check.outputs["sda"]["smart_status"]["passed"] = False
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1 and "SMART health status FAILED" in alerts[0]
    assert check.run(CHECK_DISKS) == []


def test_check_disk_not_answering(check):
    check.outputs = {"sda": load("scsi_hdd_ok")}
    alerts = check.run(CHECK_DISKS)
    assert len(alerts) == 1 and "sdb (SSD0000002): smartctl does not answer" in alerts[0]


def test_check_tracks_disks_by_serial_not_device(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    renamed = [disk("sdc", "HDD0000001"), disk("sdd", "SSD0000002", "ssd")]
    check.outputs = {"sdc": load("scsi_hdd_ok"), "sdd": load("ata_ssd_ok")}
    assert check.run(renamed) == []
    assert set(check.state) == {"HDD0000001", "SSD0000002"}


def test_check_monthly_summary_once_in_the_evening(check):
    """One HDD: its long test on rotation day 1, the SSDs on day 2 (Tuesday 2 March 2027)."""
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_extended")}
    day = dt.date(2027, 3, 2)
    s.cmd_check(CHECK_DISKS, day, now=dt.datetime(2027, 3, 2, 2, 30))
    assert check.alerts == []  # morning: no summary yet
    s.cmd_check(CHECK_DISKS, day, now=dt.datetime(2027, 3, 2, 21, 0))
    assert len(check.alerts) == 1
    assert check.alerts[0].startswith("📋 SMART tests of 03/2027 completed:")
    # the newest long test in the real log of this disk was aborted
    assert "sda hdd HDD0000001: aborted" in check.alerts[0]
    assert "sdb ssd SSD0000002: ok" in check.alerts[0]
    check.alerts.clear()
    s.cmd_check(CHECK_DISKS, day, now=dt.datetime(2027, 3, 2, 21, 30))
    assert check.alerts == []


# --- configuration ---------------------------------------------------------


def test_config_defaults():
    assert s.LANG == "en"
    assert s.ROTATION_DAYS == {0, 1, 2, 3, 4}
    assert s.SSD_LONG_DAY == "after_hdds"
    assert s.SUMMARY_HOUR == 20
    assert s.TELEGRAM_CONFIG is None


@pytest.mark.parametrize(
    "cfg, key",
    [
        ({"language": "fr"}, "language"),
        ({"rotation_weekdays": []}, "rotation_weekdays"),
        ({"rotation_weekdays": ["monday"]}, "rotation_weekdays"),
        ({"rotation_weekdays": "mon"}, "rotation_weekdays"),
        ({"ssd_long_day": 0}, "ssd_long_day"),
        ({"ssd_long_day": True}, "ssd_long_day"),
        ({"ssd_long_day": "first"}, "ssd_long_day"),
        ({"summary_hour": 24}, "summary_hour"),
        ({"hdd_priority": "SERIAL"}, "hdd_priority"),
    ],
)
def test_config_rejects_bad_values(cfg, key):
    with pytest.raises(SystemExit, match=f"config.json: {key}:"):
        s.apply_config(cfg)


def test_config_example_is_valid():
    cfg = json.loads((ROOT / "config.example.json").read_text())
    s.apply_config(cfg)
    assert s.HDD_PRIORITY and s.ROTATION_DAYS


def test_italian_messages(check):
    s.apply_config({"language": "it"})
    check.outputs = {"sda": load("scsi_hdd_defects"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    worse = load("scsi_hdd_defects")
    worse["scsi_grown_defect_list"] = 57
    check.outputs["sda"] = worse
    alerts = check.run(CHECK_DISKS)
    assert alerts == ["🧪 Test SMART:\n🟠 sda (HDD0000001): grown_defects salito da 56 a 57"]


def test_every_language_has_every_message():
    keys = set(s.MESSAGES["en"])
    for lang, messages in s.MESSAGES.items():
        assert set(messages) == keys, lang


# --- configurable rotation -------------------------------------------------


def test_rotation_on_custom_weekdays():
    s.apply_config({"rotation_weekdays": ["tue", "thu"]})
    assert s.rotation_index(dt.date(2027, 3, 1)) == 0  # Monday
    assert s.rotation_index(dt.date(2027, 3, 2)) == 1  # Tuesday
    assert s.rotation_index(dt.date(2027, 3, 4)) == 2  # Thursday
    assert s.rotation_index(dt.date(2027, 3, 30)) == 9
    assert s.rotation_days_in_month(dt.date(2027, 3, 15)) == 9


@pytest.mark.parametrize(
    "day, expected",
    [(dt.date(2027, 2, 10), 20), (dt.date(2027, 3, 1), 23), (dt.date(2028, 2, 1), 21)],
)
def test_rotation_days_in_month(day, expected):
    assert s.rotation_days_in_month(day) == expected


def test_cmd_daily_ssd_on_a_fixed_day(started):
    s.apply_config({"ssd_long_day": 1})
    s.cmd_daily(DISKS, dt.date(2027, 3, 1))
    assert started == [("HDD0000001", "long"), ("SSD0000001", "long"), ("NVME000001", "long")]
    started.clear()
    s.cmd_daily(DISKS, dt.date(2027, 3, 4))
    assert started == []


def test_cmd_daily_ssd_never(started):
    s.apply_config({"ssd_long_day": "never"})
    for n in range(1, 32):
        s.cmd_daily(DISKS, dt.date(2027, 3, n))
    assert [c for c in started if c[0] in ("SSD0000001", "NVME000001")] == []
    assert len(started) == 3


def test_cmd_daily_warns_when_the_month_is_too_short(started):
    s.apply_config({"rotation_weekdays": ["sat"]})  # 4 Saturdays in February 2027
    hdds = [disk(f"sd{c}", f"HDD000000{i}") for i, c in enumerate("abcdef", 1)]
    for n in range(1, 29):
        s.cmd_daily(hdds, dt.date(2027, 2, n))
    longs = [c for c in started if c[1] == "long"]
    warnings = [c[1] for c in started if c[0] == "telegram"]
    assert [c[0] for c in longs] == ["HDD0000001", "HDD0000002", "HDD0000003", "HDD0000004"]
    assert len(warnings) == 1
    assert "2 HDD(s) got no long test this month" in warnings[0]
    assert "sde (HDD0000005), sdf (HDD0000006)" in warnings[0]


def test_list_output(monkeypatch, capsys):
    s.cmd_list(DISKS, dt.date(2027, 3, 3))
    out = capsys.readouterr().out
    assert "HDD long on rotation day 1: sdb HDD0000001" in out
    assert "SSD/NVMe long on rotation day 4: sdc, nvme0" in out
    assert "rotation days: mon, tue, wed, thu, fri; 23 this month; today 2027-03-03 is rotation day #3" in out
    assert "WARNING" not in out
