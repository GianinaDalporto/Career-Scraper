"""Frontline AppliTrack public Output.asp job lists (multi-tenant).

Feed pattern (no auth):
  https://www.applitrack.com/{slug}/onlineapp/jobpostings/Output.asp?all=1

Detail (optional, bounded):
  .../Output.asp?AppliTrackJobId={id}&AppliTrackLayoutMode=detail&AppliTrackViewPosting=1

Response is a large HTML/JS document.write payload with escaped quotes.
Only curated tenants with non-empty JobID feeds should be enabled.
"""

from __future__ import annotations

import contextvars
import html as html_lib
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Iterable

from job_scout.adapters.base import SourceAdapter
from job_scout.adapters.http import HttpClient, SourceBudgetExceeded
from job_scout.models.enums import SourcePreference, SourceType
from job_scout.models.job import RawJobRecord
from job_scout.utils.dates import parse_datetime
from job_scout.utils.text import collapse_ws, strip_html

logger = logging.getLogger(__name__)

_JOB_RE = re.compile(
    r"id='wrapword'[^>]*>([^<]{3,300})</td>.*?JobID:\s*(\d+)(.*?)(?=id='wrapword'|</ul>|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_LOCATION_RE = re.compile(
    r"Location:\s*</span>\s*<br/>\s*(?:&nbsp;|\s)*<span[^>]*>([^<]+)</span>",
    re.IGNORECASE,
)
_POSTED_RE = re.compile(
    r"Date Posted:\s*</span>\s*<br/>\s*(?:&nbsp;|\s)*<span[^>]*>([^<]+)</span>",
    re.IGNORECASE,
)
_CLOSING_RE = re.compile(
    r"Closing Date:\s*</span>\s*<br/>\s*(?:&nbsp;|\s)*<span[^>]*>([^<]+)</span>",
    re.IGNORECASE,
)

# Detail pages embed Position Purpose / Qualifications blocks.
_DETAIL_SECTION_RE = re.compile(
    r"(Position Purpose|Qualifications|Major Responsibilities|Essential Functions|"
    r"Job Description|Duties|Role Overview)</(?:strong|span|b)>",
    re.IGNORECASE,
)

_DETAIL_TITLE_HINTS = (
    "teacher",
    "tutor",
    "instructor",
    "educator",
    "principal",
    "assistant",
    "secretary",
    "clerk",
    "paraprofessional",
    "aide",
)


_WRITE_JOIN_RE = re.compile(r"'\)\s*;?\s*document\.write\('")


def _unescape_feed(text: str) -> str:
    # AppliTrack wraps markup in document.write('...'); quotes are backslash-escaped, and long
    # markup is split across consecutive document.write calls (even mid-title), so join them.
    text = text.replace("\\'", "'").replace('\\"', '"')
    return _WRITE_JOIN_RE.sub("", text)


def extract_applitrack_jobs(html: str) -> list[dict[str, Any]]:
    body = _unescape_feed(html)
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _JOB_RE.finditer(body):
        title = collapse_ws(html_lib.unescape(match.group(1)))
        jid = match.group(2)
        block = match.group(3)[:4000]
        if not title or not jid or jid in seen:
            continue
        seen.add(jid)
        loc_m = _LOCATION_RE.search(block)
        posted_m = _POSTED_RE.search(block)
        close_m = _CLOSING_RE.search(block)
        jobs.append(
            {
                "id": jid,
                "title": title,
                "location": collapse_ws(html_lib.unescape(loc_m.group(1))) if loc_m else None,
                "date_posted": collapse_ws(html_lib.unescape(posted_m.group(1))) if posted_m else None,
                "closing": collapse_ws(html_lib.unescape(close_m.group(1))) if close_m else None,
            }
        )
    return jobs


def extract_applitrack_detail_text(html: str) -> str | None:
    """Best-effort plain text from an AppliTrack detail Output.asp page."""
    body = _unescape_feed(html)
    # Prefer content after the first recognised section heading through the footer-ish markers;
    # many districts use plain "Qualifications:" text instead, so fall back to the posting body
    # from its "JobID:" line.
    start = _DETAIL_SECTION_RE.search(body)
    if start:
        chunk = body[start.start() :]
    else:
        idx = body.find("JobID:")
        if idx < 0:
            return None
        chunk = body[idx:]
    for stopper in (
        "Email To A Friend",
        "Print Version",
        "Openings as of",
        "postingsList",
        "</body>",
    ):
        idx = chunk.lower().find(stopper.lower())
        if idx > 200:
            chunk = chunk[:idx]
            break
    text = strip_html(chunk)
    text = collapse_ws(text)
    if len(text) < 80:
        return None
    return text[:12000]


def _title_filter():
    """Title-only family check from profile.yaml, so details are fetched for likely matches only."""
    from job_scout.config.settings import load_profile
    from job_scout.pipelines.common import is_family_relevant

    try:
        profile = load_profile()
    except Exception:  # noqa: BLE001
        return lambda _title: True
    return lambda title: is_family_relevant(title, "", profile)


def _wants_detail(title: str) -> bool:
    key = title.lower()
    return any(hint in key for hint in _DETAIL_TITLE_HINTS)


