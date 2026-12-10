"""HireTrue job boards (public JSON behind the candidate site).

Alabama's State Department of Education posts nearly every public-school vacancy in the
state on one HireTrue board (about 140 school systems), so one source covers Alabama.

    GET https://hiretrue-prod.com/hiretrue/api/ce3/job-board?externalId={board uuid}
        -> board primaryKey (XML unless Accept: application/json)
    GET .../job-board/requisitions?jobBoardPrimaryKey={pk}
        -> every open job: title, school system, location, category, dates, short preview
    GET .../job-board/requisitions/{job primaryKey}
        -> full description and pay
    Public job page: https://hiretrue-prod.com/hiretrue/ce3/job-board/{board uuid}/{job uuid}

The list is one fast call; details are fetched only for titles that match the profile.
"""

from __future__ import annotations

import contextvars
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Iterable

from job_scout.adapters.base import SourceAdapter
from job_scout.adapters.http import HttpClient, SourceBudgetExceeded
from job_scout.models.enums import SourcePreference, SourceType
from job_scout.models.job import RawJobRecord
from job_scout.utils.text import strip_html

logger = logging.getLogger(__name__)

HOST = "https://hiretrue-prod.com"
API = f"{HOST}/hiretrue/api/ce3/job-board"
_JSON = {"Accept": "application/json"}
_INLINE_IMAGE = re.compile(r'src="data:[^"]*"')
# Location values that are not a town ("** County School System", "County-Wide", "TBD").
_NOT_A_TOWN = re.compile(r"\*|county|wide|tbd|various|multiple|system|district|board", re.I)
_PAY_UNITS = {"perhour": "per hour", "peryear": "per year", "permonth": "per month", "perday": "per day"}


def _title_filter():
    from job_scout.config.settings import load_profile
    from job_scout.pipelines.common import is_family_relevant

    try:
        profile = load_profile()
    except Exception:  # noqa: BLE001
        return lambda _title: True
    return lambda title: is_family_relevant(title, "", profile)


def _ms(value: Any) -> datetime | None:
    try:
        ms = int(value or 0)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc) if ms > 0 else None


def clean_html(html: str | None) -> str | None:
    """Drop inline base64 images (some postings embed whole logos)."""
    return _INLINE_IMAGE.sub('src=""', html) if html else html


def location_text(town: str | None, state: str) -> str:
    town = (town or "").strip()
    if town and not _NOT_A_TOWN.search(town):
        return f"{town}, {state}, United States"
    return f"{state}, United States"


def salary_text(detail: dict[str, Any]) -> str | None:
    raw = str(detail.get("salary") or "").strip()
    if not raw or not re.search(r"\d", raw):
        return None
    if "$" not in raw:
        raw = re.sub(r"(\d[\d,]*(?:\.\d+)?)", r"$\1", raw)
    unit = _PAY_UNITS.get(str(detail.get("salaryType") or "").lower())
    return f"{raw} {unit}" if unit and "per " not in raw.lower() else raw


