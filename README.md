# SelfControl Scheduler

[SelfControl](https://selfcontrolapp.com) can run only one block at a time, with one fixed list of
sites and one duration. This tool gives it **schedules**: different sites blocked on different days
and hours, all running unattended.

## How it works: block chaining

A root LaunchDaemon runs `sc_scheduler.py tick` every 10 minutes. Each tick:

1. does nothing if the scheduler is paused or a SelfControl block is already running;
2. works out which sites the rules in `schedule.json` say should be blocked right now;
3. finds the next moment that set changes (a rule starting or ending);
4. starts **one** SelfControl block with the union of those sites, ending exactly at that boundary.

When the block expires, the next tick starts the next segment, so overlapping rules, overnight ranges
and per-day schedules all become a chain of ordinary SelfControl blocks.

SelfControl 4.x asks even root for a password before starting a block, so
`tools/allow-root-start.sh` flips only the `allow-root` flag on SelfControl's authorization right
(`--revert` undoes it). The GUI still asks normal users for a password.

## Setup

```bash
cp schedule.example.json schedule.json   # then edit your rules
./sc_scheduler.py check                  # validate it
./sc_scheduler.py plan                   # preview the next 24 hours of blocks
sudo ./install.sh                        # install and start the LaunchDaemon
```

The paths in `com.rishant.selfcontrol-scheduler.plist` and `SelfControl Scheduler` point at where the
folder lives on my machine; change them to your location before installing. `sudo ./uninstall.sh`
removes it.

## Commands

| command | what it does |
|---|---|
| `tick` | one scheduler pass (what launchd runs; needs root to start blocks) |
| `status` | the current block and what the schedule wants right now |
| `plan` | the next 24 hours of segments |
| `check` | validate the schedule |
| `pause` / `resume` | stop or allow new blocks (a running block still finishes) |
| `run-for MIN` | resume for MIN minutes only, then pause again |

`--schedule PATH` uses another file and `--dry-run` never starts a real block.

## Schedule format

See `schedule.example.json`. `days` is `all`, `weekdays`, `weekends` or a list like
`["mon","wed"]`; times are 24-hour `HH:MM` (overnight ranges allowed), or `"all_day": true`.