class AppliTrackAdapter(SourceAdapter):
    source_name = "applitrack"
    source_type = SourceType.HTML
    supported_regions = ("US",)

    def _fetch_tenant(self, tenant: dict[str, Any], title_ok) -> list[RawJobRecord]:
        """One district: list feed plus bounded detail fetches. Own HTTP client per thread."""
        delay = self.config.get("request_delay_seconds", 1.5)
        # Feeds are often multi-MB; allow a longer timeout than the global default.
        timeout = float(self.config.get("request_timeout_seconds") or 90)
        max_detail = int(self.config.get("max_detail_fetches_per_tenant") or 40)
        fetch_details = bool(self.config.get("fetch_details", True))
        slug = tenant.get("slug")
        company = tenant.get("name") or slug
        location_hint = tenant.get("location_hint")
        out: list[RawJobRecord] = []
        client = HttpClient()
        try:
            url = f"https://www.applitrack.com/{slug}/onlineapp/jobpostings/Output.asp?all=1"
            try:
                html = client.get_text(url, delay=delay, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                logger.warning("AppliTrack feed failed %s: %s", slug, type(exc).__name__)
                return out
            detail_fetches = 0
            for item in extract_applitrack_jobs(html):
                item["_company"] = company
                item["_slug"] = slug
                item["_location_hint"] = location_hint
                title = str(item.get("title") or "")
                if (
                    fetch_details
                    and detail_fetches < max_detail
                    and _wants_detail(title)
                    and title_ok(title)
                ):
                    detail_url = (
                        f"https://www.applitrack.com/{slug}/onlineapp/jobpostings/"
                        f"Output.asp?AppliTrackJobId={item['id']}"
                        f"&AppliTrackLayoutMode=detail&AppliTrackViewPosting=1"
                    )
                    try:
                        detail_html = client.get_text(detail_url, delay=delay, timeout=timeout)
                        detail_text = extract_applitrack_detail_text(detail_html)
                        if detail_text:
                            item["description_text"] = detail_text
                        # Missing / unparseable detail stays unknown — do not invent.
                    except SourceBudgetExceeded:
                        break
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "AppliTrack detail fetch failed slug=%s id=%s: %s",
                            slug,
                            item.get("id"),
                            type(exc).__name__,
                        )
                    detail_fetches += 1
                try:
                    out.append(self.parse_job(item))
                except Exception:  # noqa: BLE001
                    continue
        finally:
            client.close()
        return out

    def fetch_jobs(self) -> Iterable[RawJobRecord]:
        tenants = [
            t for t in (self.config.get("tenants") or []) if t.get("enabled") is not False and t.get("slug")
        ]
        if not tenants:
            return
        title_ok = _title_filter() if self.config.get("title_prefilter", True) else (lambda _t: True)
        workers = max(1, int(self.config.get("tenant_workers") or 4))
        # Districts are independent, so a few run at once; each thread keeps the source's
        # time budget (a ContextVar) by running in a copy of this context.
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="applitrack") as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, self._fetch_tenant, tenant, title_ok)
                for tenant in tenants
            ]
            for future in as_completed(futures):
                try:
                    records = future.result()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("AppliTrack tenant failed: %s", type(exc).__name__)
                    continue
                yield from records

    def parse_job(self, payload: dict[str, Any]) -> RawJobRecord:
        slug = str(payload.get("_slug") or "")
        jid = str(payload.get("id") or "")
        apply = (
            f"https://www.applitrack.com/{slug}/onlineapp/jobpostings/"
            f"view.asp?AppliTrackJobId={jid}"
        )
        posted_location = payload.get("location")
        location_hint = payload.get("_location_hint")
        # Keep the posted campus/TBD text; geo resolution uses location_hint separately.
        location_text = posted_location or location_hint
        posted_raw = payload.get("date_posted")
        date_posted = parse_datetime(posted_raw) if posted_raw else None
        if date_posted is None and isinstance(posted_raw, str) and posted_raw:
            for fmt in ("%m/%d/%Y", "%m/%d/%y"):
                try:
                    date_posted = datetime.strptime(posted_raw.strip(), fmt)
                    break
                except ValueError:
                    continue

        closing = payload.get("closing")
        closing_date = None
        if isinstance(closing, str) and closing and "until filled" not in closing.lower():
            parsed = parse_datetime(closing)
            if parsed:
                closing_date = parsed.date()

        description_text = payload.get("description_text")

        return RawJobRecord(
            source_name=f"applitrack:{slug}",
            source_type=self.source_type,
            source_job_id=jid,
            source_url=apply,
            title=str(payload.get("title") or ""),
            company=payload.get("_company"),
            description_text=description_text,
            location_text=str(location_text) if location_text else None,
            work_mode_hint="onsite",
            date_posted=date_posted,
            closing_date=closing_date,
            apply_url=apply,
            direct_employer_url=apply,
            raw_payload={
                "closing_text": closing,
                "location_hint": location_hint,
                "posted_location": posted_location,
                "detail_fetched": bool(description_text),
            },
            source_preference=SourcePreference.EMPLOYER_CAREER,
        )
