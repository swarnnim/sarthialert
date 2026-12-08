#!/usr/bin/env python3
"""Notice-to-Deadline Agent — Homingo Hack Days prototype (Automation track).

Reads notice texts (emails, alerts, reminders, or web pages fetched via
Olostep) and turns each one into a structured checklist item: title,
source, deadline normalized to IST, category, next action, urgency and
an extraction-confidence label. Output is a JSON checklist, an optional
.ics calendar file, plus a human-readable summary sorted by deadline,
overdue/today first.

Stdlib-only Python. The core pipeline needs no API keys and no network.
The optional --url mode fetches a notice page through the Olostep web
data API when OLOSTEP_API_KEY is set, replays a recorded Olostep
response when OLOSTEP_FIXTURE is set (offline judging), and otherwise
falls back to a plain stdlib fetch. Extraction is rule-based (regex +
keyword scoring) so the demo runs anywhere offline and every result is
reproducible; --explain prints the candidate scoring behind each pick.

Usage:
  python3 agent.py --input samples/ --today 2026-12-01
  python3 agent.py --input samples/ --today 2026-12-01 --json out/checklist.json --ics out/checklist.ics
  cat notice.txt | python3 agent.py --stdin --today 2026-12-01
  python3 agent.py --text "SIP instalment due 4 Dec 2026" --today 2026-12-01
  python3 agent.py --url https://example.com/notice --today 2026-12-01
  python3 agent.py --input samples/ --today 2026-12-01 --explain
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
UTC = timezone.utc

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
# Case-insensitive month names, incl. "Sept" and "Sep." spellings.
_MONTH_RE = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_MONTH_FLAGS = re.IGNORECASE


def _month_number(name: str) -> int:
    return MONTHS[name.strip().lower()[:3]]


def _safe_date(year: int, month: int, day: int) -> date | None:
    """date() that returns None instead of raising on impossible dates
    (30 Feb, 31 Apr, month 13...). A malformed notice must never crash
    the whole checklist."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Timezone handling
# --------------------------------------------------------------------------
# IST is fixed (+5:30, no DST). US zones follow the real DST rule:
# daylight time runs from the second Sunday of March to the first
# Sunday of November (date-level; the 02:00 switch hour only matters
# for deadlines inside that single overnight hour).

def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (6 - first.weekday()) % 7  # days until first Sunday
    return first + timedelta(days=offset + 7 * (n - 1))


def _us_dst_active(d: date) -> bool:
    return _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1)


def tz_offset(tz_label: str | None, on: date) -> timedelta:
    if not tz_label:
        return timedelta(hours=5, minutes=30)  # default: IST
    label = tz_label.upper()
    if label == "IST":
        return timedelta(hours=5, minutes=30)
    if label in ("UTC", "GMT"):
        return timedelta(0)
    if label == "PST":
        return timedelta(hours=-8)
    if label == "PDT":
        return timedelta(hours=-7)
    if label == "PT":
        return timedelta(hours=-7) if _us_dst_active(on) else timedelta(hours=-8)
    if label == "EST":
        return timedelta(hours=-5)
    if label == "EDT":
        return timedelta(hours=-4)
    if label == "ET":
        return timedelta(hours=-4) if _us_dst_active(on) else timedelta(hours=-5)
    return timedelta(hours=5, minutes=30)


def to_ist(naive: datetime, tz_label: str | None) -> datetime:
    """Interpret `naive` as wall-clock time in tz_label, return aware IST."""
    offset = tz_offset(tz_label, naive.date())
    aware = naive.replace(tzinfo=timezone(offset))
    return aware.astimezone(IST)


# --------------------------------------------------------------------------
# Deadline extraction
# --------------------------------------------------------------------------

