#!/usr/bin/env python3
"""SarthiAlert regression tests (8 Dec 2026 audit). Run: python3 test_regressions.py

Each check pins a bug proven against the pre-audit code. Kept separate
from test_sarthi.py so the submitted 46-check suite and its cited
results stay untouched; these guard the audit fixes.
"""
from datetime import date
from pathlib import Path

import pipeline
from sarthi import SAMPLE_COMMUTERS, build_alert, parse_transport_notice, render_alert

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

# pipeline helpers: malformed am/pm hour and missing fetch module degrade.
try:
    check("pipeline: '13:00 PM' deadline degrades without crash",
          pipeline.find_deadline("Submit by 13:00 PM on 4 Dec 2026", TODAY) is not None)
except Exception:
    check("pipeline: '13:00 PM' deadline degrades without crash", False)
try:
    item = pipeline.ingest_url("https://example.invalid/notice", TODAY)
    check("pipeline: missing olostep_fetch becomes a fetch_error item",
          bool(item.get("fetch_error")))
except Exception:
    check("pipeline: missing olostep_fetch becomes a fetch_error item", False)

print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
raise SystemExit(1 if failed else 0)
