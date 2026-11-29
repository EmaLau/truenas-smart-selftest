#!/usr/bin/env python3
"""SMART self-test scheduler and checker for TrueNAS.

TrueNAS 25.10 removed SMART test scheduling from the UI and the middleware, so
this script is run by root cron jobs:

  short   e.g. every Wednesday 02:00   short test on every disk
  daily   e.g. every day 09:00         on the Nth rotation day of the month (Mon-Fri
                                       by default), a long test on the Nth HDD; on
                                       the day after the last HDD, long tests on all
                                       SSDs and NVMe drives; interrupted long tests
                                       are retried on a free rotation day
  check   e.g. 02:30 and 21:00         reads the results; alerts on failed or aborted
                                       tests, failing health, growing or too high
                                       defect counters, high temperature and disks
                                       without a recent long test; monthly summary
  list    -                            prints this month's rotation
  status  -                            prints a table with every disk (--json: the
                                       same data as JSON)
  install -                            creates the three cron jobs through the TrueNAS
                                       middleware (--disabled, --dry-run); uninstall
                                       removes them

Disks are discovered at every run and tracked by serial number, so a sdX rename
or a replaced disk needs no change.  Suspend everything with a PAUSE file next to
this script.  --dry-run prints what would happen without starting tests, sending
messages or writing state.

Settings are read from config.json next to the script (see config.example.json).
"""

import calendar
import datetime as dt
import json
import re
import shutil
import smtplib
import subprocess
import sys
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

__version__ = "1.2.1"

BASE = Path(__file__).resolve().parent
STATE = BASE / "state.json"
LOGDIR = BASE / "logs"
PAUSE = BASE / "PAUSE"
CONFIG = BASE / "config.json"

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
COUNTERS = ("grown_defects", "read_uncorrected", "ata_5", "ata_197", "ata_198", "media_errors")
COMMANDS = ("short", "daily", "check")
DEFAULT_SCHEDULE = {"short": "0 2 * * 3", "daily": "0 9 * * *", "check": "30 2,21 * * *"}
JOB_PREFIX = "truenas-smart-selftest: "
TESTED_VERSIONS = ("25.10",)  # TrueNAS versions this script has been run on (prefixes)
VERSION_FILE = Path("/etc/version")
# A test that smartctl started must show up in the self-test log within this time.
MISSING_AFTER = {"short": dt.timedelta(hours=24), "long": dt.timedelta(hours=48)}

MESSAGES = {
    "en": {
        "start_failed": "⚠️ SMART: could not start the {kind} test on {label}",
        "no_answer": "{label}: smartctl does not answer",
        "health_failed": "🔴 {label}: SMART health status FAILED",
        "test_failed": "🔴 {label}: {type} test FAILED ({result})",
        "test_aborted": "🟡 {label}: {type} test aborted ({result})",
        "retry_note": "it will be retried on the next free rotation day",
        "counter_grew": "🟠 {label}: {counter} grew from {old} to {new}",
        "over_threshold": "🔴 {label}: {counter} is {value}, above the threshold of {limit}",
        "too_hot": "🌡️ {label}: temperature {value}°C, above {limit}°C",
        "no_long_days": "⏰ {label}: no completed long test for {days} days",
        "no_long_never": "⏰ {label}: no completed long test in the self-test log",
        "alerts_title": "🧪 SMART tests:",
        "summary_title": "📋 SMART tests of {month} completed:",
        "no_long": "no long test",
        "ago": "{verdict}, {days} days ago",
        "today": "{verdict}, today",
        "yesterday": "{verdict}, yesterday",
        "not_reached": "⚠️ SMART: {count} HDD(s) got no long test this month, the rotation has only {days} days: {disks}",
        "missing": "❓ {label}: the {kind} test started on {date} never appeared in the self-test log",
        "summary_counts": "Last long test: {ok} ok, {bad} aborted or failed, {none} none",
        "summary_changes": "Counters changed this month:",
        "summary_no_changes": "No defect counter changed this month.",
    },
    "it": {
        "start_failed": "⚠️ SMART: impossibile avviare il test {kind} su {label}",
        "no_answer": "{label}: smartctl non risponde",
        "health_failed": "🔴 {label}: stato SMART FAILED",
        "test_failed": "🔴 {label}: test {type} FALLITO ({result})",
        "test_aborted": "🟡 {label}: test {type} interrotto ({result})",
        "retry_note": "verrà ripetuto nel prossimo giorno libero della rotazione",
        "counter_grew": "🟠 {label}: {counter} salito da {old} a {new}",
        "over_threshold": "🔴 {label}: {counter} vale {value}, sopra la soglia di {limit}",
        "too_hot": "🌡️ {label}: temperatura {value}°C, sopra {limit}°C",
        "no_long_days": "⏰ {label}: nessun long completato da {days} giorni",
        "no_long_never": "⏰ {label}: nessun long completato nel registro dei test",
        "alerts_title": "🧪 Test SMART:",
        "summary_title": "📋 Test SMART di {month} completati:",
        "no_long": "nessun long",
        "ago": "{verdict}, {days} giorni fa",
        "today": "{verdict}, oggi",
        "yesterday": "{verdict}, ieri",
        "not_reached": "⚠️ SMART: {count} HDD senza test lungo questo mese, la rotazione ha solo {days} giorni: {disks}",
        "missing": "❓ {label}: il test {kind} avviato il {date} non è mai comparso nel registro dei test",
        "summary_counts": "Ultimo long: {ok} ok, {bad} interrotti o falliti, {none} nessuno",
        "summary_changes": "Contatori cambiati nel mese:",
        "summary_no_changes": "Nessun contatore dei difetti è cambiato nel mese.",
    },
}


