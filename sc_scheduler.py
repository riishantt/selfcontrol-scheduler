#!/usr/bin/env python3
"""
SelfControl Scheduler — chains SelfControl blocks so different sites can be
blocked on different schedules, even though SelfControl only supports one
block at a time.

How it works ("block chaining"):
  * schedule.json holds rules: sites + days + start/end time.
  * Every tick (launchd runs us every 10 min as root) we:
      0. If state/PAUSED exists (via `pause` command) -> do nothing.
      1. If a SelfControl block is already running -> do nothing.
      2. Compute the set of sites that should be blocked *right now*.
      3. Find the next moment that set changes (a rule starting/ending).
      4. Start ONE SelfControl block with the union of those sites, ending
         exactly at that boundary. When it expires, the next tick starts the
         next segment.

Commands:
  tick        one scheduler pass (what launchd calls)      [needs root to start blocks]
  status      show current block + what the schedule wants right now
  plan        print the next 24h of segments the scheduler would create
  check       validate schedule.json
  pause       stop the scheduler from starting NEW blocks (a running block still finishes)
  resume      re-enable the scheduler
  run-for MIN resume for MIN minutes only, then auto-pause again; blocks never run past
              that window. Ticks immediately (needs root to start the first block)
Flags:
  --schedule PATH   use a different schedule file
  --dry-run         never call selfcontrol-cli start; just say what would happen
"""

import argparse
import datetime as dt
import json
import os
import plistlib
import subprocess
import sys
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SCHEDULE = os.path.join(HERE, "schedule.json")
STATE_DIR = os.path.join(HERE, "state")
LOG_DIR = os.path.join(HERE, "logs")
LOG_FILE = os.path.join(LOG_DIR, "scheduler.log")
BLOCKLIST_FILE = os.path.join(STATE_DIR, "current.selfcontrol")
PAUSE_FILE = os.path.join(STATE_DIR, "PAUSED")
RUN_UNTIL_FILE = os.path.join(STATE_DIR, "RUN_UNTIL")

SC_CLI = "/Applications/SelfControl.app/Contents/MacOS/selfcontrol-cli"
SC_SETTINGS_GLOB = "/usr/local/etc/.*.plist"

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_ALIASES = {
    "all": list(range(7)),
    "everyday": list(range(7)),
    "daily": list(range(7)),
    "weekdays": [0, 1, 2, 3, 4],
    "weekends": [5, 6],
}
# Don't bother starting a segment shorter than this; the next tick will handle it.
MIN_SEGMENT_SECS = 15


# ----------------------------------------------------------------------------
# logging
# ----------------------------------------------------------------------------
def log(msg):
    line = f"[{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG_FILE, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ----------------------------------------------------------------------------
# schedule parsing
# ----------------------------------------------------------------------------
class Rule:
    def __init__(self, raw, idx):
        self.name = raw.get("name", f"rule {idx + 1}")
        sites = raw.get("sites")
        if not isinstance(sites, list) or not sites or not all(isinstance(s, str) and s.strip() for s in sites):
            raise ValueError(f"{self.name}: 'sites' must be a non-empty list of strings")
        self.sites = [s.strip().lower() for s in sites]
        self.days = parse_days(raw.get("days", "all"), self.name)
        if raw.get("all_day"):
            self.start, self.end = 0, 1440
        else:
            self.start = parse_time(raw.get("start"), self.name, "start")
            self.end = parse_time(raw.get("end"), self.name, "end")
        if self.start == self.end:
            raise ValueError(f"{self.name}: start and end are identical")

    def active_at(self, when):
        """True if this rule wants its sites blocked at datetime `when` (local)."""
        t = when.hour * 60 + when.minute
        wd = when.weekday()
        if self.start < self.end:
            return wd in self.days and self.start <= t < self.end
        # overnight rule, e.g. 22:00 -> 06:00: the 'day' is the day it starts on
        return (wd in self.days and t >= self.start) or (((wd - 1) % 7) in self.days and t < self.end)

    def describe(self):
        days = "every day" if len(self.days) == 7 else ",".join(DAY_NAMES[d] for d in sorted(self.days))
        span = "all day" if (self.start, self.end) == (0, 1440) else f"{fmt_min(self.start)}-{fmt_min(self.end)}"
        return f"{self.name}: {', '.join(self.sites)}  [{days} {span}]"


