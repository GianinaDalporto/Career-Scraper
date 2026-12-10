"""HireTrue (Alabama statewide school job board) adapter."""

from __future__ import annotations

from datetime import date

from job_scout.adapters.ats import hiretrue
from job_scout.adapters.ats.hiretrue import HireTrueAdapter, location_text, salary_text

BOARD = {"name": "Alabama State Department of Education", "slug": "al", "state": "AL", "external_id": "board-uuid"}

ITEM = {
    "primaryKey": 121378,
    "externalId": "job-uuid",
    "requisitionNumber": "26-101",
    "title": "Elementary Teacher",
    "position": "Elementary Teacher",
    "subdivision": "Arab City Schools",
    "thirddivision": "Brindlee Mountain Primary",
    "department": "Certified",
    "location": "Arab",
    "positionType": "Full Time",
    "openTimestamp": 1764000000000,
    "closeTimestamp": 0,
    "lastPostedTimestamp": 1765000000000,
    "descriptionPreview": "<p>Teach grade 2.</p>",
}

DETAIL = {
    "salary": "48,000 - 60,000",
    "salaryType": "perYear",
    "descriptionSection1": '<p><img src="data:image/png;base64,AAAA"></p><p>Teach grade 2 reading and math.</p>',
    "descriptionSection2": "<p>Alabama certificate or eligibility.</p>",
}


def test_parse_job_builds_public_link_location_and_pay():
    job = HireTrueAdapter({"name": "hiretrue_al"}).parse_job({"list": ITEM, "detail": DETAIL, "board": BOARD})
    assert job.source_name == "hiretrue:al"
    assert job.source_url == "https://hiretrue-prod.com/hiretrue/ce3/job-board/board-uuid/job-uuid"
    assert job.company == "Arab City Schools"
    assert job.location_text == "Arab, AL, United States"
    assert job.salary_text == "$48,000 - $60,000 per year"
    assert "base64" not in (job.description_html or "")
    assert "Alabama certificate" in (job.description_text or "")
    assert job.closing_date is None
    assert job.raw_payload["school"] == "Brindlee Mountain Primary"


def test_location_falls_back_to_state_for_non_towns():
    assert location_text("** County School System", "AL") == "AL, United States"
    assert location_text("County-Wide", "AL") == "AL, United States"
    assert location_text("Tuscaloosa", "AL") == "Tuscaloosa, AL, United States"


def test_salary_text_ignores_blank_pay():
    assert salary_text({"salary": "", "salaryType": "perHour"}) is None
    assert salary_text({"salary": "15.50", "salaryType": "perHour"}) == "$15.50 per hour"


def test_fetch_jobs_details_only_matching_titles(monkeypatch):
    other = dict(ITEM, primaryKey=2, externalId="bus-uuid", title="Bus Driver", department="Classified")
    closed = dict(ITEM, primaryKey=3, externalId="old-uuid", closeTimestamp=1600000000000)
    calls: list[str] = []

    def fake_get_json(self, url, **kwargs):
        calls.append(url)
        if "externalId=" in url:
            return {"primaryKey": 1053}
        if url.endswith("requisitions?jobBoardPrimaryKey=1053"):
            return [ITEM, other, closed]
        return DETAIL

    monkeypatch.setattr(hiretrue.HttpClient, "get_json", fake_get_json)
    monkeypatch.setattr(hiretrue, "_title_filter", lambda: (lambda title: "Teacher" in title))
    jobs = list(HireTrueAdapter({"name": "hiretrue_al", "boards": [BOARD]}).fetch_jobs())
    assert sorted(j.title for j in jobs) == ["Bus Driver", "Elementary Teacher"]  # closed job dropped
    detail_calls = [c for c in calls if "/requisitions/" in c]
    assert detail_calls == ["https://hiretrue-prod.com/hiretrue/api/ce3/job-board/requisitions/121378"]
    teacher = next(j for j in jobs if j.title == "Elementary Teacher")
    assert teacher.raw_payload["detail_fetched"] is True
    assert teacher.closing_date is None or isinstance(teacher.closing_date, date)
