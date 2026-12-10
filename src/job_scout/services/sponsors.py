"""US green-card sponsor history from the Department of Labor's PERM disclosure data.

An employer (school district, charter network, edtech company...) that recently got PERM
labor certifications for teachers or school/office admin staff is the strongest public
signal that it will sponsor an EB-2 / EB-3 green card - far more reliable than whether one
advert happens to mention visas.

Build the list (once per year, after downloading the xlsx from
https://www.dol.gov/agencies/eta/foreign-labor/performance in a browser):

    pip install -e ".[data]"
    python -m job_scout sponsors path/to/PERM_Disclosure_Data_FY2025.xlsx [more.xlsx ...]

which writes config/visa_sponsors.csv. Without that file every lookup returns None.

The CSV column / record field is still called ``engineering_certified`` (shared with the
upstream Job Scout code); here it counts certified cases in ``TARGET_SOC_PREFIXES``.
"""

from __future__ import annotations

import csv
import re
import logging
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from job_scout.config.settings import get_settings
from job_scout.utils.text import normalise_key

logger = logging.getLogger(__name__)

SPONSORS_FILE = "visa_sponsors.csv"

# SOC codes for the occupations this candidate targets (teachers, tutors, school/office admin).
TARGET_SOC_PREFIXES = (
    "25-2",  # preschool, kindergarten, elementary (25-2021), middle school, special education teachers
    "25-3",  # adult basic education / ESL (25-3011), tutors (25-3041), other teachers
    "25-9",  # teaching assistants, instructional coordinators
    "11-9032",  # education administrators, K-12
    "43-6",  # secretaries and administrative assistants
    "43-4171",  # receptionists
    "43-9061",  # office clerks, general
)
# Name kept for compatibility with the upstream Job Scout code.
ENGINEERING_SOC_PREFIXES = TARGET_SOC_PREFIXES

_SUFFIXES = {
    "inc", "incorporated", "llc", "l l c", "ltd", "limited", "corp", "corporation", "co", "company",
    "lp", "llp", "plc", "pc", "pllc", "the", "holdings", "group", "usa", "us", "na", "north america",
    "americas", "technologies", "technology",
}


def employer_key(name: str | None) -> str:
    """Normalise an employer name so 'Black & Veatch Corporation' == 'Black and Veatch'."""
    text = normalise_key((name or "").replace("&", " and "))
    words = text.split()
    while words and words[0] == "the":
        words = words[1:]
    changed = True
    while changed and words:
        changed = False
        for size in (3, 2, 1):
            if len(words) > size and " ".join(words[-size:]) in _SUFFIXES:
                words = words[:-size]
                changed = True
                break
    return " ".join(words)


@dataclass(frozen=True)
class SponsorRecord:
    employer: str
    engineering_certified: int
    total_certified: int
    states: frozenset[str] = frozenset()  # employer's US state(s) from the PERM filings


@lru_cache(maxsize=1)
def _load() -> dict[str, SponsorRecord]:
    path = get_settings().config_dir() / SPONSORS_FILE
    if not path.exists():
        return {}
    out: dict[str, SponsorRecord] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                rec = SponsorRecord(
                    employer=row["employer"],
                    engineering_certified=int(row["engineering_certified"]),
                    total_certified=int(row["total_certified"]),
                    states=frozenset(x for x in (row.get("states") or "").split(";") if x),
                )
            except (KeyError, ValueError):
                continue
            out[row["employer_key"]] = rec
    logger.info("Loaded %s PERM sponsor employers", len(out))
    return out


def clear_cache() -> None:
    _load.cache_clear()
    _sorted_keys.cache_clear()


# First words too common to identify a company on their own ("Our Next Energy" must not
# match "Our Lady Hospital"; "Black & Veatch" must not match "Black Construction").
_GENERIC_FIRST_WORDS = {
    "our", "new", "first", "american", "america", "national", "united", "general", "global",
    "advanced", "applied", "pacific", "atlantic", "solid", "black", "blue", "green", "red", "white",
    "north", "south", "east", "west", "northern", "southern", "eastern", "western", "central",
    "energy", "power", "water", "data", "digital", "smart", "precision", "integrated", "international",
    "commonwealth", "western", "midwest", "texas", "california", "florida", "york", "city", "state",
    "us", "usa", "one", "all", "big", "great", "best", "true", "prime", "core", "next", "future",
}
_MIN_SINGLE_WORD = 4


@lru_cache(maxsize=1)
def _sorted_keys() -> list[str]:
    return sorted(_load())


def _prefixed(prefix: str) -> list[str]:
    """Sponsor keys equal to `prefix` or starting with `prefix + ' '` (its subsidiaries)."""
    import bisect

    keys = _sorted_keys()
    out = []
    i = bisect.bisect_left(keys, prefix)
    while i < len(keys) and keys[i].startswith(prefix):
        if keys[i] == prefix or keys[i][len(prefix)] == " ":
            out.append(keys[i])
        i += 1
    return out


# --- school districts -------------------------------------------------------------------
# County and city names repeat across states, districts are numbered, and a district must not
# borrow a private school's history ("San Antonio ISD" is not "San Antonio Christian School").
_SCHOOL_WORDS = re.compile(
    r"\b(isd|cisd|school|schools|district|board of education|boe|education|academy|public schools)\b"
)
_DISTRICT_WORDS = re.compile(
    r"\b(isd|cisd|independent school district|school district|school system|public schools|"
    r"county schools|city schools|board of education|unified|consolidated|schools)\b"
)
_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}


def _school_key(key: str) -> str:
    words = ["independent school district" if w == "isd" else w for w in key.split()]
    return " ".join(_NUMBER_WORDS.get(w, w) for w in words)


