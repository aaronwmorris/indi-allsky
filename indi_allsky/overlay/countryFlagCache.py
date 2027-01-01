"""Background preparation of the optional country-flag cache."""

import logging
import threading
import time

from pathlib import Path

from .countryFlagOverlay import IndiAllskyCountryFlagOverlay


logger = logging.getLogger('indi_allsky')

# Keep cache downloads outside Config request and image-capture paths.
_workers = set()
_workers_lock = threading.Lock()
COUNTRY_FLAG_CACHE_RETRY_DELAYS_SECONDS = (5, 15, 30)
COUNTRY_FLAG_CACHE_FAILURE_COOLDOWN_SECONDS = 300
_failed_workers = {}


def _prepare_cache(country, varlib_folder):
    """Retry flag downloads with bounded delays, outside capture requests."""
    overlay = IndiAllskyCountryFlagOverlay({'VARLIB_FOLDER': varlib_folder})
    for attempt in range(len(COUNTRY_FLAG_CACHE_RETRY_DELAYS_SECONDS) + 1):
        try:
            if overlay.prepare_cache(country):
                return True
        except Exception:
            logger.exception(
                'Unexpected error preparing country flag cache for %s',
                country,
            )

        if attempt < len(COUNTRY_FLAG_CACHE_RETRY_DELAYS_SECONDS):
            time.sleep(COUNTRY_FLAG_CACHE_RETRY_DELAYS_SECONDS[attempt])

    logger.warning('Country flag cache download retries exhausted for %s', country)
    return False


def _run_worker(country, varlib_folder, worker_key):
    """Run one cache job and always release its worker key.

    The active-worker set prevents concurrent jobs for the same cache key.
    After a failed job releases that key, its failure timestamp blocks new jobs
    until the cooldown expires. Success clears any earlier failure timestamp.
    """
    succeeded = False
    try:
        succeeded = _prepare_cache(country, varlib_folder)
        return succeeded
    finally:
        with _workers_lock:
            _workers.discard(worker_key)
            if succeeded:
                _failed_workers.pop(worker_key, None)
            else:
                _failed_workers[worker_key] = time.monotonic()


def start_country_flag_cache_worker(country, varlib_folder):
    """Start at most one bounded cache worker per country and cache directory."""
    country = str(country or '').strip().lower()
    worker_key = (str(Path(varlib_folder).resolve()), country)
    with _workers_lock:
        if worker_key in _workers:
            return None

        failed_at = _failed_workers.get(worker_key)
        if failed_at is not None:
            if time.monotonic() - failed_at < COUNTRY_FLAG_CACHE_FAILURE_COOLDOWN_SECONDS:
                return None
            _failed_workers.pop(worker_key, None)

        _workers.add(worker_key)

    worker = threading.Thread(
        target=_run_worker,
        args=(country, varlib_folder, worker_key),
        name='country-flag-cache',
        daemon=True,
    )
    try:
        worker.start()
    except RuntimeError:
        with _workers_lock:
            _workers.discard(worker_key)
        raise
    return worker



def ensure_country_flag_cache(country, varlib_folder):
    """Queue cache preparation when a preview needs a flag that is not ready.

    Returns True while preparation is needed. The caller can expose that state
    to the browser without performing network I/O in the request.
    """
    overlay = IndiAllskyCountryFlagOverlay({'VARLIB_FOLDER': varlib_folder})
    if overlay.cache_is_valid(country):
        return False

    start_country_flag_cache_worker(country, varlib_folder)
    return True
