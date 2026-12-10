# Nina Career Scraper

USA-first automated job scout for **Nina** (primary teacher, grades 1–5), forked from [Career-Python-Scraper / Job Scout](https://github.com/tiaandelange/Career-Python-Scraper).

Architecture handoff: [`docs/FORK_HANDOFF.md`](docs/FORK_HANDOFF.md)  
Product design: [`DESIGN.md`](DESIGN.md)

## Who it’s for

- **Nina** — South African, B.Ed, TEFL, ~4 years experience, fluent English & Afrikaans
- **Primary teaching** (grades 1–5) in the **United States**, preferring Southern / Bible Belt states (TX, AL, TN, SC, NC, KY, FL, CO, GA, …)
- **Visa sponsorship or self-sponsorship OK** (J-1 / H-1B signals boosted; “must already have US work auth” is **flagged**, not hard-rejected)
- **Remote** full-time or part-time tutoring / online teaching / curriculum / edtech
- **Any US admin assistant** roles

Salary floors (when published): **USD 2 800 / month** or **ZAR 40 000 / month**.

## Quick start

```powershell
cd C:\Users\Tiaan\GitHub\Nina-Career-Scraper
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # then fill Supabase + Resend (separate from Job Scout)
python -m job_scout health --memory
python -m job_scout scrape --memory
python -m job_scout digest --memory --print-html
```

## Supabase

Use a **new** Supabase project (do not share Job Scout’s DB).

1. Run `supabase/migrations/0001_init.sql`
2. If upgrading an older schema, also run `supabase/migrations/APPLY_PENDING_JOBS_COLUMNS.sql`
3. Run every later migration in `supabase/migrations/` in number order, including
   `0004_closed_jobs.sql` (closed-job tombstones) and `0005_job_status.sql` (application tracking)
4. Put `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY` in `.env` and GitHub Actions secrets

## GitHub Actions

Workflows: scrape (7× daily), digest (08:00 SAST), health.

| Scrape run (SAST) | Sources (`run_group` in `config/sources.yaml`) |
| --- | --- |
| 00:30, 04:15 | `schoolspring_1` — SchoolSpring district boards in TN and AL, and TeachGeorgia |
| 02:30, 06:00 | `schoolspring_2` — SchoolSpring district boards in GA, TX and SC |
| 10:00, 14:00, 22:00 | `main` — everything else (AppliTrack districts, Adzuna, remote boards, ATS employers) |

Each run saves to Supabase, so the 08:00 digest and the dashboard combine all of them.
SchoolSpring's API fails at random for a few minutes at a time, which is why those boards run
on their own at US night-time, twice per group, with a second pass for boards that did not answer.
A saved job is only removed after 7 days unseen, so one good fetch every few days keeps it.
Run one group by hand with `python -m job_scout scrape --group schoolspring_1`,
or from GitHub: Actions → scraper → Run workflow → group.

Secrets: see `docs/GITHUB_SECRETS.md`.

## Where the jobs come from

- **US school districts in TN, TX, SC, AL and GA (119 hiring sites)** — `config/sources.yaml`:
  - Frontline **AppliTrack** boards (`applitrack_tx_north`, `applitrack_tx_south`, `applitrack_ga`,
    `applitrack_sc`, `applitrack_tn_al`) read from each district's public `Output.asp?all=1` feed.
  - PowerSchool **SchoolSpring** boards (`schoolspring_*`) read from SchoolSpring's public job API.
    TalentEd / tedk12 boards now redirect to SchoolSpring.
  - Add a district: copy a line in the matching block with the district's slug / domain and a
    `location_hint` of `"City, ST, United States"`.
- Adzuna US searches (elementary / ESL / bilingual teacher, tutoring, admin) — needs `ADZUNA_APP_ID` / `ADZUNA_APP_KEY`.
- Remote boards and ATS employers (Greenhouse, Lever, Ashby, Workday, …) for online teaching and edtech.

- **Alabama statewide** (`hiretrue_al`): since 2024 nearly every Alabama public-school vacancy is
  posted on the State Department of Education's HireTrue board (~140 school systems, ~2,000 jobs).
  One request lists them all; full descriptions and pay are fetched for matching titles.
- **Memphis-Shelby County Schools, TN** (`icims_schools`) via its iCIMS career portal.
- **Fulton County Schools, GA** (`successfactors_schools`) via its SuccessFactors job feed, and
  **Atlanta Public Schools** in `applitrack_ga`.
- **Georgia statewide** (`teachgeorgia`): the Georgia DOE's TeachGeorgia.org board (~370 jobs).
  The site has no per-job links, so a job's link opens the board's search page.
- **Alief ISD, TX** (an H-1B sponsor) in `schoolspring_tx_east`. Bibb County, GA is in `schoolspring_ga_south`.
- Not covered: Tennessee's statewide board (Nimble Connect) has no public feed, and Cobb County's
  PowerSchool ATS serves web browsers only. Most Tennessee districts are already covered above.

## The morning email

Counts, a link to the dashboard, and the top 15 new jobs grouped by state. Each job shows a start
tag when the advert gives one: "Starts Jan 2027", "This year (2026-27)", "Next year (2027-28)" or
"Hiring pool" (the dashboard shows the same tag). Jobs already listed in an earlier email are not repeated.

Filters worth knowing (`config/profile.yaml`): bookkeeping, accounting and payroll titles are
dropped, and remote jobs open only to residents of one US state are rejected
(`geographic.remote.reject_single_state_residency`).

## Each scrape run

Every source in the run's group is fetched once, in parallel, each with its own time budget → filter, score and save →
`prune` closed jobs → rebuild and deploy the dashboard. Jobs without a published salary are kept and
flagged; a job is rejected only when the employer publishes pay below the floor.

## Dashboard (GitHub Pages)

`https://<owner>.github.io/<repo>/` lists every open match with search and filters.
One-time setup: **Settings → Pages → Source: GitHub Actions**.
On a public repository the dashboard is public too.

### Application tracking

Each job card gets a status (Saved, Applied, Interviewing, Offer, Rejected, Not interested) and notes.
Statuses are stored in Supabase (`job_status`, private to the signed-in account), and the morning email
leaves tracked jobs out and shows application counts.

1. Run migrations `0004_closed_jobs.sql` and `0005_job_status.sql`.
2. Supabase → Project Settings → API: put the **anon / publishable** key (never the service-role key)
   in a GitHub secret named `SUPABASE_ANON_KEY`.
3. Supabase → Authentication → URL Configuration: set Site URL and a Redirect URL of
   `https://<owner>.github.io/<repo>/`.
4. Open the dashboard, enter the email address, click the link that arrives.
5. Supabase → Authentication → Sign In / Providers: turn off "Allow new users to sign up".

Without `SUPABASE_ANON_KEY` the dashboard has no tracking bar.

## Email

One short summary email each morning (counts, the best new matches, a link to the dashboard)
via Resend. `--send` is the only path that marks jobs notified.

## Visa signals and sponsor history

Descriptions are scanned for J-1 / H-1B / international-teacher sponsorship wording, "no sponsorship"
wording and citizenship requirements (flagged, not rejected).

Optional, once a year: download the latest `PERM_Disclosure_Data_*.xlsx` from the
[DOL performance data page](https://www.dol.gov/agencies/eta/foreign-labor/performance) in a browser, then:

```powershell
pip install -e ".[data]"
python -m job_scout sponsors "$HOME\Downloads\PERM_Disclosure_Data_FY2025.xlsx"
git add config/visa_sponsors.csv; git commit -m "Update PERM sponsor list"; git push
```

US employers with green-card certifications for teaching / school-admin occupations then get a score
boost and a "Green-card sponsor history" tag. The current list (FY2025–FY2026) has 2,937 employers.
School districts only match in the same state, with the same district number, and never a private
school with a similar name ("San Antonio ISD" is not "San Antonio Christian School").

## Filters

`config/profile.yaml`: `exclude_titles` (always-drop titles such as professor, intern, AI trainer) and
`exclude_employers`. `config/salary_policy.yaml`: monthly floors.

## Commands

```powershell
python -m job_scout scrape
python -m job_scout digest --send
python -m job_scout health
python -m job_scout prune --dry-run   # list closed jobs, delete nothing
python -m job_scout prune
python -m job_scout dashboard --out site
python -m job_scout sponsors <PERM xlsx>
```

## Intended GitHub remote

Public: `https://github.com/GianinaDalporto/Career-Scraper`
