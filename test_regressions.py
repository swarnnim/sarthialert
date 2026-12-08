#!/usr/bin/env python3
"""SarthiAlert regression tests (8 Dec 2026 audit). Run: python3 test_regressions.py

Each check pins a bug proven against the pre-audit code. Kept separate
from test_sarthi.py so the submitted 46-check suite and its cited
results stay untouched; these guard the audit fixes.
"""
from datetime import date, datetime
from pathlib import Path

from sarthi import (SAMPLE_COMMUTERS, build_alert, normalize_route_place,
                    operator_review_queue, parse_transport_notice, render_alert,
                    run_demo, sms_segment_info)

TODAY = date(2026, 12, 7)
HERE = Path(__file__).resolve().parent
passed = failed = 0


def check(name: str, cond: bool) -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}")


H = "Subject: T\nFrom: T (reported by T, 1 Dec 2026)\nSource: https://example.invalid\n\n"


def P(body: str, today: date = TODAY) -> dict:
    return parse_transport_notice(H + body, "t", today)


A = SAMPLE_COMMUTERS[0]

# Midnight end boundary: N2 ends 2027-02-04T00:00, so 4 Feb must not alert.
n2 = parse_transport_notice(
    (HERE / "notices" / "02-makarba-underpass-closure.txt").read_text(encoding="utf-8"), "n2", TODAY)
check("Midnight end: alerts on last live day 2027-02-03",
      build_alert(n2, SAMPLE_COMMUTERS[1], date(2027, 2, 3)) is not None)
check("Midnight end: no alert on 2027-02-04 (ended 00:00)",
      build_alert(n2, SAMPLE_COMMUTERS[1], date(2027, 2, 4)) is None)

# Year-less dates roll to next year when >90 days past.
n = P("The Maninagar road will remain closed from December 20 to January 10. Commuters can travel via Khokhra.")
check("Year-less range Dec->Jan rolls end to next year",
      n["window"]["start"] == "2026-12-20" and n["window"]["end"] == "2027-01-10")
n = P("The Gandhinagar crossing will remain closed from 8am on December 5 until 8pm on December 7. "
      "Trains will operate on diverted routes until January 10. "
      "The diverted services will receive additional stoppages at Mehsana and Palanpur.")
check("Year-less diversion end rolls to next year", n["window"]["diversion_until"] == "2027-01-10")

# Malformed times degrade, never crash.
try:
    n = P("The Gandhinagar crossing will remain closed from 8:99am on December 5 until 8pm on December 7.")
    check("Malformed time 8:99am does not crash; dates still parse",
          n["window"]["start"] == "2026-12-05" and n["window"]["end"] == "2026-12-07")
except Exception:
    check("Malformed time 8:99am does not crash; dates still parse", False)

# Stoppages: trailing period optional, case-insensitive.
base = "The Gandhinagar crossing will remain closed from 8am on December 5 until 8pm on December 7. "
check("Stoppages without trailing period",
      P(base + "The diverted services will receive additional stoppages at Mehsana and Palanpur")["extra_stoppages"]
      == ["Mehsana", "Palanpur"])
check("Stoppages lowercase",
      P(base + "The diverted services will receive additional stoppages at mehsana and palanpur.")["extra_stoppages"]
      == ["Mehsana", "Palanpur"])

# Via-chain keeps the notice's place order.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
      "Towards Khokhra: commuters can travel via Anupam Bridge, Hedki Garden and L.G. Corner.")
check("Via-chain order follows the sentence",
      [r["display"] for r in n["alternative_routes"]]
      == ["Khokhra via Anupam Bridge → Hedki Garden → L.G. Corner"])

# Degenerate via (nothing after "via") does not duplicate the destination.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
      "The Khokhra via route can be used.")
check("Degenerate via renders plain route",
      [r["display"] for r in n["alternative_routes"]] == ["Khokhra"])

# An alternative sentence naming only an affected place names no alternative.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
      "From Maninagar, commuters can use the alternative route.")
