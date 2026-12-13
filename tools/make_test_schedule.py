#!/usr/bin/env python3
"""
Writes schedule.test.json with two short back-to-back segments starting ~1 min from now,
so you can watch the scheduler chain blocks without locking yourself out for long:
   segment A: example.com + example.org   (2 min)
   segment B: example.com only            (1 min)   <- proves the set can shrink at a boundary
Usage: python3 tools/make_test_schedule.py [seg_a_minutes] [seg_b_minutes]
Then:  sudo ./sc_scheduler.py tick --schedule schedule.test.json   (repeat every minute or so by hand while testing; the daemon only ticks every 10 min)
"""
import datetime as dt, json, os, sys
a = int(sys.argv[1]) if len(sys.argv) > 1 else 2
b = int(sys.argv[2]) if len(sys.argv) > 2 else 1
start = (dt.datetime.now() + dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
mid = start + dt.timedelta(minutes=a)
end = mid + dt.timedelta(minutes=b)
f = lambda t: t.strftime("%H:%M")
sched = {"max_segment_minutes": 1440, "rules": [
    {"name": "test A", "sites": ["example.com"], "days": "all", "start": f(start), "end": f(end)},
    {"name": "test B", "sites": ["example.org"], "days": "all", "start": f(start), "end": f(mid)},
]}
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedule.test.json")
json.dump(sched, open(out, "w"), indent=2)
print(f"wrote {out}\n  {f(start)}-{f(mid)}  example.com + example.org\n  {f(mid)}-{f(end)}  example.com only")
