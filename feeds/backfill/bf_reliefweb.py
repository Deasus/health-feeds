"""ReliefWeb epidemic disasters and epidemic reports, dated range → data/sources/reliefweb/.  GUARDED: needs RELIEFWEB_APPNAME.

ReliefWeb's API v2 requires a pre-approved app name on every call ("Every API URL needs a pre-approved appname so
ReliefWeb can monitor usage", apidoc.reliefweb.int, read 2026-11-14); health-feeds has none yet (PLAN decision 9). Without
it this module makes NO request: it records status "skipped" and an empty coverage, so the replay reports every unit
ReliefWeb would have covered as covered by something else or not scorable, never as "no signal".

With the app name, two walks, SPACING_S between calls:
1. disasters: one POST per 1,000, `type.name = Epidemic` and `date.created ≥ since`, oldest first, decoded by
   fetch_reliefweb.decode() and dated by `date.created` (when ReliefWeb first recorded the epidemic). The live decoder's
   `updated` is `date.changed`, the latest edit, which a replay cannot use; it is replaced here and kept in bf.changed.
2. reports (2026-12-04): `disaster_type.name = Epidemic` and `date.created` in [since, until], oldest first, 1,000 per
   call (the API's maximum), decoded by fetch_reliefweb.decode_reports() (the live feed's rows and events: a pathogen from
   the title or the one every linked disaster names, the primary country) and dated by `date.created` (when the report
   appeared on ReliefWeb; the publisher's own `date.original`, often a day earlier, is kept in bf.original). Pages
   advance by a date cursor (the last page's newest `date.created`, duplicates dropped by report id), not by a deep
   offset. The cursor is checkpointed, so a stopped walk resumes in the next leg.

Calls: 1 for disasters (about 200 epidemic disasters since April 2024, one page) + ceil(N / 1,000) for N epidemic reports
since `since`, + 1 when N is a multiple of 1,000. The first reports page records ReliefWeb's own `totalCount` in the
manifest (reports.total_upstream). Hard caps: MAX_PAGES + MAX_REPORT_PAGES = 45 calls a leg.
Coverage: the window's interval only when both walks completed (every request succeeded).
Like the live decoders, this follows the documented response shape and is NOT YET RUN: check the first response.
"""
import json
import os
import time
import urllib.error
import urllib.request
from hf import HFError, UA, parse_date
import fetch_reliefweb
from fetch_reliefweb import rw_date
from bf_common import (Budget, finalise, keep_earliest, load_state, save_state, load_items, save_items, add_interval, sleep_s,
                       iso, now, log)

SLUG = 'reliefweb'
SOURCE = 'ReliefWeb'
LIMIT = 1000
MAX_PAGES = 5
MAX_REPORT_PAGES = 40
SPACING_S = 2.0


def body_for(since, offset: int) -> dict:
    b = json.loads(json.dumps(fetch_reliefweb.BODY))
    b['filter'] = {'operator': 'AND', 'conditions': [
        {'field': 'type.name', 'value': 'Epidemic'},
        {'field': 'date.created', 'value': {'from': rw_date(since)}}]}
    b['sort'] = ['date.created:asc']
    b['limit'] = LIMIT
    b['offset'] = offset
    return b


def report_body_for(cursor, until) -> dict:
    return {
        'filter': {'operator': 'AND', 'conditions': [
            {'field': 'disaster_type.name', 'value': 'Epidemic'},
            {'field': 'date.created', 'value': {'from': rw_date(cursor), 'to': rw_date(until)}}]},
        'sort': ['date.created:asc', 'id:asc'],
        'limit': LIMIT,
        'fields': {'include': list(fetch_reliefweb.REPORT_FIELDS)},
    }


