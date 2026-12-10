"""TeachGeorgia.org, the Georgia Department of Education's statewide educator job board.

An ASP.NET WebForms site with no API and no per-job links:

    GET  /AdvSearch.aspx                                  -> search form (ViewState)
    POST /AdvSearch.aspx  imgBtnSearch.x/.y               -> job list page 1 (15 rows)
    POST /AdvSearch.aspx  __EVENTTARGET=gvJobList,
                          __EVENTARGUMENT=Page$N          -> job list page N
    POST /AdvSearch.aspx  __EVENTTARGET=<row's lbtnSubject> -> that job's detail panel

Each post sends back the hidden fields of the page it was made from. The detail panel has the
grade level, start date, closing date, a short description and the school system's website;
its HR contact details are not copied. A job's URL is the search page plus a fragment that
identifies it, so dedupe can tell jobs apart; applicants register on TeachGeorgia or apply on
the district's site.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime
from typing import Any, Iterable

from lxml import html as lxml_html

from job_scout.adapters.base import SourceAdapter
from job_scout.adapters.http import HttpClient, SourceBudgetExceeded
from job_scout.models.enums import SourcePreference, SourceType
from job_scout.models.job import RawJobRecord

logger = logging.getLogger(__name__)

BASE = "https://www.teachgeorgia.org/AdvSearch.aspx"
_GRID = "ctl00$Body$gvJobList"
_POSTBACK = re.compile(r"__doPostBack\('([^']+)','([^']*)'\)")
_CITY = re.compile(r"([A-Za-z .'-]+),\s*(?:GA|Georgia)\b\s*\d{0,5}")
_DETAIL_FIELDS = {
    "title": "Body_lblJobTitle",
    "system": "Body_lblSchoolSystem",
    "subject": "Body_lblSubject",
    "grade_level": "Body_lblGradeLevel",
    "closing": "Body_lblClosingDate",
    "start": "Body_lblStartDate",
    "description": "Body_lblJobDescription",
    "website": "Body_lblWebSite",
    "address": "Body_lblAddress",
}


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def hidden_fields(page: str) -> dict[str, str]:
    doc = lxml_html.fromstring(page)
    return {
        el.get("name"): el.get("value") or ""
        for el in doc.xpath("//input[@type='hidden']")
        if el.get("name")
    }


def parse_list(page: str) -> tuple[list[dict[str, Any]], set[int]]:
    """Rows of the job grid, and the page numbers its pager links to."""
    doc = lxml_html.fromstring(page)
    rows: list[dict[str, Any]] = []
    for tr in doc.xpath("//table[@id='Body_gvJobList']/tr[td]"):
        cells = tr.xpath("./td")
        link = tr.xpath(".//a[contains(@id,'lbtnSubject')]")
        if len(cells) < 5 or not link:
            continue
        target = _POSTBACK.search(link[0].get("href") or "")
        rows.append(
            {
                "subject": _clean(link[0].text_content()),
                "title": _clean(cells[1].text_content()),
                "system": _clean(cells[2].text_content()),
                "closing": _clean(cells[3].text_content()),
                "posted": _clean(cells[4].text_content()),
                "target": target.group(1) if target else None,
            }
        )
    pages: set[int] = set()
    for href in doc.xpath("//table[@id='Body_gvJobList']//a/@href"):
        found = _POSTBACK.search(href)
        if found and found.group(1) == _GRID and found.group(2).startswith("Page$"):
            number = found.group(2)[5:]
            if number.isdigit():
                pages.add(int(number))
    return rows, pages


def parse_detail(page: str) -> dict[str, str]:
    doc = lxml_html.fromstring(page)
    out: dict[str, str] = {}
    for key, element_id in _DETAIL_FIELDS.items():
        found = doc.xpath(f"//span[@id='{element_id}']")
        if not found:
            continue
        if key == "address":
            out[key] = " | ".join(_clean(t) for t in found[0].itertext() if _clean(t))
        else:
            out[key] = _clean(found[0].text_content())
    return out


def full_title(row: dict[str, Any]) -> str:
    """TeachGeorgia titles are often bare ("Teacher"); the subject says what is taught."""
    title, subject = row.get("title") or "", row.get("subject") or ""
    if subject and subject.lower() not in title.lower():
        return f"{title} - {subject}" if title else subject
    return title


def _date(value: str | None) -> date | None:
    value = _clean(value)
    for fmt in ("%m/%d/%Y", "%b. %d, %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def job_key(row: dict[str, Any]) -> str:
    raw = "|".join(row.get(k) or "" for k in ("system", "title", "subject", "posted", "closing")).lower()
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def city_of(address: str | None) -> str | None:
    found = _CITY.search((address or "").split("|")[-1])
    return _clean(found.group(1)) if found else None


def _title_filter():
    from job_scout.config.settings import load_profile
    from job_scout.pipelines.common import is_family_relevant

    try:
        profile = load_profile()
    except Exception:  # noqa: BLE001
        return lambda _title: True
    return lambda title: is_family_relevant(title, "", profile)


class TeachGeorgiaAdapter(SourceAdapter):
    source_name = "teachgeorgia"
    source_type = SourceType.ATS
    supported_regions = ("US",)

    def fetch_jobs(self) -> Iterable[RawJobRecord]:
        delay = float(self.config.get("request_delay_seconds", 1.0))
        timeout = float(self.config.get("request_timeout_seconds") or 45)
        max_pages = int(self.config.get("max_pages") or 40)
        max_details = int(self.config.get("max_detail_fetches") or 120)
        max_age = int(self.config.get("max_job_age_days") or 0)
        title_ok = _title_filter() if self.config.get("title_prefilter", True) else (lambda _t: True)
        client = HttpClient(allowed_hosts={"www.teachgeorgia.org"})
        details = 0
        seen: set[str] = set()
        today = date.today()
        try:
            try:
                form = hidden_fields(client.get_text(BASE, delay=delay, timeout=timeout))
                form["ctl00$Body$imgBtnSearch.x"] = "10"
                form["ctl00$Body$imgBtnSearch.y"] = "10"
                page = client.request("POST", BASE, data=form, delay=delay, timeout=timeout).text
            except SourceBudgetExceeded:
                return
            number = 1
            while True:
                rows, pages = parse_list(page)
                if not rows:
                    if number == 1:
                        logger.warning("TeachGeorgia returned no job rows")
                    break
                state = hidden_fields(page)
                for row in rows:
                    key = job_key(row)
                    while key in seen:  # identical postings in one district on one day
                        key = hashlib.sha1(key.encode()).hexdigest()[:16]
                    seen.add(key)
                    posted = _date(row["posted"])
                    if max_age and posted and (today - posted).days > max_age:
                        continue
                    detail: dict[str, str] = {}
                    if details < max_details and row.get("target") and title_ok(full_title(row)):
                        details += 1
                        try:
                            body = client.request(
                                "POST",
                                BASE,
                                data={**state, "__EVENTTARGET": row["target"], "__EVENTARGUMENT": ""},
                                delay=delay,
                                timeout=timeout,
                            ).text
                            detail = parse_detail(body)
                            if detail.get("system") and detail["system"].lower() != row["system"].lower():
                                logger.debug("TeachGeorgia detail did not match its row; dropped")
                                detail = {}
                        except SourceBudgetExceeded:
                            max_details = 0
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("TeachGeorgia detail failed: %s", type(exc).__name__)
                    try:
                        yield self.parse_job({"row": row, "detail": detail, "key": key})
                    except Exception:  # noqa: BLE001
                        continue
                number += 1
                if number > max_pages or number not in pages:  # the "..." link carries the next block's number
                    break
                try:
                    page = client.request(
                        "POST",
                        BASE,
                        data={**state, "__EVENTTARGET": _GRID, "__EVENTARGUMENT": f"Page${number}"},
                        delay=delay,
                        timeout=timeout,
                    ).text
                except SourceBudgetExceeded:
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning("TeachGeorgia page %s failed: %s", number, type(exc).__name__)
                    break
        finally:
            client.close()

    def parse_job(self, payload: dict[str, Any]) -> RawJobRecord:
        row = payload["row"]
        detail = payload.get("detail") or {}
        key = payload.get("key") or job_key(row)
        url = f"{BASE}#tg-{key}"
        city = city_of(detail.get("address"))
        start = _clean(detail.get("start"))
        website = _clean(detail.get("website"))
        description_lines = [
            f"Subject: {row.get('subject')}" if row.get("subject") else "",
            f"Grade level: {detail['grade_level']}" if detail.get("grade_level") else "",
            f"Start date: {start}" if start else "",
            f"Closing date: {row.get('closing')}" if row.get("closing") else "",
            detail.get("description", "") if detail.get("description", "").lower() != "see job posting" else "",
            f"Apply through TeachGeorgia.org or the school system's site: {website}" if website else "",
        ]
        description = "\n".join(line for line in description_lines if line)
        return RawJobRecord(
            source_name="teachgeorgia",
            source_type=self.source_type,
            source_job_id=key,
            source_url=url,
            title=full_title(row),
            company=row.get("system") or detail.get("system"),
            description_text=description or None,
            location_text=f"{city}, GA, United States" if city else "GA, United States",
            work_mode_hint="onsite",
            date_posted=datetime.combine(_date(row.get("posted")), datetime.min.time()) if _date(row.get("posted")) else None,
            closing_date=_date(detail.get("closing") or row.get("closing")),
            apply_url=url,
            direct_employer_url=url,
            raw_payload={
                "subject": row.get("subject"),
                "grade_level": detail.get("grade_level"),
                "start_date": start or None,
                "school_system_website": website or None,
                "detail_fetched": bool(detail),
            },
            source_preference=SourcePreference.EMPLOYER_ATS,
        )