def parse_days(raw, name):
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in DAY_ALIASES:
            return DAY_ALIASES[key]
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError(f"{name}: 'days' must be 'all', 'weekdays', 'weekends' or a list like ['mon','tue']")
    out = set()
    for d in raw:
        key = str(d).strip().lower()[:3]
        if key not in DAY_NAMES:
            raise ValueError(f"{name}: unknown day '{d}'")
        out.add(DAY_NAMES.index(key))
    if not out:
        raise ValueError(f"{name}: 'days' is empty")
    return sorted(out)


def parse_time(raw, name, field):
    if raw is None:
        raise ValueError(f"{name}: missing '{field}' (use HH:MM, or all_day: true)")
    try:
        h, m = str(raw).strip().split(":")
        h, m = int(h), int(m)
    except ValueError:
        raise ValueError(f"{name}: '{field}' must be HH:MM, got {raw!r}")
    if not (0 <= h <= 24 and 0 <= m <= 59) or (h == 24 and m != 0):
        raise ValueError(f"{name}: '{field}' out of range: {raw!r}")
    return h * 60 + m


def fmt_min(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def load_schedule(path):
    with open(path) as f:
        data = json.load(f)
    rules = [Rule(r, i) for i, r in enumerate(data.get("rules", []))]
    cfg = {
        "rules": rules,
        "max_segment_minutes": int(data.get("max_segment_minutes", 1440)),
        "controlling_uid": data.get("controlling_uid"),
    }
    if not (1 <= cfg["max_segment_minutes"] <= 1440):
        raise ValueError("max_segment_minutes must be between 1 and 1440")
    return cfg


# ----------------------------------------------------------------------------
# schedule evaluation
# ----------------------------------------------------------------------------
def active_sites(rules, when):
    """Ordered, de-duplicated union of sites from all rules active at `when`."""
    seen, out = set(), []
    for r in rules:
        if r.active_at(when):
            for s in r.sites:
                if s not in seen:
                    seen.add(s)
                    out.append(s)
    return out


def next_segment(cfg, now):
    """
    Returns (sites, end_datetime). `sites` is what should be blocked from `now`
    until `end_datetime`, the first minute at which the active set changes
    (or the max_segment cap). sites may be empty => nothing to block right now.
    """
    rules = cfg["rules"]
    current = active_sites(rules, now)
    # walk forward minute by minute (max 1440 steps — cheap) until the set changes
    probe = now.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    cap = now + dt.timedelta(minutes=cfg["max_segment_minutes"])
    while probe < cap:
        if active_sites(rules, probe) != current:
            return current, probe
        probe += dt.timedelta(minutes=1)
    return current, cap


# ----------------------------------------------------------------------------
# SelfControl interaction
# ----------------------------------------------------------------------------
def read_sc_settings():
    """SelfControl's secured settings plist is world-readable; grab it if present."""
    for path in glob.glob(SC_SETTINGS_GLOB):
        try:
            with open(path, "rb") as f:
                d = plistlib.load(f)
            if "BlockIsRunning" in d:
                return d
        except Exception:
            continue
    return None


def cli_is_running():
    """Ask the CLI (authoritative: also detects legacy blocks). Returns True/False/None."""
    if not os.path.exists(SC_CLI):
        return None
    try:
        p = subprocess.run([SC_CLI, "is-running"], capture_output=True, text=True, timeout=20)
    except Exception as e:
        log(f"WARN: is-running failed: {e}")
        return None
    out = (p.stdout + p.stderr)
    if "YES" in out:
        return True
    if "NO" in out:
        return False
    return None


def block_state():
    """Returns (running: bool, end_date: datetime|None, sites: list)."""
    running = cli_is_running()
    settings = read_sc_settings() or {}
    if running is None:
        running = bool(settings.get("BlockIsRunning"))
    end = settings.get("BlockEndDate")
    if isinstance(end, dt.datetime):
        # plistlib gives naive UTC datetimes
        end = end.replace(tzinfo=dt.timezone.utc).astimezone()
    else:
        end = None
    return running, end, list(settings.get("ActiveBlocklist", []) or [])


def controlling_uid(cfg):
    if cfg.get("controlling_uid"):
        return int(cfg["controlling_uid"])
    # owner of /dev/console is the logged-in GUI user
    try:
        return os.stat("/dev/console").st_uid
    except OSError:
        return os.getuid()


def write_blocklist(sites):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(BLOCKLIST_FILE, "wb") as f:
        plistlib.dump({"HostBlacklist": sites, "BlockAsWhitelist": False}, f, fmt=plistlib.FMT_BINARY)
    return BLOCKLIST_FILE


def start_block(cfg, sites, end_local, dry_run):
    end_utc = end_local.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    uid = controlling_uid(cfg)
    cmd = [SC_CLI, "--uid", str(uid), "start", "--blocklist", BLOCKLIST_FILE, "--enddate", end_utc]
    log(f"START block until {end_local.strftime('%a %H:%M:%S')} ({end_utc}) uid={uid} sites={sites}")
    if dry_run:
        log(f"DRY-RUN would run: {' '.join(cmd)}")
        return True
    if os.geteuid() != 0:
        log("ERROR: must run as root to start a block (use sudo, or the LaunchDaemon)")
        return False
    write_blocklist(sites)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        log("ERROR: selfcontrol-cli start timed out")
        return False
    out = (p.stdout + p.stderr).strip()
    if p.returncode == 0 and "successfully" in out:
        log("OK: block started")
        return True
    log(f"ERROR: selfcontrol-cli exit={p.returncode}: {out[-600:]}")
    return False


# ----------------------------------------------------------------------------
# pause / resume
# ----------------------------------------------------------------------------
def is_paused():
    return os.path.exists(PAUSE_FILE)


def paused_since():
    try:
        return open(PAUSE_FILE).read().strip()
    except OSError:
        return "?"


def run_until():
    """End of a `run-for` window as an aware datetime, or None if not in one."""
    try:
        return dt.datetime.fromisoformat(open(RUN_UNTIL_FILE).read().strip())
    except (OSError, ValueError):
        return None


def clear_run_until():
    try:
        os.remove(RUN_UNTIL_FILE)
    except OSError:
        pass


def pause():
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(PAUSE_FILE, "w") as f:
        f.write(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    clear_run_until()


def cmd_pause(_cfg, _args):
    pause()
    log("PAUSED: scheduler will not start new blocks until `resume`")
    running, end, _ = block_state()
    if running and end:
        print(f"note: the block already running continues until {end.strftime('%a %H:%M')} (SelfControl can't stop it early)")
    return 0


def cmd_resume(_cfg, _args):
    had_window = run_until() is not None
    clear_run_until()
    if not is_paused():
        print("scheduler was not paused" + ("; run-for window cleared, now active indefinitely" if had_window else ""))
        return 0
    os.remove(PAUSE_FILE)
    log("RESUMED: scheduler active again (next block starts on the next tick)")
    return 0


def cmd_run_for(cfg, args):
    if not args.minutes or args.minutes <= 0:
        print("usage: run-for MINUTES")
        return 2
    until = (dt.datetime.now().astimezone() + dt.timedelta(minutes=args.minutes)).replace(microsecond=0)
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(RUN_UNTIL_FILE, "w") as f:
        f.write(until.isoformat())
    if is_paused():
        os.remove(PAUSE_FILE)
    log(f"RUN-FOR: scheduler active until {until.strftime('%a %H:%M')}, then auto-pauses")
    return cmd_tick(cfg, args)


# ----------------------------------------------------------------------------
# commands
# ----------------------------------------------------------------------------
def cmd_check(cfg, path):
    print(f"Schedule OK: {path}")
    print(f"max_segment_minutes = {cfg['max_segment_minutes']}")
    for r in cfg["rules"]:
        print("  -", r.describe())
    return 0


def cmd_status(cfg, _args):
    running, end, sites = block_state()
    now = dt.datetime.now().astimezone()
    window = run_until()
    print(f"Scheduler: {'PAUSED since ' + paused_since() + '  (run `resume` to re-enable)' if is_paused() else 'active'}"
          f"{' until ' + window.strftime('%a %H:%M') + ' (run-for window, then auto-pause)' if window and not is_paused() else ''}")
    if running:
        left = (end - now) if end else None
        print(f"SelfControl block: RUNNING until {end.strftime('%a %H:%M:%S') if end else '?'}"
              f"{f' ({int(left.total_seconds() // 60)} min left)' if left else ''}")
        print(f"  currently blocked: {', '.join(sites) or '?'}")
    else:
        print("SelfControl block: none running")
    want, until = next_segment(cfg, now)
    if want:
        print(f"Schedule wants NOW: {', '.join(want)}  until {until.strftime('%a %H:%M')}")
    else:
        print(f"Schedule wants NOW: nothing  (next change at {until.strftime('%a %H:%M')})")
    return 0


def cmd_plan(cfg, _args):
    now = dt.datetime.now().astimezone()
    horizon = now + dt.timedelta(hours=24)
    t = now
    print(f"Segments from now ({now.strftime('%a %H:%M')}) for 24h:")
    while t < horizon:
        sites, end = next_segment(cfg, t)
        label = ", ".join(sites) if sites else "(nothing blocked)"
        print(f"  {t.strftime('%a %H:%M')} -> {end.strftime('%a %H:%M')}   {label}")
        t = end
    return 0


def cmd_tick(cfg, args):
    window = run_until()
    if window and dt.datetime.now().astimezone() >= window:
        pause()
        log(f"RUN-FOR window ended at {window.strftime('%a %H:%M')}: scheduler auto-paused")
        return 0
    if is_paused():
        if args.verbose:
            log(f"tick: scheduler paused since {paused_since()}; nothing to do")
        return 0
    running, end, _ = block_state()
    now = dt.datetime.now().astimezone()
    if running:
        if args.verbose:
            log(f"tick: block already running until {end.strftime('%H:%M:%S') if end else '?'}; nothing to do")
        return 0
    sites, until = next_segment(cfg, now)
    if window and until > window:
        until = window
    if not sites:
        if args.verbose:
            log(f"tick: nothing scheduled right now (next change {until.strftime('%a %H:%M')})")
        return 0
    if (until - now).total_seconds() < MIN_SEGMENT_SECS:
        log(f"tick: segment would be <{MIN_SEGMENT_SECS}s, skipping until next tick")
        return 0
    return 0 if start_block(cfg, sites, until, args.dry_run) else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["tick", "status", "plan", "check", "pause", "resume", "run-for"])
    ap.add_argument("minutes", nargs="?", type=int, help="window length for run-for")
    ap.add_argument("--schedule", default=DEFAULT_SCHEDULE)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()

    try:
        cfg = load_schedule(args.schedule)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        log(f"ERROR: bad schedule {args.schedule}: {e}")
        return 2

    return {"tick": cmd_tick, "status": cmd_status, "plan": cmd_plan,
            "check": lambda c, a: cmd_check(c, args.schedule),
            "pause": cmd_pause, "resume": cmd_resume, "run-for": cmd_run_for}[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