def _is_int(v, low, high=None):
    return isinstance(v, int) and not isinstance(v, bool) and v >= low and (high is None or v <= high)


def apply_config(cfg):
    """Validate config.json and set the module settings. Exits with a message on bad values."""
    global TELEGRAM_CONFIG, SMARTCTL, HDD_PRIORITY, LANG, ROTATION_DAYS, SSD_LONG_DAY, SUMMARY_HOUR
    global MAX_DAYS_WITHOUT_LONG, THRESHOLDS, MAX_TEMPERATURE, RETRY_INTERRUPTED, NOTIFY, STATUS_FILE, SCHEDULE
    global DEVICE_TYPES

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
    if SSD_LONG_DAY not in ("after_hdds", "never") and not _is_int(SSD_LONG_DAY, 1, 31):
        bad("ssd_long_day", '"after_hdds", "never" or a rotation day number (1 = first)')

    SUMMARY_HOUR = cfg.get("summary_hour", 20)
    if not _is_int(SUMMARY_HOUR, 0, 23):
        bad("summary_hour", "must be an hour from 0 to 23")

    MAX_DAYS_WITHOUT_LONG = cfg.get("max_days_without_long", 45)
    if not _is_int(MAX_DAYS_WITHOUT_LONG, 0):
        bad("max_days_without_long", "must be a number of days (0 = never alert)")

    THRESHOLDS = cfg.get("thresholds", {})
    if not isinstance(THRESHOLDS, dict):
        bad("thresholds", 'must be an object like {"grown_defects": 100}')
    for k, v in THRESHOLDS.items():
        if k not in COUNTERS:
            bad("thresholds", f"{k!r} is not one of {', '.join(COUNTERS)}")
        if not _is_int(v, 0):
            bad("thresholds", f"{k}: must be a number from 0 up")

    MAX_TEMPERATURE = cfg.get("max_temperature")
    if MAX_TEMPERATURE is not None and not _is_int(MAX_TEMPERATURE, 1, 150):
        bad("max_temperature", "must be degrees Celsius, or null")

    RETRY_INTERRUPTED = cfg.get("retry_interrupted", True)
    if not isinstance(RETRY_INTERRUPTED, bool):
        bad("retry_interrupted", "must be true or false")

    NOTIFY = cfg.get("notify", {})
    if not isinstance(NOTIFY, dict) or any(k not in ("ntfy", "webhook", "email") for k in NOTIFY):
        bad("notify", "may contain only ntfy, webhook and email")
    for k in ("ntfy", "webhook"):
        if k in NOTIFY and not str(NOTIFY[k].get("url", "")).startswith(("http://", "https://")):
            bad(f"notify.{k}", "needs an http(s) url")
    if "email" in NOTIFY:
        e = NOTIFY["email"]
        if not e.get("host") or not e.get("from") or not isinstance(e.get("to"), list) or not e["to"]:
            bad("notify.email", "needs host, from and a list of to addresses")

    # smartctl -d type for disks it cannot reach on its own (e.g. {"SERIAL": "sat"} behind a USB bridge),
    # by serial number as lsblk or smartctl shows it.
    DEVICE_TYPES = cfg.get("device_types", {})
    if not isinstance(DEVICE_TYPES, dict):
        bad("device_types", 'must be an object like {"SERIAL": "sat"}')
    for k, v in DEVICE_TYPES.items():
        if not isinstance(v, str) or not re.fullmatch(r"[a-z0-9][a-z0-9,+_-]*", v):
            bad("device_types", f'{k}: must be a smartctl -d type like "sat" or "usbjmicron"')

    STATUS_FILE = Path(cfg["status_file"]) if cfg.get("status_file") else None

    sched = cfg.get("schedule", {})
    if not isinstance(sched, dict) or any(k not in COMMANDS for k in sched):
        bad("schedule", f"may contain only {', '.join(COMMANDS)}")
    SCHEDULE = {**DEFAULT_SCHEDULE, **sched}
    for k, v in SCHEDULE.items():
        if not isinstance(v, str) or len(v.split()) != 5:
            bad(f"schedule.{k}", f"must be a cron schedule with 5 fields, like {DEFAULT_SCHEDULE[k]!r}")


