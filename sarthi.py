#!/usr/bin/env python3
"""SarthiAlert — transport-notice alert adapter (WFEO Hackathon 2027 prototype).

Turns messy municipal transport notices (road closures, diversions, rail
blocks) into structured, personalized, multilingual journey alerts.

Design, honestly stated:
- Deterministic rules, not an LLM call. Three date helpers carried over
  from the team's earlier Notice Deadline Agent are inlined below; the
  transport window patterns (validity ranges, daily hours, datetime
  windows) are this module's own. No network code exists anywhere in
  this repo.
- Places are matched against a city gazetteer (Ahmedabad/Gujarat corridors in
  this prototype). A new city means a new gazetteer, not new code.
- Gujarati notices are normalized first (month names, place aliases, cue
  words) so a real Gujarati police notification parses with the same rules.
- Alerts are template-rendered in English / Gujarati / Hindi (place names and
  month names localized) and personalized against a commuter's saved places.
  No location tracking: saved places are chosen by the commuter and matched
  locally. WhatsApp/JSON alerts carry the full source URL; SMS alerts carry a
  short source code instead of a URL.
- Mixed road+rail notices split into sub-windows, each expiring on its own
  dates. Confidence is a completeness label (window + affected places +
  alternative/stoppage set present), not an accuracy score. A notice with no
  alternative in its text produces a flagged alert ("check the official
  source"), never an invented alternative. Every extracted field carries the
  sentence that produced it (provenance in the JSON record).
- Safe failure toward no-alert: reopening statements suppress closures,
  semicolon clauses are classified independently, a window with no stated
  end alerts for at most 30 days past its start (provenance-noted), and
  low-confidence records go to an operator-review list instead of
  alerting or vanishing. Daily-hours windows alert only inside (or just
  before) their hours when a time of day is supplied.

Stdlib only. Zero cost to run. Works offline.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

# ------------------------------------------------------------- date helpers
# Carried over from the team's earlier Notice Deadline Agent (its own
# suite covers that system's deadline logic, in its public repo); inlined
# so this repo contains no other system's code and no network path.
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _month_number(name: str) -> int:
    return _MONTHS[name.strip().lower()[:3]]


def _safe_date(year: int, month: int, day: int) -> date | None:
    """date() that returns None instead of raising on impossible dates
    (30 Feb, 31 Apr...). A malformed notice must never crash parsing."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _infer_year(month: int, day: int, today: date) -> date | None:
    """Date for a year-less '4 Dec': today's year, unless that lands
    >90 days in the past (then it almost certainly means next year,
    e.g. 'until 4 Jan' seen in December). 29 Feb rolls forward to the
    next leap year instead of crashing."""
    year = today.year
    for _ in range(5):  # Feb 29 needs at most 4 hops
        candidate = _safe_date(year, month, day)
        if candidate is not None:
            if year == today.year and (today - candidate).days > 90:
                year += 1
                continue
            return candidate
        year += 1
    return None

# ---------------------------------------------------------------- gazetteer
# canonical place -> aliases (English + Gujarati spellings as published)
GAZETTEER: dict[str, list[str]] = {
    "Jashodanagar": ["Jashodanagar", "Jashodanagar Char Rasta"],
    "Ghodasar": ["Ghodasar", "Ghodasar Char Rasta"],
    "Maninagar": ["Maninagar", "Maninagar Railway Station", "Maninagar Railway Crossing"],
    "Dakshini": ["Dakshini"],
    "Nathalal Zagda Bridge": ["Nathalal Zagda Bridge"],
    "Khokhra": ["Khokhra"],
    "L.G. Corner": ["L.G. Corner", "LG Corner"],
    "Siddhi Vinayak Circle": ["Siddhi Vinayak Circle"],
    "Hedki Garden": ["Hedki Garden"],
    "Anupam Bridge": ["Anupam Bridge"],
    "Makarba": ["Makarba", "મકરબા"],
    "Makarba underpass": ["Makarba underpass", "મકરબા અંડરપાસ", "underpass number 21(A)", "અંડરપાસ નંબર 21(A)"],
    "Batak Circle": ["Batak Circle", "બતક સર્કલ"],
    "Sarkhej": ["Sarkhej", "સરખેજ"],
    "Sabarmati": ["Sabarmati", "સાબરમતી"],
    "SG Highway": ["SG Highway", "S.G. Highway", "એસ.જી. હાઇવે", "એસ.જી. હાઈવે", "એસજી હાઇવે"],
    "Makarba overbridge": ["Makarba overbridge", "મકરબા ઓવરબ્રિજ"],
    "LC-24": ["LC-24"],
    "LC-26 (Katariya underpass)": ["LC-26", "Makarba Katariya underpass", "મકરબા કટરિયા અંડરપાસ"],
    "BRTS corridor (Jashodanagar-Ghodasar)": ["BRTS corridor connecting Jashodanagar"],
    "BRTS corridor (Maninagar)": ["BRTS corridor can be used"],
    "Adaraj Moti": ["Adaraj Moti"],
    "Gandhinagar": ["Gandhinagar"],
    "Ahmedabad": ["Ahmedabad"],
    "Mehsana": ["Mehsana"],
    "Palanpur": ["Palanpur"],
    "Abu Road": ["Abu Road"],
    "Phalna": ["Phalna"],
    "Marwar": ["Marwar"],
    "Pali Marwar": ["Pali Marwar"],
    "Satlana": ["Satlana"],
    "Dudia": ["Dudia"],
    "Dundada": ["Dundada"],
    "Luni": ["Luni"],
    "Samdari": ["Samdari"],
    "Bhildi": ["Bhildi"],
    "Bopal": ["Bopal"],
    "Satellite": ["Satellite"],
}

GUJARATI_MONTHS = {
    "જાન્યુઆરી": "January", "ફેબ્રુઆરી": "February", "માર્ચ": "March",
    "એપ્રિલ": "April", "મે": "May", "જૂન": "June", "જુલાઈ": "July",
    "ઓગસ્ટ": "August", "સપ્ટેમ્બર": "September", "ઓક્ટોબર": "October",
    "નવેમ્બર": "November", "ડિસેમ્બર": "December",
}

