#!/usr/bin/env python3
"""SMART self-test scheduler and checker for TrueNAS.

TrueNAS 25.10 removed SMART test scheduling from the UI and the middleware, so
this script is run by root cron jobs:

  short   e.g. every Wednesday 02:00   short test on every disk
  daily   e.g. every day 09:00         on the Nth rotation day of the month (Mon-Fri
                                       by default), a long test on the Nth HDD; on
                                       the day after the last HDD, long tests on all
                                       SSDs and NVMe drives
  check   e.g. 02:30 and 21:00         reads the results; alerts on failed or aborted
                                       tests, failing health or growing defect
                                       counters; monthly summary after the last long test
  list    -                            prints this month's rotation

Disks are discovered at every run and tracked by serial number, so a sdX rename
or a replaced disk needs no change.  Suspend everything with a PAUSE file next to
this script.  --dry-run prints what would happen without starting tests, sending
messages or writing state.

Settings are read from config.json next to the script (see config.example.json).
"""

import calendar
import datetime as dt
import json
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

__version__ = "1.0.0"

BASE = Path(__file__).resolve().parent
STATE = BASE / "state.json"
LOGDIR = BASE / "logs"
PAUSE = BASE / "PAUSE"
CONFIG = BASE / "config.json"

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

MESSAGES = {
    "en": {
        "start_failed": "⚠️ SMART: could not start the {kind} test on {label}",
        "no_answer": "{label}: smartctl does not answer",
        "health_failed": "🔴 {label}: SMART health status FAILED",
        "test_failed": "🔴 {label}: {type} test FAILED ({result})",
        "test_aborted": "🟡 {label}: {type} test aborted ({result})",
        "counter_grew": "🟠 {label}: {counter} grew from {old} to {new}",
        "alerts_title": "🧪 SMART tests:",
        "summary_title": "📋 SMART tests of {month} completed:",
        "no_long": "no long test",
        "not_reached": "⚠️ SMART: {count} HDD(s) got no long test this month, the rotation has only {days} days: {disks}",
    },
    "it": {
        "start_failed": "⚠️ SMART: impossibile avviare il test {kind} su {label}",
        "no_answer": "{label}: smartctl non risponde",
        "health_failed": "🔴 {label}: stato SMART FAILED",
        "test_failed": "🔴 {label}: test {type} FALLITO ({result})",
        "test_aborted": "🟡 {label}: test {type} interrotto ({result})",
        "counter_grew": "🟠 {label}: {counter} salito da {old} a {new}",
        "alerts_title": "🧪 Test SMART:",
        "summary_title": "📋 Test SMART di {month} completati:",
        "no_long": "nessun long",
        "not_reached": "⚠️ SMART: {count} HDD senza test lungo questo mese, la rotazione ha solo {days} giorni: {disks}",
    },
}


def apply_config(cfg):
    """Validate config.json and set the module settings. Exits with a message on bad values."""
    global TELEGRAM_CONFIG, SMARTCTL, HDD_PRIORITY, LANG, ROTATION_DAYS, SSD_LONG_DAY, SUMMARY_HOUR

    def bad(key, why):
        sys.exit(f"config.json: {key}: {why}")

    # JSON file with "bot_token" and "allowed_chat_ids"; empty = no Telegram alerts.
    TELEGRAM_CONFIG = Path(cfg["telegram_config"]) if cfg.get("telegram_config") else None
    SMARTCTL = cfg.get("smartctl", "/usr/sbin/smartctl")
    # Serial numbers tested first in the monthly long-test rotation (e.g. a disk you
    # are watching, then the oldest one); the other HDDs follow, sorted by serial.
    HDD_PRIORITY = cfg.get("hdd_priority", [])
    if not isinstance(HDD_PRIORITY, list):
        bad("hdd_priority", "must be a list of serial numbers")

    LANG = cfg.get("language", "en")
    if LANG not in MESSAGES:
        bad("language", f"{LANG!r} is not one of {', '.join(MESSAGES)}")

    days = cfg.get("rotation_weekdays", WEEKDAYS[:5])
    if not isinstance(days, list) or not days or any(d not in WEEKDAYS for d in days):
        bad("rotation_weekdays", f"must be a non-empty list of {', '.join(WEEKDAYS)}")
    ROTATION_DAYS = {WEEKDAYS.index(d) for d in days}

    SSD_LONG_DAY = cfg.get("ssd_long_day", "after_hdds")
    is_day = isinstance(SSD_LONG_DAY, int) and not isinstance(SSD_LONG_DAY, bool) and 1 <= SSD_LONG_DAY <= 31
    if SSD_LONG_DAY not in ("after_hdds", "never") and not is_day:
        bad("ssd_long_day", '"after_hdds", "never" or a rotation day number (1 = first)')

    SUMMARY_HOUR = cfg.get("summary_hour", 20)
    if not (isinstance(SUMMARY_HOUR, int) and not isinstance(SUMMARY_HOUR, bool) and 0 <= SUMMARY_HOUR <= 23):
        bad("summary_hour", "must be an hour from 0 to 23")


