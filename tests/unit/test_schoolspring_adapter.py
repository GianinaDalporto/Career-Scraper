"""SchoolSpring (PowerSchool, formerly TalentEd) district boards."""

from __future__ import annotations

import json
from pathlib import Path

from job_scout.adapters.ats.schoolspring import SchoolSpringAdapter, board_domain, salary_text
from job_scout.services.normalisation import normalise_job

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "schoolspring" / "wcschools_job.json"


def _detail():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["value"]


def test_board_domain_accepts_slug_or_full_domain():
    assert board_domain({"domain": "wcschools"}) == "wcschools.schoolspring.com"
    assert board_domain({"domain": "wcschools.schoolspring.com"}) == "wcschools.schoolspring.com"
    assert board_domain({}) == ""


def test_salary_text_only_when_published():
    assert salary_text({"payDisplay": 1, "payMin": 50016.0, "payMax": 0.0, "salaryCode": "Per Year"}) == "$50,016 per year"
    assert salary_text({"payDisplay": 1, "payMin": 15, "payMax": 18.5, "salaryCode": "Per Hour"}) == "$15 - $18.50 per hour"
    assert salary_text({"payDisplay": 0, "payMin": 50016.0, "salaryCode": "Per Year"}) is None
    assert salary_text({"payDisplay": 1, "payMin": 0, "payMax": 0, "salaryCode": "Per Year"}) is None


def test_parse_job_from_list_and_detail():
    item = {
        "jobId": 6012258,
        "employer": "Lakeview Elementary",
        "title": "Kindergarten Teacher",
        "location": "Mt. Juliet, Tennessee",
        "displayDate": "2026-12-07T06:00:00",
    }
    raw = SchoolSpringAdapter({}).parse_job(
        {"list": item, "detail": _detail(), "board": {"name": "Wilson County Schools"}, "domain": "wcschools.schoolspring.com"}
    )
    assert raw.source_name == "schoolspring:wcschools"
    assert raw.source_job_id == "6012258"
    assert raw.source_url == "https://wcschools.schoolspring.com/jobdetail?jobId=6012258"
    assert raw.apply_url == "https://wcschools.tedk12.com/hire/ViewJob.aspx?JobID=5822"
    assert raw.company == "Wilson County School District"
    assert raw.location_text == "Mt. Juliet, Tennessee, United States"
    assert raw.salary_text == "$50,016 per year"
    assert raw.closing_date is None  # "Posted until filled" (2050-01-01)
    assert "K-5" in (raw.description_text or "")
    job = normalise_job(raw)
    assert job.geo.country_code == "US"
    assert job.geo.region == "TN"
    assert job.salary.published is True


def test_parse_job_without_detail_keeps_list_fields():
    item = {"jobId": 1, "employer": "Some School", "title": "Bus Driver", "location": "Lebanon, Tennessee", "displayDate": "2026-12-01T06:00:00"}
    raw = SchoolSpringAdapter({}).parse_job(
        {"list": item, "detail": {}, "board": {"name": "Lebanon SSD"}, "domain": "lssd.schoolspring.com"}
    )
    assert raw.company == "Lebanon SSD"
    assert raw.salary_text is None and raw.description_text is None
    assert raw.apply_url == "https://lssd.schoolspring.com/jobdetail?jobId=1"


def test_fetch_lists_pages_and_fetches_details_for_relevant_titles(monkeypatch):
    calls: list[str] = []
    detail = _detail()

    class FakeClient:
        def get_json(self, url, **_kw):
            calls.append(url)
            if "GetPagedJobsWithSearch" in url:
                return {"value": {"jobsList": [
                    {"jobId": 6012258, "employer": "Lakeview Elementary", "title": "Elementary Teacher - Grade 2",
                     "location": "Mt. Juliet, Tennessee", "displayDate": "2026-12-07T06:00:00"},
                    {"jobId": 9, "employer": "Bus Barn", "title": "Bus Driver",
                     "location": "Mt. Juliet, Tennessee", "displayDate": "2026-12-07T06:00:00"},
                ]}}
            return {"value": detail}

        def close(self):
            pass

    monkeypatch.setattr("job_scout.adapters.ats.schoolspring.HttpClient", FakeClient)
    adapter = SchoolSpringAdapter({"boards": [{"name": "Wilson County Schools", "domain": "wcschools"}], "page_size": 20})
    jobs = list(adapter.fetch_jobs())
    assert [j.title for j in jobs] == ["Elementary Teacher - Grade 2", "Bus Driver"]
    detail_calls = [c for c in calls if "GetPagedJobsWithSearch" not in c]
    assert len(detail_calls) == 1 and "/Jobs/6012258?" in detail_calls[0]  # bus driver: no detail call
    assert jobs[1].description_text is None


def test_unavailable_board_gets_a_second_pass(monkeypatch):
    from job_scout.adapters.ats import schoolspring as ss

    calls: dict[str, int] = {}

    def fake_fetch(self, board, title_ok):
        calls[board["domain"]] = calls.get(board["domain"], 0) + 1
        if board["domain"] == "flaky.schoolspring.com" and calls[board["domain"]] == 1:
            raise ss._BoardUnavailable(board["domain"])
        return [board["domain"]]

    monkeypatch.setattr(ss.SchoolSpringAdapter, "_fetch_board", fake_fetch)
    adapter = ss.SchoolSpringAdapter(
        {
            "name": "schoolspring_test",
            "title_prefilter": False,
            "boards": [{"domain": "ok.schoolspring.com"}, {"domain": "flaky.schoolspring.com"}],
        }
    )
    assert sorted(adapter.fetch_jobs()) == ["flaky.schoolspring.com", "ok.schoolspring.com"]
    assert calls == {"ok.schoolspring.com": 1, "flaky.schoolspring.com": 2}