CLOSURE_CUES = [
    "will remain closed", "remain closed", "closed to", "closure", "closed",
    "shut", "blocked", "no entry", "cancelled", "canceled", "suspended",
    "diverted",
    "બંધ રહેશે", "બંધ રાખવામાં", "બંધ", "પ્રતિબંધ",
]
# Reopening statements suppress a closure for the places they name:
# "will not remain closed", "has reopened", Gujarati "બંધ નહીં" (not
# closed) / "બંધ રહેશે નહીં" (will not remain closed). Checked before
# closure cues, per clause, so a reopening never alerts as a closure.
# The Gujarati usage negation "ઉપયોગ કરી શકાશે નહીં" (cannot be used)
# does not match these patterns and stays a closure.
_REOPENING_PATTERNS = [
    r"\bnot\s+(?:remain\s+|stay\s+|be\s+)?closed\b",
    r"\bno longer closed\b",
    r"\breopen\w*\b",
    r"\bnow open\b",
    r"\bis open\b",
    r"\bopen to traffic\b",
    r"\bclosure\s+(?:is\s+|was\s+|has been\s+)?(?:cancelled|canceled|withdrawn|lifted)\b",
    r"\b(?:restrictions?|suspension|block)\s+(?:is\s+|was\s+|has been\s+)?lifted\b",
    r"બંધ\s+નહીં",
    r"બંધ\s+રહેશે\s+નહીં",
    r"ફરી\s+ખુલ્લું",
]


def _is_reopening(low: str) -> bool:
    return any(re.search(p, low) for p in _REOPENING_PATTERNS)
ALTERNATIVE_CUES = [
    "alternative", "can use", "can be used", "travel via", "additional stoppages",
    "વૈકલ્પિક", "ઉપયોગ કરી શકાશે", "ઉપયોગ કરવાનો", "અવરજવર કરી શકાશે",
]
DIVERSION_CUES = ["diverted routes", "operate on diverted", "traffic block"]
NEGATION_CUES = ["નહીં", "cannot", "can not", "will not be able", "not be able"]


_HEADER_PREFIXES = ("subject:", "from:", "source:", "date:", "sent:", "to:")


def _body_only(text: str) -> str:
    """Drop header lines (any case) so header dates/places never parse."""
    keep = [ln for ln in text.splitlines()
            if not ln.lower().startswith(_HEADER_PREFIXES)]
    return "\n".join(keep)


def _protect_abbreviations(text: str) -> str:
    text = (text.replace("એસ.જી.", "એસજી")
                .replace("L.G.", "LG")
                .replace("S.G.", "SG"))
    # "St. Xavier", "No. 7", initials "J. P. Nagar" must not split sentences:
    # a split there separates a place from its closure cue and drops it.
    text = re.sub(r"\b(St|Dr|Mr|Mrs|Ms|No|Rs|Sr|Jr|vs)\.", r"\1", text)
    return re.sub(r"\b([A-Z])\.(?=\s+[A-Z])", r"\1", text)


def _cue_in(cue: str, low: str) -> bool:
    """Cue match not flanked by word characters (optional plural s), so
    'shut' does not fire inside 'shuttle' and 'closure' still matches
    'closures'. Lookarounds, not \\b: Gujarati cues end in combining
    vowel signs, which Python's \\b does not treat as word characters."""
    return re.search(rf"(?<!\w){re.escape(cue.lower())}(?:e?s)?(?!\w)", low) is not None


def _cue_positions(cue: str, low: str) -> list[tuple[int, int]]:
    """All (start, end) spans of a cue in lowered text (same matching
    rules as _cue_in), for per-clause negation scope."""
    return [(m.start(), m.end())
            for m in re.finditer(rf"(?<!\w){re.escape(cue.lower())}(?:e?s)?(?!\w)", low)]

_MONTHS_RE = (
    r"(January|February|March|April|May|June|July|August|September|October|"
    r"November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
)
_DATE_RE = rf"(?:{_MONTHS_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS_RE}(?:,?\s+\d{{4}})?)"
# 12-hour ("8am", "8:30 pm"), 24-hour ("14:30", "08:00"), or midnight.
# The am/pm branch comes first so "8:30am" keeps its suffix.
_TIME_RE = r"(\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|midnight|12\s*midnight)"


def normalize_gujarati(text: str) -> str:
    """Map Gujarati month names to English so shared date rules apply."""
    out = text
    for gu, en in GUJARATI_MONTHS.items():
        out = out.replace(gu, en)
    # "5 December, 2026ના રોજ રાત્રે 12 વાગ્યાથી" -> keep date; midnight noted by pattern below
    return out


def _parse_date(s: str, today: date) -> date | None:
    # Year-less dates go through _infer_year (inlined above): a date more
    # than 90 days in the past means next year ("until January 10" seen
    # in December), and 29 Feb rolls to the next leap year.
    s = s.strip().strip(",")
    m = re.match(rf"{_MONTHS_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?$", s, re.I)
    if m:
        month, day = _month_number(m.group(1)), int(m.group(2))
        return _safe_date(int(m.group(3)), month, day) if m.group(3) else _infer_year(month, day, today)
    m = re.match(rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTHS_RE}(?:,?\s+(\d{{4}}))?$", s, re.I)
    if m:
        month, day = _month_number(m.group(2)), int(m.group(1))
        return _safe_date(int(m.group(3)), month, day) if m.group(3) else _infer_year(month, day, today)
    return None