# Words that mark a date as a deadline (searched in the sentence text
# just before it).
_DEADLINE_KEYWORDS = [
    r"\bdue\b", r"clos\w*", r"deadline", r"\bby\b", r"before", r"end\w*",
    r"expir\w*", r"submi\w*", r"regist\w*", r"enrol\w*", r"refund",
    r"\bpay\b", r"until", r"last date", r"\bjoin\b", r"renew\w*",
    r"instalment", r"installment",
]
# Words that mark a date as metadata (sent/received/generated/submitted-on),
# not a deadline. "submitted" is here on purpose: a date something was
# submitted ON is history, while "submit by <date>" still scores via "by".
# A candidate whose only context is metadata scores negative and is
# rejected outright — the agent reports "no deadline" rather than
# inventing one from a history date.
_METADATA_WORDS = [r"received", r"\bsent\b", r"issued", r"generated", r"dated",
                   r"submitted", r"applied"]

_SENTENCE_BOUNDARIES = (". ", "! ", "? ", "\n\n")


def _segment_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Sentence-ish segment around [start, end): bounded by '. '/'! '/
    '? ' or a blank line. Single newlines are treated as wrapped lines
    (email bodies wrap mid-sentence), not as boundaries."""
    left = 0
    for b in _SENTENCE_BOUNDARIES:
        i = text.rfind(b, 0, start)
        if i != -1:
            left = max(left, i + len(b))
    right = len(text)
    for b in _SENTENCE_BOUNDARIES:
        i = text.find(b, end)
        if i != -1:
            right = min(right, i)
    return left, right


def _infer_year(month: int, day: int, today: date) -> date | None:
    """Date for a year-less '4 Dec': today's year, unless that lands
    >90 days in the past (then it almost certainly means next year,
    e.g. 'due 4 Jan' seen in December). 29 Feb rolls forward to the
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


_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(?:to|[-–])\s*\d{1,2}:\d{2}(?::\d{2})?)?\s*(AM|PM|am|pm)?"
)
_TZ_RE = re.compile(r"\b(IST|UTC|GMT|PT|PST|PDT|ET|EST|EDT)\b")


def _find_time(text: str, start: int, end: int) -> tuple[int, int, int, str | None] | None:
    """Find the time belonging to a date match: the time closest to the
    date inside the same sentence segment (so a time in the previous
    sentence is never stolen, and '5:00 PM IST on 6 Dec' works).
    Ranges ('4:30 to 5:30 PM') return the start, which is when you
    must join/act."""
    left, right = _segment_bounds(text, start, end)
    segment = text[left:right]
    best = None
    for m in _TIME_RE.finditer(segment):
        m_start, m_end = left + m.start(), left + m.end()
        if m_start < end and m_end > start:
            continue  # overlaps the date itself (e.g. ISO-like text)
        distance = (start - m_end) if m_end <= start else (m_start - end)
        # Prefer a time after the date on ties (the common layout).
        key = (distance, 0 if m_start >= end else 1)
        if best is None or key < best[0]:
            best = (key, m)
    if best is None:
        return None
    m = best[1]
    hour, minute = int(m.group(1)), int(m.group(2))
    second = int(m.group(3)) if m.group(3) else 0
    ampm = m.group(4)
    if hour > 23 or minute > 59 or second > 59:
        return None
    if ampm and hour > 12:
        return None  # "13:00 PM" is malformed; adjusting it would crash time()
    if ampm:
        if ampm.lower() == "pm" and hour != 12:
            hour += 12
        elif ampm.lower() == "am" and hour == 12:
            hour = 0
    # Timezone label: prefer one right after the chosen time.
    tz_m = _TZ_RE.search(segment, m.end()) or _TZ_RE.search(segment)
    return hour, minute, second, (tz_m.group(1) if tz_m else None)


def _score_context(text: str, start: int) -> int:
    """Score a date candidate by deadline keywords in the sentence text
    before it (max 60 chars, never crossing a sentence boundary, so
    keywords from the previous sentence cannot inflate a distractor)."""
    left, _ = _segment_bounds(text, start, start)
    window = text[max(left, start - 60):start].lower()
    score = 0
    for kw in _DEADLINE_KEYWORDS:
        if re.search(kw, window):
            score += 1
    for kw in _METADATA_WORDS:
        if re.search(kw, window):
            score -= 3
    return score


