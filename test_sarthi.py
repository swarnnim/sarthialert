#!/usr/bin/env python3
"""SarthiAlert prototype tests. Run: python3 test_sarthi.py

Assertions pin extraction against three real December 2026 Ahmedabad
notice reports in notices/ (sources cited in each file), plus one held-out
notice in notices_heldout/ that was NOT used to build the gazetteer or cue
lists — its honest partial result measures generalisation, not regression.
"""
from datetime import date
from pathlib import Path

from sarthi import SAMPLE_COMMUTERS, build_alert, parse_transport_notice, render_alert, run_demo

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


def load(fname: str) -> dict:
    return parse_transport_notice((HERE / "notices" / fname).read_text(encoding="utf-8"), fname, TODAY)


n1 = load("01-bullet-train-night-diversions.txt")
check("N1 window 2026-12-01 -> 2027-01-31", n1["window"]["start"] == "2026-12-01" and n1["window"]["end"] == "2027-01-31")
check("N1 daily hours 00:00-05:00", n1["window"]["daily_hours"] == "00:00-05:00")
check("N1 kind road_closure", n1["kind"] == "road_closure")
check("N1 affected has Jashodanagar+Ghodasar+Maninagar",
      all(p in n1["affected_places"] for p in ("Jashodanagar", "Ghodasar", "Maninagar", "Nathalal Zagda Bridge")))
check("N1 alternative routes grouped (Maninagar BRTS segment + Khokhra via-chain)",
      [r["display"] for r in n1["alternative_routes"]] ==
      ["BRTS corridor (Maninagar)", "Khokhra via L.G. Corner → Siddhi Vinayak Circle → Hedki Garden → Anupam Bridge"])
check("N1 segment model: closed BRTS segment affected, Maninagar BRTS segment alternative",
      "BRTS corridor (Jashodanagar-Ghodasar)" in n1["affected_places"]
      and "Maninagar" not in n1["alternative_places"]
      and "BRTS corridor (Maninagar)" in n1["alternative_places"])
check("N1 confidence high", n1["confidence"] == "high")
check("N1 provenance covers affected places", set(n1["provenance"]["affected"]) == set(n1["affected_places"]))

n2 = load("02-makarba-underpass-closure.txt")
check("N2 Gujarati window 2026-12-05 -> 2027-02-04", n2["window"]["start"] == "2026-12-05" and n2["window"]["end"] == "2027-02-04")
check("N2 midnight boundaries pinned", n2["window"]["start_dt"] == "2026-12-05T00:00:00" and n2["window"]["end_dt"] == "2027-02-04T00:00:00")
check("N2 affected has Makarba underpass+Sarkhej+SG Highway",
      all(p in n2["affected_places"] for p in ("Makarba underpass", "Sarkhej", "SG Highway")))
check("N2 alternative routes are the three diversions only",
      [r["display"] for r in n2["alternative_routes"]] ==
      ["Makarba overbridge", "LC-24", "LC-26 (Katariya underpass)"])
check("N2 no affected place leaks into alternative core",
      not (set(n2["alternative_places"]) & set(n2["affected_places"])))
check("N2 negated 'cannot use' is not an alternative",
      "Makarba underpass" not in n2["alternative_places"])
check("N2 confidence high", n2["confidence"] == "high")
check("N2 source short code", n2["source_short"] == "GSTV 4Dec")

n3 = load("03-train-diversions-gandhinagar.txt")
check("N3 crossing window datetimes", n3["window"]["start_dt"] == "2026-12-05T08:00:00" and n3["window"]["end_dt"] == "2026-12-07T20:00:00")
check("N3 diversion until 2026-12-21", n3["window"]["diversion_until"] == "2026-12-21")
check("N3 stoppages exact six", n3["extra_stoppages"] == ["Mehsana", "Palanpur", "Abu Road", "Phalna", "Marwar", "Pali Marwar"])
check("N3 sub-windows split road vs rail",
      [(s["type"], s["end"]) for s in n3["sub_windows"]] == [("road", "2026-12-07"), ("rail", "2026-12-21")])
check("N3 road sub-window places are crossing only",
      n3["sub_windows"][0]["places"] == ["Adaraj Moti", "Gandhinagar"])
check("N3 rail places derived from diversion sentence (no hard-coded corridor)",
      all(p in n3["sub_windows"][1]["places"] for p in ("Ahmedabad", "Mehsana", "Palanpur")))
check("N3 road alternative missing flagged -> confidence medium",
      n3["road_alternative_missing"] is True and n3["confidence"] == "medium")
