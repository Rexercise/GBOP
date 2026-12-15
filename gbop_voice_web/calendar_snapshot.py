"""Calendar provenance and coverage, independent of delivery and trading rules."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
MAX_AGE = timedelta(hours=2)


def ny_time(value):
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (float, int)):
            return datetime.fromtimestamp(value, NY)
        parsed = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
        return (parsed.replace(tzinfo=NY) if parsed.tzinfo is None else parsed).astimezone(NY)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def week_start(when):
    """Forex calendar week: Sunday 00:00 through next Sunday, New York."""
    local = when.astimezone(NY)
    return (local - timedelta(days=(local.weekday() + 1) % 7)).replace(
        hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class CalendarEntry:
    title: str
    currency: str
    when: datetime
    time_status: str = 'scheduled'
    impact: str = 'High'


@dataclass(frozen=True)
class CalendarSnapshot:
    events: tuple[CalendarEntry, ...] = ()
    source: str = 'unavailable'
    retrieved_at: datetime | None = None
    source_at: datetime | None = None
    start: datetime | None = None
    end: datetime | None = None
    issues: tuple[str, ...] = ()
    refresh_failed: bool = False

    def freshness(self, now):
        if self.retrieved_at is None:
            return 'unavailable'
        if self.refresh_failed:
            return 'stale'
        if self.source_at is None:
            return 'unverified'
        age = now.astimezone(timezone.utc) - self.source_at.astimezone(timezone.utc)
        return 'fresh' if timedelta(minutes=-5) <= age <= MAX_AGE else 'stale'


def normalize_snapshot(payload, *, source, retrieved_at, source_at):
    """The weekly endpoint is the coverage contract; never infer it from High rows only.

    Empty exports, malformed rows, mixed weeks and undated releases cannot
    establish a complete week. The mirror needs its own atomic fetch timestamp,
    not the time at which this process happened to download an old cache.
    """
    rows = payload.get('events') if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError('Calendar export must contain an events list')
    issues, weeks, events = set(), set(), []
    if not rows:
        issues.add('empty_export_without_week_metadata')
    for row in rows:
        if not isinstance(row, dict):
            issues.add('malformed_rows')
            continue
        title, currency, impact = (str(row.get(k) or '').strip()
                                   for k in ('title', 'country', 'impact'))
        when = ny_time(row.get('date'))
        if not title or not currency or not impact or when is None:
            issues.add('unresolved_rows')
            continue
        weeks.add(week_start(when))
        if impact.lower() not in ('high', 'medium', 'low'):
            if impact.lower() not in ('non-economic', 'holiday'):
                issues.add('unknown_impact')
            continue
        time_text = str(row.get('time') or '').strip().lower()
        raw_date = str(row.get('date') or '')
        status = ('tentative' if row.get('tentative') is True or 'tentative' in time_text
                  else 'all_day' if time_text in ('all day', 'all-day')
                  else 'time_unavailable' if len(raw_date) == 10 or time_text in ('tbd', 'n/a')
                  else 'scheduled')
        events.append(CalendarEntry(title, currency.upper(), when, status, impact.title()))
    start = next(iter(weeks)) if len(weeks) == 1 else None
    if len(weeks) > 1:
        issues.add('mixed_week_export')
    # A thisweek file with old rows or mislabeled future rows is not current
    # coverage, even when it was just downloaded successfully.
    if start is not None and source_at is not None and week_start(source_at) != start:
        issues.add('source_week_mismatch')
    # Fold-aware identity/order: the repeated fall-back hour has two instants.
    # Prefer the higher classification if a provider row is repeated.
    unique = {(e.title, e.currency, e.when.timestamp(), e.time_status): e
              for e in sorted(events, key=lambda row: ('Low', 'Medium', 'High').index(row.impact))}
    events = tuple(sorted(unique.values(), key=lambda e: (e.when.timestamp(), e.currency, e.title)))
    return CalendarSnapshot(events, source, retrieved_at, source_at, start,
                            start + timedelta(days=7) if start else None,
                            tuple(sorted(issues)))


def failed_snapshot(snapshot):
    return replace(snapshot or CalendarSnapshot(), refresh_failed=True)