def load_config():
    try:
        return json.loads(CONFIG.read_text())
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        sys.exit(f"config.json: {e}")


apply_config(load_config())
DRY = "--dry-run" in sys.argv


def msg(key, **kw):
    return MESSAGES[LANG][key].format(**kw)


def log(text):
    line = f"{dt.datetime.now():%Y-%m-%dT%H:%M:%S} {text}"
    print(line)
    if not DRY:
        LOGDIR.mkdir(exist_ok=True)
        with open(LOGDIR / f"smart-{dt.date.today():%Y%m}.log", "a") as f:
            f.write(line + "\n")


def telegram(text):
    if DRY:
        log(f"TELEGRAM (dry): {text}")
        return
    if TELEGRAM_CONFIG is None:
        log(f"ALERT (no Telegram configured): {text}")
        return
    try:
        d = json.loads(TELEGRAM_CONFIG.read_text())
        token = d["bot_token"].strip()
        for chat in d["allowed_chat_ids"]:
            data = urllib.parse.urlencode({"chat_id": str(chat), "text": text[:4000]}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20).read()
        log(f"TELEGRAM: {text.splitlines()[0]}")
    except (OSError, ValueError, KeyError, TypeError) as e:  # an alert failure must not stop the run
        log(f"TELEGRAM FAILED: {e!r}")


def smart(dev, *args):
    r = subprocess.run([SMARTCTL, "-j", *args, f"/dev/{dev}"], capture_output=True, text=True, check=False)
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return {}


def discover():
    """Return [{dev, serial, kind, model}] with kind in hdd/ssd/nvme."""
    out = subprocess.run(["lsblk", "-dn", "-o", "NAME,TYPE,ROTA"], capture_output=True, text=True, check=False).stdout
    disks = []
    for line in out.splitlines():
        name, typ, rota = line.split()
        if typ != "disk" or name.startswith(("zd", "loop", "sr")):
            continue
        info = smart(name, "-i")
        serial = info.get("serial_number")
        if not serial:
            continue
        kind = "nvme" if name.startswith("nvme") else ("hdd" if rota == "1" else "ssd")
        model = info.get("model_name") or info.get("scsi_model_name") or ""
        disks.append({"dev": name, "serial": serial, "kind": kind, "model": model})
    return disks


def label(disk):
    return f"{disk['dev']} ({disk['serial']})"


def hdd_order(disks):
    hdds = [d for d in disks if d["kind"] == "hdd"]
    rank = {s: i for i, s in enumerate(HDD_PRIORITY)}
    return sorted(hdds, key=lambda d: (rank.get(d["serial"], len(rank)), d["serial"]))


def rotation_index(day):
    """1-based count of rotation days from the 1st of the month up to day; 0 if day is not a rotation day."""
    if day.weekday() not in ROTATION_DAYS:
        return 0
    return sum(1 for n in range(1, day.day + 1) if dt.date(day.year, day.month, n).weekday() in ROTATION_DAYS)


def rotation_days_in_month(day):
    length = calendar.monthrange(day.year, day.month)[1]
    return sum(1 for n in range(1, length + 1) if dt.date(day.year, day.month, n).weekday() in ROTATION_DAYS)


def ssd_day(n_hdds):
    """Rotation day of the SSD/NVMe long tests, or None."""
    if SSD_LONG_DAY == "never":
        return None
    return n_hdds + 1 if SSD_LONG_DAY == "after_hdds" else SSD_LONG_DAY


def last_long_day(n_hdds):
    return max(n_hdds, ssd_day(n_hdds) or 0)