check("Affected-only alternative sentence yields no route",
      n["alternative_routes"] == [] and "Maninagar" not in n["alternative_places"])
a = build_alert(n, A, TODAY)
check("Affected-only alternative renders the no-alternative flag",
      a is not None and "No alternative route is stated" in render_alert(n, a, "en")["whatsapp"])

# Low-confidence records never alert (dateless notice must not alert forever).
n = P("The Maninagar road will remain closed. Commuters can travel via Khokhra.")
check("Dateless notice is low confidence and never alerts",
      n["confidence"] == "low" and build_alert(n, A, date(2030, 1, 1)) is None)

# A single "until" full date is an end, not a start.
n = P("The Maninagar road will remain closed until December 20, 2026. Commuters can travel via Khokhra.")
check("Single until-date sets end only",
      n["window"]["start"] is None and n["window"]["end"] == "2026-12-20")

# Start-only window: medium confidence, and the alert still shows the date.
n = P("The Maninagar road will remain closed from December 5, 2026. Commuters can travel via Khokhra.")
check("Start-only window is medium, not high", n["confidence"] == "medium")
a = build_alert(n, A, TODAY)
check("Start-only alert shows its from-date",
      a is not None and "From 05 Dec 2026" in render_alert(n, a, "en")["whatsapp"])

# Abbreviations do not split a place from its closure cue.
n = P("The Maninagar road near St. Xavier will remain closed from December 5, 2026, to December 9, 2026. "
      "Commuters can travel via Khokhra.")
check("'St.' abbreviation keeps Maninagar affected", "Maninagar" in n["affected_places"])

# Cue matching respects word boundaries ("shut" must not fire in "shuttle").
n = P("Shuttle buses will run via Khokhra from December 5, 2026, to December 9, 2026. "
      "The Maninagar road will remain closed from December 5, 2026, to December 9, 2026.")
check("'shuttle' does not mark Khokhra affected",
      "Khokhra" not in n["affected_places"] and "Maninagar" in n["affected_places"])

# A place named only inside a longer place name is not itself affected.
n = P("The Pali Marwar crossing will remain closed from December 5, 2026, to December 9, 2026. "
      "Commuters can travel via Khokhra.")
check("'Pali Marwar' alone does not affect 'Marwar'",
      "Pali Marwar" in n["affected_places"] and "Marwar" not in n["affected_places"])

# Headers parse in any case; Date: headers never leak into the body.
txt = ("subject: Lowercase subject\nfrom: T (reported by T, 1 Dec 2026)\n"
       "source: https://example.invalid\nDate: November 2, 2026\n\n"
       "The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
       "Commuters can travel via Khokhra.")
n = parse_transport_notice(txt, "t", TODAY)
check("Lowercase headers keep title, source and window",
      n["title"] == "Lowercase subject" and n["source_url"] == "https://example.invalid"
      and n["window"]["start"] == "2026-12-05" and n["window"]["end"] == "2026-12-09")

# Rendering and matching tolerate unknown language / missing routes.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
      "Commuters can travel via Khokhra.")
a = build_alert(n, A, TODAY)
try:
    r = render_alert(n, a, "fr")
    check("Unknown render language falls back to English", "Your route is affected" in r["whatsapp"])
except Exception:
    check("Unknown render language falls back to English", False)
try:
    check("Commuter without routes gets no alert, no crash",
          build_alert(n, {"name": "x"}, TODAY) is None)
except Exception:
    check("Commuter without routes gets no alert, no crash", False)

# Inlined date helpers (pipeline.py removed 8 Dec 2026): malformed
# am/pm hour degrades, and no network code exists anywhere in the repo.
try:
    n = P("The Gandhinagar crossing will remain closed from 13:00pm on December 5 until 8pm on December 7.")
    check("inlined helpers: '13:00pm' degrades without crash; dates still parse",
          n["window"]["start"] == "2026-12-05" and n["window"]["end"] == "2026-12-07")
