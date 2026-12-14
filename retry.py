# retry.py – gemeinsamer HTTP-Retry-Helper für transient fehleranfällige Calls.
#
# Warum: LLM-/Such-APIs antworten im Free Tier regelmäßig mit 429 (Rate Limit)
# oder 5xx. Ohne Retry kostet ein einzelner transienter Fehler den Tages-Post
# (in CI ist der Provider gepinnt → kein Fallback). Muster analog image.py:http()
# (Retry-After + exponentieller Backoff), hier für `requests` verallgemeinert.
#
# Retrybar: HTTP 429/500/502/503/504 sowie ConnectionError/Timeout.
# NICHT retrybar: 4xx außer 429 (z. B. 400 Bad Request, 401/403 Auth) –
# ein sofortiger Fehlschlag ist dort korrekt.
import logging
import random
import time

import requests

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _wait_time(resp: requests.Response | None, delay: float,
               max_delay: float) -> float:
    """Wartezeit: Retry-After-Header wenn vorhanden, sonst Backoff + Jitter."""
    if resp is not None:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), max_delay)
            except ValueError:
                pass
    return min(delay, max_delay) + random.uniform(0, 1)


def request_with_retry(method: str, url: str, *,
                       attempts: int = 3,
                       base_delay: float = 2.0,
                       max_delay: float = 30.0,
                       label: str = "",
                       **kwargs) -> requests.Response:
    """requests-Call mit Retry bei 429/5xx und Netzwerkfehlern.

    Gibt die letzte Response zurück – auch Nicht-2xx, wenn der Status nicht
    retrybar ist oder die Versuche erschöpft sind. Die Auswertung des
    Statuscodes bleibt beim Caller (bestehende Fehlerpfade ändern sich nicht).
    ConnectionError/Timeout werden nach dem letzten Versuch weitergereicht.
    """
    tag = label or url.split("?")[0]
    delay = base_delay
    resp: requests.Response | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.request(method, url, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt >= attempts:
                raise
            wait = _wait_time(None, delay, max_delay)
            logger.warning(
                "%s: Netzwerkfehler (Versuch %d/%d): %s – Retry in %.1fs",
                tag, attempt, attempts, e, wait,
            )
            time.sleep(wait)
            delay = min(delay * 2, max_delay)
            continue
        if resp.status_code in RETRYABLE_STATUS and attempt < attempts:
            wait = _wait_time(resp, delay, max_delay)
            logger.warning(
                "%s: HTTP %d (Versuch %d/%d) – Retry in %.1fs",
                tag, resp.status_code, attempt, attempts, wait,
            )
            time.sleep(wait)
            delay = min(delay * 2, max_delay)
            continue
        return resp
    assert resp is not None  # Schleife läuft mind. einmal
    return resp
