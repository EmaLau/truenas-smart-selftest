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
    s.DEV_TYPE.clear()
    yield
    s.apply_config({})
    s.DEV_TYPE.clear()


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
def started(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(s, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(s, "HDD_PRIORITY", [])
    monkeypatch.setattr(s, "start", lambda d, kind, state=None: calls.append((d["serial"], kind)) or True)
    monkeypatch.setattr(s, "log", lambda msg: None)
    monkeypatch.setattr(s, "notify", lambda text: calls.append(("telegram", text)))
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
        # the tests written for 1.0 do not expect the "no recent long test" alert
        s.apply_config({"max_days_without_long": 0})
        monkeypatch.setattr(s, "STATE", tmp_path / "state.json")
        monkeypatch.setattr(s, "DRY", False)
        monkeypatch.setattr(s, "HDD_PRIORITY", [])
        monkeypatch.setattr(s, "log", lambda msg: None)
        monkeypatch.setattr(s, "notify", self.alerts.append)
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
    s.apply_config({"language": "it", "max_days_without_long": 0})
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


# ===========================================================================
# 1.1
# ===========================================================================


def add_scsi_entry(j, code, value, result, hours):
    """Put a new entry on top of a SCSI self-test log, as smartctl shows it."""
    i = 0
    while f"scsi_self_test_{i}" in j:
        i += 1
    for k in range(i, 0, -1):
        j[f"scsi_self_test_{k}"] = j[f"scsi_self_test_{k - 1}"]
    j["scsi_self_test_0"] = {
        "code": {"value": 2, "string": code},
        "result": {"value": value, "string": result},
        "power_on_time": {"hours": hours},
    }
    return j


# --- test age ----------------------------------------------------------------


def test_entries_have_kind_and_hours():
    rows = s.entries(load("ata_ssd_extended"))
    assert rows[0]["kind"] == "short" and rows[0]["hours"] == 15157
    assert ("long", "Extended offline", 12281) in [(e["kind"], e["type"], e["hours"]) for e in rows]


@pytest.mark.parametrize(
    "fixture, kind, expected",
    [
        ("scsi_hdd_ok", "short", "ok, 4 days ago"),  # 54616 - 54509 power-on hours
        ("scsi_hdd_ok", "long", "aborted, 73 days ago"),
        ("ata_ssd_extended", "long", "ok, 136 days ago"),
        ("nvme_ok", "short", "ok, 4 days ago"),
        ("scsi_hdd_running", "short", "ok, 4 days ago"),  # the running test is skipped
        ("ata_ssd_ok", "long", "ok, 16 days ago"),
        ("ata_ssd_interrupted", "short", "aborted, 4 days ago"),
    ],
)
def test_describe(fixture, kind, expected):
    assert s.describe(load(fixture), kind) == expected


def test_describe_today():
    j = load("scsi_hdd_ok")
    j["power_on_time"]["hours"] = 54509 + 23
    assert s.describe(j, "short") == "ok, today"
    j["power_on_time"]["hours"] = 54509 + 47
    assert s.describe(j, "short") == "ok, yesterday"
    j["power_on_time"]["hours"] = 54509 + 48
    assert s.describe(j, "short") == "ok, 2 days ago"


def test_describe_without_any_long_test():
    j = load("ata_ssd_ok")
    table = j["ata_smart_self_test_log"]["standard"]["table"]
    j["ata_smart_self_test_log"]["standard"]["table"] = [e for e in table if "Short" in e["type"]["string"]]
    assert s.describe(j, "long") == "no long test"


def test_hours_ago_ata_wraps_at_16_bits():
    j = load("ata_ssd_ok")
    j["power_on_time"]["hours"] = 65536 + 100
    assert s.hours_ago(j, 65500) == 136  # logged before the wrap
    assert s.hours_ago(j, 64) == 36  # logged after the wrap: the log keeps 65600 as 64


def test_hours_ago_unknown():
    j = load("scsi_hdd_ok")
    assert s.hours_ago(j, None) is None
    assert s.hours_ago(j, 99999) is None
    del j["power_on_time"]
    assert s.hours_ago(j, 1) is None


def test_summary_shows_the_age(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_extended")}
    s.cmd_check(CHECK_DISKS, dt.date(2027, 3, 2), now=dt.datetime(2027, 3, 2, 21, 0))
    assert "sda hdd HDD0000001: aborted, 73 days ago" in check.alerts[-1]
    assert "sdb ssd SSD0000002: ok, 136 days ago" in check.alerts[-1]


# --- no recent long test -------------------------------------------------------


def test_no_long_alerts_once_and_again_after_a_good_test(check):
    s.apply_config({"max_days_without_long": 45})
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_extended")}
    alerts = check.run(CHECK_DISKS)
    assert alerts == [
        (
            "🧪 SMART tests:\n"
            "⏰ sda (HDD0000001): no completed long test in the self-test log\n"
            "⏰ sdb (SSD0000002): no completed long test for 136 days"
        )
    ]
    assert check.run(CHECK_DISKS) == []
    # a long test completes on sda: the condition ends silently...
    done = add_scsi_entry(load("scsi_hdd_ok"), "Background long", 0, "Completed", 54600)
    check.outputs["sda"] = done
    assert check.run(CHECK_DISKS) == []
    assert "no_long" not in check.state["HDD0000001"]["alerted"]
    # ...and 46 days later it starts again
    later = copy.deepcopy(done)
    later["power_on_time"]["hours"] = 54600 + 46 * 24
    check.outputs["sda"] = later
    assert check.run(CHECK_DISKS) == ["🧪 SMART tests:\n⏰ sda (HDD0000001): no completed long test for 46 days"]


def test_no_long_ignores_young_disks_and_ssds_without_long_tests(check):
    s.apply_config({"max_days_without_long": 45, "ssd_long_day": "never"})
    young = load("scsi_hdd_ok")
    young["power_on_time"]["hours"] = 30 * 24
    for i in range(5):
        young[f"scsi_self_test_{i}"]["power_on_time"]["hours"] = 1
    check.outputs = {"sda": young, "sdb": load("ata_ssd_extended")}
    assert check.run(CHECK_DISKS) == []


def test_no_long_can_be_turned_off(check):
    s.apply_config({"max_days_without_long": 0})
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_extended")}
    assert check.run(CHECK_DISKS) == []


# --- thresholds and temperature ---------------------------------------------------


def test_threshold_alerts_once_while_above(check):
    s.apply_config({"max_days_without_long": 0, "thresholds": {"grown_defects": 50, "read_uncorrected": 100}})
    check.outputs = {"sda": load("scsi_hdd_defects"), "sdb": load("ata_ssd_ok")}
    alerts = check.run(CHECK_DISKS)  # even on the first run: it is a condition, not an old log entry
    assert alerts == ["🧪 SMART tests:\n🔴 sda (HDD0000001): grown_defects is 56, above the threshold of 50"]
    assert check.run(CHECK_DISKS) == []
    lower = load("scsi_hdd_defects")
    lower["scsi_grown_defect_list"] = 50
    check.outputs["sda"] = lower
    assert check.run(CHECK_DISKS) == []
    check.outputs["sda"] = load("scsi_hdd_defects")
    alerts = check.run(CHECK_DISKS)
    assert "grown_defects grew from 50 to 56" in alerts[0]
    assert "grown_defects is 56, above the threshold of 50" in alerts[0]


def test_temperature_alert(check):
    s.apply_config({"max_days_without_long": 0, "max_temperature": 40})
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_interrupted")}  # 30 and 42 °C
    assert check.run(CHECK_DISKS) == ["🧪 SMART tests:\n🌡️ sdb (SSD0000002): temperature 42°C, above 40°C"]
    assert check.run(CHECK_DISKS) == []


@pytest.mark.parametrize(
    "cfg, key",
    [
        ({"max_days_without_long": -1}, "max_days_without_long"),
        ({"thresholds": {"bad_sectors": 1}}, "thresholds"),
        ({"thresholds": {"ata_5": "10"}}, "thresholds"),
        ({"thresholds": [5]}, "thresholds"),
        ({"max_temperature": 0}, "max_temperature"),
        ({"retry_interrupted": "yes"}, "retry_interrupted"),
        ({"notify": {"slack": {}}}, "notify"),
        ({"notify": {"ntfy": {"url": "ntfy.sh/x"}}}, "notify.ntfy"),
        ({"notify": {"email": {"host": "smtp.example.com", "from": "a@example.com"}}}, "notify.email"),
    ],
)
def test_config_rejects_bad_values_1_1(cfg, key):
    with pytest.raises(SystemExit, match=f"config.json: {key}:"):
        s.apply_config(cfg)


# --- interrupted long tests ------------------------------------------------------


def test_check_schedules_a_retry_for_an_interrupted_long_test(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS, today=dt.date(2027, 3, 2))
    check.outputs["sda"] = add_scsi_entry(load("scsi_hdd_ok"), "Background long", 2, "Aborted (device reset ?)", 54610)
    alerts = check.run(CHECK_DISKS, today=dt.date(2027, 3, 2))
    assert alerts == [
        (
            "🧪 SMART tests:\n🟡 sda (HDD0000001): Background long test aborted (Aborted (device reset ?)): "
            "it will be retried on the next free rotation day"
        )
    ]
    assert check.state["HDD0000001"]["retry"] == "2027-03"


def test_check_retries_only_once_a_month(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    state = check.state
    state["HDD0000001"]["retried"] = "2027-03"
    check.state_file.write_text(json.dumps(state))
    check.outputs["sda"] = add_scsi_entry(load("scsi_hdd_ok"), "Background long", 2, "Aborted (device reset ?)", 54610)
    alerts = check.run(CHECK_DISKS, today=dt.date(2027, 3, 20))
    assert "retried" not in alerts[0] and "retry" not in check.state["HDD0000001"]


def test_check_no_retry_when_disabled(check):
    s.apply_config({"max_days_without_long": 0, "retry_interrupted": False})
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    check.outputs["sda"] = add_scsi_entry(load("scsi_hdd_ok"), "Background long", 2, "Aborted (device reset ?)", 54610)
    check.run(CHECK_DISKS)
    assert "retry" not in check.state["HDD0000001"]


def write_retries(path, month, *serials):
    path.write_text(json.dumps({x: {"seen": [], "counters": {}, "health_ok": True, "retry": month} for x in serials}))


def test_daily_retries_on_free_days_one_hdd_at_a_time(started):
    write_retries(s.STATE, "2027-03", "HDD0000003", "HDD0000002", "NVME000001")
    s.cmd_daily(DISKS, dt.date(2027, 3, 2))  # rotation day 2: HDD0000002's own turn, no retries
    assert started == [("HDD0000002", "long")]
    started.clear()
    s.cmd_daily(DISKS, dt.date(2027, 3, 3))  # day 3: the last HDD's turn, still no HDD retry beside it
    assert started == [("HDD0000003", "long")]
    started.clear()
    s.cmd_daily(DISKS, dt.date(2027, 3, 4))  # day 4: the SSDs' turn; one HDD retry, the NVMe already runs
    assert started == [("SSD0000001", "long"), ("NVME000001", "long"), ("HDD0000002", "long")]
    started.clear()
    s.cmd_daily(DISKS, dt.date(2027, 3, 5))  # day 5: the next HDD retry and the NVMe retry
    assert started == [("HDD0000003", "long"), ("NVME000001", "long")]
    started.clear()
    s.cmd_daily(DISKS, dt.date(2027, 3, 8))
    assert started == []
    state = json.loads(s.STATE.read_text())
    assert all(state[x].get("retried") == "2027-03" and "retry" not in state[x] for x in state)


def test_daily_ignores_retries_of_past_months(started):
    write_retries(s.STATE, "2027-02", "HDD0000003")
    s.cmd_daily(DISKS, dt.date(2027, 3, 5))
    assert started == []


# --- notifications -------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch, tmp_path):
    out = []
    monkeypatch.setattr(s, "DRY", False)
    monkeypatch.setattr(s, "log", lambda text: out.append(("log", text)))
    monkeypatch.setattr(s, "post", lambda url, data, headers: out.append(("post", url, data, headers)))
    return out


def test_notify_without_channels_only_logs(sent):
    s.notify("hello")
    assert sent == [("log", "ALERT (no notification channel configured): hello")]


def test_notify_telegram_ntfy_and_webhook(sent, tmp_path):
    tg = tmp_path / "telegram.json"
    tg.write_text(json.dumps({"bot_token": "123:abc", "allowed_chat_ids": [1, 2]}))
    s.apply_config(
        {
            "telegram_config": str(tg),
            "notify": {
                "ntfy": {"url": "https://ntfy.example.com/disks", "token": "tk"},
                "webhook": {"url": "https://hooks.example.com/x", "field": "content"},
            },
        }
    )
    s.notify("🧪 SMART tests:\nline")
    posts = [p for p in sent if p[0] == "post"]
    assert [p[1] for p in posts] == [
        "https://api.telegram.org/bot123:abc/sendMessage",
        "https://api.telegram.org/bot123:abc/sendMessage",
        "https://ntfy.example.com/disks",
        "https://hooks.example.com/x",
    ]
    assert b"chat_id=2" in posts[1][2]
    assert posts[2][2] == "🧪 SMART tests:\nline".encode() and posts[2][3]["Authorization"] == "Bearer tk"
    assert json.loads(posts[3][2]) == {"content": "🧪 SMART tests:\nline"}


def test_notify_a_failing_channel_does_not_stop_the_others(sent, monkeypatch):
    s.apply_config(
        {"notify": {"ntfy": {"url": "https://ntfy.example.com/a"}, "webhook": {"url": "https://h.example.com"}}}
    )

    def post(url, data, headers):
        if "ntfy" in url:
            raise OSError("connection refused")
        sent.append(("post", url))

    monkeypatch.setattr(s, "post", post)
    s.notify("x")
    assert ("post", "https://h.example.com") in sent
    assert any(p[0] == "log" and p[1].startswith("NTFY FAILED") for p in sent)


def test_notify_email(sent, monkeypatch, tmp_path):
    pw = tmp_path / "pw"
    pw.write_text("secret\n")
    smtp = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            smtp.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            smtp.append(("starttls",))

        def login(self, user, password):
            smtp.append(("login", user, password))

        def send_message(self, m):
            smtp.append(("send", m["Subject"], m["To"], m.get_content().strip()))

    monkeypatch.setattr(s.smtplib, "SMTP", FakeSMTP)
    s.apply_config(
        {
            "notify": {
                "email": {
                    "host": "smtp.example.com",
                    "username": "nas",
                    "password_file": str(pw),
                    "from": "nas@example.com",
                    "to": ["me@example.com", "you@example.com"],
                }
            }
        }
    )
    s.notify("🧪 SMART tests:\nsda failed")
    assert smtp == [
        ("connect", "smtp.example.com", 587),
        ("starttls",),
        ("login", "nas", "secret"),
        ("send", "🧪 SMART tests:", "me@example.com, you@example.com", "🧪 SMART tests:\nsda failed"),
    ]


def test_notify_dry_run_sends_nothing(sent, monkeypatch):
    monkeypatch.setattr(s, "DRY", True)
    s.apply_config({"notify": {"ntfy": {"url": "https://ntfy.example.com/a"}}})
    s.notify("x")
    assert sent == [("log", "NOTIFY (dry): x")]


# --- status --------------------------------------------------------------------


@pytest.mark.parametrize(
    "today, n, expected",
    [
        (dt.date(2027, 3, 3), 3, dt.date(2027, 3, 3)),
        (dt.date(2027, 3, 3), 1, dt.date(2027, 4, 1)),
        (dt.date(2027, 12, 20), 2, dt.date(2028, 1, 4)),
        (dt.date(2027, 3, 3), 25, None),  # no month has 25 weekdays
    ],
)
def test_next_rotation_date(today, n, expected):
    assert s.next_rotation_date(today, n) == expected


def test_status_table(monkeypatch, capsys):
    outputs = {
        "sda": load("scsi_hdd_running"),
        "sdb": load("scsi_hdd_defects"),
        "sdc": load("ata_ssd_extended"),
        "nvme0": load("nvme_ok"),
    }
    monkeypatch.setattr(s, "smart", lambda dev, *args: outputs.get(dev, {}))
    disks = [
        disk("sda", "HDD0000001"),
        disk("sdb", "HDD0000002"),
        disk("sdc", "SSD0000003", "ssd"),
        disk("nvme0", "NVME000001", "nvme"),
        disk("sdz", "HDD0000009"),
    ]
    s.cmd_status(disks, dt.date(2027, 3, 2))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("DEV") and "LAST SHORT" in lines[0] and "NEXT LONG" in lines[0]
    rows = {line.split()[0]: line for line in lines[1:]}
    assert "ok, testing" in rows["sda"] and "aborted, 73 days ago" in rows["sda"] and "2027-04-01" in rows["sda"]
    assert "grown_defects=56 read_uncorrected=39" in rows["sdb"] and "2027-03-02" in rows["sdb"]
    assert "23°C" in rows["sdc"] and "ok, 136 days ago" in rows["sdc"] and "2027-03-04" in rows["sdc"]
    assert "media_errors=0" in rows["nvme0"]
    assert "no answer" in rows["sdz"]


# ===========================================================================
# 1.2
# ===========================================================================

# --- tests that never reach the log ---------------------------------------------


class FakeRun:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.stdout = ""
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(args)
        return self


def test_start_remembers_the_test(monkeypatch):
    monkeypatch.setattr(s, "DRY", False)
    monkeypatch.setattr(s, "log", lambda text: None)
    monkeypatch.setattr(s, "smart", lambda dev, *a: load("ata_ssd_ok"))
    run = FakeRun()
    monkeypatch.setattr(s.subprocess, "run", run)
    state = {}
    assert s.start(disk("sdc", "SSD0000001", "ssd"), "long", state) is True
    assert run.calls == [["/usr/sbin/smartctl", "-t", "long", "/dev/sdc"]]
    [p] = state["SSD0000001"]["pending"]
    assert p["kind"] == "long" and p["hours"] == 12518 and p["started"]


def test_start_remembers_nothing_on_failure_running_or_dry_run(monkeypatch):
    monkeypatch.setattr(s, "log", lambda text: None)
    monkeypatch.setattr(s, "notify", lambda text: None)
    monkeypatch.setattr(s, "subprocess", type("P", (), {"run": FakeRun(returncode=2)}))
    state = {}
    monkeypatch.setattr(s, "smart", lambda dev, *a: load("ata_ssd_ok"))
    monkeypatch.setattr(s, "DRY", False)
    assert s.start(disk("sdc", "SSD0000001", "ssd"), "long", state) is False  # smartctl could not open the disk
    monkeypatch.setattr(s, "smart", lambda dev, *a: load("ata_ssd_running"))
    assert s.start(disk("sdc", "SSD0000001", "ssd"), "long", state) is False  # already testing
    monkeypatch.setattr(s, "smart", lambda dev, *a: load("ata_ssd_ok"))
    monkeypatch.setattr(s, "DRY", True)
    assert s.start(disk("sdc", "SSD0000001", "ssd"), "long", state) is True
    assert state == {}


def with_pending(check, serial, kind, started, hours):
    state = check.state
    state[serial]["pending"] = [{"kind": kind, "started": started, "hours": hours}]
    check.state_file.write_text(json.dumps(state))


def run_at(check, when):
    check.alerts.clear()
    s.cmd_check(CHECK_DISKS, when.date(), now=when)
    return check.alerts


def test_missing_test_alerts_after_the_grace_time(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    with_pending(check, "HDD0000001", "long", "2027-03-01T09:00:00", 54600)  # newest log entry: 54509
    assert run_at(check, dt.datetime(2027, 3, 2, 2, 30)) == []
    assert check.state["HDD0000001"]["pending"]
    alerts = run_at(check, dt.datetime(2027, 3, 3, 21, 0))
    assert alerts == [
        "🧪 SMART tests:\n❓ sda (HDD0000001): the long test started on 2027-03-01 09:00 never appeared in the self-test log"
    ]
    assert "pending" not in check.state["HDD0000001"]
    assert run_at(check, dt.datetime(2027, 3, 4, 21, 0)) == []


def test_missing_test_found_in_the_log(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    with_pending(check, "HDD0000001", "long", "2027-03-01T09:00:00", 54600)
    check.outputs["sda"] = add_scsi_entry(load("scsi_hdd_ok"), "Background long", 0, "Completed", 54610)
    assert run_at(check, dt.datetime(2027, 3, 5, 21, 0)) == []
    assert "pending" not in check.state["HDD0000001"]


def test_missing_test_logged_in_the_same_hour_it_started(check):
    """A short test often ends within the power-on hour it started in."""
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    with_pending(check, "HDD0000001", "short", "2027-03-01T02:00:00", 54616)
    check.outputs["sda"] = add_scsi_entry(load("scsi_hdd_ok"), "Background short", 0, "Completed", 54616)
    assert run_at(check, dt.datetime(2027, 3, 3, 21, 0)) == []
    assert "pending" not in check.state["HDD0000001"]


def test_missing_test_still_running_is_kept(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    with_pending(check, "HDD0000001", "short", "2027-03-01T09:00:00", 54616)
    check.outputs["sda"] = load("scsi_hdd_running")
    assert run_at(check, dt.datetime(2027, 3, 9, 21, 0)) == []
    assert check.state["HDD0000001"]["pending"]


def test_missing_test_on_ata_with_wrapped_hours(check):
    """The ATA log keeps 16 bits: a test logged after the wrap still counts as found."""
    j = load("ata_ssd_ok")
    j["power_on_time"]["hours"] = 65536 + 10
    table = j["ata_smart_self_test_log"]["standard"]["table"]
    table.insert(0, dict(table[0], type={"value": 2, "string": "Extended offline"}, lifetime_hours=8))
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    with_pending(check, "SSD0000002", "long", "2027-03-01T09:00:00", 65536 + 5)
    check.outputs["sdb"] = j
    assert run_at(check, dt.datetime(2027, 3, 5, 21, 0)) == []
    assert "pending" not in check.state["SSD0000002"]


# --- baseline per disk -----------------------------------------------------------


def test_a_disk_added_later_gets_its_own_baseline(check):
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    check.outputs["sdc"] = load("ata_ssd_interrupted")
    assert check.run([*CHECK_DISKS, disk("sdc", "SSD0000009", "ssd")]) == []


def test_short_before_the_first_check_does_not_hide_the_baseline(check):
    """short and daily write state too: old log entries must still not alert on the first check."""
    check.state_file.write_text(
        json.dumps(
            {"SSD0000002": {"seen": [], "counters": {}, "health_ok": True, "pending": []}},
        )
    )
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_interrupted")}
    assert check.run(CHECK_DISKS) == []


# --- monthly report ------------------------------------------------------------------


def test_monthly_report(check):
    check.outputs = {"sda": load("scsi_hdd_defects"), "sdb": load("ata_ssd_extended")}
    s.cmd_check(CHECK_DISKS, dt.date(2027, 2, 26), now=dt.datetime(2027, 2, 26, 21, 0))
    s.cmd_check(CHECK_DISKS, dt.date(2027, 3, 1), now=dt.datetime(2027, 3, 1, 2, 30))  # March baseline: 56
    worse = load("scsi_hdd_defects")
    worse["scsi_grown_defect_list"] = 58
    check.outputs["sda"] = worse
    check.alerts.clear()
    s.cmd_check(CHECK_DISKS, dt.date(2027, 3, 2), now=dt.datetime(2027, 3, 2, 21, 0))
    report = check.alerts[-1].splitlines()
    assert report == [
        "📋 SMART tests of 03/2027 completed:",
        "Last long test: 2 ok, 0 aborted or failed, 0 none",
        "sda hdd HDD0000001: ok, 18 days ago · 31°C · 33482 h",
        "sdb ssd SSD0000002: ok, 136 days ago · 23°C · 15559 h",
        "Counters changed this month:",
        "sda (HDD0000001): grown_defects 56 → 58",
    ]


def test_monthly_report_without_changes_in_italian(check):
    s.apply_config({"language": "it", "max_days_without_long": 0})
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_extended")}
    s.cmd_check(CHECK_DISKS, dt.date(2027, 3, 2), now=dt.datetime(2027, 3, 2, 21, 0))
    report = check.alerts[-1].splitlines()
    assert report[1] == "Ultimo long: 1 ok, 1 interrotti o falliti, 0 nessuno"
    assert report[-1] == "Nessun contatore dei difetti è cambiato nel mese."


# --- JSON status ---------------------------------------------------------------------


def test_check_writes_the_status_file(check, tmp_path):
    out = tmp_path / "smart-status.json"
    s.apply_config({"max_days_without_long": 0, "status_file": str(out), "thresholds": {"grown_defects": 50}})
    check.outputs = {"sda": load("scsi_hdd_defects")}
    s.cmd_check(CHECK_DISKS, dt.date(2027, 3, 2), now=dt.datetime(2027, 3, 2, 21, 30))
    doc = json.loads(out.read_text())
    assert doc["generated"] == "2027-03-02T21:30:00" and doc["ok"] is False
    a, b = doc["disks"]
    assert a["serial"] == "HDD0000001" and a["counters"]["grown_defects"] == 56
    assert a["active_alerts"] == ["threshold:grown_defects"]
    assert a["last_long"]["verdict"] == "ok" and a["last_good_long_hours_ago"] == a["last_long"]["hours_ago"]
    assert a["next_long"] == "2027-04-01"
    assert b == {"dev": "sdb", "serial": "SSD0000002", "kind": "ssd", "model": "", "answered": False}
    assert not list(tmp_path.glob("*.tmp"))


def test_check_dry_run_writes_no_status_file(check, tmp_path, monkeypatch):
    out = tmp_path / "smart-status.json"
    s.apply_config({"status_file": str(out)})
    monkeypatch.setattr(s, "DRY", True)
    check.outputs = {"sda": load("scsi_hdd_ok"), "sdb": load("ata_ssd_ok")}
    check.run(CHECK_DISKS)
    assert not out.exists()


def test_status_json(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(s, "AS_JSON", True)
    monkeypatch.setattr(s, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(s, "smart", lambda dev, *a: load("nvme_ok"))
    s.cmd_status([disk("nvme0n1", "NVME000001", "nvme")], dt.date(2027, 3, 2))
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True and doc["disks"][0]["last_short"]["verdict"] == "ok"


def test_status_example_is_up_to_date():
    import make_status_example

    committed = json.loads((ROOT / "docs" / "status.example.json").read_text())
    assert committed == json.loads(json.dumps(make_status_example.example(), ensure_ascii=False))


# --- installer -----------------------------------------------------------------------


class FakeMiddleware:
    def __init__(self, jobs=()):
        self.jobs = [dict(j) for j in jobs]
        self.calls = []

    def __call__(self, method, *args):
        self.calls.append(method)
        if method == "cronjob.query":
            return copy.deepcopy(self.jobs)
        if method == "cronjob.create":
            job = json.loads(args[0])
            job["id"] = 100 + len(self.jobs)
            job["schedule"] = {
                k: ("00" if v == "0" else v) for k, v in job["schedule"].items()
            }  # as TrueNAS returns it
            self.jobs.append(job)
        elif method == "cronjob.update":
            job = next(j for j in self.jobs if j["id"] == int(args[0]))
            job.update(json.loads(args[1]))
        elif method == "cronjob.delete":
            self.jobs = [j for j in self.jobs if j["id"] != int(args[0])]
        return None


@pytest.fixture
def middleware(monkeypatch, tmp_path):
    mw = FakeMiddleware()
    monkeypatch.setattr(s, "midclt", mw)
    monkeypatch.setattr(s.shutil, "which", lambda name: "/usr/bin/midclt")
    monkeypatch.setattr(s, "VERSION_FILE", tmp_path / "version")
    (tmp_path / "version").write_text("25.10.1\n")
    monkeypatch.setattr(s, "BASE", Path("/mnt/tank/apps/smart-selftest"))
    monkeypatch.setattr(s, "DRY", False)
    return mw


def test_install_creates_three_jobs_then_reports_ok(middleware, capsys):
    s.cmd_install()
    jobs = {j["description"]: j for j in middleware.jobs}
    assert set(jobs) == {
        "truenas-smart-selftest: short",
        "truenas-smart-selftest: daily",
        "truenas-smart-selftest: check",
    }
    check_job = jobs["truenas-smart-selftest: check"]
    assert check_job["command"] == f"{sys.executable} /mnt/tank/apps/smart-selftest/smart_selftest.py check"
    assert check_job["user"] == "root" and check_job["enabled"] is True
    assert check_job["schedule"] == {"minute": "30", "hour": "2,21", "dom": "*", "month": "*", "dow": "*"}
    assert "3 change(s)" in capsys.readouterr().out
    s.cmd_install()
    out = capsys.readouterr().out
    assert out.count("ok     job") == 3 and "0 change(s)" in out
    assert "WARNING" not in out  # its own jobs are not "made by hand"
    assert len(middleware.jobs) == 3


def test_install_updates_a_changed_schedule(middleware, capsys):
    s.cmd_install()
    s.apply_config({"schedule": {"daily": "15 8 * * 1-5"}})
    s.cmd_install()
    out = capsys.readouterr().out
    assert "update job" in out and "1 change(s)" in out
    daily = next(j for j in middleware.jobs if j["description"].endswith("daily"))
    assert daily["schedule"]["dow"] == "1-5" and len(middleware.jobs) == 3


def test_install_warns_about_jobs_made_by_hand(middleware, capsys):
    middleware.jobs = [
        {
            "id": 12,
            "description": "SMART self-test: short",
            "command": "/bin/python3 /mnt/Apps/x/smart_selftest.py short",
        },
        {"id": 7, "description": "other", "command": "/bin/bash /mnt/Apps/other.sh"},
    ]
    s.cmd_install()
    out = capsys.readouterr().out
    assert "WARNING: job 12 ('SMART self-test: short') also runs 'short'" in out
    assert out.count("WARNING: job") == 1
    assert any(j["id"] == 12 for j in middleware.jobs)  # never touched


def test_install_dry_run_and_disabled(middleware, capsys, monkeypatch):
    monkeypatch.setattr(s, "DRY", True)
    s.cmd_install()
    assert middleware.calls == ["cronjob.query"] and "dry run: nothing changed" in capsys.readouterr().out
    monkeypatch.setattr(s, "DRY", False)
    s.cmd_install(enabled=False)
    assert all(j["enabled"] is False for j in middleware.jobs)
    assert "jobs created disabled" in capsys.readouterr().out


def test_uninstall_removes_only_its_jobs(middleware, capsys):
    middleware.jobs = [{"id": 7, "description": "other", "command": "x"}]
    s.cmd_install()
    s.cmd_install(uninstall=True)
    assert middleware.jobs == [{"id": 7, "description": "other", "command": "x"}]
    assert "3 change(s)" in capsys.readouterr().out.splitlines()[-1]


def test_install_warnings_and_missing_midclt(middleware, capsys, monkeypatch, tmp_path):
    (tmp_path / "version").write_text("26.04.0\n")
    monkeypatch.setattr(s, "BASE", Path("/root/smart-selftest"))
    s.cmd_install()
    out = capsys.readouterr().out
    assert "WARNING: TrueNAS 26.04.0 has not been tested" in out
    assert "is not under /mnt" in out
    monkeypatch.setattr(s.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="midclt not found"):
        s.cmd_install()


@pytest.mark.parametrize(
    "cfg, key",
    [
        ({"schedule": {"weekly": "0 2 * * 3"}}, "schedule"),
        ({"schedule": {"short": "0 2 * *"}}, "schedule.short"),
        ({"schedule": []}, "schedule"),
    ],
)
def test_config_rejects_bad_values_1_2(cfg, key):
    with pytest.raises(SystemExit, match=f"config.json: {key}:"):
        s.apply_config(cfg)


# --- 1.2.1 ---------------------------------------------------------------------------


def test_install_only_notes_disabled_jobs_made_by_hand(middleware, capsys):
    middleware.jobs = [
        {
            "id": 12,
            "description": "SMART self-test: short",
            "command": "/bin/python3 /mnt/Apps/x/smart_selftest.py short",
            "enabled": False,
        },
        {
            "id": 13,
            "description": "SMART self-test: check",
            "command": "/bin/python3 /mnt/Apps/x/smart_selftest.py check",
            "enabled": True,
        },
    ]
    s.cmd_install()
    out = capsys.readouterr().out
    assert "note: job 12 ('SMART self-test: short') also runs 'short' but is disabled" in out
    assert "WARNING: job 12" not in out
    assert "WARNING: job 13 ('SMART self-test: check') also runs 'check'" in out
    assert {12, 13} <= {j["id"] for j in middleware.jobs}  # never touched


class FakeSystem:
    """lsblk and smartctl: a USB disk answers only with -d sat, and lsblk sees its bridge's serial."""

    LSBLK = (
        'NAME="sda" TYPE="disk" ROTA="1" SERIAL="WD-SAS0001"\n'
        'NAME="sdb" TYPE="disk" ROTA="1" SERIAL="BRIDGE01"\n'
        'NAME="sdc" TYPE="disk" ROTA="0" SERIAL=""\n'
        'NAME="zd0" TYPE="disk" ROTA="0" SERIAL=""\n'
        'NAME="sr0" TYPE="rom" ROTA="1" SERIAL=""\n'
    )

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(args)
        out = ""
        if args[0] == "lsblk":
            out = self.LSBLK
        elif args[-1] == "/dev/sda":
            out = json.dumps({"serial_number": "WD-SAS0001", "scsi_model_name": "SAS disk"})
        elif args[-1] == "/dev/sdb" and "sat" in args:
            out = json.dumps({"serial_number": "USB-DISK-01", "model_name": "USB disk"})
        elif args[-1] == "/dev/sdc":
            out = json.dumps({"serial_number": "SSD-USB-02", "model_name": "SSD"})
        elif args[-1] == "/dev/zd0":
            out = json.dumps({"serial_number": "ZVOL-0"})  # skipped by name, whatever smartctl says
        return type("R", (), {"stdout": out, "returncode": 0})()


def test_device_types_by_lsblk_or_smartctl_serial(monkeypatch):
    system = FakeSystem()
    monkeypatch.setattr(s.subprocess, "run", system)
    assert [d["serial"] for d in s.discover()] == ["WD-SAS0001", "SSD-USB-02"]  # sdb needs -d sat
    assert s.DEV_TYPE == {}
    s.apply_config({"device_types": {"BRIDGE01": "sat", "SSD-USB-02": "usbjmicron"}})
    disks = s.discover()
    assert [(d["dev"], d["serial"], d["kind"]) for d in disks] == [
        ("sda", "WD-SAS0001", "hdd"),
        ("sdb", "USB-DISK-01", "hdd"),
        ("sdc", "SSD-USB-02", "ssd"),
    ]
    assert s.DEV_TYPE == {"sdb": "sat", "sdc": "usbjmicron"}
    assert s.smartctl_args("sdb", "-t", "long") == ["/usr/sbin/smartctl", "-t", "long", "-d", "sat", "/dev/sdb"]
    assert s.smartctl_args("sda", "-j", "-a") == ["/usr/sbin/smartctl", "-j", "-a", "/dev/sda"]
    system.calls.clear()
    s.smart("sdc", "-a")
    assert system.calls == [["/usr/sbin/smartctl", "-j", "-a", "-d", "usbjmicron", "/dev/sdc"]]
    s.apply_config({})
    assert len(s.discover()) == 2 and s.DEV_TYPE == {}  # nothing left from the previous run


@pytest.mark.parametrize("value", [[], {"X": 1}, {"X": "sat -T permissive"}, {"X": ""}, {"X": "--all"}])
def test_config_rejects_bad_device_types(value):
    with pytest.raises(SystemExit, match="config.json: device_types:"):
        s.apply_config({"device_types": value})
