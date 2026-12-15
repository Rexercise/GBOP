# Private economic calendar

The owner can ask GBOP for scheduled releases in a private Discord conversation, in Discord voice or through the browser backend. Private text and browser requests for a clear calendar lookup go directly to the current calendar. Voice also has a read-only tool named `get_economic_news`. Access follows the authenticated user. The model cannot select another owner. These requests never subscribe anyone to alerts or save a trade.

## Asking for releases

- “Do we have news this week?” lists high-impact releases for the New York calendar week.
- “Anything for USD/JPY?” includes both currencies. Without a period it covers the rest of this week.
- “Broader US” selects USD and includes High, Medium and Low economic releases. It keeps the preceding calendar question’s date scope when available and otherwise uses this week. High-impact releases stand out. Days and times are in New York.
- “Next week” uses the next Sunday through Saturday. Sunday planning uses the week starting that Sunday. The provider publishes a weekly export. GBOP flags missing coverage when the requested week is outside that export.

The source covers scheduled economic releases. Breaking headlines and market commentary fall outside that scope. Tool responses include a matching count and an offset for additional pages. Private text groups rows by day and marks tentative events.

## Source and delivery

The legacy alert reader and the private calendar share one lock and cache. Scheduled member alerts still select High events and use the existing lead time and delivery keys. The existing owner pre/post-shift message has one bounded calendar field. The previous night's context can be partial across a Sunday rollover. Other members keep their existing daily excerpt.

The direct weekly export is preferred. A versioned mirror stores the original source fetch time with the rows. The legacy raw file remains usable and its freshness is unverified. A failed refresh marks retained data stale. The allowed age is two hours with five minutes of clock skew. A fresh fetch records retrieval time and makes no claim about the publisher's last editorial update. Only complete and fresh coverage can establish that no releases match.

Each successful refresh prints one [GBOP-CALENDAR] line with source, week, freshness, issue count and aggregate row counts. No member identifiers or question text are included.

## Tests

Run `python -m unittest tests.test_weekly_news tests.test_forex_news` from the repository root. The fixtures use local synthetic users, dates, mocked delivery and mocked provider responses. The Discord message test follows the message handler through the check-in guard and the private chat handler, without a model call or network send.