def find_candidates(text: str, today: date) -> list[dict]:
    """Every date-like candidate in the text, best first.

    Each candidate: {deadline (aware IST datetime), raw, score,
    has_time, start, rejected}. Candidates with a negative score are
    metadata dates (generated/submitted/...) and are marked rejected.
    Ranking: score, then earliest deadline (the most urgent action
    wins ties — a registration deadline beats a later submission
    deadline), then explicit time over bare date, then earliest
    mention.
    """
    candidates: list[dict] = []
    taken_spans: list[tuple[int, int]] = []

    def add(start: int, end: int, d: date | None, raw: str,
            fixed_dt: datetime | None = None) -> None:
        if d is None and fixed_dt is None:
            return
        for s, e in taken_spans:
            if start < e and end > s:  # overlaps an existing (better) match
                return
        taken_spans.append((start, end))
        if fixed_dt is not None:
            dt, has_time = fixed_dt, False
        else:
            found = _find_time(text, start, end)
            if found:
                hour, minute, second, tz = found
                dt = to_ist(datetime.combine(d, time(hour, minute, second)), tz)
                has_time = True
            else:
                dt = datetime.combine(d, time(23, 59), tzinfo=IST)
                has_time = False
        score = _score_context(text, start)
        candidates.append({
            "deadline": dt, "raw": raw, "score": score,
            "has_time": has_time, "start": start,
            "rejected": score < 0,
        })

    # 0. Date ranges — the actionable date is the range END.
    #    "4-6 Dec 2026", "4 Dec to 6 Dec 2026", "1 Nov 2026 to 30 Nov 2026"
    for m in re.finditer(
            r"(\d{1,2})(?:st|nd|rd|th)?\s*[-–]\s*(\d{1,2})(?:st|nd|rd|th)?\s+"
            + _MONTH_RE + r"\s+(\d{4})", text, _MONTH_FLAGS):
        d1, d2 = int(m.group(1)), int(m.group(2))
        if d2 > d1:
            add(m.start(), m.end(),
                _safe_date(int(m.group(4)), _month_number(m.group(3)), d2),
                m.group(0))
    for m in re.finditer(
            r"(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"(?:\s+(\d{4}))?"
            r"\s+(?:to|[-–])\s+(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE
            + r"\s+(\d{4})", text, _MONTH_FLAGS):
        add(m.start(), m.end(),
            _safe_date(int(m.group(6)), _month_number(m.group(5)), int(m.group(4))),
            m.group(0))
    for m in re.finditer(
            r"(\d{1,2})(?:st|nd|rd|th)?\s*[-–]\s*(\d{1,2})(?:st|nd|rd|th)?\s+"
            + _MONTH_RE + r"\b", text, _MONTH_FLAGS):
        d1, d2 = int(m.group(1)), int(m.group(2))
        if d2 > d1:
            add(m.start(), m.end(),
                _infer_year(_month_number(m.group(3)), d2, today), m.group(0))

    # 1. "4 Dec 2026" / "4 December 2026"
    for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"\s+(\d{4})",
                         text, _MONTH_FLAGS):
        add(m.start(), m.end(),
            _safe_date(int(m.group(3)), _month_number(m.group(2)), int(m.group(1))),
            m.group(0))

    # 2. "Dec 4, 2026" / "December 4 2026"
    for m in re.finditer(_MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})",
                         text, _MONTH_FLAGS):
        add(m.start(), m.end(),
            _safe_date(int(m.group(3)), _month_number(m.group(1)), int(m.group(2))),
            m.group(0))

    # 3. ISO "2026-12-04"
    for m in re.finditer(r"(\d{4})-(\d{2})-(\d{2})", text):
        add(m.start(), m.end(),
            _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))),
            m.group(0))

    # 4. Numeric "25/11/2026", "25.11.2026", "25-11-2026".
    #    Indian DD/MM default; swapped to MM/DD only when the second
    #    number cannot be a month (e.g. US "04/13/2026").
    for m in re.finditer(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text):
        a, b, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a > 12 and b <= 12:
            day, month = a, b
        elif b > 12 and a <= 12:
            month, day = a, b
        elif a <= 12 and b <= 12:
            day, month = a, b
        else:
            continue
        add(m.start(), m.end(), _safe_date(year, month, day), m.group(0))

    # 5. Year-less "4 Dec" / "Dec 4" (year inferred from --today)
    for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"\b",
                         text, _MONTH_FLAGS):
        add(m.start(), m.end(),
            _infer_year(_month_number(m.group(2)), int(m.group(1)), today),
            m.group(0))
    for m in re.finditer(_MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b",
                         text, _MONTH_FLAGS):
        add(m.start(), m.end(),
            _infer_year(_month_number(m.group(1)), int(m.group(2)), today),
            m.group(0))

    # 6. Relative dates anchored to --today
    for m in re.finditer(r"\b(today|tonight)\b", text, re.IGNORECASE):
        add(m.start(), m.end(), today, m.group(0))
    for m in re.finditer(r"\btomorrow\b", text, re.IGNORECASE):
        add(m.start(), m.end(), today + timedelta(days=1), m.group(0))
    for m in re.finditer(r"\bin\s+(\d{1,3})\s+days?\b", text, re.IGNORECASE):
        add(m.start(), m.end(), today + timedelta(days=int(m.group(1))), m.group(0))
    for m in re.finditer(r"\bin\s+(\d{1,2})\s+weeks?\b", text, re.IGNORECASE):
        add(m.start(), m.end(), today + timedelta(weeks=int(m.group(1))), m.group(0))
    for m in re.finditer(r"\bwithin\s+(\d{1,3})\s+days?\b", text, re.IGNORECASE):
        add(m.start(), m.end(), today + timedelta(days=int(m.group(1))), m.group(0))
    for m in re.finditer(r"\bwithin\s+(\d{1,3})\s+hours?\b", text, re.IGNORECASE):
        # Anchored to the start of --today (IST): the notice gives no
        # send time we can trust, so this is the honest anchor.
        dt = datetime.combine(today, time(0, 0), tzinfo=IST) + timedelta(hours=int(m.group(1)))
        add(m.start(), m.end(), None, m.group(0), fixed_dt=dt)

    candidates.sort(key=lambda c: (c["rejected"], -c["score"],
                                   c["deadline"], not c["has_time"], c["start"]))
    return candidates


