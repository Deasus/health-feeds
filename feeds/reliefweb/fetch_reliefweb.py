#!/usr/bin/env python3
"""ReliefWeb API v2: epidemic disasters → data/disasters.json, and the last 72 h of epidemic reports → data/reports.json.

Upstream (gate verified 2026-10-22): https://api.reliefweb.int/v2/disasters needs a pre-approved
appname (403 otherwise: "Kindly request an appname from ReliefWeb"). Apply (free) at
https://apidoc.reliefweb.int/parameters#appname and set RELIEFWEB_APPNAME. v1 is decommissioned (410).

Calls: exactly two per run (one POST /v2/disasters, one POST /v2/reports), and the conductor runs this feed every hour,
so 48 calls a day: the volume the app-name request told ReliefWeb. Limits (apidoc.reliefweb.int/read/response/, read
2026-12-04): at most 1,000 entries per call; the page states 10,000 calls a day.

Reports (2026-12-04): reports whose disaster type is Epidemic (`disaster_type.name`, the GLIDE hazard code EP), created on
ReliefWeb in the last REPORTS_HOURS, newest first, at most REPORTS_LIMIT. Disaster type Epidemic rather than theme Health:
the Epidemic tag is what ReliefWeb's editors put on reports about an epidemic (with or without a disaster record yet),
while the Health theme covers all health-sector reporting (health services in conflict, attacks on health care, mental
health, nutrition), which would bring catalogue-like noise into an aggregator layer that corroborates; it is also the
scope the app-name request described ("filtered to epidemics"). Every report is kept as a row (title, dates, the
originating organisations, primary country and countries as ISO3, the linked disasters with GLIDE, URL, format, language);
a report becomes a HealthEvent only when a pathogen is recognised in its title, or, failing that, when every linked
disaster names the same one. Report bodies are never requested or republished.

NOT YET RUN LIVE: both decoders follow the documented response shape (apidoc.reliefweb.int/read/resources/disasters/ and
/reports/, read 2026-12-04): data[].fields.{name, glide, status, date.created, date.changed, country[].{name, iso3},
primary_country, type[].name, url} for disasters; data[].fields.{title, date.{created, original, changed},
source[].{name, shortname, type.name}, country[].{iso3, name, primary}, primary_country.{iso3, name},
disaster[].{name, glide, status}, disaster_type[].name, format[].name, language[].{name, code}, url} for reports.
Verify against the first real response and fix the decoder if a field differs.
"""
import json
import os
import time
import urllib.request
from datetime import timedelta
from hf import write_if_changed, envelope, parse_date, log, fail, HFError, UA, now, first_sentence, iso
import events, geocode, pathogens

BASE = 'https://api.reliefweb.int/v2/disasters'
REPORTS = 'https://api.reliefweb.int/v2/reports'
CREDIT = 'ReliefWeb (OCHA); reports © their publishers'
LICENCE = 'ReliefWeb API terms: attribution'
BODY = {
    'filter': {'field': 'type.name', 'value': 'Epidemic'},
    'sort': ['date.changed:desc'],
    'limit': 60,
    'fields': {'include': ['name', 'glide', 'status', 'date', 'country', 'primary_country', 'type', 'url', 'description']},
}
# apidoc.reliefweb.int (read 2026-12-04) lists a disaster's status as 'current', 'alert' or 'past'; the website says "ongoing".
SEVERITY = {'ongoing': events.MODERATE, 'current': events.MODERATE, 'alert': events.MINOR, 'past': events.INFO}

REPORTS_HOURS = 72
REPORTS_LIMIT = 300          # 72 h of epidemic reports fits well inside one call; `truncated` in the file says if not
REPORT_FIELDS = ['title', 'date', 'source', 'country', 'primary_country', 'disaster', 'disaster_type', 'format', 'language',
                 'theme', 'url', 'url_alias', 'origin']
SPACING_S = 2.0
# A report ReliefWeb carries from an agency the merge already reads counts, for corroboration, as that agency: WHO's own
# notice reposted on ReliefWeb is not a second, independent source for WHO's notice (build_events.corroboration_key).
ALREADY_MERGED = {'who': 'WHO DON', 'world health organization': 'WHO DON',
                  'paho': 'PAHO', 'pan american health organization': 'PAHO',
                  'ecdc': 'ECDC CDTR', 'european centre for disease prevention and control': 'ECDC CDTR',
                  'woah': 'WOAH WAHIS', 'world organisation for animal health': 'WOAH WAHIS'}


def rw_date(dt) -> str:
    """A filter date in the form apidoc.reliefweb.int shows ("2024-01-01T00:00:00+00:00")."""
    return iso(dt).replace('Z', '+00:00')