def load_config():
    try:
        return json.loads(CONFIG.read_text())
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        sys.exit(f"config.json: {e}")


apply_config(load_config())
DRY = "--dry-run" in sys.argv
AS_JSON = "--json" in sys.argv


def msg(key, **kw):
    return MESSAGES[LANG][key].format(**kw)


def log(text):
    line = f"{dt.datetime.now():%Y-%m-%dT%H:%M:%S} {text}"
    print(line)
    if not DRY:
        LOGDIR.mkdir(exist_ok=True)
        with open(LOGDIR / f"smart-{dt.date.today():%Y%m}.log", "a") as f:
            f.write(line + "\n")


# --- notifications ----------------------------------------------------------


def post(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=20).read()


def send_telegram(text):
    d = json.loads(TELEGRAM_CONFIG.read_text())
    token = d["bot_token"].strip()
    for chat in d["allowed_chat_ids"]:
        data = urllib.parse.urlencode({"chat_id": str(chat), "text": text[:4000]}).encode()
        post(f"https://api.telegram.org/bot{token}/sendMessage", data, {})


def send_ntfy(text):
    c = NOTIFY["ntfy"]
    headers = {"Title": "SMART", "Tags": "floppy_disk"}
    if c.get("token"):
        headers["Authorization"] = f"Bearer {c['token']}"
    post(c["url"], text.encode(), headers)


def send_webhook(text):
    c = NOTIFY["webhook"]
    post(c["url"], json.dumps({c.get("field", "text"): text}).encode(), {"Content-Type": "application/json"})


def send_email(text):
    c = NOTIFY["email"]
    m = EmailMessage()
    m["Subject"] = text.splitlines()[0]
    m["From"] = c["from"]
    m["To"] = ", ".join(c["to"])
    m.set_content(text)
    with smtplib.SMTP(c["host"], c.get("port", 587), timeout=20) as s:
        if c.get("starttls", True):
            s.starttls()
        if c.get("username"):
            s.login(c["username"], Path(c["password_file"]).read_text().strip())
        s.send_message(m)


def notify(text):
    """Send text to every configured channel. A failing channel never stops the run."""
    if DRY:
        log(f"NOTIFY (dry): {text}")
        return
    channels = [
        (n, f) for n, f in (("ntfy", send_ntfy), ("webhook", send_webhook), ("email", send_email)) if n in NOTIFY
    ]
    if TELEGRAM_CONFIG is not None:
        channels.insert(0, ("telegram", send_telegram))
    if not channels:
        log(f"ALERT (no notification channel configured): {text}")
        return
    for name, send in channels:
        try:
            send(text)
            log(f"{name.upper()}: {text.splitlines()[0]}")
        except (OSError, ValueError, KeyError, TypeError, smtplib.SMTPException) as e:
            log(f"{name.upper()} FAILED: {e!r}")


# --- disks and smartctl -----------------------------------------------------


DEV_TYPE = {}  # dev -> smartctl -d type, filled by discover() from device_types


def smartctl_args(dev, *args):
    dtype = DEV_TYPE.get(dev)
    return [SMARTCTL, *args, *(["-d", dtype] if dtype else []), f"/dev/{dev}"]


def smart(dev, *args):
    r = subprocess.run(smartctl_args(dev, "-j", *args), capture_output=True, text=True, check=False)
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return {}