def _numbers(key: str) -> set[str]:
    return set(re.findall(r"\d+", _school_key(key)))


def is_school(company: str | None) -> bool:
    return bool(_SCHOOL_WORDS.search(employer_key(company)))


def _school_lookup(key: str, state: str | None) -> SponsorRecord | None:
    sponsors = _load()
    query = _school_key(key)
    wanted = _numbers(query)
    words = query.split()
    state = (state or "").upper() or None
    # Shorten from the end, but never below the place name plus one word.
    for size in range(len(words), 1, -1):
        prefix = " ".join(words[:size])
        matches = []
        for m in _prefixed(prefix):
            rec = sponsors[m]
            if not _DISTRICT_WORDS.search(_school_key(m)):
                continue
            if _numbers(m) != wanted:
                continue
            if state and rec.states and state not in rec.states:
                continue
            matches.append(m)
        if not matches:
            continue
        recs = [sponsors[m] for m in dict.fromkeys(matches)]
        best = max(recs, key=lambda r: r.engineering_certified)
        return SponsorRecord(
            employer=best.employer,
            engineering_certified=sum(r.engineering_certified for r in recs),
            total_certified=sum(r.total_certified for r in recs),
            states=frozenset().union(*(r.states for r in recs)),
        )
    return None


def lookup(company: str | None, state: str | None = None) -> SponsorRecord | None:
    """Green-card sponsor record for an employer, summed over its filing entities.

    "Jacobs" -> Jacobs Engineering Group + Jacobs Project Management + ...;
    "Lucid Motors" -> "Lucid USA" (shortened until something matches). Shortening stops
    before a lone generic word so unrelated companies never merge.
    """
    key = employer_key(company)
    if not key:
        return None
    sponsors = _load()
    if not sponsors:
        return None
    if is_school(company):
        return _school_lookup(key, state)
    words = key.split()
    for size in range(len(words), 0, -1):
        prefix = " ".join(words[:size])
        if size == 1:
            if prefix in _GENERIC_FIRST_WORDS or len(prefix) < 3:
                break
            if len(words) > 1:
                # "Lucid Motors" -> "lucid" only if an employer is exactly "Lucid (USA, Inc.)";
                # "Stanley Consultants" must never become "Stanley Black & Decker".
                if len(prefix) < _MIN_SINGLE_WORD or prefix not in sponsors:
                    break
                matches = [prefix]
            else:
                matches = _prefixed(prefix)
        else:
            matches = _prefixed(prefix)
        if matches:
            recs = [sponsors[m] for m in matches]
            best = max(recs, key=lambda r: r.engineering_certified)
            return SponsorRecord(
                employer=best.employer,
                engineering_certified=sum(r.engineering_certified for r in recs),
                total_certified=sum(r.total_certified for r in recs),
            )
    return None


# --- building the CSV from DOL xlsx files ---------------------------------------------


def _find_col(headers: list[str], *needles: str, exclude: tuple[str, ...] = ()) -> int | None:
    for idx, header in enumerate(headers):
        h = (header or "").upper()
        if all(n in h for n in needles) and not any(x in h for x in exclude):
            return idx
    return None


def build_sponsor_csv(xlsx_paths: list[Path], out_path: Path) -> dict[str, int]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError('openpyxl is required: pip install -e ".[data]"') from exc

    names: dict[str, Counter] = {}
    states: dict[str, set[str]] = {}
    eng: Counter = Counter()
    total: Counter = Counter()
    rows_read = 0
    for path in xlsx_paths:
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h or "") for h in next(rows)]
        # Old and revised ETA-9089 files name these columns differently; match loosely.
        status_col = _find_col(headers, "CASE_STATUS")
        employer_col = None
        for candidate in (
            _find_col(headers, "EMPLOYER", "NAME", exclude=("CONTACT", "POC", "FIRST", "LAST", "PREPARER")),
            _find_col(headers, "EMP_BUSINESS_NAME"),
            _find_col(headers, "BUSINESS_NAME", exclude=("AGENT", "ATTY", "LAWFIRM")),
        ):
            if candidate is not None:  # column 0 is a valid index
                employer_col = candidate
                break
        soc_col = _find_col(headers, "SOC_CODE", exclude=("TITLE",))
        # Employer state; some filings leave it blank, so fall back to the worksite state.
        state_cols = [headers.index(c) for c in ("EMP_STATE", "PRIMARY_WORKSITE_STATE") if c in headers]
        if status_col is None or employer_col is None or soc_col is None:
            raise RuntimeError(
                f"{path.name}: could not find CASE_STATUS / employer name / SOC code columns "
                f"(found {len(headers)} columns)"
            )
        for row in rows:
            rows_read += 1
            status = str(row[status_col] or "").lower()
            if not status.startswith("certified"):
                continue
            employer = str(row[employer_col] or "").strip()
            key = employer_key(employer)
            if not key:
                continue
            names.setdefault(key, Counter())[employer] += 1
            total[key] += 1
            soc = str(row[soc_col] or "").strip()
            if soc.startswith(ENGINEERING_SOC_PREFIXES):
                eng[key] += 1
                for col in state_cols:
                    st = str(row[col] or "").strip().upper()
                    if len(st) == 2:
                        states.setdefault(key, set()).add(st)
                        break
        wb.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    kept = 0
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["employer_key", "employer", "engineering_certified", "total_certified", "states"])
        for key, count in sorted(eng.items(), key=lambda kv: (-kv[1], kv[0])):
            writer.writerow(
                [key, names[key].most_common(1)[0][0], count, total[key], ";".join(sorted(states.get(key, ())))]
            )
            kept += 1
    clear_cache()
    return {"rows_read": rows_read, "employers_certified": len(total), "engineering_sponsors": kept}
