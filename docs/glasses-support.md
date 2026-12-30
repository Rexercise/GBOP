# GTOP Glasses support release check

The local member guide in `gbop_voice_web/glasses_support.py` targets published revision 145, verified December 30, 2026. It covers the isolated fill, monthly titles, candle grouping SMT marker placement and styling, and the NY PM range after the OANDA NAS/SPX session break. It returns one topic at a time through the authenticated Discord and browser paths. There is no connection to a member's TradingView account. Deploying GBOP is a separate release.

In Settings → Inputs, **1 · Quick Display** contains View, Time ribbon, Event alerts, Runtime, Calculation coverage, SMT line color and SMT line thickness. The defaults are GTOP, Off, All events, Chart + alerts, Full history, gray and 1 px. Diagonal SMT lines accept 1–5 px. **1 · Quick Display · Ranges and evidence** holds isolation and Candle evidence. **4 · Time ribbon** controls appearance and retained days. **4 · Event alerts** still holds the 3M and 6M overrides. Chart changes leave saved TradingView alert snapshots in place. To use the corrected H4 logic in an existing alert, record its settings and recreate that alert from the updated indicator.

## When the indicator changes

1. Prepare the guide and tests against the exact release candidate. Check indicator title, Inputs group names, visible labels, defaults, active controls, confirmation mapping and subscription instructions. Test a narrow chart and an unsupported version. Keep pre-release directions out of the deployed guide.
2. After approval, verify the existing Private and Protected listing, revision and release notes. Match its source to the privately tested build in the owner workspace. Never copy private source, screenshots, links, subscriptions or release credentials into GBOP.
3. Set `REVISION` and update the relevant topics, this receipt and `tests/test_glasses_support.py` together. Check the version against the verified publication during release review. Run `python -m unittest discover -s tests -p test_glasses_support.py`, the full Python suite and the three browser tests in CI. A different reported revision must return a version warning without unverified menu directions.
4. Release GBOP through its authorized deployment process. Verify a regular member can get a short answer about a changed setting in text and voice. Ask what happens to an existing TradingView alert. Confirm revocation still denies access. Record the tested indicator revision and GBOP commit together. If the two releases diverge, report the supported revision and withhold unverified instructions.

A member changing a chart, preset or alert never initiates a guide update. No alert creation, group announcement or access grant is part of this check.