except Exception:
    check("inlined helpers: '13:00pm' degrades without crash; dates still parse", False)
try:
    repo_py = "\n".join(p.read_text(encoding="utf-8") for p in HERE.glob("*.py")
                        if not p.name.startswith("test_"))
    check("repo contains no network code (README no-network claim)",
          not any(tok in repo_py for tok in ("urllib", "requests", "socket", "olostep", "http.client")))
except Exception:
    check("repo contains no network code (README no-network claim)", False)

# --- 8 Dec 2026 cross-check round 2 (ChatGPT-verified findings) ---

# C1: semicolon clause splitting — negation scope is per clause.
n = P("The Maninagar road cannot be used from December 5, 2026, to December 9, 2026; commuters can use Ghodasar.")
check("C1: 'cannot be used; can use Ghodasar' keeps Ghodasar alternative, not affected",
      "Maninagar" in n["affected_places"] and "Ghodasar" not in n["affected_places"]
      and "Ghodasar" in n["alternative_places"])
# C2: mixed closure+alternative sentence keeps the closed place.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026; commuters can travel via Khokhra.")
check("C2: mixed semicolon sentence keeps closed place and route",
      "Maninagar" in n["affected_places"] and "Khokhra" in n["alternative_places"])
n = P("The Maninagar road cannot be used from December 5, 2026, to December 9, 2026, commuters can use Khokhra.")
check("C1b: negation scope holds without semicolon too",
      "Maninagar" in n["affected_places"] and "Khokhra" in n["alternative_places"])
n = P("Commuters can use Khokhra, Maninagar cannot be used from December 5, 2026, to December 9, 2026.")
check("C1c: place hugged by a later negation is closed, not routed through",
      "Maninagar" in n["affected_places"] and "Khokhra" in n["alternative_places"]
      and "Maninagar" not in n["alternative_places"])

# Via-branch: affected places stripped, origin is not the destination.
n = P("The Khokhra road will remain closed from December 5, 2026, to December 9, 2026. "
      "From Maninagar, commuters can travel via Khokhra and Anupam Bridge.")
check("Via: closed place stripped from via chain, origin not shown as destination",
      [r["display"] for r in n["alternative_routes"]] == ["Anupam Bridge"])
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. "
      "From Jashodanagar towards Khokhra, commuters can travel via Anupam Bridge.")
check("Via: 'towards' place is the destination, not the origin",
      [r["display"] for r in n["alternative_routes"]] == ["Khokhra via Anupam Bridge"])

# Reopening negation suppresses a closure (English + Gujarati).
n = P("The Maninagar road will not remain closed from December 5, 2026, to December 9, 2026.")
check("Reopening: 'will not remain closed' sends no alert",
      build_alert(n, A, TODAY) is None and "Maninagar" not in n["affected_places"])
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. The Maninagar road has reopened.")
check("Reopening: later 'has reopened' removes the place from affected",
      "Maninagar" not in n["affected_places"] and build_alert(n, A, TODAY) is None)
n = P("The Maninagar road બંધ નહીં from December 5, 2026, to December 9, 2026.")
check("Reopening: Gujarati 'બંધ નહીં' sends no alert",
      build_alert(n, A, TODAY) is None and "Maninagar" not in n["affected_places"])
n = P("The Maninagar road closure is cancelled. The closure was to run from December 5, 2026, to December 9, 2026.")
check("Reopening: 'closure is cancelled' sends no alert",
      build_alert(n, A, TODAY) is None)

# Daily-hours eligibility (with a time of day supplied).
n1 = parse_transport_notice(
    (HERE / "notices" / "01-bullet-train-night-diversions.txt").read_text(encoding="utf-8"), "n1", TODAY)
check("Daily hours: no alert at 14:00 for a 00:00-05:00 window",
      build_alert(n1, A, TODAY, now=datetime(2026, 12, 7, 14, 0)) is None)
