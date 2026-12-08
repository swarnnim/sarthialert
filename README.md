# SarthiAlert

**Verified, expiring transit-disruption alerts for Ahmedabad BRTS and rail commuters — in English, Hindi and Gujarati.**

WFEO Hackathon 2027, Challenge 3: Smart, Digital and Data-Driven Transport (SDG 9)
Team Sam10 Voyagers — lead: **Swarnnim Agnihotri**, Diploma in Computer Engineering, Pandit Deendayal Energy University (PDEU), 2028

*Sarthi* (સારથી) is the guide who steers the chariot.

## The problem

Transport operators already publish disruption information — road closures, night diversions, rail blocks, shifted stops. Commuters still miss it, because a prose notice on a news page never reaches *their* route, in *their* language, *before* they travel. A notice also hides its validity window in prose: a road crossing may reopen on 7 December while the rail diversion in the same notice runs until 21 December. Treating the whole notice as one alert either cries wolf after expiry or goes silent too early.

## What SarthiAlert does

SarthiAlert turns prose transport notices into structured, personalized, multilingual alerts that expire exactly when the disruption does:

1. **Structure** — extracts the validity window (start/end, exact datetimes including Gujarati midnight boundaries, recurring daily hours), splits mixed road+rail notices into sub-windows that expire independently, classifies affected places vs. alternative routes by clause cues (semicolon clauses classified independently; usage negation checked per clause: "cannot be used" is a closure, never an alternative; reopening statements — "will not remain closed", "has reopened", Gujarati "બંધ નહીં" — suppress a closure), groups alternatives into routes (affected places stripped from route cores including "via" chains, whose destination is taken only from a "towards X" phrase or heading, never from an origin), models places at segment level where the notice does (e.g. two distinct BRTS corridor segments), and extracts extra train stoppages. Every extracted field stores the sentence that produced it (provenance). Confidence is a completeness label (high / medium / low), not an accuracy score. A window with a stated start but no stated end alerts for at most 30 days past its start, with the cap noted in provenance — it never alerts forever and never invents an end date.
2. **Match** — intersects a commuter's saved places with live sub-window places. Saved places are alias-normalized ("Maninagar Railway Station" matches Maninagar). No GPS, no app install: saved places + preferred language are enough. A place that appears only as an *alternative* never triggers an alert. When a time of day is supplied, a daily-hours window (e.g. 00:00–05:00) alerts only inside those hours or within 3 hours before they start; the demo's pinned-date mode checks at date granularity.
3. **Deliver (rendered)** — template alerts in **English, Gujarati and Hindi** with localized place and month names. WhatsApp/JSON carry the full source URL; SMS carries a short source code (e.g. "Src: GSTV 4Dec") at 172–263 chars. Billed segments are computed by the renderer with GSM-7/UCS-2 awareness (the "→" arrow and Indic scripts force UCS-2): the three demo alerts are 4 UCS-2, 2 GSM-7 and 3 UCS-2 segments — the 2–4 range, now derived from code, not estimated. Alert window displays show the last live day, so a window ending 00:00 on 4 Feb displays "to 03 Feb" — display and eligibility use the same rule. If a notice states no alternative, the alert is flagged — SarthiAlert never invents a route. Low-confidence records never alert; they appear on an operator-review list in the output with the reason, as do records whose end date was capped.

Extraction is deterministic rules over a place gazetteer (English + Gujarati aliases) — no LLM call, no paid APIs, no network calls. The prototype ingests local notice text offline; fetched-page/PDF ingest are pilot-phase adapters behind the same parser interface.

## Pipeline

```
prose notice (EN / GU)
        │
        ▼
┌──────────────────┐   window + sub-windows, affected vs alternative
│  1. Structure    │   places, grouped routes, stoppages,
│                  │   confidence + per-field provenance
└──────────────────┘
        │
        ▼
┌──────────────────┐   saved places ∩ live sub-window places
│  2. Match        │   (alternative-only places never alert)
└──────────────────┘
        │
        ▼
┌──────────────────┐   EN / GU / HI template alerts,
│  3. Deliver      │   WhatsApp + JSON (full source URL),
│                  │   SMS (short source code)
└──────────────────┘
```

## Run it

Python 3 standard library only — nothing to install.