def discover():
    """Return [{dev, serial, kind, model}] with kind in hdd/ssd/nvme."""
    out = subprocess.run(
        ["lsblk", "-dn", "-P", "-o", "NAME,TYPE,ROTA,SERIAL"], capture_output=True, text=True, check=False
    ).stdout
    disks = []
    DEV_TYPE.clear()
    for line in out.splitlines():
        f = dict(re.findall(r'(\w+)="([^"]*)"', line))
        name, typ, rota = f.get("NAME", ""), f.get("TYPE", ""), f.get("ROTA", "")
        if typ != "disk" or name.startswith(("zd", "loop", "sr")):
            continue
        # A USB bridge may hide the serial from smartctl until it gets the right -d type: try lsblk's first.
        if f.get("SERIAL", "").strip() in DEVICE_TYPES:
            DEV_TYPE[name] = DEVICE_TYPES[f["SERIAL"].strip()]
        info = smart(name, "-i")
        serial = info.get("serial_number")
        if not serial:
            continue
        if name not in DEV_TYPE and serial in DEVICE_TYPES:
            DEV_TYPE[name] = DEVICE_TYPES[serial]
        kind = "nvme" if name.startswith("nvme") else ("hdd" if rota == "1" else "ssd")
        model = info.get("model_name") or info.get("scsi_model_name") or ""
        disks.append({"dev": name, "serial": serial, "kind": kind, "model": model})
    return disks