def in_progress(dev, j=None):
    j = j or smart(dev, "-a")
    if "ata_smart_data" in j:
        st = j["ata_smart_data"].get("self_test", {}).get("status", {})
        return "remaining_percent" in st
    if "nvme_self_test_log" in j:
        return j["nvme_self_test_log"].get("current_self_test_operation", {}).get("value", 0) != 0
    res = j.get("scsi_self_test_0", {}).get("result", {})
    return res.get("value") == 15  # SCSI: self-test in progress


def start(disk, kind):
    if in_progress(disk["dev"]):
        log(f"{disk['dev']} {disk['serial']}: test already running, {kind} skipped")
        return
    if DRY:
        log(f"(dry) would start {kind} on {disk['dev']} {disk['serial']}")
        return
    r = subprocess.run([SMARTCTL, "-t", kind, f"/dev/{disk['dev']}"], capture_output=True, text=True, check=False)
    ok = r.returncode & 0b11 == 0  # bits 0-1: command line / device open errors
    log(
        f"{disk['dev']} {disk['serial']}: {kind} test {'started' if ok else 'FAILED to start'}"
        + ("" if ok else f" rc={r.returncode} {r.stdout.strip()[-200:]}")
    )
    if not ok:
        telegram(msg("start_failed", kind=kind, label=label(disk)))


def cmd_short(disks):
    for d in disks:
        start(d, "short")


def cmd_daily(disks, today):
    n = rotation_index(today)
    if n == 0:
        log("not a rotation day: nothing to do")
        return
    hdds = hdd_order(disks)
    started = False
    if n <= len(hdds):
        start(hdds[n - 1], "long")
        started = True
    if n == ssd_day(len(hdds)):
        for d in disks:
            if d["kind"] != "hdd":
                start(d, "long")
                started = True
    if not started:
        log(f"rotation day {n}: no long test scheduled")
    days = rotation_days_in_month(today)
    if n == days and len(hdds) > days:
        missed = hdds[days:]
        telegram(msg("not_reached", count=len(missed), days=days, disks=", ".join(label(d) for d in missed)))


def latest_results(dev, j):
    """Return list of (signature, type_string, result_string, verdict) newest first.
    verdict: ok / aborted / failed / running."""
    rows = []
    if "ata_smart_self_test_log" in j:
        for e in j["ata_smart_self_test_log"].get("standard", {}).get("table", []):
            s = e["status"]["string"]
            v = e["status"]["value"]
            if v >> 4 == 15:
                verdict = "running"
            elif e["status"].get("passed"):
                verdict = "ok"
            elif v >> 4 in (1, 2):  # aborted by host / interrupted by reset
                verdict = "aborted"
            else:
                verdict = "failed"
            rows.append((f"{e['type']['string']}|{s}|{e.get('lifetime_hours')}", e["type"]["string"], s, verdict))
    elif "nvme_self_test_log" in j:
        for e in j["nvme_self_test_log"].get("table", []):
            v = e["self_test_result"]["value"]
            verdict = (
                "ok" if v == 0 else "aborted" if v in (1, 2, 3, 4, 8, 9) else "failed" if v in (5, 6, 7) else "unknown"
            )
            typ = e["self_test_code"]["string"]
            rows.append((f"{typ}|{v}|{e.get('power_on_hours')}", typ, e["self_test_result"]["string"], verdict))
    else:
        for i in range(20):
            e = j.get(f"scsi_self_test_{i}")
            if not e:
                break
            v = e["result"]["value"]
            verdict = "ok" if v == 0 else "running" if v == 15 else "aborted" if v in (1, 2) else "failed"
            hours = e.get("power_on_time", {}).get("hours")
            rows.append((f"{e['code']['string']}|{v}|{hours}", e["code"]["string"], e["result"]["string"], verdict))
    return rows


def counters(j):
    """Defect counters that should never grow."""
    c = {}
    if "scsi_grown_defect_list" in j:
        c["grown_defects"] = j["scsi_grown_defect_list"]
    err = j.get("scsi_error_counter_log", {}).get("read", {})
    if "total_uncorrected_errors" in err:
        c["read_uncorrected"] = err["total_uncorrected_errors"]
    for a in j.get("ata_smart_attributes", {}).get("table", []):
        if a["id"] in (5, 197, 198):
            c[f"ata_{a['id']}"] = a["raw"]["value"]
    nv = j.get("nvme_smart_health_information_log", {})
    if "media_errors" in nv:
        c["media_errors"] = nv["media_errors"]
    return c


