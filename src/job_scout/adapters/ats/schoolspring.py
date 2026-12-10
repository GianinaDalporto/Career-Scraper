"""PowerSchool SchoolSpring district job boards (formerly TalentEd / tedk12.com).

Each district board ({sub}.schoolspring.com) is a React app backed by the same public,
unauthenticated JSON API the browser calls:

    GET https://api.schoolspring.com/api/Jobs/GetPagedJobsWithSearch?domainName={sub}.schoolspring.com
        &keyword=&location=&category=&gradelevel=&jobtype=&organization=
        &swLat=&swLon=&neLat=&neLon=&page=1&size=100&sortDateAscending=false
    GET https://api.schoolspring.com/api/Jobs/{jobId}?domainName={sub}.schoolspring.com

The list gives id, title, school, city/state and posted date. Details (description, published
pay, district, original TalentEd link) are fetched only for titles that match the job families.
The API is slow and returns 504 when hit hard, so at most `board_workers` boards (default 2)
are read at once, with requests spaced out; 504s are retried by the HTTP client.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import urlencode

from job_scout.adapters.base import SourceAdapter
from job_scout.adapters.http import HttpClient, SourceBudgetExceeded
from job_scout.models.enums import SourcePreference, SourceType
from job_scout.models.job import RawJobRecord
from job_scout.utils.dates import parse_datetime
from job_scout.utils.text import strip_html

logger = logging.getLogger(__name__)

API = "https://api.schoolspring.com/api/Jobs"
_NO_CLOSE_YEAR = 2049  # "Posted until filled" is stored as 2050-01-01.
# One API serves every SchoolSpring board and it times out under load, so all
# schoolspring_* sources together share a few request slots.
_API_SLOTS = threading.BoundedSemaphore(4)


class _BoardUnavailable(Exception):
    """The board's first page never answered; worth one more try later in the run."""


_ATTEMPTS = 5
_RETRY_PAUSE_SECONDS = 3.0


def _get_json(client: HttpClient, url: str, delay: float, timeout: float) -> Any:
    """GET with quick retries outside the shared slots.

    A board's first query often hangs or answers 504 while SchoolSpring builds it, then the
    same query answers in well under a second. So: short timeout, release the slot, retry.
    """
    for attempt in range(_ATTEMPTS):
        try:
            with _API_SLOTS:
                return client.get_json(url, delay=delay, timeout=timeout, retries=0)
        except SourceBudgetExceeded:
            raise
        except Exception:  # noqa: BLE001
            if attempt == _ATTEMPTS - 1:
                raise
            time.sleep(_RETRY_PAUSE_SECONDS * (attempt + 1))
    return None


def _title_filter():
    from job_scout.config.settings import load_profile
    from job_scout.pipelines.common import is_family_relevant

    try:
        profile = load_profile()
    except Exception:  # noqa: BLE001
        return lambda _title: True
    return lambda title: is_family_relevant(title, "", profile)


def board_domain(board: dict[str, Any]) -> str:
    domain = str(board.get("domain") or board.get("slug") or "").strip().lower()
    if domain and "." not in domain:
        domain = f"{domain}.schoolspring.com"
    return domain


def salary_text(info: dict[str, Any]) -> str | None:
    """Employer-published pay only (payDisplay=1); never invents a figure."""
    if not info.get("payDisplay"):
        return None
    low = float(info.get("payMin") or 0)
    high = float(info.get("payMax") or 0)
    if low <= 0 and high <= 0:
        return None
    period = str(info.get("salaryCode") or "").strip().lower()
    unit = {
        "per year": "per year",
        "per hour": "per hour",
        "per day": "per day",
        "per month": "per month",
        "per week": "per week",
    }.get(period, period or None)
    if not unit:
        return None
    if low > 0 and high > low:
        return f"${low:,.2f} - ${high:,.2f} {unit}".replace(".00", "")
    return f"${(low or high):,.2f} {unit}".replace(".00", "")


