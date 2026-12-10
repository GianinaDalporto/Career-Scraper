"""TeachGeorgia.org statewide board adapter (ASP.NET postbacks)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from job_scout.adapters.ats import teachgeorgia
from job_scout.adapters.ats.teachgeorgia import (
    TeachGeorgiaAdapter,
    city_of,
    full_title,
    job_key,
    parse_detail,
    parse_list,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "teachgeorgia"
LIST = (FIXTURES / "list_page.html").read_text(encoding="utf-8")
DETAIL = (FIXTURES / "detail_page.html").read_text(encoding="utf-8")


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


def test_parse_list_reads_rows_and_pager():
    rows, pages = parse_list(LIST)
    assert [r["system"] for r in rows] == ["Coweta County", "Cobb County", "Baldwin County"]
    first = rows[0]
    assert first["subject"] == "Elementary Education (Grades P-5)"
    assert first["title"] == "Grades K-5 Combination"
    assert first["closing"] == "Jan. 29, 2027"
    assert first["posted"] == "12/08/2026"
    assert first["target"] == "ctl00$Body$gvJobList$ctl02$lbtnSubject"
    assert pages == {2, 3, 11}


def test_parse_detail_and_title():
    detail = parse_detail(DETAIL)
    assert detail["grade_level"] == "Early Childhood (P-5)"
    assert detail["start"] == "8/1/2027"
    assert city_of(detail["address"]) == "Newnan"
    assert full_title({"title": "Teacher", "subject": "Chemistry"}) == "Teacher - Chemistry"
    assert full_title({"title": "Administrative Assistant", "subject": ""}) == "Administrative Assistant"


def test_parse_job_builds_record_without_contact_details():
    rows, _ = parse_list(LIST)
    job = TeachGeorgiaAdapter({"name": "teachgeorgia"}).parse_job(
        {"row": rows[0], "detail": parse_detail(DETAIL), "key": job_key(rows[0])}
    )
    assert job.title == "Grades K-5 Combination - Elementary Education (Grades P-5)"
    assert job.company == "Coweta County"
    assert job.location_text == "Newnan, GA, United States"
    assert job.closing_date == date(2027, 1, 29)
    assert job.date_posted is not None and job.date_posted.date() == date(2026, 12, 8)
    assert job.source_url.startswith("https://www.teachgeorgia.org/AdvSearch.aspx#tg-")
    assert job.apply_url == job.source_url
    assert job.raw_payload["start_date"] == "8/1/2027"
    text = job.description_text or ""
    assert "Start date: 8/1/2027" in text and "2027-2028 school year" in text
    assert "hr@example.org" not in text and "555-0100" not in text


def test_job_keys_are_distinct_per_posting():
    rows, _ = parse_list(LIST)
    assert len({job_key(r) for r in rows}) == 3


def test_fetch_jobs_pages_and_posts_details_only_for_matches(monkeypatch):
    posts: list[dict] = []

    def fake_get_text(self, url, **kwargs):
        return LIST

    def fake_request(self, method, url, **kwargs):
        data = kwargs.get("data") or {}
        posts.append(data)
        target = data.get("__EVENTTARGET", "")
        return _Response(DETAIL if target.endswith("lbtnSubject") else LIST)

    monkeypatch.setattr(teachgeorgia.HttpClient, "get_text", fake_get_text)
    monkeypatch.setattr(teachgeorgia.HttpClient, "request", fake_request)
    monkeypatch.setattr(teachgeorgia, "_title_filter", lambda: (lambda title: "Elementary" in title))
    jobs = list(TeachGeorgiaAdapter({"name": "teachgeorgia", "max_pages": 2}).fetch_jobs())
    # Page 2 repeats page 1's rows; each repeat gets its own key rather than being dropped.
    assert len(jobs) == 6
    assert len({j.source_job_id for j in jobs}) == 6
    page_posts = [p for p in posts if p.get("__EVENTTARGET") == "ctl00$Body$gvJobList"]
    assert [p["__EVENTARGUMENT"] for p in page_posts] == ["Page$2"]
    assert page_posts[0]["__VIEWSTATE"] == "vs-page-1"
    detail_posts = [p for p in posts if p.get("__EVENTTARGET", "").endswith("lbtnSubject")]
    assert len(detail_posts) == 2  # one Elementary row per page
    coweta = [j for j in jobs if j.company == "Coweta County"]
    assert all(j.raw_payload["detail_fetched"] for j in coweta)
    # A detail panel for another school system is not attached to the wrong row.
    assert not any(j.raw_payload["detail_fetched"] for j in jobs if j.company != "Coweta County")