class HireTrueAdapter(SourceAdapter):
    source_name = "hiretrue"
    source_type = SourceType.ATS
    supported_regions = ("US",)

    def _board(self, client: HttpClient, external_id: str, timeout: float) -> dict[str, Any]:
        return client.get_json(f"{API}?externalId={external_id}", headers=_JSON, timeout=timeout, delay=0) or {}

    def fetch_jobs(self) -> Iterable[RawJobRecord]:
        timeout = float(self.config.get("request_timeout_seconds") or 60)
        max_details = int(self.config.get("max_detail_fetches_per_board") or 200)
        max_age_days = int(self.config.get("max_job_age_days") or 0)
        workers = max(1, int(self.config.get("detail_workers") or 4))
        title_ok = _title_filter() if self.config.get("title_prefilter", True) else (lambda _t: True)
        for board in self.config.get("boards") or []:
            if board.get("enabled") is False or not board.get("external_id"):
                continue
            client = HttpClient()
            try:
                info = self._board(client, board["external_id"], timeout)
                pk = info.get("primaryKey") or board.get("primary_key")
                if not pk:
                    logger.warning("HireTrue board %s not found", board.get("name"))
                    continue
                jobs = client.get_json(
                    f"{API}/requisitions?jobBoardPrimaryKey={pk}", headers=_JSON, timeout=timeout, delay=0
                ) or []
            except SourceBudgetExceeded:
                client.close()
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("HireTrue board %s failed: %s", board.get("name"), type(exc).__name__)
                client.close()
                continue
            client.close()
            now = datetime.now(timezone.utc)
            wanted: list[dict[str, Any]] = []
            others: list[dict[str, Any]] = []
            for item in jobs:
                posted = _ms(item.get("lastPostedTimestamp")) or _ms(item.get("openTimestamp"))
                if max_age_days and posted and (now - posted).days > max_age_days:
                    continue
                closes = _ms(item.get("closeTimestamp"))
                if closes and closes < now:
                    continue
                (wanted if title_ok(str(item.get("title") or "")) else others).append(item)
            details = self._details(wanted[:max_details], workers, timeout)
            for item in wanted + others:
                try:
                    yield self.parse_job(
                        {"list": item, "detail": details.get(item.get("primaryKey")) or {}, "board": board}
                    )
                except Exception:  # noqa: BLE001
                    continue

    def _details(self, items: list[dict[str, Any]], workers: int, timeout: float) -> dict[Any, dict]:
        """Full description and pay for the matching jobs, a few at a time."""

        def fetch(chunk: list[dict[str, Any]]) -> dict[Any, dict]:
            out: dict[Any, dict] = {}
            client = HttpClient()
            try:
                for item in chunk:
                    pk = item.get("primaryKey")
                    try:
                        out[pk] = client.get_json(f"{API}/requisitions/{pk}", headers=_JSON, timeout=timeout, delay=0.2) or {}
                    except SourceBudgetExceeded:
                        break
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("HireTrue detail %s failed: %s", pk, type(exc).__name__)
            finally:
                client.close()
            return out

        if not items:
            return {}
        chunks = [items[i::workers] for i in range(workers)]
        merged: dict[Any, dict] = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="hiretrue") as pool:
            for result in pool.map(lambda c: contextvars.copy_context().run(fetch, c), chunks):
                merged.update(result)
        return merged

    def parse_job(self, payload: dict[str, Any]) -> RawJobRecord:
        item = payload.get("list") or {}
        detail = payload.get("detail") or {}
        board = payload.get("board") or {}
        state = str(board.get("state") or "AL")
        url = f"{HOST}/hiretrue/ce3/job-board/{board['external_id']}/{item['externalId']}"
        sections = [detail.get(f"descriptionSection{i}") for i in range(1, 6)]
        html = clean_html("\n".join(s for s in sections if s) or item.get("descriptionPreview"))
        system = item.get("subdivision") or board.get("name")
        closes = _ms(item.get("closeTimestamp"))
        return RawJobRecord(
            source_name=f"hiretrue:{board.get('slug') or state.lower()}",
            source_type=self.source_type,
            source_job_id=str(item.get("primaryKey")),
            source_url=url,
            title=str(item.get("title") or item.get("position") or ""),
            company=system,
            description_html=html,
            description_text=strip_html(html) if html else None,
            location_text=location_text(item.get("location"), state),
            work_mode_hint="onsite",
            salary_text=salary_text(detail),
            date_posted=_ms(item.get("lastPostedTimestamp")) or _ms(item.get("openTimestamp")),
            closing_date=closes.date() if closes else None,
            apply_url=url,
            direct_employer_url=url,
            raw_payload={
                "school": item.get("thirddivision"),
                "school_system": system,
                "category": item.get("department"),
                "position_type": item.get("positionType"),
                "requisition": item.get("requisitionNumber"),
                "detail_fetched": bool(detail),
            },
            source_preference=SourcePreference.EMPLOYER_ATS,
        )
