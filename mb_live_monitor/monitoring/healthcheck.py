"""Optional ping to a health check service after the daily run.

Services such as healthchecks.io give every monitored job a private URL
and raise an alarm when the expected ping stays away. The daily run pings
``healthcheck_url`` from ``glacier.yml`` when every step succeeded, and
posts the summary to ``<url>/fail`` otherwise, which the service shows in
its alert. Any service that accepts a plain GET works; the ``/fail``
suffix follows the healthchecks.io convention.

The URL is a secret: keep it in an environment variable and reference it
as ``${MBLM_HEALTHCHECK_URL}`` in ``glacier.yml``, never in the
repository. A ping never raises: a failed ping is logged and the pipeline
continues, so an outage of the service cannot break the monitor.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

#: suffix appended to the URL when the run failed (healthchecks.io style)
FAIL_SUFFIX = "/fail"
#: longest message posted with a failure
MAX_MESSAGE_BYTES = 10_000
USER_AGENT = "mb_live_monitor"


def ping(
    url: str,
    *,
    ok: bool = True,
    message: str | None = None,
    timeout: float = 10.0,
) -> bool:
    """Signal the outcome of a run to ``url``; returns True if it was received.

    ``ok=True`` sends a GET to ``url``; ``ok=False`` sends a POST with
    ``message`` as body to ``url`` + :data:`FAIL_SUFFIX`. Only ``http`` and
    ``https`` URLs are accepted. Errors are logged, never raised.
    """
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        logger.warning("health check URL ignored (not http(s)): %s", _redact(url))
        return False
    target = url if ok else url.rstrip("/") + FAIL_SUFFIX
    body = None if ok else (message or "run failed").encode("utf-8")[:MAX_MESSAGE_BYTES]
    request = urllib.request.Request(
        target,
        data=body,
        method="GET" if ok else "POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "text/plain; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        logger.warning("health check %s answered %s", _redact(target), exc.code)
        return False
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.warning("health check %s not reachable: %s", _redact(target), exc)
        return False
    received = 200 <= status < 300
    (logger.info if received else logger.warning)(
        "health check %s: %s (%s)", "ok" if ok else "fail", status, _redact(target)
    )
    return received


def _redact(url: str) -> str:
    """The URL without its path (the path usually is the secret token)."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/..." if parts.netloc else "<url>"
