"""Email grouped by state, start-date tags, one-state remote jobs and finance-title exclusions."""

from __future__ import annotations

from datetime import date

import pytest

from job_scout.config.settings import load_profile
from job_scout.models.enums import FitCategory, WorkMode
from job_scout.pipelines.common import title_excluded
from job_scout.services.eligibility import geographic_decision
from job_scout.services.email_digest import group_by_place, place_group, render_digest_html, select_digest_jobs
from job_scout.services.geo import single_state_residency
from job_scout.services.start_dates import current_school_year, start_label
from tests.conftest import canonical_job

TODAY = date(2026, 12, 10)


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        ("Teacher - Chemistry", "Grade level: High School\nStart date: 1/4/2027\nClosing date: Jan. 15, 2027", "Starts Jan 2027"),
        ("3rd Grade Teacher", "Start date: August 1, 2027. Salary per district scale.", "Starts Aug 2027"),
        ("Kindergarten Teacher", "This position starts immediately.", "Starts now"),
        ("Kindergarten Teacher", "Start date: 11/1/2026", "Starts now"),
        ("2027-2028 Teacher - 1st Grade @ Boone Elementary", "", "Next year (2027-28)"),
        ("2026-2027 Teacher - 1st Grade", "", "This year (2026-27)"),
        ("Elementary Teacher", "Applications for the 2027-28 school year are open.", "Next year (2027-28)"),
        ("Elementary Teacher Applicant Pool", "", "Hiring pool"),
        ("ESL Teacher (Anticipated Vacancy)", "", "Hiring pool"),
        ("Pool Attendant", "", None),
        ("Elementary Teacher", "Budget 2025-2030 strategic plan.", None),
        ("Elementary Teacher", "", None),
    ],
)
def test_start_label(title, text, expected):
    assert start_label(title, text, TODAY) == expected


def test_school_year_rollover():
    assert current_school_year(date(2026, 12, 10)) == 2026
    assert current_school_year(date(2027, 3, 1)) == 2026
    assert current_school_year(date(2027, 7, 1)) == 2027


@pytest.mark.parametrize(
    ("text", "state"),
    [
        ("Candidates must reside in Texas.", "TX"),
        ("This remote role is open only to residents of Georgia.", "GA"),
        ("Florida residents only.", "FL"),
        ("You must be a NC resident.", "NC"),
        ("Applicants must live in the state of Tennessee.", "TN"),
        ("Must be located in the United States.", None),
        ("Our office is in Texas; we hire nationwide.", None),
        ("Must reside in or be willing to relocate to the district.", None),
        ("Join us in teaching kids in grades 3-5.", None),
    ],
)
def test_single_state_residency(text, state):
    assert single_state_residency(text) == state


def test_remote_one_state_job_is_rejected_but_onsite_is_not():
    from job_scout.services.normalisation import normalise_job
    from tests.conftest import raw_job

    profile = load_profile()

    def job(mode: str, text: str):
        return normalise_job(
            raw_job(title="Online Elementary Teacher", work_mode_hint=mode, location_text="United States", description_text=text)
        )

    decision = geographic_decision(job("remote", "Fully remote. Must reside in Texas."), profile)
    assert not decision.accepted
    assert decision.reasons == ["remote_state_residents_only:TX"]
    assert geographic_decision(job("remote", "Fully remote across the US."), profile).accepted
    onsite = normalise_job(
        raw_job(title="Elementary Teacher", work_mode_hint="onsite", location_text="Austin, TX", description_text="Must reside in Texas.")
    )
    assert "remote_state_residents_only:TX" not in geographic_decision(onsite, profile).reasons


@pytest.mark.parametrize(
    ("title", "excluded"),
    [
        ("Bookkeeper", True),
        ("Accounting Clerk", True),
        ("Accounts Payable Specialist", True),
        ("Payroll Clerk - Central Office", True),
        ("Administrative Assistant", False),
        ("Attendance Clerk", False),
        ("School Secretary", False),
    ],
)
def test_finance_titles_excluded(title, excluded):
    assert title_excluded(title, load_profile()) is excluded


def _job(i: int, region: str | None, country: str = "US", mode: WorkMode = WorkMode.ONSITE, score: int = 80):
    job = canonical_job(title=f"Elementary Teacher {i}", canonical_fingerprint=f"g{i}", country_code=country, work_mode=mode)
    job.region = region
    job.fit_score = score
    job.fit_category = FitCategory.GOOD
    job.apply_url = f"https://example.com/job/{i}"
    return job


def test_email_groups_top_jobs_by_state():
    jobs = [
        _job(1, "GA", score=90),
        _job(2, "TX", score=88),
        _job(3, "GA", score=85),
        _job(4, None, mode=WorkMode.REMOTE, score=84),
        _job(5, "AL", score=80),
    ]
    assert place_group(jobs[0]) == "Georgia"
    assert place_group(jobs[3]) == "Remote"
    groups = group_by_place(jobs)
    assert [name for name, _ in groups] == ["Georgia", "Texas", "Remote", "Alabama"]
    assert [j.canonical_fingerprint for j in groups[0][1]] == ["g1", "g3"]
    jobs[0].title = "2027-2028 Elementary Teacher"
    html = render_digest_html(select_digest_jobs(jobs), health={}, dashboard_url="")
    assert "Georgia &middot; 2" in html and "Alabama &middot; 1" in html
    assert html.index("Georgia &middot;") < html.index("Texas &middot;")
    assert "Next year (2027-28)" in html
    assert "Top 5 new matches, by state" in html
