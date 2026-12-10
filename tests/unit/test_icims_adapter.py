"""iCIMS career portal adapter (Memphis-Shelby County Schools)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from job_scout.adapters.ats import icims
from job_scout.adapters.ats.icims import IcimsAdapter, full_title, parse_cards

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "icims"
SEARCH = (FIXTURES / "search_page.html").read_text(encoding="utf-8")
JOB = (FIXTURES / "job_page.html").read_text(encoding="utf-8")
PORTAL = {
    "name": "Memphis-Shelby County Schools",
    "slug": "mscs",
    "host": "instructional-scsk12.icims.com",
    "location_hint": "Memphis, TN, United States",
}


def test_parse_cards_reads_id_title_subject_and_school():
    cards = parse_cards(SEARCH)
    assert len(cards) == 3
    first = cards[0]
    assert first["id"].isdigit()
    assert first["url"].startswith("https://instructional-scsk12.icims.com/jobs/")
    assert first["title"]
    assert "Location Name" in first["fields"]


def test_full_title_joins_subject():
    assert full_title({"title": "Classroom Teacher", "subject": "Foreign Language - Spanish"}) == (
        "Classroom Teacher - Foreign Language - Spanish"
    )
    assert full_title({"title": "Classroom Teacher", "subject": ""}) == "Classroom Teacher"


def test_parse_job_uses_job_page_data():
    card = {
        "id": "67617",
        "url": "https://instructional-scsk12.icims.com/jobs/67617/classroom-teacher/job",
        "title": "Classroom Teacher",
        "subject": "Foreign Language - Spanish",
        "fields": {},
        "snippet": "short",
    }
    job = IcimsAdapter({"name": "icims_schools"}).parse_job({"card": card, "page": JOB, "portal": PORTAL})
    assert job.source_name == "icims:mscs"
    assert job.title == "Classroom Teacher - Foreign Language - Spanish"
    assert job.company == "Memphis Shelby County Schools"
    assert job.location_text == "Memphis, TN, United States"
    assert job.closing_date == date(2026, 12, 31)
    assert job.date_posted is not None
    assert "Tennessee certificate" in (job.description_text or "")
    assert job.raw_payload["school"] == "White Station Elementary"
    assert job.raw_payload["category"] == "Elementary Teacher"


def test_fetch_jobs_reads_pages_and_details_only_for_matches(monkeypatch):
    calls: list[str] = []

    def fake_get_text(self, url, **kwargs):
        calls.append(url)
        return SEARCH if "/jobs/search" in url else JOB

    monkeypatch.setattr(icims.HttpClient, "get_text", fake_get_text)
    monkeypatch.setattr(icims, "_title_filter", lambda: (lambda title: "Spanish" not in title))
    jobs = list(IcimsAdapter({"name": "icims_schools", "max_pages": 2, "portals": [PORTAL]}).fetch_jobs())
    assert len(jobs) == 3  # page 2 repeats the same cards and is de-duplicated
    assert sum(1 for c in calls if "/jobs/search" in c) == 2
    detail_calls = [c for c in calls if "/jobs/search" not in c]
    assert len(detail_calls) == sum(1 for j in jobs if "Spanish" not in j.title)
