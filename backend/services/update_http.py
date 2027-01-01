"""One per-host budget across update clients, including image requests."""
import json
import logging
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit

import requests

from services import update_jobs as jobs

_hosts = {}
_lock = threading.Lock()
MAX_IN_FLIGHT = 4
log = logging.getLogger(__name__)


class Host:
    def __init__(self):
        self.slots = threading.BoundedSemaphore(MAX_IN_FLIGHT)
        self.lock = threading.Lock()
        self.next_at = 0.0


def _retry_after(response):
    value = response.headers.get('Retry-After') if response is not None else None
    if isinstance(value, str):
        try:
            return max(0, float(value))
        except ValueError:
            try:
                return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return 0


def _reserve(coord, gate, host, interval, deadline):
    """Reserve a start time and a permit. Never sleep while holding a row lock."""
    if coord.sqlite:
        with gate.lock:
            start = max(gate.next_at, time.monotonic())
            if start >= deadline:
                raise requests.Timeout('Host rate deadline')
            gate.next_at = start + interval
            return None, start
    while True:
        jobs.checkpoint()
        with coord.transaction() as conn:
            cur = conn.cursor()
            cur.execute('INSERT INTO update_host_limits(host) VALUES (%s) ON CONFLICT DO NOTHING', (host,))
            cur.execute('SELECT next_at, permits FROM update_host_limits WHERE host=%s FOR UPDATE', (host,))
            row = cur.fetchone()
            now = coord.now(conn)
            local = time.monotonic()
            delay = max(0, (row['next_at'] - now).total_seconds())
            if local + delay >= deadline:
                raise requests.Timeout('Host rate deadline')
            # A killed worker cannot hold a permit past its HTTP budget.
            permits = {k: v for k, v in row['permits'].items() if datetime.fromisoformat(v) > now}
            if len(permits) < MAX_IN_FLIGHT:
                token = uuid.uuid4().hex
                permits[token] = (now + timedelta(seconds=deadline - local)).isoformat()
                cur.execute('UPDATE update_host_limits SET next_at=%s, permits=%s::jsonb WHERE host=%s',
                            (now + timedelta(seconds=delay + interval), json.dumps(permits), host))
                return token, local + delay
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.Timeout('Host concurrency deadline')
        time.sleep(min(remaining, random.uniform(.15, .3)))


def _release(coord, host, token, response):
    # Delete only this token, even if the request returned after expiry. Share
    # Retry-After with subsequent callers as well as respecting it on this retry.
    cooldown = min(3600, _retry_after(response)) if response is not None and response.status_code in (429, 503) else 0
    try:
        with coord.transaction() as conn:
            conn.cursor().execute('''UPDATE update_host_limits SET permits=permits - %s::text,
                next_at=GREATEST(next_at, (clock_timestamp() AT TIME ZONE 'UTC') + %s * interval '1 second')
                WHERE host=%s''', (token, cooldown, host))
    except Exception:
        log.exception('Failed to release HTTP permit for %s; it will expire automatically', host)


def request(url, *, method='get', session=None, timeout=15, attempts=3, budget=55, max_bytes=16 * 1024 * 1024, **kwargs):
    # All callers consume finite responses. Bound the *decoded* body even if
    # the peer omits Content-Length or sends a slow, chunked response.
    kwargs['stream'] = True
    host = (urlsplit(url).hostname or '').rstrip('.')
    if not host:
        raise requests.RequestException('Missing request host')
    coord = jobs.coordinator()
    with _lock:
        gate = _hosts.setdefault(host, Host())
    interval = .10
    if host == 'ptcgtw.shop':
        import config
        # Validate the same encoded query as Requests, not just the URL:
        # a caller can also supply params= or Session.params separately.
        # Do not inspect request bodies: the detail endpoint accepts POST data.
        params = kwargs.get('params')
        if params is not None and not isinstance(params, (dict, str, bytes, list, tuple)):
            raise requests.RequestException('Unsupported Shop query parameter format')
        prepared = requests.PreparedRequest()
        prepared.prepare_url(url, params)
        query = set(parse_qs(urlsplit(prepared.url).query, keep_blank_values=True))
        if isinstance(session, requests.Session) and session.params:
            prepared.prepare_url(url, session.params)
            query.update(parse_qs(urlsplit(prepared.url).query, keep_blank_values=True))
        query = {name.casefold() for name in query}
        if 'search' in query or ('page' in query and not config.JP_DECK_AUTHORIZED_PAGINATION):
            raise requests.RequestException('Shop page crawling requires upstream permission')
        # Keep requests across all workers at least ten seconds apart. Don't
        # allow a redirect to turn a home-feed request into a paged crawl.
        interval = 10.0
        kwargs['allow_redirects'] = False
    deadline = time.monotonic() + budget
    if jobs.current():
        deadline = min(deadline, jobs.current().deadline)
    attempts = max(1, min(3, attempts))
    for index in range(attempts):
        jobs.checkpoint()
        if not gate.slots.acquire(timeout=max(0, deadline - time.monotonic())):
            raise requests.Timeout('Host concurrency deadline')
        response = token = None
        try:
            token, start = _reserve(coord, gate, host, interval, deadline)
            time.sleep(max(0, start - time.monotonic()))
            remaining = min(timeout, deadline - time.monotonic())
            if remaining <= 0:
                raise requests.Timeout('Request deadline')
            jobs.checkpoint()
            response = getattr(session or requests, method.lower())(url, timeout=(min(5, remaining), remaining), **kwargs)
            if response.status_code not in (429, 500, 502, 503, 504) or index + 1 == attempts:
                if isinstance(response, getattr(requests, 'Response', ())):
                    try:
                        body = bytearray()
                        for chunk in response.iter_content(64 * 1024):
                            jobs.checkpoint()
                            if time.monotonic() > deadline:
                                raise requests.Timeout('Download deadline')
                            if len(body) + len(chunk) > max_bytes:
                                raise requests.RequestException('Response too large')
                            body.extend(chunk)
                        response._content = bytes(body)
                        response._content_consumed = True
                    finally:
                        response.close()
                return response
            response.close()
        except (requests.Timeout, requests.ConnectionError):
            if index + 1 == attempts:
                raise
        finally:
            gate.slots.release()
            if token:
                _release(coord, host, token, response)
        backoff = max(_retry_after(response), .5 * 2 ** index + random.uniform(0, .25))
        if time.monotonic() + backoff >= deadline:
            raise requests.Timeout('Retry-After exceeds request budget')
        time.sleep(backoff)