check("Daily hours: alert inside the window at 03:00",
      build_alert(n1, A, TODAY, now=datetime(2026, 12, 7, 3, 0)) is not None)
check("Daily hours: alert in the lead time at 23:00 (starts 00:00)",
      build_alert(n1, A, TODAY, now=datetime(2026, 12, 7, 23, 0)) is not None)
check("Daily hours: date-only mode (now=None) still alerts (demo semantics)",
      build_alert(n1, A, TODAY) is not None)

# Commuter route alias normalization.
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026. Commuters can travel via Khokhra.")
check("Aliases: 'Maninagar Railway Station' saved place alerts",
      build_alert(n, {"name": "x", "routes": ["Maninagar Railway Station"], "lang": "en"}, TODAY) is not None)
check("Aliases: 'mehsana station' normalizes to Mehsana",
      normalize_route_place("mehsana station") == ["Mehsana"])
check("Aliases: 'Maninagar Railway Station' normalizes to Maninagar",
      normalize_route_place("Maninagar Railway Station") == ["Maninagar"])
check("Aliases: unknown place passes through unchanged (no false match)",
      normalize_route_place("RTO Circle") == ["RTO Circle"])

# Midnight-expiry display/eligibility consistency.
a = build_alert(n2, SAMPLE_COMMUTERS[1], TODAY)
r = render_alert(n2, a, "en")
check("Midnight: display end is last live day 03 Feb, matching eligibility",
      "to 03 Feb 2027" in r["whatsapp"] and build_alert(n2, SAMPLE_COMMUTERS[1], date(2027, 2, 3)) is not None
      and build_alert(n2, SAMPLE_COMMUTERS[1], date(2027, 2, 4)) is None)

# Rail end inheritance guard: no diversion end -> capped, never forever,
# never the road segment's end.
n = P("The Gandhinagar crossing will remain closed from 8am on December 5 until 8pm on December 7. "
      "Trains travelling through Mehsana will operate on diverted routes. "
      "The diverted services will receive additional stoppages at Mehsana and Palanpur.")
rail = [s for s in n["sub_windows"] if s["type"] == "rail"][0]
check("Rail guard: missing diversion end capped at start+30d, not road end, not forever",
      rail["end"] == "2027-01-04" and rail["end_capped"] is True
      and build_alert(n, SAMPLE_COMMUTERS[2], date(2027, 1, 3)) is not None
      and build_alert(n, SAMPLE_COMMUTERS[2], date(2027, 1, 10)) is None)

# Closure cue additions.
for cue_body, label in [
        ("The Maninagar road is blocked", "blocked"),
        ("No entry at Maninagar", "no entry"),
        ("Trains through Maninagar are cancelled", "cancelled"),
        ("Services at Maninagar are suspended", "suspended"),
        ("Trains through Maninagar are diverted", "diverted-only")]:
    n = P(cue_body + " from December 5, 2026, to December 9, 2026. Commuters can travel via Khokhra.")
    check(f"Closure cue '{label}' marks Maninagar affected", "Maninagar" in n["affected_places"])
n = P("Traffic at Maninagar is diverted via Khokhra from December 5, 2026, to December 9, 2026.")
check("Diverted-via: origin affected, via place is the alternative",
      "Maninagar" in n["affected_places"] and "Khokhra" in n["alternative_places"]
      and "Khokhra" not in n["affected_places"])

# Two-dates fallback requires closure-context dates.
n = P("A coordination meeting will be held on December 2, 2026, and December 3, 2026, at the office. "
      "The Maninagar road will remain closed. Commuters can travel via Khokhra.")
check("Two-dates fallback: meeting dates are not adopted as a window",
      n["window"]["start"] is None and n["confidence"] == "low")
n = P("The Maninagar road will remain closed. The closure runs December 5, 2026, and December 9, 2026. "
      "Commuters can travel via Khokhra.")
check("Two-dates fallback: closure-context dates still adopted",
      n["window"]["start"] == "2026-12-05" and n["window"]["end"] == "2026-12-09")

