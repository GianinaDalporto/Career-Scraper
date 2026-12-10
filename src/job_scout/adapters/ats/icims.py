"""iCIMS career portals (public search pages and job pages).

    GET https://{host}/jobs/search?pr={page}&in_iframe=1   -> job cards, 20-ish per page
    GET https://{host}/jobs/{id}/{slug}/job?in_iframe=1    -> JSON-LD JobPosting + header fields

Memphis-Shelby County Schools posts every teaching vacancy as "Classroom Teacher" and puts the
subject or grade above the title, so the card's subject is joined to the title
("Classroom Teacher - Foreign Language - Spanish") to make the title filters meaningful.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from datetime import datetime
from typing import Any, Iterable

from job_scout.adapters.base import SourceAdapter
from job_scout.adapters.http import HttpClient, SourceBudgetExceeded
from job_scout.models.enums import SourcePreference, SourceType
from job_scout.models.job import RawJobRecord
from job_scout.utils.dates import parse_datetime
from job_scout.utils.text import strip_html

logger = logging.getLogger(__name__)

_CARD = re.compile(r'<li class="iCIMS_JobCardItem">(.*?)</li>', re.S)
_LINK = re.compile(r'href="(https://[^"]+/jobs/(\d+)/[^"]+/job)[^"]*"[^>]*>.*?<h3[^>]*>(.*?)</h3>', re.S)
_HEADER_LEFT = re.compile(r'<div class="col-xs-6 header left">(.*?)</div>', re.S)
_FIELDS = re.compile(
    r'<dt class="iCIMS_JobHeaderField">(.*?)</dt>\s*<dd class="iCIMS_JobHeaderData">(.*?)</dd>', re.S
)
_SNIPPET = re.compile(r'<div class="col-xs-12 description">(.*?)</div>', re.S)
_LD_JSON = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
_LAST_PAGE = re.compile(r"of (\d+)\s*(?:,|<)")


def _plain(fragment: str | None) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def _text(fragment: str | None) -> str:
    """Visible text: drops screen-reader-only labels ("Vacancy Title", "Subject")."""
    return _plain(re.sub(r"<span class=\"sr-only[^\"]*\">.*?</span>", " ", fragment or "", flags=re.S))


def header_fields(page: str) -> dict[str, str]:
    # Labels on the search cards are screen-reader-only spans, so keep them here.
    return {_plain(k): _text(v) for k, v in _FIELDS.findall(page)}


def parse_cards(page: str) -> list[dict[str, Any]]:
    cards = []
    for block in _CARD.findall(page):
        link = _LINK.search(block)
        if not link:
            continue
        url, job_id, title = link.group(1), link.group(2), _text(link.group(3))
        left = _HEADER_LEFT.search(block)
        subject = _text(left.group(1)) if left else ""
        subject = re.sub(r"^(Subject|Category|Department)\s*", "", subject).strip()
        snippet = _SNIPPET.search(block)
        cards.append(
            {
                "id": job_id,
                "url": url,
                "title": title,
                "subject": subject,
                "fields": header_fields(block),
                "snippet": _text(snippet.group(1)) if snippet else "",
            }
        )
    return cards


def full_title(card: dict[str, Any]) -> str:
    title, subject = card.get("title") or "", card.get("subject") or ""
    if subject and subject.lower() not in title.lower():
        return f"{title} - {subject}"
    return title


def job_posting(page: str) -> dict[str, Any]:
    for raw in _LD_JSON.findall(page):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def _title_filter():
    from job_scout.config.settings import load_profile
    from job_scout.pipelines.common import is_family_relevant

    try:
        profile = load_profile()
    except Exception:  # noqa: BLE001
        return lambda _title: True
    return lambda title: is_family_relevant(title, "", profile)


class IcimsAdapter(SourceAdapter):
    source_name = "icims"
    source_type = SourceType.ATS
    supported_regions = ("US",)

    def fetch_jobs(self) -> Iterable[RawJobRecord]:
        delay = float(self.config.get("request_delay_seconds", 1.0))
        timeout = float(self.config.get("request_timeout_seconds") or 30)
        max_pages = int(self.config.get("max_pages") or 15)
        max_details = int(self.config.get("max_detail_fetches_per_portal") or 60)
        title_ok = _title_filter() if self.config.get("title_prefilter", True) else (lambda _t: True)
        for portal in self.config.get("portals") or []:
            if portal.get("enabled") is False or not portal.get("host"):
                continue
            client = HttpClient()
            details = 0
            seen: set[str] = set()
            try:
                last_page = max_pages
                for page in range(max_pages):
                    if page >= last_page:
                        break
                    try:
                        body = client.get_text(
                            f"https://{portal['host']}/jobs/search?pr={page}&in_iframe=1&searchRelation=keyword_all",
                            delay=delay,
                            timeout=timeout,
                        )
                    except SourceBudgetExceeded:
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("iCIMS list failed %s p%s: %s", portal["host"], page, type(exc).__name__)
                        break
                    if page == 0:
                        found = _LAST_PAGE.search(body)
                        last_page = min(max_pages, int(found.group(1))) if found else 1
                    cards = parse_cards(body)
                    if not cards:
                        break
                    for card in cards:
                        if card["id"] in seen:
                            continue
                        seen.add(card["id"])
                        detail_page = ""
                        if details < max_details and title_ok(full_title(card)):
                            details += 1
                            try:
                                detail_page = client.get_text(f"{card['url']}?in_iframe=1", delay=delay, timeout=timeout)
                            except SourceBudgetExceeded:
                                max_details = 0
                            except Exception as exc:  # noqa: BLE001
                                logger.debug("iCIMS detail failed %s: %s", card["url"], type(exc).__name__)
                        try:
                            yield self.parse_job({"card": card, "page": detail_page, "portal": portal})
                        except Exception:  # noqa: BLE001
                            continue
            finally:
                client.close()

    def parse_job(self, payload: dict[str, Any]) -> RawJobRecord:
        card = payload["card"]
        portal = payload.get("portal") or {}
        page = payload.get("page") or ""
        posting = job_posting(page) if page else {}
        fields = {**(card.get("fields") or {}), **(header_fields(page) if page else {})}
        description = posting.get("description") or card.get("snippet")
        school = fields.get("Location Name")
        closing = None
        if fields.get("Close Date"):
            try:
                closing = datetime.strptime(fields["Close Date"], "%m/%d/%Y").date()
            except ValueError:
                closing = None
        url = card["url"]
        return RawJobRecord(
            source_name=f"icims:{portal.get('slug') or portal['host'].split('.')[0]}",
            source_type=self.source_type,
            source_job_id=str(card["id"]),
            source_url=url,
            title=full_title(card),
            company=(posting.get("hiringOrganization") or {}).get("name") or portal.get("name"),
            description_html=description if posting else None,
            description_text=strip_html(description) if description else None,
            location_text=portal.get("location_hint"),
            work_mode_hint="onsite",
            date_posted=parse_datetime(posting.get("datePosted")),
            closing_date=closing,
            apply_url=url,
            direct_employer_url=url,
            raw_payload={
                "school": school,
                "category": posting.get("occupationalCategory") or fields.get("Category"),
                "subject": card.get("subject"),
                "fiscal_year": fields.get("Fiscal Year"),
                "position_type": fields.get("Position Type (Portal Searching)"),
                "detail_fetched": bool(posting),
            },
            source_preference=SourcePreference.EMPLOYER_ATS,
        )