def find_deadline(text: str, today: date) -> tuple[datetime, str] | None:
    """Return (deadline in IST, raw matched text) for the best
    non-rejected candidate, or None if the notice carries no usable
    deadline (no dates at all, or only metadata dates)."""
    for cand in find_candidates(text, today):
        if not cand["rejected"]:
            return cand["deadline"], cand["raw"]
    return None


def _confidence(score: int) -> str:
    if score >= 2:
        return "high"
    if score == 1:
        return "medium"
    return "low"


# --------------------------------------------------------------------------
# Classification + next action
# --------------------------------------------------------------------------

_CATEGORY_KEYWORDS = {
    "investment": [
        "sip", "autopay", "ipo", "allotment", "refund", "demat", "dividend",
        "contract note", "margin statement", "mutual fund", "shares",
        "instalment", "installment", "brokerage", "unblock",
    ],
    "bill": [
        "electricity", "power bill", "water bill", "broadband", "recharge",
        "utility", "bill amount", "amount due", "kwh", "units consumed",
        "bill", "invoice",
    ],
    "hackathon": [
        "hackathon", "hack days", "submissions", "submit your project",
        "registration closes", "challenge", "workshop", "credits",
        "demo video", "judges",
    ],
}


def classify(text: str) -> str:
    """Category by keyword-hit count, not first match.

    A whole web page (via --url) can mention a stray investment word
    ("refund policy") inside an unmistakably hackathon text; counting
    hits lets the dominant topic win. Ties keep the original
    investment > bill > hackathon precedence.
    """
    low = text.lower()
    best_category, best_hits = "other", 0
    for category in ("investment", "bill", "hackathon"):
        hits = 0
        for kw in _CATEGORY_KEYWORDS[category]:
            if " " in kw:
                hits += low.count(kw)
            else:
                hits += len(re.findall(r"\b" + re.escape(kw) + r"\b", low))
        if hits > best_hits:
            best_category, best_hits = category, hits
    return best_category