def estimate_calls(n_reports: int) -> int:
    """Calls one complete backfill makes for n_reports epidemic reports in the window: one disasters page, then report
    pages until one comes back short. After the first page each page repeats at least the cursor's last report (dropped
    by id), so it brings at most LIMIT - 1 new ones."""
    pages = 1 if n_reports < LIMIT else (n_reports - LIMIT) // (LIMIT - 1) + 2
    return 1 + pages


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST',
                                 headers={'User-Agent': UA, 'Content-Type': 'application/json', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as e:
        raise HFError(f'HTTP {e.code}') from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise HFError(str(e)[:160]) from e


def run(since, until=None, budget=None, post_json=post, appname=None, sleep=time.sleep):
    budget = budget or Budget()
    st = load_state(SLUG, {'source': SOURCE, 'class': 'aggregator', 'date_field': 'date.created'})
    prev = st.get('reports') or {}
    resume = bool(prev.get('cursor')) and not prev.get('complete') and st.get('since') == iso(since) and st.get('until')
    until = parse_date(st['until']) if resume else (until or now())
    st.update(requested={'since': iso(since), 'until': iso(until)}, since=iso(since), until=iso(until), intervals=[],
              requests=st.get('requests', 0) if resume else 0, failures=0, notes=[])
    appname = appname if appname is not None else os.environ.get('RELIEFWEB_APPNAME')
    if not appname:
        st.update(status='skipped', items=0, resumable=False,
                  reason='RELIEFWEB_APPNAME is not set: ReliefWeb needs a pre-approved app name (PLAN decision 9); no request made')
        save_items(SLUG, {})
        save_state(SLUG, st)
        log('ReliefWeb backfill: skipped (no approved app name)')
        return st, {}
    items = load_items(SLUG) if resume else {}
    calls = [0]

    def call(url, body):
        if calls[0]:
            sleep_s(SPACING_S, sleep)
        calls[0] += 1
        budget.count()
        st['requests'] += 1
        return post_json(url, body)

    # 1. epidemic disasters, oldest first, offset pages (a few hundred records: one page)
    dis = {'requests': 0, 'items': 0, 'complete': False}
    offset = 0
    for _ in range(MAX_PAGES):
        if budget.spent():
            st['notes'].append('budget spent (disasters)')
            break
        try:
            dis['requests'] += 1
            payload = call(f'{fetch_reliefweb.BASE}?appname={appname}', body_for(since, offset))
        except HFError as e:
            st['failures'] += 1
            st['notes'].append(f'disasters offset {offset}: {e}')
            break
        data = payload.get('data') or []
        for ev in fetch_reliefweb.decode(payload):
            created = parse_date(ev.get('onset'))           # decode() sets onset = date.created
            if not created or created > until:
                continue
            keep_earliest(items, finalise(ev, source_date=created, field='date.created',
                                          key=f"{ev.get('url') or ev['title']}|{ev.get('country_code') or ''}",
                                          extra={'changed': ev.get('updated'), 'kind': 'disaster'}))
            dis['items'] += 1
        offset += len(data)
        total = payload.get('totalCount')
        if len(data) < LIMIT or (total is not None and offset >= int(total)):
            dis['complete'] = True
            break

    # 2. epidemic reports, oldest first, by a date cursor (resumes from the checkpoint)
    rep = {'requests': prev.get('requests', 0) if resume else 0, 'rows': prev.get('rows', 0) if resume else 0, 'items': 0,
           'complete': False, 'total_upstream': prev.get('total_upstream') if resume else None,
           'cursor': prev.get('cursor') if resume else iso(since)}
    cursor = parse_date(rep['cursor'])
    seen = set(prev.get('last_ids') or []) if resume else set()
    for page in range(MAX_REPORT_PAGES):
        if budget.spent():
            st['notes'].append('budget spent (reports)')
            break
        try:
            rep['requests'] += 1
            payload = call(f'{fetch_reliefweb.REPORTS}?appname={appname}', report_body_for(cursor, until))
        except HFError as e:
            st['failures'] += 1
            st['notes'].append(f'reports from {iso(cursor)}: {e}')
            break
        if rep['total_upstream'] is None and payload.get('totalCount') is not None:
            rep['total_upstream'] = int(payload['totalCount'])
        data = payload.get('data') or []
        fresh = [d for d in data if d.get('id') not in seen]
        rows, evs = fetch_reliefweb.decode_reports({'data': fresh})
        rep['rows'] += len(rows)
        for ev in evs:
            created = parse_date(ev.get('updated'))         # decode_reports() sets updated = date.created
            if not created or created < since or created > until:
                continue
            keep_earliest(items, finalise(ev, source_date=created, field='date.created', key=f"report-{ev['report']['id']}",
                                          extra={'kind': 'report', 'original': ev['report']['date_original'],
                                                 'changed': ev['report']['date_changed']}))
            rep['items'] += 1
        if len(data) < LIMIT:
            rep['complete'] = True
            break
        last = parse_date(fetch_reliefweb.report_row(data[-1])['date_created'])
        if last is None or last <= cursor:
            st['notes'].append(f'reports: the cursor did not advance past {iso(cursor)} ({LIMIT} reports share one date?)')
            break
        cursor = last
        seen = {d.get('id') for d in data if parse_date(fetch_reliefweb.report_row(d)['date_created']) == last}
        rep['cursor'], rep['last_ids'] = iso(cursor), sorted(seen)
        save_items(SLUG, items)                             # checkpoint: a stopped walk resumes here
        st['reports'] = dict(rep)
        save_state(SLUG, st)
    if rep['complete']:
        rep.pop('last_ids', None)
    complete = dis['complete'] and rep['complete']
    st['disasters'], st['reports'] = dis, rep
    st['status'] = 'complete' if complete else ('partial' if items else 'failed')
    st['intervals'] = add_interval([], since, until) if complete else []
    st['items'] = len(items)
    st['resumable'] = not complete
    save_items(SLUG, items)
    save_state(SLUG, st)
    log(f'ReliefWeb backfill: {dis["items"]} disaster items, {rep["rows"]} reports ({rep["total_upstream"]} upstream), '
        f'{len(items)} items, {st["requests"]} calls, {st["status"]}')
    return st, items


__all__ = ['run', 'body_for', 'report_body_for', 'estimate_calls', 'SLUG', 'SOURCE']