```
python3 test_sarthi.py       # 46 checks, expect "46 passed, 0 failed"
python3 test_regressions.py  # 64 checks, expect "64 passed, 0 failed"
python3 sarthi.py            # demo run, writes outputs/alerts.json
```

The demo pins "today" to 7 December 2026 so all three notice windows are live whenever you run it (the real windows expire Dec 2026–Feb 2027). Change `today` in `main()` to test expiry behaviour — e.g. 8 Dec 2026: the Gandhinagar road commuter stops alerting while the Mehsana rail passenger still does (sub-window expiry).

## Verified results (7 Dec 2026)

| Notice | Window | Routes / stoppages | Confidence |
|---|---|---|---|
| Bullet Train night diversions | 1 Dec 2026–31 Jan 2027, daily 00:00–05:00 | BRTS corridor (Maninagar); Khokhra via L.G. Corner → Siddhi Vinayak Circle → Hedki Garden → Anupam Bridge | high |
| Makarba underpass (Gujarati) | 5 Dec 2026 00:00 – 4 Feb 2027 00:00 (alerts run through 3 Feb, the last live day) | Makarba overbridge; LC-24; LC-26 (Katariya underpass) | high |
| Train diversions | Road 5 Dec 08:00–7 Dec 20:00; rail until 21 Dec 2026 | Stoppages: Mehsana, Palanpur, Abu Road, Phalna, Marwar, Pali Marwar; road alternative not stated (flagged) | medium |

Demo outcome: Commuter A (Gujarati) + B (English) + C (Hindi) alerted; D (no overlap) and a Khokhra-only commuter (alternative-only place) get nothing. Runtime ≈ 0.04 s for the 3 demo notices.

**Tests: 110/110 passing** (`test_sarthi.py` 46 + `test_regressions.py` 64), covering window extraction, sub-window expiry, negation and reopening handling, clause-level classification, route grouping, segment modelling, trilingual rendering, SMS source codes and segment math, alias matching, daily-hours eligibility, the operator-review queue, and the held-out test below. The regression suite pins every bug found in two independent cross-checks (8 Dec 2026).

## Honest limits

- **Held-out generalization bound:** a fourth notice (`notices_heldout/`, never used to build the gazetteer) parses to **low confidence with no false alert** and is surfaced on the operator-review list with its reasons — unseen places and missing explicit dates degrade honestly instead of guessing. Widening the gazetteer and date patterns is pilot work.
- **Offline prototype:** notices are local text excerpts of real Dec 2026 reports (sources cited in `notices/`). Live page/PDF ingest, operator feeds and actual WhatsApp/SMS sending are pilot-phase adapters, not in this repo. No network code exists anywhere in this repo (a regression test enforces this).
- **Confidence ≠ accuracy:** high/medium/low labels extraction completeness (window, places, alternatives found), not a measured precision score.
- **No-end windows:** a notice stating a start but no end alerts for at most 30 days past the start (provenance-noted, operator-review listed); the stated window itself keeps end=None.
- **Templates:** Gujarati/Hindi alerts are short fixed templates with localized names; native-speaker review is scheduled before the WFEO submission.
- Three date helpers are carried over from the team's earlier Notice Deadline Agent and inlined in `sarthi.py` (that system's own 92-check suite covers its deadline logic, in its public repo). The earlier engine file was removed from this repo on 8 Dec 2026 so the no-network claim holds for the whole repo, not just `sarthi.py`.

## Files

- `sarthi.py` — transport adapter (extraction, matching, trilingual rendering; 3 date helpers inlined from the team's prior Notice Deadline Agent)
- `test_sarthi.py` — 46 checks
- `test_regressions.py` — 64 regression checks (cross-check bug pins)
- `notices/` — operative excerpts of three real Dec 2026 notice reports, with sources
- `notices_heldout/` — held-out generalization test notice
- `outputs/` — verified demo output (`alerts.json`, `demo-output.txt`)

## Author

Swarnnim Agnihotri — Diploma in Computer Engineering, Pandit Deendayal Energy University (PDEU), graduating 2028. Team Sam10 Voyagers.

*AI disclosure: AI tools assisted drafting and review of this prototype and its submission. Extraction is rule-based; all results above were produced by running this code.*