def next_action(text: str, category: str) -> str:
    low = text.lower()
    if "2fa" in low or "two-factor" in low or "two factor" in low:
        return "Enable two-factor authentication before access is restricted"
    if "autopay" in low or "sip" in low:
        return "Set up AutoPay or add funds before the instalment date"
    if category == "investment" and ("refund" in low or "unblock" in low):
        return "Verify the refund/unblocked amount landed in your bank account"
    if category == "investment" and "allotment" in low:
        return "Check the allotment status and any refund"
    if "credit" in low and ("close" in low or "request" in low):
        return "Request the free credits before requests close"
    if ("submissions close" in low or "submit your project" in low
            or "submit the project" in low or "submit a project" in low
            or "submit your entry" in low):
        return "Finish and submit the project before the deadline"
    if "registration" in low and ("close" in low or "register" in low):
        return "Register before registration closes"
    if "workshop" in low:
        return "Register and join the workshop session"
    if "trial" in low:
        return "Decide whether to cancel before the trial ends"
    if category == "bill":
        return "Pay the bill before the due date"
    if category == "investment":
        return "Review the investment notice and act before the deadline"
    if category == "hackathon":
        return "Prepare and submit before the deadline"
    return "Review and act before the deadline"


def urgency(deadline: datetime, today: date) -> str:
    """Date-granularity urgency vs --today: a deadline earlier today
    (e.g. 05:30) is still 'due-today', because --today anchors a date,
    not a moment. The exact time is always shown next to it."""
    d = deadline.date()
    if d < today:
        return "overdue"
    if d == today:
        return "due-today"
    if d <= today + timedelta(days=7):
        return "this-week"
    return "later"


# --------------------------------------------------------------------------
# Notice parsing
# --------------------------------------------------------------------------