# Yearless English range New-Year rollover.
n = P("The Maninagar road will remain closed from December 28 to January 3. Commuters can travel via Khokhra.",
      today=date(2027, 1, 2))
check("Rollover: yearless '28 Dec - 3 Jan' end rolls forward, range never inverts",
      n["window"]["start"] == "2027-12-28" and n["window"]["end"] == "2028-01-03")
n = P("The Maninagar road will remain closed 28 Dec – 3 Jan. Commuters can travel via Khokhra.")
check("Rollover: dash range '28 Dec – 3 Jan' parses across New Year",
      n["window"]["start"] == "2026-12-28" and n["window"]["end"] == "2027-01-03")

# Medium-confidence no-end expiry bound (cap chosen over queue-only).
n = P("The Maninagar road will remain closed from December 5, 2026. Commuters can travel via Khokhra.")
check("No-end cap: alerts at start+29d, silent at start+31d, provenance notes the cap",
      build_alert(n, A, date(2027, 1, 3)) is not None
      and build_alert(n, A, date(2027, 1, 5)) is None
      and n["end_capped"] is True and "capped" in n["provenance"]["window_end"]
      and n["window"]["end"] is None)

# 24-hour time parsing.
n = P("The Gandhinagar crossing will remain closed from 14:30 on December 5 until 20:00 on December 7.")
check("24h: datetime window parses 14:30 / 20:00",
      n["window"]["start_dt"] == "2026-12-05T14:30:00" and n["window"]["end_dt"] == "2026-12-07T20:00:00")
n = P("The Maninagar road will remain closed from December 5, 2026, to December 9, 2026, daily between 14:30 and 18:00.")
check("24h: daily hours parse 14:30-18:00", n["window"]["daily_hours"] == "14:30-18:00")
try:
    n = P("The Gandhinagar crossing will remain closed from 25:00 on December 5 until 20:00 on December 7.")
    check("24h: malformed 25:00 degrades to date granularity, no crash",
          n["window"]["start"] == "2026-12-05" and n["window"]["start_dt"] is None)
except Exception:
    check("24h: malformed 25:00 degrades to date granularity, no crash", False)

# SMS segment math with UCS-2 awareness.
check("SMS: GSM-7 single segment at 160 septets", sms_segment_info("a" * 160) == ("GSM-7", 1))
check("SMS: GSM-7 concatenated segments at 153", sms_segment_info("a" * 188) == ("GSM-7", 2))
check("SMS: arrow forces UCS-2", sms_segment_info("Route A → B") == ("UCS-2", 1))
check("SMS: UCS-2 segments at 67 units", sms_segment_info("અ" * 263) == ("UCS-2", 4))
result = run_demo(TODAY, SAMPLE_COMMUTERS)
segs = {x["commuter"].split(" —")[0]: (x["rendered"]["sms_chars"], x["rendered"]["sms_encoding"],
                                        x["rendered"]["sms_segments"]) for x in result["alerts"]}
check("SMS: demo segments A=263 UCS-2/4, B=188 GSM-7/2, C=172 UCS-2/3",
      segs.get("Commuter A") == (263, "UCS-2", 4) and segs.get("Commuter B") == (188, "GSM-7", 2)
      and segs.get("Commuter C") == (172, "UCS-2", 3))

# Low-confidence closures surface to the operator-review list.
h = parse_transport_notice(
    (HERE / "notices_heldout" / "04-brts-rto-circle-stop-shifted.txt").read_text(encoding="utf-8"),
    "heldout", TODAY)
queue = operator_review_queue([h])
check("Operator review: low-confidence held-out notice is queued with reasons, not dropped",
      len(queue) == 1 and queue[0]["reasons"] and h["operator_review"] is True
      and all(build_alert(h, x, TODAY) is None for x in SAMPLE_COMMUTERS))
check("Operator review: demo notices need no review (queue empty in demo output)",
      result["operator_review"] == [])

print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
raise SystemExit(1 if failed else 0)