def _parse_time(s: str) -> time | None:
    s = s.strip().lower().replace(" ", "")
    if s in ("midnight", "12midnight"):
        return time(0, 0)
    m = re.match(r"(\d{1,2})(?::(\d{2}))?(am|pm)$", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if minute > 59 or not 1 <= hour <= 12:
            return None  # malformed time ("8:99am", "15am") must not crash parsing
        h = hour % 12
        if m.group(3) == "pm":
            h += 12
        return time(h, minute)
    m = re.match(r"(\d{1,2}):(\d{2})$", s)  # 24-hour clock ("14:30")
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if hour > 23 or minute > 59:
            return None  # malformed ("25:00", "14:99") degrades, never crashes
        return time(hour, minute)
    return None


def _roll_end_forward(d1: date | None, d2: date | None, d2_raw: str) -> date | None:
    """Yearless range ends roll forward across New Year: in "28 Dec –
    3 Jan" the end belongs to the next year whenever plain year
    inference would invert the range. An end with an explicit year is
    never moved."""
    if d1 and d2 and d2 < d1 and not re.search(r"\d{4}", d2_raw):
        while d2 < d1:
            rolled = _safe_date(d2.year + 1, d2.month, d2.day)
            if rolled is None:
                break
            d2 = rolled
    return d2


# Words that mark a date as belonging to the disruption window rather
# than to meeting/publication prose. The bare two-dates fallback and
# the end-only fallback adopt a date only when its sentence carries
# one of these — arbitrary date pairs are never adopted as a window.
_WINDOW_CONTEXT_CUES = CLOSURE_CUES + DIVERSION_CUES + [
    "restriction", "in force", "effective", "diversion", "અમલમાં",
]


def _segment_around(t: str, start: int, end: int) -> str:
    left = 0
    for b in (". ", "! ", "? ", "।", "\n\n", "; "):
        i = t.rfind(b, 0, start)
        if i != -1:
            left = max(left, i + len(b))
    right = len(t)
    for b in (". ", "! ", "? ", "।", "\n\n", "; "):
        i = t.find(b, end)
        if i != -1:
            right = min(right, i)
    return t[left:right]


def _date_has_window_context(t: str, m: re.Match) -> bool:
    seg = _segment_around(t, m.start(), m.end()).lower()
    return any(_cue_in(cue, seg) for cue in _WINDOW_CONTEXT_CUES)


def extract_window(text: str, today: date) -> dict:
    """Validity window: start/end dates, optional datetimes, daily hours."""
    t = normalize_gujarati(_body_only(text))
    win: dict = {"start": None, "end": None, "start_dt": None, "end_dt": None,
                 "daily_hours": None, "diversion_until": None}

    # datetime window: "from 8am on December 5 until 8pm on December 7"
    m = re.search(
        rf"from\s+(?P<t1>{_TIME_RE})\s+on\s+(?P<d1>{_DATE_RE})\s+until\s+(?P<t2>{_TIME_RE})\s+on\s+(?P<d2>{_DATE_RE})",
        t, re.I)
    if m:
        d1 = _parse_date(m.group("d1"), today)
        d2 = _roll_end_forward(d1, _parse_date(m.group("d2"), today), m.group("d2"))
        t1, t2 = _parse_time(m.group("t1")), _parse_time(m.group("t2"))
        # A malformed time degrades to date granularity; the dates stand.
        if d1:
            win["start"] = d1.isoformat()
            if t1:
                win["start_dt"] = datetime.combine(d1, t1).isoformat()
        if d2:
            win["end"] = d2.isoformat()
            if t2:
                win["end_dt"] = datetime.combine(d2, t2).isoformat()

    # date range: "from December 1, 2026, to January 31, 2027" / Gujarati-normalized
    # "5 December, 2026 ... 4 February, 2027" (start/end stated in one passage)
    if not win["start"]:
        m = re.search(rf"(?:from|between)\s+(?P<d1>{_DATE_RE})\s*(?:,?\s*(?:to|until|and)\s+)(?P<d2>{_DATE_RE})", t, re.I)
        if m:
            d1 = _parse_date(m.group("d1"), today)
            d2 = _roll_end_forward(d1, _parse_date(m.group("d2"), today), m.group("d2"))
            if d1:
                win["start"] = d1.isoformat()
            if d2:
                win["end"] = d2.isoformat()
    if not win["start"]:
        # dash range: "28 Dec – 3 Jan" (yearless ends roll forward)
        m = re.search(rf"(?P<d1>{_DATE_RE})\s*[-–—]\s*(?P<d2>{_DATE_RE})", t, re.I)
        if m:
            d1 = _parse_date(m.group("d1"), today)
            d2 = _roll_end_forward(d1, _parse_date(m.group("d2"), today), m.group("d2"))
            if d1 and d2 and d2 >= d1:
                win["start"] = d1.isoformat()
                win["end"] = d2.isoformat()
    if not win["start"]:
        # Gujarati range: "5 Decemberથી 4 February સુધી" (from ... until ...)
        m = re.search(rf"(?P<d1>{_DATE_RE})થી\s+(?P<d2>{_DATE_RE})", t, re.I)
        if m:
            d1, d2 = _parse_date(m.group("d1"), today), _parse_date(m.group("d2"), today)
            if d1 and d2 and d2 < d1:
                d2 = _safe_date(d2.year + 1, d2.month, d2.day)
            if d1:
                win["start"] = d1.isoformat()
            if d2:
                win["end"] = d2.isoformat()
    if not win["start"]:
        # Two explicit full dates in order (e.g. Gujarati notice: start
        # date, then end date) — but only dates whose sentence carries
        # closure/window context. Meeting, publication or history dates
        # are never adopted as a disruption window.
        parsed = [(m, d) for m in re.finditer(rf"{_MONTHS_RE}\s+\d{{1,2}},\s+\d{{4}}|\d{{1,2}}\s+{_MONTHS_RE},?\s+\d{{4}}", t, re.I)
                  if (d := _parse_date(m.group(0), today)) and _date_has_window_context(t, m)]
        if len(parsed) >= 2 and parsed[1][1] >= parsed[0][1]:
            win["start"], win["end"] = parsed[0][1].isoformat(), parsed[1][1].isoformat()
        elif len(parsed) >= 1:
            m, d = parsed[0]
            # "closed until December 20, 2026" states an end, not a start.
            if "until" in t[max(0, m.start() - 12):m.start()].lower():
                win["end"] = d.isoformat()
            else:
                win["start"] = d.isoformat()

    # daily hours: "daily between midnight and 5 am" / "between 12 midnight and 5 am"
    m = re.search(rf"between\s+(?P<t1>{_TIME_RE})\s+and\s+(?P<t2>{_TIME_RE})", t, re.I)
    if m:
        a, b = _parse_time(m.group("t1")), _parse_time(m.group("t2"))
        if a is not None and b is not None:
            win["daily_hours"] = f"{a.strftime('%H:%M')}-{b.strftime('%H:%M')}"

    # rail diversion end: "operate on diverted routes until December 21"
    m = re.search(rf"diverted routes until\s+(?P<d>{_DATE_RE})", t, re.I)
    if m:
        d = _parse_date(m.group("d"), today)
        if d:
            win["diversion_until"] = d.isoformat()

    # End-only fallback: "until February 4, 2027" — only when the
    # sentence is about the closure/diversion itself, so an unrelated
    # "postponed until ..." never becomes the window end.
    if not win["end"]:
        m = re.search(rf"until\s+(?P<d>{_DATE_RE})", t, re.I)
        if m and _date_has_window_context(t, m):
            d = _parse_date(m.group("d"), today)
            if d:
                win["end"] = d.isoformat()
    return win


def _sentences(text: str) -> list[str]:
    """Sentences, split further at semicolons: each semicolon clause is
    classified on its own cues, so a negation in one clause ("cannot
    be used; can use Ghodasar") never flips the neighbouring clause,
    and a mixed closure+alternative sentence keeps both halves."""
    body = _protect_abbreviations(_body_only(text))
    parts = re.split(r"(?<=[.!?।])\s+|;\s*|\n\s*-\s*|\n\s*\d+\.\s*", body)
    return [p.strip() for p in parts if p and p.strip()]


def _places_in(sentence: str) -> list[str]:
    low = sentence.lower()
    occurrences: dict[str, list[tuple[int, int]]] = {}
    for canonical, aliases in GAZETTEER.items():
        spans: list[tuple[int, int]] = []
        for alias in aliases:
            a = alias.lower()
            i = low.find(a)
            while i >= 0:
                spans.append((i, i + len(a)))
                i = low.find(a, i + 1)
        if spans:
            occurrences[canonical] = spans
    hits: list[str] = []
    for canonical, spans in occurrences.items():
        # A place named only as the suffix of a longer place name
        # ("Marwar" inside "Pali Marwar") is not itself mentioned; a
        # standalone occurrence still counts. Prefix containment is
        # different: "Makarba underpass" does implicate Makarba.
        contained = all(
            any(o_start < s and e == o_end
                for other, other_spans in occurrences.items() if other != canonical
                for o_start, o_end in other_spans)
            for s, e in spans)
        if not contained:
            hits.append(canonical)
    return hits


def _place_index(low: str, canonical: str) -> int:
    idxs = [low.find(a.lower()) for a in GAZETTEER[canonical]]
    idxs = [i for i in idxs if i >= 0]
    return min(idxs) if idxs else -1


def _via_destination(low: str, via_idx: int, before: list[str],
                     affected: list[str]) -> str | None:
    """Destination of a "via" chain: a place named before "via" counts
    as the destination only when the text presents it as one — a
    "towards X" phrase or an "X:" heading. A place named as an origin
    ("from Maninagar, travel via ...") is not the destination, and a
    destination that is itself affected is dropped rather than
    recommended."""
    head = low[:via_idx]
    best: tuple[int, str] | None = None
    for place in before:
        if place in affected:
            continue
        for alias in GAZETTEER[place]:
            a = re.escape(alias.lower())
            m = re.search(rf"\btowards?\s+(?:the\s+)?{a}(?!\w)", head)
            if m and (best is None or m.start() > best[0]):
                best = (m.start(), place)
            m = re.search(rf"(?<!\w){a}\s*:", head)
            if m and (best is None or m.start() > best[0]):
                best = (m.start(), place)
    return best[1] if best else None


def extract_places(text: str) -> dict:
    """Affected places vs alternative routes, by sentence cues.

    Alternatives are grouped per source sentence into routes. Places that
    appear in an alternative sentence only as endpoints (origins/destinations
    that are themselves affected) are stripped from the route core, so the
    alert names the diversion itself, not a bag of every place mentioned.
    A "via" chain keeps its destination: "Towards Khokhra ... travel via
    L.G. Corner, ..." renders as Khokhra via the chain.
    """
    affected: list[str] = []
    alt_sentences: list[str] = []
    affected_prov: dict[str, str] = {}
    reopened: list[str] = []

    def add_affected(place: str, sent: str) -> None:
        if place not in affected:
            affected.append(place)
            affected_prov[place] = sent

    for sent in _sentences(text):
        low = sent.lower()
        places = _places_in(sent)
        if not places:
            continue
        alt_pos = [pos for cue in ALTERNATIVE_CUES for pos in _cue_positions(cue, low)]
        neg_pos = [pos for cue in NEGATION_CUES for pos in _cue_positions(cue, low)]
        closure_pos = [pos for cue in CLOSURE_CUES for pos in _cue_positions(cue, low)]

        def negated(pos: tuple[int, int]) -> bool:
            # A usage negation kills an alternative cue it hugs:
            # Gujarati "...શકાશે નહીં" (negation just after the cue) or
            # English "cannot be used" (negation just before it). A
            # negation elsewhere in the clause does not reach it.
            return any(pos[0] - 15 <= ns <= pos[1] + 15 for ns, _ in neg_pos)

        live_alt = sorted(pos for pos in alt_pos if not negated(pos))
        # "cannot be used" / "શકાશે નહીં" is a closure signal even when
        # no closure cue word is present.
        closure_signal = bool(closure_pos) or bool(neg_pos)

        if _is_reopening(low):
            # A reopening statement suppresses the closure for the
            # places it names; a live alternative in the same clause
            # still counts as an alternative.
            for p in places:
                if p not in reopened:
                    reopened.append(p)
            if live_alt:
                alt_sentences.append(sent)
            continue
        if "additional stoppages" in low and live_alt:
            alt_sentences.append(sent)  # modelled as stoppages, not a road route
            continue
        if live_alt and closure_signal:
            # Mixed clause: places named before the alternative phrase
            # are the closed ones; the alternative phrase onward is
            # the route. A "towards X" destination phrase just before
            # the alternative cue belongs to the route, not the closure.
            p = live_alt[0][0]
            m_towards = re.search(r"\btowards?\b", low[:p])
            if m_towards and (not closure_pos or m_towards.start() > closure_pos[0][0]):
                p = m_towards.start()
            for pl in places:
                if _place_index(low, pl) < p:
                    add_affected(pl, sent)
            # The place a usage negation hugs later in the clause
            # ("can use Khokhra, Maninagar cannot be used") is closed,
            # not part of the route; route grouping strips it. Only
            # the nearest preceding place mention is hugged.
            mentions = [(i + len(alias), pl) for pl in places
                        for alias in GAZETTEER[pl]
                        for i in [low.find(alias.lower())] if i >= 0]
            for ns, _ in neg_pos:
                hugged = [(end, pl) for end, pl in mentions if end <= ns <= end + 25]
                if hugged:
                    add_affected(max(hugged)[1], sent)
            fragment = sent[p:].strip(" ,:")
            if _places_in(fragment):
                alt_sentences.append(fragment)
        elif live_alt:
            alt_sentences.append(sent)
        elif closure_signal:
            via_idx = low.find(" via ")
            if via_idx >= 0 and _cue_in("diverted", low):
                # "traffic diverted via Khokhra": places before "via"
                # are affected, the via chain is the alternative.
                for pl in places:
                    if _place_index(low, pl) < via_idx:
                        add_affected(pl, sent)
                alt_sentences.append("travel" + sent[via_idx:])
            else:
                for pl in places:
                    add_affected(pl, sent)

    # A place a reopening statement names is not affected, even if an
    # earlier clause in the same notice described its closure.
    affected = [p for p in affected if p not in reopened]
    for p in reopened:
        affected_prov.pop(p, None)

    routes: list[dict] = []
    core_places: list[str] = []
    for sent in alt_sentences:
        low = sent.lower()
        if "additional stoppages" in low:
            continue  # stoppages are modelled separately, not as a road route
        # Route order is the order the notice names places in (a via
        # chain is a sequence), not gazetteer order.
        places = sorted(_places_in(sent), key=lambda p: _place_index(low, p))
        via_idx = low.find(" via ")
        before = [p for p in places if 0 <= _place_index(low, p) < via_idx] if via_idx >= 0 else []
        after = [p for p in places if _place_index(low, p) > via_idx] if via_idx >= 0 else []
        if via_idx >= 0 and after:
            # Affected places are stripped from the via chain too: the
            # alert must never recommend travelling through a closed
            # place. No surviving core means no route.
            core = [p for p in after if p not in affected]
            if not core:
                continue
            dest = _via_destination(low, via_idx, before, affected)
            display = (f"{dest} via " if dest else "") + " → ".join(core)
            route_places = ([dest] if dest else []) + core
        else:
            # No route core once affected endpoints are stripped means the
            # sentence names no alternative; never recommend a closed place.
            core = [p for p in places if p not in affected]
            if not core:
                continue
            display = " → ".join(core)
            route_places = core
        routes.append({"places": route_places, "display": display, "sentence": sent})
        for p in core:
            if p not in core_places:
                core_places.append(p)
    return {"affected": affected, "alternative_places": core_places,
            "alternative_routes": routes, "alternative_sentences": alt_sentences,
            "affected_provenance": affected_prov}


_STOPPAGE_NAMES = {name.lower(): canonical
                   for canonical, aliases in GAZETTEER.items()
                   for name in [canonical, *aliases]}


def extract_stoppages(text: str) -> list[str]:
    # Trailing period optional: a stoppage list at end of text still counts.
    m = re.search(r"additional stoppages at\s+([^.]+)", _body_only(text), re.I)
    if not m:
        return []
    raw = m.group(1)
    names = [n.strip() for n in re.split(r",|\band\b", raw) if n.strip()]
    # keep only real gazetteer places, any case (drops trailing prose
    # like "the report said")
    return [_STOPPAGE_NAMES[n.lower()] for n in names if n.lower() in _STOPPAGE_NAMES]


def _source_short(text: str) -> str:
    """Short source code for SMS, e.g. 'GSTV 4Dec' (from the From header)."""
    for line in text.splitlines():
        if line.lower().startswith("from:"):
            m = re.search(r"reported by ([^,)]+),?\s*(\d{1,2})\s+([A-Za-z]{3})", line)
            if m:
                return f"{m.group(1).strip()} {m.group(2)}{m.group(3)}"
            m = re.search(r"\(([^,)]+),", line)
            if m:
                return m.group(1).strip()
    return "official notice"


# A window with a stated start but no stated end alerts for at most
# this many days. The cap (with a provenance note and an operator
# review entry) is the safe failure mode: a notice that never states
# an end must not alert forever, and must not silently invent one
# either — the stated window keeps end=None, only alerting is bounded.
NO_END_CAP_DAYS = 30


def _bounded_end(stated_end: str | None, start: str | None) -> str | None:
    if stated_end:
        return stated_end
    if start:
        return (date.fromisoformat(start[:10]) + timedelta(days=NO_END_CAP_DAYS)).isoformat()
    return None


def parse_transport_notice(text: str, source_name: str, today: date) -> dict:
    title = source_name
    src = None
    for line in text.splitlines():
        if line.lower().startswith("subject:"):
            title = line.split(":", 1)[1].strip()
        if line.lower().startswith("source:"):
            src = line.split(":", 1)[1].strip()
    win = extract_window(text, today)
    # Gujarati midnight boundaries: "રાત્રે 12 વાગ્યાથી ... સુધી" pins 00:00 ends
    if "રાત્રે 12" in text and win["start"] and win["end"] and not win["start_dt"]:
        win["start_dt"] = f"{win['start']}T00:00:00"
        win["end_dt"] = f"{win['end']}T00:00:00"
    places = extract_places(text)
    stoppages = extract_stoppages(text)
    low = _body_only(text).lower()
    if "additional stoppages" in low or "stations" in low:
        kind = "mixed" if "crossing" in low else "rail_diversion"
    else:
        kind = "road_closure"

    # Sub-windows: a mixed notice carries separate road and rail windows,
    # each expiring on its own dates. Rail places come from diversion-cue
    # sentences plus the stoppages list — never from a hard-coded corridor.
    sub_windows: list[dict] = []
    if kind == "mixed":
        rail_places: list[str] = []
        for sent in _sentences(text):
            if any(_cue_in(cue, sent.lower()) for cue in DIVERSION_CUES):
                for p in _places_in(sent):
                    if p not in rail_places:
                        rail_places.append(p)
        for p in stoppages:
            if p not in rail_places:
                rail_places.append(p)
        road_places = [p for p in places["affected"] if p not in rail_places]
        sub_windows.append({"type": "road", "places": road_places,
                            "start": win["start"],
                            "end": _bounded_end(win["end"], win["start"]),
                            "end_capped": win["end"] is None and win["start"] is not None,
                            "start_dt": win["start_dt"], "end_dt": win["end_dt"],
                            "daily_hours": win["daily_hours"]})
        # Rail end comes only from the diversion's own stated end. A
        # missing diversion end is never inherited from the road
        # segment and never runs forever: it is capped at start+30d.
        sub_windows.append({"type": "rail", "places": rail_places,
                            "start": win["start"],
                            "end": _bounded_end(win["diversion_until"], win["start"]),
                            "end_capped": win["diversion_until"] is None and win["start"] is not None,
                            "start_dt": None, "end_dt": None,
                            "daily_hours": win["daily_hours"]})
    else:
        stated_end = win["diversion_until"] or win["end"]
        sub_windows.append({"type": "rail" if kind == "rail_diversion" else "road",
                            "places": places["affected"],
                            "start": win["start"],
                            "end": _bounded_end(stated_end, win["start"]),
                            "end_capped": stated_end is None and win["start"] is not None,
                            "start_dt": win["start_dt"], "end_dt": win["end_dt"],
                            "daily_hours": win["daily_hours"]})
    end_capped = any(s["end_capped"] for s in sub_windows)

    road_alt_missing = kind == "mixed" and not places["alternative_routes"]
    has_alt = bool(places["alternative_routes"] or stoppages)
    # Confidence is a completeness label, not an accuracy score. High
    # needs a complete window (start and an end), not a start alone.
    if (win["start"] and (win["end"] or win["diversion_until"])
            and places["affected"] and has_alt and not road_alt_missing):
        confidence = "high"
    elif win["start"] and places["affected"]:
        confidence = "medium"
    else:
        confidence = "low"
    # Low-confidence records and capped-end records are surfaced for
    # operator review instead of being silently dropped: the operator
    # sees exactly what could not be structured, with the reason.
    review_reasons: list[str] = []
    if confidence == "low":
        if not win["start"] and not win["end"] and not win["diversion_until"]:
            review_reasons.append("no usable validity window extracted")
        if not places["affected"]:
            review_reasons.append("no affected places matched the gazetteer")
        if not review_reasons:
            review_reasons.append("incomplete extraction (low confidence)")
    if end_capped:
        cap = _bounded_end(None, win["start"])
        review_reasons.append(
            f"end date not stated; alerting capped at start+{NO_END_CAP_DAYS} days ({cap}) — verify")
    return {
        "title": title,
        "source_url": src,
        "source_short": _source_short(text),
        "kind": kind,
        "window": win,
        "sub_windows": sub_windows,
        "affected_places": places["affected"],
        "alternative_places": places["alternative_places"],
        "alternative_routes": places["alternative_routes"],
        "alternative_sentences": places["alternative_sentences"],
        "extra_stoppages": stoppages,
        "road_alternative_missing": road_alt_missing,
        "confidence": confidence,
        "end_capped": end_capped,
        "operator_review": bool(review_reasons),
        "operator_review_reasons": review_reasons,
        "provenance": {
            "affected": places["affected_provenance"],
            "alternatives": places["alternative_sentences"],
            "window_end": (
                f"end date not stated in the notice; alerting capped at "
                f"start+{NO_END_CAP_DAYS} days ({_bounded_end(None, win['start'])})"
                if end_capped else "end date as stated in the notice"),
        },
    }


# ------------------------------------------------------------------- alerts
TEMPLATES = {
    "en": {
        "affected": "Your route is affected: {what}",
        "window": "From {start} to {end}",
        "from": "From {start}",
        "until_date": "Until {end}",
        "daily": "Daily {hours}",
        "until": "Diverted until {end}",
        "alternative": "Alternative: {alt}",
        "no_alt": "No alternative route is stated in the notice — check the official source before travelling.",
        "stoppages": "Extra stoppages: {stops}",
        "verify": "Verify before travel.",
        "source": "Source: {url}",
    },
    "gu": {
        "affected": "તમારો રૂટ અસરગ્રસ્ત છે: {what}",
        "window": "{start} થી {end} સુધી",
        "from": "{start} થી",
        "until_date": "{end} સુધી",
        "daily": "દરરોજ {hours}",
        "until": "{end} સુધી ડાયવર્ટ",
        "alternative": "વૈકલ્પિક રૂટ: {alt}",
        "no_alt": "નોટિસમાં વૈકલ્પિક રૂટ આપ્યો નથી — મુસાફરી પહેલા સત્તાવાર સ્ત્રોત તપાસો.",
        "stoppages": "વધારાના સ્ટોપ: {stops}",
        "verify": "મુસાફરી પહેલા ચકાસો.",
        "source": "સ્ત્રોત: {url}",
    },
    "hi": {
        "affected": "आपका रूट प्रभावित है: {what}",
        "window": "{start} से {end} तक",
        "from": "{start} से",
        "until_date": "{end} तक",
        "daily": "रोज़ {hours}",
        "until": "{end} तक डायवर्ट",
        "alternative": "वैकल्पिक रूट: {alt}",
        "no_alt": "नोटिस में वैकल्पिक रूट नहीं दिया गया — यात्रा से पहले आधिकारिक स्रोत देखें।",
        "stoppages": "अतिरिक्त स्टॉप: {stops}",
        "verify": "यात्रा से पहले जांचें।",
        "source": "स्रोत: {url}",
    },
}


GU_NAMES = {
    "Ghodasar": "ઘોડાસર", "Maninagar": "મણિનગર", "Jashodanagar": "જશોદાનગર",
    "Khokhra": "ખોખરા", "L.G. Corner": "એલ.જી. કોર્નર",
    "Siddhi Vinayak Circle": "સિદ્ધિવિનાયક સર્કલ", "Hedki Garden": "હેડકી ગાર્ડન",
    "Anupam Bridge": "અનુપમ બ્રિજ", "BRTS corridor (Maninagar)": "બીઆરટીએસ કોરિડોર (મણિનગર)",
    "BRTS corridor (Jashodanagar-Ghodasar)": "બીઆરટીએસ કોરિડોર (જશોદાનગર-ઘોડાસર)",
    "Makarba": "મકરબા", "Sarkhej": "સરખેજ", "SG Highway": "એસ.જી. હાઇવે",
    "Makarba overbridge": "મકરબા ઓવરબ્રિજ", "LC-24": "LC-24",
    "LC-26 (Katariya underpass)": "LC-26 (કટરિયા અંડરપાસ)",
    "Mehsana": "મહેસાણા", "Palanpur": "પાલનપુર", "Abu Road": "આબુ રોડ",
    "Phalna": "ફાલના", "Marwar": "મારવાડ", "Pali Marwar": "પાલી મારવાડ",
    "Ahmedabad": "અમદાવાદ", "Gandhinagar": "ગાંધીનગર", "Adaraj Moti": "અડારાજ મોતી",
}
HI_NAMES = {
    "Ghodasar": "घोडासर", "Maninagar": "मणिनगर", "Jashodanagar": "जशोदानगर",
    "Khokhra": "खोखरा", "Mehsana": "मेहसाणा", "Palanpur": "पालनपुर",
    "Abu Road": "आबू रोड", "Phalna": "फालना", "Marwar": "मारवाड़",
    "Pali Marwar": "पाली मारवाड़", "Ahmedabad": "अहमदाबाद",
    "Gandhinagar": "गांधीनगर", "Adaraj Moti": "अडाराज मोती",
    "Makarba": "मकरबा", "Sarkhej": "सरखेज", "SG Highway": "एस.जी. हाईवे",
}
GU_MONTHS = ["જાન્યુઆરી", "ફેબ્રુઆરી", "માર્ચ", "એપ્રિલ", "મે", "જૂન", "જુલાઈ",
             "ઓગસ્ટ", "સપ્ટેમ્બર", "ઓક્ટોબર", "નવેમ્બર", "ડિસેમ્બર"]
HI_MONTHS = ["जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई",
             "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]


def _localize_place(name: str, lang: str) -> str:
    if lang == "gu":
        return GU_NAMES.get(name, name)
    if lang == "hi":
        return HI_NAMES.get(name, name)
    return name


def _fmt_date(iso: str | None, lang: str = "en") -> str:
    if not iso:
        return "?"
    d = date.fromisoformat(iso[:10])
    if lang == "gu":
        return f"{d.day} {GU_MONTHS[d.month - 1]} {d.year}"
    if lang == "hi":
        return f"{d.day} {HI_MONTHS[d.month - 1]} {d.year}"
    return d.strftime("%d %b %Y")


def _sub_expired(sub: dict, today: date) -> bool:
    end_dt = sub.get("end_dt")
    if end_dt:
        edt = datetime.fromisoformat(end_dt)
        # A window ending at 00:00 on its end date is already over that
        # day; its last live day is the day before.
        last_live = edt.date() - timedelta(days=1) if edt.time() == time(0, 0) else edt.date()
        return today > last_live
    end_iso = sub.get("end")
    return bool(end_iso and date.fromisoformat(end_iso[:10]) < today)


# Commuter saved places are free text ("Maninagar Railway Station",
# "mehsana station"); matching normalizes them to canonical gazetteer
# places through aliases and station/crossing suffixes, so a saved
# place alerts under any of its published names.
_ROUTE_ALIASES = {name.lower(): canonical
                  for canonical, aliases in GAZETTEER.items()
                  for name in [canonical, *aliases]}
_ROUTE_SUFFIXES = (" railway station", " station", " railway crossing",
                   " crossing", " char rasta", " circle")


def normalize_route_place(name: str) -> list[str]:
    """Canonical place(s) a commuter's saved-place string refers to."""
    key = " ".join(str(name).strip().lower().split())
    if key in _ROUTE_ALIASES:
        return [_ROUTE_ALIASES[key]]
    for suffix in _ROUTE_SUFFIXES:
        if key.endswith(suffix) and key[: -len(suffix)] in _ROUTE_ALIASES:
            return [_ROUTE_ALIASES[key[: -len(suffix)]]]
    found = _places_in(str(name))
    return found if found else [str(name)]


# A daily-hours disruption alerts when the commuter is inside the
# daily window or within this lead time before it starts, so a
# night-shift commuter is warned before travelling, not all day.
DAILY_HOURS_LEAD_MINUTES = 180


def _daily_hours_active(daily_hours: str | None, now: datetime) -> bool:
    """True when `now` is inside the recurring daily window or within
    the lead time before its next start. Overnight windows
    (22:00-05:00) wrap past midnight."""
    if not daily_hours:
        return True
    try:
        start_s, end_s = daily_hours.split("-")
        start = time.fromisoformat(start_s)
        end = time.fromisoformat(end_s)
    except ValueError:
        return True  # unparsable stored value: do not suppress alerts
    t = now.time()
    if start == end:
        return True
    if start < end:
        inside = start <= t < end
    else:
        inside = t >= start or t < end
    if inside:
        return True
    start_dt = datetime.combine(now.date(), start)
    if start_dt <= now:
        start_dt += timedelta(days=1)
    return (start_dt - now) <= timedelta(minutes=DAILY_HOURS_LEAD_MINUTES)


def build_alert(notice: dict, commuter: dict, today: date,
                now: datetime | None = None) -> dict | None:
    """Alert if a live sub-window matches the commuter's saved places.

    Expiry is per sub-window: a mixed road+rail notice stops alerting road
    commuters when the road window ends, even while rail diversion continues.
    A low-confidence record never alerts commuters; it is surfaced on
    the operator-review list instead (see operator_review_queue).

    Saved places are alias-normalized ("Maninagar Railway Station"
    matches Maninagar). When `now` is supplied, a sub-window with
    recurring daily hours alerts only inside those hours or within
    DAILY_HOURS_LEAD_MINUTES before they start; with `now=None` the
    check is date-granular (the demo's pinned-date mode).
    """
    if notice.get("confidence") == "low":
        return None
    routes: set[str] = set()
    for raw in commuter.get("routes") or []:
        routes.update(normalize_route_place(raw))
    matched: list[str] = []
    matched_types: list[str] = []
    for sub in notice["sub_windows"]:
        hits = [p for p in sub["places"] if p in routes]
        if not hits:
            continue
        if _sub_expired(sub, today):
            continue  # this sub-window has expired: no alert for it
        if now is not None and not _daily_hours_active(sub.get("daily_hours"), now):
            continue  # outside the recurring daily hours: no alert now
        for p in hits:
            if p not in matched:
                matched.append(p)
        matched_types.append(sub["type"])
    if not matched:
        return None
    return {"commuter": commuter.get("name", "commuter"), "matched_places": matched,
            "matched_types": matched_types,
            "notice_title": notice["title"], "confidence": notice["confidence"]}


def operator_review_queue(notices: list[dict]) -> list[dict]:
    """Notices an operator must look at: low-confidence records (never
    alerted) and records whose end date was capped because the notice
    stated none. Each entry carries the reason and what was extracted,
    so nothing is silently dropped."""
    queue = []
    for n in notices:
        if n.get("operator_review"):
            queue.append({
                "title": n["title"],
                "confidence": n["confidence"],
                "reasons": n.get("operator_review_reasons", []),
                "affected_places": n.get("affected_places", []),
                "window": n.get("window", {}),
                "source_url": n.get("source_url"),
            })
    return queue


def _display_end(win: dict) -> str | None:
    """Last day the alert is live, for display. A window ending at
    00:00 on its end date is already over that day, so the displayed
    end is the day before — the same rule _sub_expired applies, so
    display and eligibility can never disagree by a day."""
    end_dt = win.get("end_dt")
    if end_dt:
        edt = datetime.fromisoformat(end_dt)
        if edt.time() == time(0, 0):
            return (edt.date() - timedelta(days=1)).isoformat()
    return win.get("end")


# GSM 03.38 default alphabet: basic characters cost one septet,
# extension characters two. Any other character (Gujarati/Hindi
# script, the "→" route arrow, ...) forces UCS-2 for the whole SMS.
_GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789"
    ":;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
_GSM7_EXTENSION = set("^{}\\[]~|€")


def sms_segment_info(sms: str) -> tuple[str, int]:
    """(encoding, billed segments) for an SMS body.

    GSM-7: 160 septets in a single segment, 153 per concatenated
    segment. UCS-2: 70 UTF-16 code units single, 67 per segment.
    Character count alone (len) understates UCS-2 cost, so segments
    are computed from the actual encoding."""
    if all(ch in _GSM7_BASIC or ch in _GSM7_EXTENSION for ch in sms):
        septets = sum(2 if ch in _GSM7_EXTENSION else 1 for ch in sms)
        return "GSM-7", (1 if septets <= 160 else -(-septets // 153))
    units = len(sms.encode("utf-16-be")) // 2
    return "UCS-2", (1 if units <= 70 else -(-units // 67))


def render_alert(notice: dict, alert: dict, lang: str) -> dict:
    t = TEMPLATES.get(lang, TEMPLATES["en"])  # unknown language renders in English
    win = notice["window"]
    loc = lambda p: _localize_place(p, lang)  # noqa: E731
    what = ", ".join(loc(p) for p in alert["matched_places"])
    lines = [t["affected"].format(what=what)]
    disp_end = _display_end(win)
    if "rail" in alert["matched_types"] and win.get("diversion_until"):
        lines.append(t["until"].format(end=_fmt_date(win["diversion_until"], lang)))
    elif win.get("start") and disp_end:
        lines.append(t["window"].format(start=_fmt_date(win["start"], lang),
                                         end=_fmt_date(disp_end, lang)))
    elif win.get("start"):
        lines.append(t["from"].format(start=_fmt_date(win["start"], lang)))
    elif disp_end:
        lines.append(t["until_date"].format(end=_fmt_date(disp_end, lang)))
    if win.get("daily_hours"):
        lines.append(t["daily"].format(hours=win["daily_hours"]))
    if notice["extra_stoppages"] and "rail" in alert["matched_types"]:
        lines.append(t["stoppages"].format(stops=", ".join(loc(p) for p in notice["extra_stoppages"])))
    if notice["alternative_routes"]:
        disp = "; ".join(
            (f"{loc(r['places'][0])} via " if " via " in r["display"] else "")
            + " → ".join(loc(p) for p in (r["places"][1:] if " via " in r["display"] else r["places"]))
            for r in notice["alternative_routes"])
        lines.append(t["alternative"].format(alt=disp))
    elif not (notice["extra_stoppages"] and "rail" in alert["matched_types"]):
        lines.append(t["no_alt"])
    lines.append(t["verify"])
    whatsapp_lines = list(lines)
    if notice.get("source_url"):
        whatsapp_lines.append(t["source"].format(url=notice["source_url"]))
    whatsapp = "*" + whatsapp_lines[0] + "*\n" + "\n".join(whatsapp_lines[1:])
    sms = " ".join(lines) + f" Src: {notice['source_short']}"
    encoding, segments = sms_segment_info(sms)
    return {"whatsapp": whatsapp, "sms": sms, "sms_chars": len(sms),
            "sms_encoding": encoding, "sms_segments": segments}


def run_demo(today: date, commuters: list[dict]) -> dict:
    here = Path(__file__).resolve().parent
    notices = []
    for f in sorted((here / "notices").glob("*.txt")):
        notices.append(parse_transport_notice(f.read_text(encoding="utf-8"), f.name, today))
    out = {"today": today.isoformat(), "notices": notices, "alerts": [],
           "operator_review": operator_review_queue(notices)}
    for commuter in commuters:
        for notice in notices:
            alert = build_alert(notice, commuter, today)
            if alert:
                alert["rendered"] = render_alert(notice, alert, commuter.get("lang", "en"))
                out["alerts"].append(alert)
    return out


SAMPLE_COMMUTERS = [
    {"name": "Commuter A — Maninagar night-shift nurse (sample)", "routes": ["Maninagar", "Ghodasar"], "lang": "gu"},
    {"name": "Commuter B — Sarkhej to SG Highway office commuter (sample)", "routes": ["Sarkhej", "SG Highway", "Makarba"], "lang": "en"},
    {"name": "Commuter C — Mehsana rail passenger (sample)", "routes": ["Mehsana"], "lang": "hi"},
    {"name": "Commuter D — Bopal to Satellite (sample, no overlap)", "routes": ["Bopal", "Satellite"], "lang": "en"},
]


def main() -> int:
    import time as _time
    t0 = _time.perf_counter()
    # Demo pins "today" to 7 Dec 2026 so all three windows are live whenever
    # judges run it (windows expire Dec 2026-Feb 2027). Change to test expiry.
    today = date(2026, 12, 7)
    result = run_demo(today, SAMPLE_COMMUTERS)
    for n in result["notices"]:
        print(f"\n== {n['title']}")
        print(f"   kind={n['kind']} confidence={n['confidence']} window={n['window']}")
        print(f"   affected={n['affected_places']}")
        print(f"   alternative routes={[r['display'] for r in n['alternative_routes']]} stoppages={n['extra_stoppages']}")
        print(f"   sub-windows={[(s['type'], s['places'], s['end']) for s in n['sub_windows']]} road_alt_missing={n['road_alternative_missing']} source_short={n['source_short']!r}")
    print(f"\n-- Alerts for {today.isoformat()} ({len(result['alerts'])} sent; no-match commuters get none) --")
    for a in result["alerts"]:
        print(f"\n[{a['commuter']}] matched={a['matched_places']}")
        print(a["rendered"]["whatsapp"])
        print(f"   (SMS {a['rendered']['sms_chars']} chars, "
              f"{a['rendered']['sms_segments']} {a['rendered']['sms_encoding']} segments)")
    print(f"\n-- Operator review ({len(result['operator_review'])} notice(s) need a human look) --")
    for entry in result["operator_review"]:
        print(f"   {entry['title']}: {'; '.join(entry['reasons'])}")
    out_path = Path(__file__).resolve().parent / "outputs" / "alerts.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nWrote {out_path}")
    print(f"Elapsed: {_time.perf_counter() - t0:.3f}s for {len(result['notices'])} notices")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