def parse_notice(text: str, source_name: str, today: date) -> dict:
    """Turn one notice text into a structured checklist item."""
    title = None
    title_from_header = False
    source = source_name
    body_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if low.startswith("subject:") and title is None:
            title = stripped.split(":", 1)[1].strip()
            title_from_header = True
        elif low.startswith("from:"):
            raw_from = stripped.split(":", 1)[1].strip()
            source = re.sub(r"\s*<[^>]*>", "", raw_from).strip() or source_name
        elif low.startswith(("date:", "sent:", "to:")):
            continue  # header metadata — keep it out of deadline extraction
        else:
            body_lines.append(line)

    body = "\n".join(body_lines)
    if title is None:
        for line in body_lines:
            if line.strip():
                title = line.strip()[:80]
                break
        title = title or "(untitled notice)"

    # Deadline search runs over subject + body (deadlines often live in the
    # subject line), with Date:/Sent: headers already stripped above.
    # A title derived from the body itself is not prepended again, or
    # every date in that first line would be counted twice.
    search_text = (title + "\n" + body) if title_from_header else body
    candidates = find_candidates(search_text, today)
    usable = [c for c in candidates if not c["rejected"]]

    item = {
        "title": title,
        "source": source,
        "category": classify(search_text),
        "deadline_ist": None,
        "deadline_text": None,
        "confidence": None,
        "other_deadlines": [],
        "urgency": "later",
        "next_action": None,
        "days_left": None,
    }
    if usable:
        # A page can carry historical dates (past rounds, timelines)
        # that out-score the live deadline. When a future candidate
        # exists, the primary pick is the best-scoring future one —
        # triage acts on what is still ahead; past candidates stay
        # visible in other_deadlines. With no future candidate, the
        # best past one remains primary (genuinely overdue notice).
        future = [c for c in usable if c["deadline"].date() >= today]
        best = future[0] if future else usable[0]
        deadline = best["deadline"]
        item["deadline_ist"] = deadline.isoformat()
        item["deadline_text"] = best["raw"]
        item["confidence"] = _confidence(best["score"])
        item["urgency"] = urgency(deadline, today)
        item["days_left"] = (deadline.date() - today).days
        # Additional plausible deadlines stay visible instead of being
        # silently dropped: a notice can carry a registration deadline
        # AND a submission deadline. The bar is deliberately higher
        # than for the primary pick (score >= 2, or an explicit time)
        # so weak matches like a statement-period range stay out.
        seen = {deadline}
        others = []
        for cand in usable:
            if cand is best:
                continue
            if (cand["score"] >= 2 or (cand["score"] >= 1 and cand["has_time"])) \
                    and cand["deadline"] not in seen:
                seen.add(cand["deadline"])
                others.append({
                    "deadline_ist": cand["deadline"].isoformat(),
                    "deadline_text": cand["raw"],
                })
        item["other_deadlines"] = sorted(others, key=lambda o: o["deadline_ist"])
    item["next_action"] = next_action(search_text, item["category"])
    item["_candidates"] = candidates
    return item