class SchoolSpringAdapter(SourceAdapter):
    source_name = "schoolspring"
    source_type = SourceType.ATS
    supported_regions = ("US",)

    def _list(self, client: HttpClient, domain: str, page: int, size: int, delay: float, timeout: float) -> list[dict]:
        params = {
            "domainName": domain,
            "keyword": "",
            "location": "",
            "category": "",
            "gradelevel": "",
            "jobtype": "",
            "organization": "",
            "swLat": "",
            "swLon": "",
            "neLat": "",
            "neLon": "",
            "page": page,
            "size": size,
            "sortDateAscending": "false",
        }
        payload = _get_json(client, f"{API}/GetPagedJobsWithSearch?{urlencode(params)}", delay, timeout)
        return list(((payload or {}).get("value") or {}).get("jobsList") or [])

    def _fetch_board(self, board: dict[str, Any], title_ok) -> list[RawJobRecord]:
        delay = float(self.config.get("request_delay_seconds", 1.0))
        timeout = float(self.config.get("request_timeout_seconds") or 90)
        size = int(self.config.get("page_size") or 25)
        max_pages = int(self.config.get("max_pages") or 6)
        max_details = int(self.config.get("max_detail_fetches_per_board") or 15)
        max_age_days = int(self.config.get("max_job_age_days") or 0)
        domain = board_domain(board)
        out: list[RawJobRecord] = []
        client = HttpClient()
        details = 0
        seen: set[str] = set()
        try:
            for page in range(1, max_pages + 1):
                try:
                    jobs = self._list(client, domain, page, size, delay, timeout)
                except SourceBudgetExceeded:
                    break
                except Exception as exc:  # noqa: BLE001
                    logger.warning("SchoolSpring list failed %s: %s", domain, type(exc).__name__)
                    if page == 1:
                        raise _BoardUnavailable(domain) from exc
                    break
                for item in jobs:
                    jid = str(item.get("jobId") or "")
                    title = str(item.get("title") or "")
                    if not jid or not title or jid in seen:
                        continue
                    seen.add(jid)
                    if max_age_days:
                        posted = parse_datetime(item.get("displayDate"))
                        if posted and (datetime.now(posted.tzinfo) - posted).days > max_age_days:
                            continue
                    info: dict[str, Any] = {}
                    if details < max_details and title_ok(title):
                        details += 1
                        try:
                            detail = _get_json(client, f"{API}/{jid}?{urlencode({'domainName': domain})}", delay, timeout)
                            info = dict((detail or {}).get("value") or {})
                        except SourceBudgetExceeded:
                            max_details = 0  # out of time: keep listing, stop detail calls
                        except Exception as exc:  # noqa: BLE001
                            # Missing detail stays unknown - the list fields are still valid.
                            logger.debug("SchoolSpring detail failed %s %s: %s", domain, jid, type(exc).__name__)
                    try:
                        out.append(self.parse_job({"list": item, "detail": info, "board": board, "domain": domain}))
                    except Exception:  # noqa: BLE001
                        continue
                if len(jobs) < size:
                    break
        finally:
            client.close()
        return out

    def fetch_jobs(self) -> Iterable[RawJobRecord]:
        boards = [b for b in (self.config.get("boards") or []) if b.get("enabled") is not False and board_domain(b)]
        if not boards:
            return
        title_ok = _title_filter() if self.config.get("title_prefilter", True) else (lambda _t: True)
        # The API answers 504 when hit hard, so only a couple of boards run at once. Each thread
        # keeps the source's time budget (a ContextVar) by running in a copy of this context.
        workers = max(1, int(self.config.get("board_workers") or 2))
        pending = boards
        # The API fails at random per board and recovers minutes later, so boards whose first
        # page never answered get a second pass once the others are done.
        for attempt in range(2):
            retry: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="schoolspring") as pool:
                futures = {
                    pool.submit(contextvars.copy_context().run, self._fetch_board, board, title_ok): board
                    for board in pending
                }
                for future in as_completed(futures):
                    try:
                        records = future.result()
                    except _BoardUnavailable:
                        retry.append(futures[future])
                        continue
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("SchoolSpring board failed: %s", type(exc).__name__)
                        continue
                    yield from records
            if not retry or attempt == 1:
                if retry:
                    logger.warning(
                        "SchoolSpring boards unavailable this run: %s",
                        ", ".join(board_domain(b) for b in retry),
                    )
                break
            pending = retry

    def parse_job(self, payload: dict[str, Any]) -> RawJobRecord:
        item = payload.get("list") or {}
        detail = payload.get("detail") or {}
        info = detail.get("jobInfo") or {}
        board = payload.get("board") or {}
        domain = payload["domain"]
        jid = str(item.get("jobId") or info.get("jobId"))
        public_url = f"https://{domain}/jobdetail?jobId={jid}"
        locations = detail.get("jobLocations") or []
        location = (locations[0].get("displayLocation") if locations else None) or item.get("location")
        if location and "united states" not in location.lower():
            location = f"{location}, United States"
        location = location or board.get("location_hint")
        district = info.get("employerName") or board.get("name") or item.get("employer")
        school = info.get("displayEmployer") or item.get("employer")
        closing = parse_datetime(info.get("closeDate"))
        closing_date = closing.date() if closing and closing.year < _NO_CLOSE_YEAR else None
        description = info.get("jobDescription")
        categories = [
            " / ".join(x for x in (c.get("category"), c.get("subCategory")) if x)
            for c in (detail.get("jobCategories") or [])
        ]
        return RawJobRecord(
            source_name=f"schoolspring:{domain.split('.')[0]}",
            source_type=self.source_type,
            source_job_id=jid,
            source_url=public_url,
            title=str(item.get("title") or info.get("jobTitle") or ""),
            company=district,
            description_html=description,
            description_text=strip_html(description) if description else None,
            location_text=location,
            work_mode_hint="onsite",
            salary_text=salary_text(info),
            date_posted=parse_datetime(info.get("postDate") or item.get("displayDate")),
            closing_date=closing_date,
            apply_url=info.get("infoURL") or public_url,
            direct_employer_url=public_url,
            raw_payload={
                "school": school,
                "board": board.get("name"),
                "categories": categories,
                "job_type": info.get("jobTypeName"),
                "detail_fetched": bool(info),
            },
            source_preference=SourcePreference.EMPLOYER_ATS,
        )