def cmd_check(disks, today, now=None):
    now = now or dt.datetime.now()
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    first_run = not state
    alerts = []
    summary = []
    for d in disks:
        j = smart(d["dev"], "-a")
        if not j:
            alerts.append(msg("no_answer", label=label(d)))
            continue
        s = state.setdefault(d["serial"], {"seen": [], "counters": {}, "health_ok": True})

        healthy = j.get("smart_status", {}).get("passed", True)
        if not healthy and s.get("health_ok", True):
            alerts.append(msg("health_failed", label=label(d)))
        s["health_ok"] = healthy

        rows = latest_results(d["dev"], j)
        for sig, typ, res, verdict in rows:
            if sig in s["seen"] or verdict == "running":
                continue
            if not first_run:
                if verdict == "failed":
                    alerts.append(msg("test_failed", label=label(d), type=typ, result=res))
                elif verdict == "aborted":
                    alerts.append(msg("test_aborted", label=label(d), type=typ, result=res))
            s["seen"].append(sig)
        s["seen"] = s["seen"][-40:]

        for k, v in counters(j).items():
            old = s["counters"].get(k)
            if old is not None and v > old:
                alerts.append(msg("counter_grew", label=label(d), counter=k, old=old, new=v))
            s["counters"][k] = v

        long_rows = [r for r in rows if r[3] != "running" and any(w in r[1].lower() for w in ("long", "extended"))]
        last = long_rows[0][3] if long_rows else msg("no_long")
        summary.append(f"{d['dev']} {d['kind']} {d['serial']}: {last}")

    for a in alerts:
        log(f"ALERT {a}")
    if alerts:
        telegram(msg("alerts_title") + "\n" + "\n".join(alerts))

    # Monthly summary in the evening of the day the last long tests ran.
    month_key = f"{today:%Y-%m}"
    if (
        rotation_index(today) == last_long_day(len(hdd_order(disks)))
        and now.hour >= SUMMARY_HOUR
        and state.get("_summary_sent") != month_key
    ):
        telegram(msg("summary_title", month=f"{today:%m/%Y}") + "\n" + "\n".join(summary))
        state["_summary_sent"] = month_key

    if first_run:
        log(f"first run: baseline saved for {len(disks)} disks, no alerts for old entries")
    if not DRY:
        STATE.write_text(json.dumps(state, indent=1))
    else:
        log("(dry) summary: " + "; ".join(summary))


def cmd_list(disks, today):
    hdds = hdd_order(disks)
    days = rotation_days_in_month(today)
    for i, d in enumerate(hdds, 1):
        print(f"HDD long on rotation day {i}: {d['dev']} {d['serial']} {d['model']}")
    sd = ssd_day(len(hdds))
    others = ", ".join(d["dev"] for d in disks if d["kind"] != "hdd") or "none"
    print(f"SSD/NVMe long on rotation day {sd}: {others}" if sd else f"SSD/NVMe long: never ({others})")
    rot = ", ".join(w for i, w in enumerate(WEEKDAYS) if i in ROTATION_DAYS)
    print(f"rotation days: {rot}; {days} this month; today {today} is rotation day #{rotation_index(today)}")
    if last_long_day(len(hdds)) > days:
        print(f"WARNING: this month has only {days} rotation days, some disks get no long test")


def main():
    if "--version" in sys.argv:
        print(__version__)
        return
    cmd = next((a for a in sys.argv[1:] if not a.startswith("--")), "")
    if cmd not in ("short", "daily", "check", "list"):
        sys.exit(__doc__)
    if PAUSE.exists() and cmd != "list":
        log(f"{cmd}: PAUSE present, skipped")
        return
    disks = discover()
    today = dt.date.today()
    if cmd == "list":
        cmd_list(disks, today)
        return
    log(f"=== {cmd} ({len(disks)} disks){' dry-run' if DRY else ''}")
    if cmd == "short":
        cmd_short(disks)
    elif cmd == "daily":
        cmd_daily(disks, today)
    else:
        cmd_check(disks, today)


if __name__ == "__main__":
    main()