def post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST',
                                 headers={'User-Agent': UA, 'Content-Type': 'application/json', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as e:
        raise HFError(f'HTTP {e.code} {e.read()[:200].decode("utf-8", "replace")}') from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise HFError(str(e)[:160]) from e


def decode(payload) -> list:
    out = []
    for d in payload.get('data', []):
        f = d.get('fields', {})
        name = f.get('name') or ''
        status = (f.get('status') or '').lower()
        dates = f.get('date') or {}
        created, changed = parse_date(dates.get('created')), parse_date(dates.get('changed'))
        countries = [c for c in (geocode.country((x.get('iso3') or '').upper()) for x in f.get('country', [])) if c]
        primary = f.get('primary_country') or {}
        pc = geocode.country((primary.get('iso3') or '').upper()) if primary else None
        pathogen = pathogens.primary(name) or pathogens.primary(f.get('description') or '')
        desc = f.get('description') or ''
        facts = [['Status', status or '—'], ['GLIDE', f.get('glide') or '—'], ['Countries', ', '.join(c['name'] for c in countries) or '—']]
        targets = countries if 0 < len(countries) <= 4 else ([pc] if pc else [None])
        for c in targets:
            out.append(events.make(
                source='ReliefWeb', source_tier='aggregator', kind='outbreak', severity=SEVERITY.get(status, events.INFO), title=name,
                headline=first_sentence(desc) if desc else None, body=events.clip(desc, 600), pathogen=pathogen,
                country_code=c['iso2'] if c else None, countries=[x['iso2'] for x in countries], updated=changed or created, onset=created,
                url=f.get('url'), facts=facts, credit=CREDIT, licence=LICENCE, tags=[f'status:{status}'] if status else [],
                source_id=f"{d.get('id')}|{c['iso2'] if c else ''}"))
    return out


# ── reports ──────────────────────────────────────────────────────────────────────────────────────────────────────

def reports_body(ref, hours: int = REPORTS_HOURS, limit: int = REPORTS_LIMIT) -> dict:
    """One call: epidemic reports created on ReliefWeb in the `hours` before `ref`, newest first."""
    return {
        'filter': {'operator': 'AND', 'conditions': [
            {'field': 'disaster_type.name', 'value': 'Epidemic'},
            {'field': 'date.created', 'value': {'from': rw_date(ref - timedelta(hours=hours))}}]},
        'sort': ['date.created:desc', 'id:desc'],
        'limit': limit,
        'fields': {'include': list(REPORT_FIELDS)},
    }


def _list(x) -> list:
    """A taxonomy field as a list of dicts (the API gives a list; tolerate a single object)."""
    if isinstance(x, list):
        return [v for v in x if isinstance(v, dict)]
    return [x] if isinstance(x, dict) else []


def _iso3(x) -> str:
    return (x.get('iso3') or '').upper() if isinstance(x, dict) else ''


def _iso_or_none(s):
    d = parse_date(s)
    return iso(d) if d else None


def corroboration_source(sources: list) -> str:
    """'ReliefWeb', or the merge source of the agency when every originating organisation is one the merge already reads."""
    mapped = [ALREADY_MERGED.get((s.get('shortname') or '').lower()) or ALREADY_MERGED.get((s.get('name') or '').lower())
              for s in sources]
    return mapped[0] if mapped and all(mapped) else 'ReliefWeb'


def report_row(d: dict) -> dict:
    """One report as a plain row (every report, whether or not it becomes an event)."""
    f = d.get('fields') or {}
    dates = f.get('date') or {}
    countries = [_iso3(c) for c in _list(f.get('country')) if _iso3(c)]
    pc = f.get('primary_country')
    pc3 = _iso3(pc) if isinstance(pc, dict) else ''
    if not pc3:
        pc3 = next((_iso3(c) for c in _list(f.get('country')) if c.get('primary') and _iso3(c)), '')
    sources = []
    for s in _list(f.get('source')):
        t = s.get('type')
        t = (t[0] if t and isinstance(t, list) else t) if t else None
        sources.append({'name': s.get('name'), 'shortname': s.get('shortname'),
                        'type': t.get('name') if isinstance(t, dict) else None})
    return {
        'id': d.get('id'),
        'title': (f.get('title') or '').strip(),
        'date_created': _iso_or_none(dates.get('created')),
        'date_original': _iso_or_none(dates.get('original')),
        'date_changed': _iso_or_none(dates.get('changed')),
        'sources': sources,
        'primary_country': pc3 or None,
        'countries': countries,
        'disasters': [{'name': x.get('name'), 'glide': x.get('glide'), 'status': (x.get('status') or None)} for x in _list(f.get('disaster'))],
        'disaster_types': [x.get('name') for x in _list(f.get('disaster_type')) if x.get('name')],
        'format': [x.get('name') for x in _list(f.get('format')) if x.get('name')],
        'language': [x.get('name') for x in _list(f.get('language')) if x.get('name')],
        'language_code': [x.get('code') for x in _list(f.get('language')) if x.get('code')],
        'url': f.get('url') or f.get('url_alias'),
    }


def report_pathogen(row: dict):
    """The title's pathogen; else the one pathogen every linked disaster names (a multi-disease bulletin gets none)."""
    p = pathogens.primary(row['title'])
    if p:
        return p
    found = {(pathogens.primary(x.get('name') or '') or {}).get('slug') for x in row['disasters']}
    if len(found) == 1 and None not in found:
        return pathogens.BY_SLUG[found.pop()]
    return None


def report_event(row: dict, pathogen) -> dict:
    """A report row → a HealthEvent (aggregator, INFO), placed at its primary country, dated when ReliefWeb posted it."""
    pc = geocode.country(row['primary_country']) if row['primary_country'] else None
    if pc is None and len(row['countries']) == 1:
        pc = geocode.country(row['countries'][0])
    iso2s = [c['iso2'] for c in (geocode.country(x) for x in row['countries']) if c]
    publishers = ', '.join(s['shortname'] or s['name'] for s in row['sources'] if s.get('shortname') or s.get('name')) or 'ReliefWeb'
    created = parse_date(row['date_created'])
    original = parse_date(row['date_original'])
    disaster = '; '.join(f"{x['name']} ({x['glide']})" if x.get('glide') else (x['name'] or '') for x in row['disasters'] if x.get('name'))
    facts = [['Published by', publishers], ['Format', ', '.join(row['format']) or '—'], ['Language', ', '.join(row['language']) or '—']]
    if disaster:
        facts.append(['Disaster', disaster])
    if original:
        facts.append(['Original date', original.strftime('%d %b %Y')])
    ev = events.make(
        source='ReliefWeb', source_tier='aggregator', kind='outbreak', severity=events.INFO, title=row['title'],
        headline=f"{', '.join(row['format']) or 'Report'} · {publishers}", body=None, pathogen=pathogen['slug'],
        country_code=pc['iso2'] if pc else None, countries=iso2s, updated=created, url=row['url'], facts=facts,
        credit=f'ReliefWeb (OCHA); report © {publishers}', licence=LICENCE,
        tags=['report'] + [f"format:{'-'.join(x.lower().split())}" for x in row['format']], source_id=f"report|{row['id']}")
    ev['report'] = {k: row[k] for k in ('id', 'sources', 'primary_country', 'countries', 'disasters', 'format', 'language',
                                        'date_created', 'date_original', 'date_changed')}
    ev['corroborates_as'] = corroboration_source(row['sources'])
    return ev


def decode_reports(payload):
    """(rows, events): every report as a row; an event for each report with a recognised pathogen and a creation date."""
    rows, out = [], []
    for d in payload.get('data') or []:
        row = report_row(d)
        p = report_pathogen(row) if row['date_created'] else None
        row['pathogen'] = p['slug'] if p else None
        rows.append(row)
        if p:
            out.append(report_event(row, p))
    return rows, out


def main():
    appname = os.environ.get('RELIEFWEB_APPNAME')
    if not appname:
        fail('RELIEFWEB_APPNAME is not set (apply at https://apidoc.reliefweb.int/parameters#appname)')
    failed = []
    try:                                                          # call 1 of 2: epidemic disasters
        payload = post_json(f'{BASE}?appname={appname}', BODY)
        items = decode(payload)
        log(f'ReliefWeb: {len(items)} epidemic events from {payload.get("count", "?")} disasters')
        write_if_changed('disasters.json', envelope(items, upstream=BASE, credit=CREDIT, licence=LICENCE))
    except HFError as e:
        log(f'  disasters: {e}')
        failed.append('disasters')
    time.sleep(SPACING_S)
    ref = now()
    try:                                                          # call 2 of 2: the last 72 h of epidemic reports
        payload = post_json(f'{REPORTS}?appname={appname}', reports_body(ref))
        rows, evs = decode_reports(payload)
        total = payload.get('totalCount')
        truncated = total is not None and int(total) > len(rows)
        log(f'ReliefWeb: {len(rows)} epidemic reports in the last {REPORTS_HOURS} h (upstream total {total}), '
            f'{len(evs)} with a pathogen{"; TRUNCATED at the limit" if truncated else ""}')
        write_if_changed('reports.json', envelope(
            evs, upstream=REPORTS, credit=CREDIT, licence=LICENCE, window_hours=REPORTS_HOURS, since=iso(ref - timedelta(hours=REPORTS_HOURS)),
            filter='disaster_type.name = Epidemic', total_upstream=total, truncated=truncated, reports=rows),
            volatile=('generated_at', 'since'))
    except HFError as e:
        log(f'  reports: {e}')
        failed.append('reports')
    if failed:
        fail(f'ReliefWeb {" and ".join(failed)} failed (previous file kept)')


if __name__ == '__main__':
    main()