def explain_item(item: dict) -> str:
    """Human-readable candidate scoring for one parsed notice."""
    lines = [f"[explain] {item['title']}"]
    candidates = item.get("_candidates") or []
    if not candidates:
        lines.append("  (no date-like text found)")
    selected_raw = item.get("deadline_text")
    selected_dt = item.get("deadline_ist")
    selected_marked = False
    for cand in candidates:
        dt_iso = cand["deadline"].isoformat()
        tag = ""
        if cand["rejected"]:
            tag = " REJECTED (metadata date)"
        elif not selected_marked and dt_iso == selected_dt and cand["raw"] == selected_raw:
            tag = " SELECTED"
            selected_marked = True
        lines.append(
            f"  candidate {cand['raw']!r} -> {dt_iso} "
            f"score={cand['score']} time={'yes' if cand['has_time'] else 'no'}{tag}"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Ingest + output
# --------------------------------------------------------------------------

def ingest_folder(folder: Path, today: date) -> list[dict]:
    items = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() in (".txt", ".md"):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
                items.append(parse_notice(text, path.stem, today))
            except Exception as exc:  # one bad file must not kill the run
                items.append({
                    "title": path.stem, "source": path.stem,
                    "category": "other", "deadline_ist": None,
                    "deadline_text": None, "confidence": None,
                    "other_deadlines": [], "urgency": "later",
                    "next_action": "Review this notice manually",
                    "days_left": None, "parse_error": str(exc),
                    "_candidates": [],
                })
    return items


def _fetch_error_item(host: str, url: str, message: str) -> dict:
    return {
        "title": f"Notice at {host}", "source": host,
        "category": "other", "deadline_ist": None,
        "deadline_text": None, "confidence": None,
        "other_deadlines": [], "urgency": "later",
        "next_action": "Fetch failed — check the link and retry",
        "days_left": None, "source_url": url,
        "fetch_error": message, "_candidates": [],
    }


def ingest_url(url: str, today: date) -> dict:
    """Fetch one notice page (Olostep when a key is configured) and
    parse it. Fetch failures become checklist items, not crashes."""
    host = urlparse(url).hostname or url
    try:
        import olostep_fetch  # local module; stdlib only
    except ImportError as exc:
        return _fetch_error_item(host, url, f"olostep_fetch module unavailable: {exc}")
    try:
        fetched = olostep_fetch.fetch_notice(
            url,
            api_key=os.environ.get("OLOSTEP_API_KEY"),
            fixture_path=os.environ.get("OLOSTEP_FIXTURE"),
        )
    except olostep_fetch.FetchError as exc:
        return _fetch_error_item(host, url, str(exc))
    title = fetched["title"] or f"Notice at {host}"
    text = f"Subject: {title}\nFrom: {host}\n\n{fetched['text']}"
    item = parse_notice(text, host, today)
    item["source_url"] = url
    item["fetched_via"] = fetched["via"]
    return item


def sort_items(items: list[dict]) -> list[dict]:
    def key(item: dict):
        # Items with no deadline sort last; everything else by deadline.
        return (item["deadline_ist"] is None, item["deadline_ist"] or "")
    return sorted(items, key=key)


def build_checklist(items: list[dict], today: date) -> dict:
    # Drop exact duplicates (same notice dropped in twice).
    seen: set[tuple] = set()
    unique: list[dict] = []
    duplicates = 0
    for item in items:
        key = (item["title"], item["source"], item["deadline_ist"])
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        unique.append(item)
    ordered = sort_items(unique)
    for i, item in enumerate(ordered, start=1):
        item["id"] = i
    return {
        "generated_for_today": today.isoformat(),
        "timezone": "Asia/Kolkata (IST)",
        "count": len(ordered),
        "duplicates_removed": duplicates,
        "items": ordered,
    }


def _public_item(item: dict) -> dict:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def public_checklist(checklist: dict) -> dict:
    out = dict(checklist)
    out["items"] = [_public_item(i) for i in checklist["items"]]
    return out


_URGENCY_LABELS = {
    "overdue": "OVERDUE",
    "due-today": "DUE TODAY",
    "this-week": "THIS WEEK",
    "later": "LATER",
}


def render_summary(checklist: dict) -> str:
    today = checklist["generated_for_today"]
    lines = [
        f"Notice-to-Deadline checklist — today: {today} (IST)",
        f"{checklist['count']} notice(s) triaged, sorted by deadline.",
    ]
    if checklist.get("duplicates_removed"):
        lines.append(f"({checklist['duplicates_removed']} duplicate notice(s) removed.)")
    lines.append("")
    for bucket in ("overdue", "due-today", "this-week", "later"):
        bucket_items = [i for i in checklist["items"] if i["urgency"] == bucket]
        if not bucket_items:
            continue
        lines.append(f"== {_URGENCY_LABELS[bucket]} ==")
        for item in bucket_items:
            when = item["deadline_ist"][:16].replace("T", " ") if item["deadline_ist"] else "no date found"
            days = item["days_left"]
            days_note = ""
            if days is not None:
                if days < 0:
                    days_note = f" ({-days}d overdue)"
                elif days == 0:
                    days_note = " (today)"
                else:
                    days_note = f" (in {days}d)"
            confidence_note = " · low confidence — verify" if item.get("confidence") == "low" else ""
            lines.append(f"[{item['id']}] {item['title']}")
            lines.append(f"    {when} IST{days_note} · {item['category']} · from {item['source']}{confidence_note}")
            lines.append(f"    Next: {item['next_action']}")
            for other in item.get("other_deadlines", []):
                lines.append(f"    Also: {other['deadline_ist'][:16].replace('T', ' ')} IST ({other['deadline_text']!r})")
            if item.get("fetch_error"):
                lines.append(f"    Fetch error: {item['fetch_error']}")
            if item.get("parse_error"):
                lines.append(f"    Parse error: {item['parse_error']}")
        lines.append("")

    lines.append("== NEXT ACTIONS ==")
    for item in checklist["items"]:
        when = item["deadline_ist"][:10] if item["deadline_ist"] else "no date"
        lines.append(f"- [{when}] {item['next_action']} — {item['title']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# .ics calendar export
# --------------------------------------------------------------------------

def _ics_escape(value: str) -> str:
    return (value.replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def _ics_fold(line: str) -> str:
    """Fold long lines at 75 octets per RFC 5545 (simple ASCII-safe fold)."""
    if len(line.encode("utf-8")) <= 75:
        return line
    parts = []
    current = ""
    for ch in line:
        if len((current + ch).encode("utf-8")) > 74:
            parts.append(current)
            current = " " + ch
        else:
            current += ch
    parts.append(current)
    return "\r\n".join(parts)


def build_ics(checklist: dict) -> str:
    """One VEVENT per dated item (DTSTART in UTC), so the checklist
    drops straight into Google Calendar / Outlook / Apple Calendar."""
    stamp = checklist["generated_for_today"].replace("-", "") + "T000000Z"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Notice-to-Deadline Agent//Homingo Hack Days 2026//EN",
        "CALSCALE:GREGORIAN",
    ]
    for item in checklist["items"]:
        if not item["deadline_ist"]:
            continue
        deadline = datetime.fromisoformat(item["deadline_ist"])
        dtstart = deadline.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
        summary = _ics_escape(f"{item['next_action']} — {item['title']}")
        description = _ics_escape(
            f"Source: {item['source']} · Category: {item['category']} · "
            f"Deadline as written: {item['deadline_text']}"
        )
        lines += [
            "BEGIN:VEVENT",
            f"UID:notice-{item['id']}-{dtstart}@notice-deadline-agent",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{dtstart}",
            _ics_fold(f"SUMMARY:{summary}"),
            _ics_fold(f"DESCRIPTION:{description}"),
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Notice-to-Deadline Agent")
    parser.add_argument("--input", type=Path, help="Folder of .txt/.md notice files")
    parser.add_argument("--stdin", action="store_true", help="Read one notice from stdin")
    parser.add_argument("--text", help="Parse a single notice given as text")
    parser.add_argument("--url", action="append", default=[],
                        help="Fetch a notice page by URL (repeatable). Uses Olostep "
                             "when OLOSTEP_API_KEY is set, a recorded response when "
                             "OLOSTEP_FIXTURE is set, else a plain fetch.")
    parser.add_argument("--today", help="Anchor date YYYY-MM-DD (default: today, IST)")
    parser.add_argument("--json", type=Path, help="Also write the JSON checklist to this path")
    parser.add_argument("--ics", type=Path, help="Also write an .ics calendar file to this path")
    parser.add_argument("--explain", action="store_true",
                        help="Print the date-candidate scoring behind each pick")
    parser.add_argument("--format", choices=("summary", "json"), default="summary",
                        help="What to print to stdout (default: summary)")
    args = parser.parse_args(argv)

    if args.today:
        try:
            today = date.fromisoformat(args.today)
        except ValueError:
            print(f"error: --today must be YYYY-MM-DD, got {args.today!r}", file=sys.stderr)
            return 2
    else:
        today = datetime.now(IST).date()

    items: list[dict] = []
    if args.input:
        if not args.input.is_dir():
            print(f"error: --input folder not found: {args.input}", file=sys.stderr)
            return 2
        items.extend(ingest_folder(args.input, today))
    if args.stdin:
        items.append(parse_notice(sys.stdin.read(), "stdin", today))
    if args.text:
        items.append(parse_notice(args.text, "cli", today))
    for url in args.url:
        items.append(ingest_url(url, today))
    if not (args.input or args.stdin or args.text or args.url):
        parser.error("give one of --input, --stdin, --text or --url")

    checklist = build_checklist(items, today)
    public = public_checklist(checklist)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(public, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.ics:
        args.ics.parent.mkdir(parents=True, exist_ok=True)
        args.ics.write_text(build_ics(public), encoding="utf-8", newline="")

    if args.format == "json":
        print(json.dumps(public, indent=2, ensure_ascii=False))
    else:
        print(render_summary(public))
    if args.explain:
        print()
        for item in checklist["items"]:
            print(explain_item(item))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
