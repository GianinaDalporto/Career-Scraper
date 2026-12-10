"""Short "when does it start" labels for the email and dashboard.

School districts post three kinds of vacancy that look alike in a list:
  * jobs that start now or mid-year ("Start date: 1/4/2027"),
  * next-year jobs ("2027-2028 Teacher", "for the 2027-28 school year"),
  * standing hiring pools ("Elementary Teacher Pool", "anticipated vacancies").
A label tells Nina at a glance whether a job could start soon, given visa lead times.
"""

from __future__ import annotations

import re
from datetime import date

from job_scout.utils.dates import utcnow

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))

_YEAR_SPAN = re.compile(r"\b(20[2-4]\d)\s*[-–/]\s*(?:20)?([2-4]\d)\b")
_START = re.compile(
    r"\b(?:start(?:s|ing)?|begin(?:ning|s)?|commenc\w*)(?:\s+date)?\s*(?:date\s*)?(?:is|:|-|on|of)?\s*"
    rf"(?P<when>\d{{1,2}}/\d{{1,2}}/(?:20)?\d{{2}}|(?:{_MONTH_RE})\.?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?20\d\d|immediately|asap|as soon as possible)",
    re.I,
)
_POOL = re.compile(r"\bpool\b|\banticipated\b|\bfuture (?:vacanc|opening)", re.I)
_NOT_POOL = re.compile(r"\b(swimming|aquatic|motor|car)\s*pool|\bpool (attendant|operator|technician|maintenance)", re.I)
_SCHOOL_YEAR_CONTEXT = re.compile(r"school\s+year|academic\s+year|\bsy\b", re.I)


def current_school_year(today: date | None = None) -> int:
    """The calendar year a school year starts in (Aug 2026 - Jul 2027 -> 2026)."""
    today = today or utcnow().date()
    return today.year if today.month >= 7 else today.year - 1


def _start_date(value: str) -> date | None:
    value = value.strip().lower().rstrip(".")
    if value in {"immediately", "asap", "as soon as possible"}:
        return None
    if "/" in value:
        month, day, year = value.split("/")
        year = int(year) + (2000 if len(year) == 2 else 0)
        try:
            return date(year, int(month), int(day))
        except ValueError:
            return None
    found = re.match(rf"({_MONTH_RE})\.?\s+(?:(\d{{1,2}})(?:st|nd|rd|th)?,?\s+)?(20\d\d)", value)
    if not found:
        return None
    try:
        return date(int(found.group(3)), _MONTHS[found.group(1)], int(found.group(2) or 1))
    except ValueError:
        return None


def _school_year_span(title: str, description: str) -> int | None:
    """Start year of a school year named in the title, or next to "school year" in the text."""
    for found in _YEAR_SPAN.finditer(title):
        first, second = int(found.group(1)), int(found.group(2))
        if second == first % 100 + 1:
            return first
    for found in _YEAR_SPAN.finditer(description):
        first, second = int(found.group(1)), int(found.group(2))
        if second != first % 100 + 1:
            continue
        window = description[max(0, found.start() - 40) : found.end() + 40]
        if _SCHOOL_YEAR_CONTEXT.search(window):
            return first
    return None


def start_label(title: str, description: str | None, today: date | None = None) -> str | None:
    """"Starts now", "Starts Jan 2027", "Next year (2027-28)" or "Hiring pool"; None if unknown."""
    today = today or utcnow().date()
    title = title or ""
    text = description or ""
    found = _START.search(text) or _START.search(title)
    if found:
        when = found.group("when")
        if when.lower().rstrip(".") in {"immediately", "asap", "as soon as possible"}:
            return "Starts now"
        start = _start_date(when)
        if start and start >= date(today.year - 1, 1, 1):
            if start <= today:
                return "Starts now"
            return f"Starts {start.strftime('%b %Y')}"
    year = _school_year_span(title, text)
    if year is not None:
        current = current_school_year(today)
        if year > current:
            return f"Next year ({year}-{(year + 1) % 100:02d})"
        if year == current:
            return f"This year ({year}-{(year + 1) % 100:02d})"
    if _POOL.search(title) and not _NOT_POOL.search(title):
        return "Hiring pool"
    return None


def start_label_for(job, today: date | None = None) -> str | None:  # noqa: ANN001 - any job record
    return start_label(getattr(job, "title", "") or "", getattr(job, "description", "") or "", today)