check("N3 kind mixed", n3["kind"] == "mixed")

a, b, c, d = SAMPLE_COMMUTERS
check("A (Maninagar/Ghodasar) alerted by N1", build_alert(n1, a, TODAY) is not None)
check("B (Sarkhej/SG Hwy) alerted by N2", build_alert(n2, b, TODAY) is not None)
check("C (Mehsana) alerted by N3 rail window", build_alert(n3, c, TODAY) is not None)
check("D (no overlap) alerted by none",
      all(build_alert(n, d, TODAY) is None for n in (n1, n2, n3)))
gandhi = {"name": "Gandhinagar road commuter (test)", "routes": ["Gandhinagar"], "lang": "en"}
check("Gandhinagar commuter alerted on 7 Dec (crossing live)", build_alert(n3, gandhi, TODAY) is not None)
check("Gandhinagar commuter NOT alerted on 8 Dec (road window expired, rail continues)",
      build_alert(n3, gandhi, date(2026, 12, 8)) is None)
check("Mehsana commuter still alerted on 8 Dec (rail window live)",
      build_alert(n3, c, date(2026, 12, 8)) is not None)
khokhra = {"name": "Khokhra-only commuter (test)", "routes": ["Khokhra"], "lang": "en"}
check("Alternative-only place (Khokhra) sends no alert", build_alert(n1, khokhra, TODAY) is None)

alert_a = build_alert(n1, a, TODAY)
r_gu = render_alert(n1, alert_a, "gu")
check("Gujarati render localizes places + months", "મણિનગર" in r_gu["whatsapp"] and "ડિસેમ્બર" in r_gu["whatsapp"])
check("Gujarati render shows grouped routes", "ખોખરા" in r_gu["whatsapp"] and "અનુપમ બ્રિજ" in r_gu["whatsapp"])
check("SMS carries source code, no URL, stays short",
      "Src: The Live Ahmedabad 2Dec" in r_gu["sms"] and "http" not in r_gu["sms"] and r_gu["sms_chars"] <= 320)
check("WhatsApp render carries full source URL", r_gu["whatsapp"].count("http") == 1)
alert_c = build_alert(n3, c, TODAY)
r_hi = render_alert(n3, alert_c, "hi")
check("Hindi render localizes places + stoppages", "आपका रूट" in r_hi["whatsapp"] and "पाली मारवाड़" in r_hi["whatsapp"])
check("Stoppages not duplicated as alternative line", r_hi["whatsapp"].count("पाली मारवाड़") == 1)
alert_g = build_alert(n3, gandhi, TODAY)
r_g = render_alert(n3, alert_g, "en")
check("Road alert flags missing road alternative", "No alternative route is stated" in r_g["whatsapp"])

# English negation: "cannot be used" must classify as closure, not alternative
neg = parse_transport_notice(
    "Subject: Test\nFrom: Test (reported by Test, 1 Dec 2026)\nSource: https://example.invalid\n\n"
    "The Maninagar underpass cannot be used from December 5, 2026, to December 9, 2026. "
    "Commuters can travel via Khokhra.", "neg-test", TODAY)
check("English 'cannot be used' -> closure, via-route -> alternative",
      "Maninagar" in neg["affected_places"] and "Khokhra" in neg["alternative_places"])

# Held-out generalisation: BRTS RTO Circle notice (gazetteer/cues never tuned on it)
h = parse_transport_notice(
    (HERE / "notices_heldout" / "04-brts-rto-circle-stop-shifted.txt").read_text(encoding="utf-8"),
    "heldout", TODAY)
check("Held-out: parses without crash, kind road_closure", h["kind"] == "road_closure")
check("Held-out: honest low confidence (no explicit dates, unseen places)", h["confidence"] == "low")
check("Held-out: no false alert to sample commuters",
      all(build_alert(h, x, TODAY) is None for x in SAMPLE_COMMUTERS))
print(f"  INFO  held-out extracted: window={h['window']} affected={h['affected_places']} routes={h['alternative_routes']}")

result = run_demo(TODAY, SAMPLE_COMMUTERS)
check("Demo sends exactly 3 alerts", len(result["alerts"]) == 3)
check("Every WhatsApp alert carries its source URL", all(x["rendered"]["whatsapp"].count("http") == 1 for x in result["alerts"]))
check("Every SMS alert carries a source code", all("Src:" in x["rendered"]["sms"] for x in result["alerts"]))

print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
raise SystemExit(1 if failed else 0)
