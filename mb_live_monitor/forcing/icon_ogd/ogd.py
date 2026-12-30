"""The MeteoSwiss Open Government Data STAC API, as far as this source needs it.

One POST to the search endpoint lists the GRIB2 files of a collection for
one variable (one item per run and lead hour, each with one asset whose
``href`` is a presigned URL that expires); the collection's static assets
(horizontal constants, parameter list) are listed under the collection.
Plain ``requests`` with retries; no client library.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlparse

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ...exceptions import ForcingError

logger = logging.getLogger(__name__)

API_URL = "https://data.geo.admin.ch/api/stac/v1"

#: short name (the ``collection`` option) -> collection id without the
#: ``ch.meteoschweiz.`` prefix
COLLECTIONS: dict[str, str] = {
    "icon-ch1": "ogd-forecasting-icon-ch1",
    "icon-ch2": "ogd-forecasting-icon-ch2",
}

#: run interval and forecast length (hours) per collection
RUN_HOURS: dict[str, tuple[int, int]] = {"icon-ch1": (3, 33), "icon-ch2": (6, 120)}

_HORIZON_RE = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$"
)
_NAME_RE = re.compile(r"-(?P<run>\d{12})-(?P<lead>\d+)-")


class OgdError(ForcingError):
    """The API refused or could not be reached."""


def make_session(*, retries: int = 4, backoff: float = 1.0) -> requests.Session:
    """A session that retries transient failures of GET and POST requests."""
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=backoff,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        raise_on_status=False,
        # a Retry-After of hours would stall the cron job: back off instead
        respect_retry_after_header=False,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
    session.mount("http://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
    return session


def parse_horizon(text: str) -> float:
    """Hours of an ISO 8601 duration such as ``P0DT03H00M00S``."""
    match = _HORIZON_RE.match(text.strip())
    if not match:
        raise ValueError(f"not a duration: {text!r}")
    parts = {k: int(v) if v else 0 for k, v in match.groupdict().items()}
    return parts["d"] * 24 + parts["h"] + parts["m"] / 60 + parts["s"] / 3600


def _run_from_name(href: str) -> tuple[pd.Timestamp, float] | None:
    match = _NAME_RE.search(urlparse(href).path)
    if not match:
        return None
    run = pd.Timestamp(
        pd.to_datetime(match.group("run"), format="%Y%m%d%H%M", errors="coerce")
    )
    if pd.isna(run):
        return None
    return run, float(match.group("lead"))


@dataclass(frozen=True)
class Asset:
    """One GRIB2 file: a variable of one run at one lead hour."""

    variable: str
    #: reference time of the run, naive UTC
    run: pd.Timestamp
    #: lead in whole hours
    lead: int
    href: str
    expires: str = ""


class OgdClient:
    """Searches and static assets of one collection."""

    def __init__(
        self,
        collection: str = "icon-ch1",
        *,
        api_url: str = API_URL,
        session: requests.Session | None = None,
        timeout: float = 60.0,
        page_size: int = 100,
    ) -> None:
        if collection not in COLLECTIONS:
            raise ForcingError(
                f"unknown collection {collection!r}; known: {', '.join(COLLECTIONS)}"
            )
        self.collection = collection
        self.collection_id = f"ch.meteoschweiz.{COLLECTIONS[collection]}"
        self.api_url = api_url.rstrip("/")
        self.session = session or make_session()
        self.timeout = timeout
        self.page_size = page_size

    # ----------------------------------------------------------------- http

    def _post(self, url: str, body: dict) -> dict:
        try:
            response = self.session.post(url, json=body, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise OgdError(f"STAC search failed: {exc}") from exc
        except ValueError as exc:
            raise OgdError(f"STAC search returned no JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise OgdError(
                f"STAC search returned {type(payload).__name__}, not an object"
            )
        return payload

    def _get(self, url: str) -> dict:
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise OgdError(f"STAC request failed: {exc}") from exc
        except ValueError as exc:
            raise OgdError(f"STAC request returned no JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise OgdError(
                f"STAC request returned {type(payload).__name__}, not an object"
            )
        return payload

    # --------------------------------------------------------------- search

    def search(
        self,
        variable: str,
        *,
        run: pd.Timestamp | None = None,
        since: pd.Timestamp | None = None,
    ) -> list[Asset]:
        """The control-run assets of ``variable``: of one ``run``, or of
        every run from ``since`` on (one of the two is required)."""
        if (run is None) == (since is None):
            raise ValueError("give either run or since")
        when = run if run is not None else since
        stamp = pd.Timestamp(when).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {
            "collections": [self.collection_id],
            "forecast:variable": variable,
            "forecast:perturbed": False,
            "forecast:reference_datetime": stamp if run is not None else f"{stamp}/..",
            "limit": self.page_size,
        }
        url = f"{self.api_url}/search"
        assets: list[Asset] = []
        for _ in range(1000):  # pages
            page = self._post(url, body)
            features = page.get("features") or []
            if not isinstance(features, list):
                raise OgdError("STAC search: 'features' is not a list")
            for feature in features:
                try:
                    assets.extend(self._assets_of(feature, variable))
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    logger.warning("malformed STAC feature skipped (%s)", exc)
            next_link = next(
                (
                    link
                    for link in page.get("links") or []
                    if isinstance(link, dict)
                    and link.get("rel") == "next"
                    and link.get("href")
                ),
                None,
            )
            if next_link is None:
                break
            url = str(next_link["href"])
            if isinstance(next_link.get("body"), dict):
                body = {**body, **next_link["body"]}
        else:
            raise OgdError("STAC search did not end after 1000 pages")
        if run is not None:
            assets = [a for a in assets if a.run == pd.Timestamp(run)]
        return sorted(assets, key=lambda a: (a.run, a.lead))

    @staticmethod
    def _assets_of(feature: dict, variable: str) -> list[Asset]:
        props = feature.get("properties") or {}
        if props.get("forecast:perturbed") is True:
            return []  # an ensemble member; only the control run is used
        run = lead = None
        if "forecast:reference_datetime" in props:
            run = pd.Timestamp(props["forecast:reference_datetime"])
            run = run.tz_convert("UTC").tz_localize(None) if run.tzinfo else run
        if "forecast:horizon" in props:
            try:
                lead = parse_horizon(str(props["forecast:horizon"]))
            except ValueError:
                lead = None
        out = []
        for asset in (feature.get("assets") or {}).values():
            href = asset.get("href") if isinstance(asset, dict) else None
            if not href:
                continue
            this_run, this_lead = run, lead
            if this_run is None or this_lead is None:
                parsed = _run_from_name(href)
                if parsed is None:
                    logger.warning("asset without run and lead, skipped: %s", href)
                    continue
                this_run = this_run if this_run is not None else parsed[0]
                this_lead = this_lead if this_lead is not None else parsed[1]
            if this_lead != int(this_lead):
                logger.debug("sub-hourly lead %.2f skipped: %s", this_lead, href)
                continue
            out.append(
                Asset(
                    variable, this_run, int(this_lead), href, props.get("expires", "")
                )
            )
        return out

    def search_many(
        self,
        variables: Iterable[str],
        *,
        run: pd.Timestamp | None = None,
        since: pd.Timestamp | None = None,
        workers: int = 4,
    ) -> dict[str, dict[tuple[pd.Timestamp, int], Asset]]:
        """:meth:`search` for several variables in parallel, as
        ``{variable: {(run, lead): asset}}``."""
        from concurrent.futures import ThreadPoolExecutor

        names = list(variables)
        with ThreadPoolExecutor(max(1, min(workers, len(names)))) as pool:
            found = list(
                pool.map(lambda v: self.search(v, run=run, since=since), names)
            )
        return {
            name: {(a.run, a.lead): a for a in assets}
            for name, assets in zip(names, found, strict=True)
        }

    # -------------------------------------------------------- static assets

    def static_asset_url(self, asset_id: str) -> str:
        """Presigned URL of a static asset of the collection."""
        url = f"{self.api_url}/collections/{self.collection_id}/assets"
        listing = self._get(url)
        for asset in listing.get("assets", []):
            if asset.get("id") == asset_id and asset.get("href"):
                return asset["href"]
        raise OgdError(f"asset {asset_id!r} not found in {self.collection_id}")

    def constants_url(self) -> str:
        """URL of the horizontal constants file (cell centres and heights)."""
        suffix = COLLECTIONS[self.collection].replace("ogd-forecasting-", "")
        return self.static_asset_url(f"horizontal_constants_{suffix}-eps.grib2")
