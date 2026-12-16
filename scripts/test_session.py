"""python scripts/test_session.py — checks session dates, late data and live bars."""
from datetime import date, datetime, timezone

import pandas as pd

from build_market_json import completed, last_completed_session as lcs, stale_is_ok

utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
assert lcs(utc(2026, 11, 11, 1, 28)) == date(2026, 11, 10)   # late cron, after Mon close
assert lcs(utc(2026, 11, 10, 20, 0)) == date(2026, 11, 9)  # Tue 15:00 ET -> Mon 9th
assert lcs(utc(2026, 11, 11, 21, 45)) == date(2026, 11, 11)  # Veterans Day: stocks open
assert lcs(utc(2026, 11, 14, 0, 15)) == date(2026, 11, 13)   # Sat backup cron -> Fri
assert lcs(utc(2026, 11, 16, 12, 0)) == date(2026, 11, 13)   # Mon morning -> Fri
assert lcs(utc(2026, 11, 27, 0, 15)) == date(2026, 11, 25)   # Thanksgiving skipped
assert lcs(utc(2026, 7, 6, 0, 15)) == date(2026, 7, 2)       # Jul 3 observed + weekend

assert stale_is_ok(date(2026, 12, 15), date(2026, 12, 14))       # one session behind: quiet
assert not stale_is_ok(date(2026, 12, 15), date(2026, 12, 11))   # two behind: fail
assert stale_is_ok(date(2026, 12, 14), date(2026, 12, 11))       # Mon vs Fri is one session
assert not stale_is_ok(date(2026, 12, 15), None)

live = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-12-14", "2026-12-15"]))
assert completed(live, date(2026, 12, 14)).tolist() == [1.0]     # live bar dropped
print("ok")