def label(disk):
    return f"{disk['dev']} ({disk['serial']})"


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def write_atomic(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def save_state(state):
    if not DRY:
        write_atomic(STATE, json.dumps(state, indent=1))


def disk_state(state, serial):
    return state.setdefault(serial, {"seen": [], "counters": {}, "health_ok": True})


# --- rotation ---------------------------------------------------------------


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


def rotation_date(year, month, n):
    """Date of the nth rotation day of a month, or None if the month is too short."""
    for d in range(1, calendar.monthrange(year, month)[1] + 1):
        day = dt.date(year, month, d)
        if rotation_index(day) == n:
            return day
    return None


def next_rotation_date(today, n):
    """The nth rotation day of this month if still to come (today included), else of next month."""
    day = rotation_date(today.year, today.month, n)
    if day and day >= today:
        return day
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return rotation_date(year, month, n)


def ssd_day(n_hdds):
    """Rotation day of the SSD/NVMe long tests, or None."""
    if SSD_LONG_DAY == "never":
        return None
    return n_hdds + 1 if SSD_LONG_DAY == "after_hdds" else SSD_LONG_DAY


def last_long_day(n_hdds):
    return max(n_hdds, ssd_day(n_hdds) or 0)


def scheduled_long_day(disk, disks):
    """Rotation day of this disk's monthly long test, or None."""
    if disk["kind"] != "hdd":
        return ssd_day(len(hdd_order(disks)))
    serials = [d["serial"] for d in hdd_order(disks)]
    return serials.index(disk["serial"]) + 1


# --- self-test logs ---------------------------------------------------------


def in_progress(dev, j=None):
    j = j or smart(dev, "-a")
    if "ata_smart_data" in j:
        st = j["ata_smart_data"].get("self_test", {}).get("status", {})
        return "remaining_percent" in st
    if "nvme_self_test_log" in j:
        return j["nvme_self_test_log"].get("current_self_test_operation", {}).get("value", 0) != 0
    res = j.get("scsi_self_test_0", {}).get("result", {})
    return res.get("value") == 15  # SCSI: self-test in progress


def entries(j):
    """Self-test log entries, newest first: dicts with sig, type, result, verdict, hours, kind.
    verdict: ok / aborted / failed / running / unknown; kind: short / long / other."""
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
            hours = e.get("lifetime_hours")
            rows.append((f"{e['type']['string']}|{s}|{hours}", e["type"]["string"], s, verdict, hours))
    elif "nvme_self_test_log" in j:
        for e in j["nvme_self_test_log"].get("table", []):
            v = e["self_test_result"]["value"]
            verdict = (
                "ok" if v == 0 else "aborted" if v in (1, 2, 3, 4, 8, 9) else "failed" if v in (5, 6, 7) else "unknown"
            )
            typ = e["self_test_code"]["string"]
            hours = e.get("power_on_hours")
            rows.append((f"{typ}|{v}|{hours}", typ, e["self_test_result"]["string"], verdict, hours))
    else:
        for i in range(20):
            e = j.get(f"scsi_self_test_{i}")
            if not e:
                break
            v = e["result"]["value"]
            verdict = "ok" if v == 0 else "running" if v == 15 else "aborted" if v in (1, 2) else "failed"
            hours = e.get("power_on_time", {}).get("hours")
            rows.append(
                (f"{e['code']['string']}|{v}|{hours}", e["code"]["string"], e["result"]["string"], verdict, hours)
            )
    out = []
    for sig, typ, res, verdict, hours in rows:
        low = typ.lower()
        kind = "long" if ("long" in low or "extended" in low) else "short" if "short" in low else "other"
        out.append({"sig": sig, "type": typ, "result": res, "verdict": verdict, "hours": hours, "kind": kind})
    return out


def latest_results(dev, j):
    """Return list of (signature, type_string, result_string, verdict) newest first."""
    return [(e["sig"], e["type"], e["result"], e["verdict"]) for e in entries(j)]


def power_on_hours(j):
    return j.get("power_on_time", {}).get("hours", j.get("nvme_smart_health_information_log", {}).get("power_on_hours"))


def hours_ago(j, hours):
    """Power-on hours since a self-test log entry; None if unknown."""
    now = power_on_hours(j)
    if now is None or hours is None:
        return None
    if "ata_smart_self_test_log" in j:  # ATA logs keep only the low 16 bits of the hours
        return (now - hours) % 65536
    return now - hours if now >= hours else None


def last_test(j, kind, verdict=None):
    """(entry, hours_ago) of the newest finished test of this kind (and verdict), or (None, None)."""
    for e in entries(j):
        if e["kind"] == kind and e["verdict"] != "running" and (verdict is None or e["verdict"] == verdict):
            return e, hours_ago(j, e["hours"])
    return None, None


def describe(j, kind):
    e, ago = last_test(j, kind)
    if e is None:
        return msg("no_long") if kind == "long" else "-"
    if ago is None:
        return e["verdict"]
    if ago < 48:
        return msg("today" if ago < 24 else "yesterday", verdict=e["verdict"])
    return msg("ago", verdict=e["verdict"], days=ago // 24)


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


def temperature(j):
    return j.get("temperature", {}).get("current")


# --- commands ---------------------------------------------------------------


def start(disk, kind, state=None):
    """Start a test; True if it was started (or would be, in dry-run).
    With state, remember it, so that check can tell if it never reaches the self-test log."""
    j = smart(disk["dev"], "-a")
    if in_progress(disk["dev"], j):
        log(f"{disk['dev']} {disk['serial']}: test already running, {kind} skipped")
        return False
    if DRY:
        log(f"(dry) would start {kind} on {disk['dev']} {disk['serial']}")
        return True
    r = subprocess.run(smartctl_args(disk["dev"], "-t", kind), capture_output=True, text=True, check=False)
    ok = r.returncode & 0b11 == 0  # bits 0-1: command line / device open errors
    log(
        f"{disk['dev']} {disk['serial']}: {kind} test {'started' if ok else 'FAILED to start'}"
        + ("" if ok else f" rc={r.returncode} {r.stdout.strip()[-200:]}")
    )
    if not ok:
        notify(msg("start_failed", kind=kind, label=label(disk)))
    elif state is not None and power_on_hours(j) is not None:
        pending = disk_state(state, disk["serial"]).setdefault("pending", [])
        pending.append(
            {"kind": kind, "started": dt.datetime.now().isoformat(timespec="seconds"), "hours": power_on_hours(j)}
        )
    return ok


def cmd_short(disks):
    state = load_state()
    for d in disks:
        start(d, "short", state)
    save_state(state)


def cmd_daily(disks, today):
    n = rotation_index(today)
    if n == 0:
        log("not a rotation day: nothing to do")
        return
    hdds = hdd_order(disks)
    state = load_state()
    started = False
    if n <= len(hdds):
        started = start(hdds[n - 1], "long", state) or started
    if n == ssd_day(len(hdds)):
        for d in disks:
            if d["kind"] != "hdd":
                started = start(d, "long", state) or started
    if n > len(hdds):
        started = retry_interrupted(disks, today, state, skip_ssds=n == ssd_day(len(hdds))) or started
    save_state(state)
    if not started:
        log(f"rotation day {n}: no long test scheduled")
    days = rotation_days_in_month(today)
    if n == days and len(hdds) > days:
        missed = hdds[days:]
        notify(msg("not_reached", count=len(missed), days=days, disks=", ".join(label(d) for d in missed)))


def retry_interrupted(disks, today, state, skip_ssds=False):
    """Restart long tests that check marked as interrupted this month: at most one HDD a day."""
    month = f"{today:%Y-%m}"
    started = hdd_done = False
    for d in hdd_order(disks) + [d for d in disks if d["kind"] != "hdd"]:
        s = state.get(d["serial"], {})
        if s.get("retry") != month or (d["kind"] == "hdd" and hdd_done) or (d["kind"] != "hdd" and skip_ssds):
            continue
        log(f"{d['dev']} {d['serial']}: retrying the interrupted long test")
        if start(d, "long", state):
            started = True
            hdd_done = hdd_done or d["kind"] == "hdd"
            s.pop("retry", None)
            s["retried"] = month
    return started


def condition(s, key, active, alerts, text):
    """Alert once when a condition starts; forget it when it ends."""
    flags = s.setdefault("alerted", {})
    if active and not flags.get(key):
        alerts.append(text)
        flags[key] = True
    elif not active:
        flags.pop(key, None)


def check_pending(d, j, s, now, alerts):
    """Tests that smartctl started: drop those that reached the log, alert on those that never did."""
    still = []
    for p in s.get("pending", []):
        now_hours = power_on_hours(j)
        since = now_hours - p["hours"] if now_hours is not None else None
        logged = since is not None and any(
            e["kind"] == p["kind"] and (ago := hours_ago(j, e["hours"])) is not None and ago <= since
            for e in entries(j)
        )
        if logged:
            continue
        started = dt.datetime.fromisoformat(p["started"])
        if in_progress(d["dev"], j) or now - started <= MISSING_AFTER.get(p["kind"], MISSING_AFTER["long"]):
            still.append(p)
        else:
            alerts.append(msg("missing", label=label(d), kind=p["kind"], date=f"{started:%Y-%m-%d %H:%M}"))
    if still:
        s["pending"] = still
    else:
        s.pop("pending", None)


def summary_line(d, j, s):
    parts = [f"{d['dev']} {d['kind']} {d['serial']}: {describe(j, 'long')}"]
    if temperature(j) is not None:
        parts.append(f"{temperature(j)}°C")
    if power_on_hours(j) is not None:
        parts.append(f"{power_on_hours(j)} h")
    return " · ".join(parts)


def month_changes(d, s):
    base = s.get("month_start", {}).get("counters", {})
    return [f"{label(d)}: {k} {base[k]} → {v}" for k, v in s["counters"].items() if k in base and v != base[k]]


def cmd_check(disks, today, now=None):
    now = now or dt.datetime.now()
    state = load_state()
    month = f"{today:%Y-%m}"
    alerts = []
    summary = []
    changes = []
    counts = {"ok": 0, "bad": 0, "none": 0}
    records = []
    new_disks = 0
    for d in disks:
        j = smart(d["dev"], "-a")
        if not j:
            alerts.append(msg("no_answer", label=label(d)))
            records.append(disk_record(d, {}, disks, today, {}))
            continue
        s = disk_state(state, d["serial"])
        # A disk seen for the first time only gets a baseline: its old log entries never alert.
        first_run = not s["seen"] and not s["counters"]
        new_disks += first_run

        healthy = j.get("smart_status", {}).get("passed", True)
        if not healthy and s.get("health_ok", True):
            alerts.append(msg("health_failed", label=label(d)))
        s["health_ok"] = healthy

        for e in entries(j):
            if e["sig"] in s["seen"] or e["verdict"] == "running":
                continue
            if not first_run:
                if e["verdict"] == "failed":
                    alerts.append(msg("test_failed", label=label(d), type=e["type"], result=e["result"]))
                elif e["verdict"] == "aborted":
                    text = msg("test_aborted", label=label(d), type=e["type"], result=e["result"])
                    if e["kind"] == "long" and RETRY_INTERRUPTED and s.get("retried") != month:
                        s["retry"] = month
                        text += f": {msg('retry_note')}"
                    alerts.append(text)
            s["seen"].append(e["sig"])
        s["seen"] = s["seen"][-40:]

        check_pending(d, j, s, now, alerts)

        if s.get("month_start", {}).get("month") != month:
            s["month_start"] = {"month": month, "counters": counters(j)}
        for k, v in counters(j).items():
            old = s["counters"].get(k)
            if old is not None and v > old:
                alerts.append(msg("counter_grew", label=label(d), counter=k, old=old, new=v))
            s["counters"][k] = v
            if k in THRESHOLDS:
                text = msg("over_threshold", label=label(d), counter=k, value=v, limit=THRESHOLDS[k])
                condition(s, f"threshold:{k}", v > THRESHOLDS[k], alerts, text)

        temp = temperature(j)
        if MAX_TEMPERATURE is not None and temp is not None:
            text = msg("too_hot", label=label(d), value=temp, limit=MAX_TEMPERATURE)
            condition(s, "temperature", temp > MAX_TEMPERATURE, alerts, text)

        if MAX_DAYS_WITHOUT_LONG and scheduled_long_day(d, disks) is not None:
            e, ago = last_test(j, "long", "ok")
            age = ago if e else power_on_hours(j)  # never completed: as old as the disk
            late = age is not None and age > MAX_DAYS_WITHOUT_LONG * 24
            text = msg("no_long_days", label=label(d), days=age // 24) if e else msg("no_long_never", label=label(d))
            condition(s, "no_long", late, alerts, text)

        summary.append(summary_line(d, j, s))
        changes += month_changes(d, s)
        e, _ = last_test(j, "long")
        counts["none" if e is None else "ok" if e["verdict"] == "ok" else "bad"] += 1
        records.append(disk_record(d, j, disks, today, s))

    for a in alerts:
        log(f"ALERT {a}")
    if alerts:
        notify(msg("alerts_title") + "\n" + "\n".join(alerts))

    # Monthly summary in the evening of the day the last long tests ran.
    if (
        rotation_index(today) == last_long_day(len(hdd_order(disks)))
        and now.hour >= SUMMARY_HOUR
        and state.get("_summary_sent") != month
    ):
        report = [msg("summary_title", month=f"{today:%m/%Y}"), msg("summary_counts", **counts), *summary]
        report += [msg("summary_changes"), *changes] if changes else [msg("summary_no_changes")]
        notify("\n".join(report))
        state["_summary_sent"] = month

    if new_disks:
        log(f"baseline saved for {new_disks} new disk(s), no alerts for their old log entries")
    save_state(state)
    if STATUS_FILE and not DRY:
        write_atomic(STATUS_FILE, json.dumps(status_document(records, today, now), indent=1, ensure_ascii=False) + "\n")
    if DRY:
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


def test_record(j, kind):
    e, ago = last_test(j, kind)
    if e is None:
        return None
    return {"type": e["type"], "result": e["result"], "verdict": e["verdict"], "hours_ago": ago}


def disk_record(d, j, disks, today, s):
    """One disk in the JSON status (see docs/status.schema.json)."""
    rec = {"dev": d["dev"], "serial": d["serial"], "kind": d["kind"], "model": d["model"], "answered": bool(j)}
    if not j:
        return rec
    n = scheduled_long_day(d, disks)
    nxt = next_rotation_date(today, n) if n else None
    ok_long, ok_ago = last_test(j, "long", "ok")
    rec.update(
        {
            "health_ok": j.get("smart_status", {}).get("passed", True),
            "testing": in_progress(d["dev"], j),
            "temperature": temperature(j),
            "power_on_hours": power_on_hours(j),
            "last_short": test_record(j, "short"),
            "last_long": test_record(j, "long"),
            "last_good_long_hours_ago": ok_ago if ok_long else None,
            "next_long": nxt.isoformat() if nxt else None,
            "counters": counters(j),
            "active_alerts": sorted(k for k, v in s.get("alerted", {}).items() if v),
        }
    )
    return rec


def status_document(records, today, now):
    return {
        "schema_version": 1,
        "tool": "truenas-smart-selftest",
        "version": __version__,
        "generated": now.isoformat(timespec="seconds"),
        "rotation": {
            "weekdays": [w for i, w in enumerate(WEEKDAYS) if i in ROTATION_DAYS],
            "days_this_month": rotation_days_in_month(today),
            "today": rotation_index(today),
        },
        "ok": all(r["answered"] and r["health_ok"] and not r["active_alerts"] for r in records),
        "disks": records,
    }


def cmd_status(disks, today):
    if AS_JSON:
        state = load_state()
        ordered = hdd_order(disks) + [d for d in disks if d["kind"] != "hdd"]
        records = [disk_record(d, smart(d["dev"], "-a"), disks, today, state.get(d["serial"], {})) for d in ordered]
        print(json.dumps(status_document(records, today, dt.datetime.now()), indent=1, ensure_ascii=False))
        return
    table_status(disks, today)


def table_status(disks, today):
    """A table with every disk: health, last tests with their age, temperature, counters, next long test."""
    rows = [("DEV", "KIND", "SERIAL", "HEALTH", "TEMP", "LAST SHORT", "LAST LONG", "NEXT LONG", "COUNTERS")]
    for d in hdd_order(disks) + [d for d in disks if d["kind"] != "hdd"]:
        j = smart(d["dev"], "-a")
        if not j:
            rows.append((d["dev"], d["kind"], d["serial"], "no answer", "", "", "", "", ""))
            continue
        health = "ok" if j.get("smart_status", {}).get("passed", True) else "FAILED"
        if in_progress(d["dev"], j):
            health += ", testing"
        temp = temperature(j)
        n = scheduled_long_day(d, disks)
        nxt = next_rotation_date(today, n) if n else None
        cnt = " ".join(f"{k}={v}" for k, v in counters(j).items())
        rows.append(
            (
                d["dev"],
                d["kind"],
                d["serial"],
                health,
                f"{temp}°C" if temp is not None else "",
                describe(j, "short"),
                describe(j, "long"),
                str(nxt) if nxt else "never",
                cnt,
            )
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


def midclt(*args):
    r = subprocess.run(["midclt", "call", *args], capture_output=True, text=True, check=True)
    return json.loads(r.stdout) if r.stdout.strip() else None


def _norm(field):
    return str(int(field)) if field.isdigit() else field


def cmd_install(uninstall=False, enabled=True):
    """Create, update or remove the three cron jobs through the middleware, like System → Advanced does.
    Jobs are recognised by their description, so running it again updates them instead of adding copies."""
    if not shutil.which("midclt"):
        sys.exit("install: midclt not found: run this on TrueNAS, as root")
    version = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else ""
    if version and not version.startswith(TESTED_VERSIONS):
        print(f"WARNING: TrueNAS {version} has not been tested (tested: {', '.join(TESTED_VERSIONS)})")
    if not str(BASE).startswith("/mnt/"):
        print(
            f"WARNING: {BASE} is not under /mnt: keep the script on a data pool, the boot pool is replaced on updates"
        )
    existing = midclt("cronjob.query") or []
    changed = 0

    def call(*args):
        print(f"  midclt call {args[0]}" + (" ..." if len(args) > 1 else ""))
        if not DRY:
            midclt(*args)

    for cmd in COMMANDS:
        tag = JOB_PREFIX + cmd
        found = [e for e in existing if e.get("description") == tag]
        if uninstall:
            for e in found:
                print(f"remove job {e['id']} ({tag})")
                call("cronjob.delete", str(e["id"]))
                changed += 1
            continue
        minute, hour, dom, month, dow = SCHEDULE[cmd].split()
        body = {
            "description": tag,
            "command": f"{sys.executable} {BASE / 'smart_selftest.py'} {cmd}",
            "user": "root",
            "enabled": enabled,
            "stdout": True,  # hide normal output: it is in the log
            "stderr": False,  # mail errors
            "schedule": {"minute": minute, "hour": hour, "dom": dom, "month": month, "dow": dow},
        }
        for e in existing:
            command = e.get("command") or ""
            if e.get("description") != tag and "smart_selftest.py" in command and re.search(rf"\b{cmd}\b", command):
                if e.get("enabled") is False:
                    print(
                        f"note: job {e['id']} ('{e.get('description')}') also runs '{cmd}' but is disabled, "
                        "so it never runs: delete it when you like"
                    )
                    continue
                print(
                    f"WARNING: job {e['id']} ('{e.get('description')}') also runs '{cmd}': remove it in "
                    "System → Advanced Settings → Cron Jobs, or the command runs twice"
                )
        if found:
            old = found[0]
            same = all(old.get(k) == v for k, v in body.items() if k != "schedule") and all(
                _norm(str(old.get("schedule", {}).get(k, ""))) == _norm(v) for k, v in body["schedule"].items()
            )
            if same:
                print(f"ok     job {old['id']} ({tag})")
                continue
            print(f"update job {old['id']} ({tag}): {SCHEDULE[cmd]}  {body['command']}")
            call("cronjob.update", str(old["id"]), json.dumps(body))
        else:
            print(f"create job ({tag}): {SCHEDULE[cmd]}  {body['command']}")
            call("cronjob.create", json.dumps(body))
        changed += 1
    note = ", jobs created disabled" if changed and not (enabled or uninstall) else ""
    print(("dry run: nothing changed" if DRY else f"{changed} change(s)") + note)


def main():
    if "--version" in sys.argv:
        print(__version__)
        return
    cmd = next((a for a in sys.argv[1:] if not a.startswith("--")), "")
    if cmd not in ("short", "daily", "check", "list", "status", "install", "uninstall"):
        sys.exit(__doc__)
    if cmd in ("install", "uninstall"):
        cmd_install(uninstall=cmd == "uninstall", enabled="--disabled" not in sys.argv)
        return
    if PAUSE.exists() and cmd not in ("list", "status"):
        log(f"{cmd}: PAUSE present, skipped")
        return
    disks = discover()
    today = dt.date.today()
    if cmd in ("list", "status"):
        (cmd_list if cmd == "list" else cmd_status)(disks, today)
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
