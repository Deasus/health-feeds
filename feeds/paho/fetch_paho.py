#!/usr/bin/env python3
"""PAHO Epidemiological Alerts and Updates → data/alerts.json (title, date, pathogen, countries and link only).

Upstream (verified 2026-10-30): https://www.paho.org/en/epidemiological-alerts-and-updates, a Drupal list with no RSS; each
item is a `views-field-created` <time datetime=…> followed by a `views-field-title` link. PAHO's documents are
CC BY-NC-SA 3.0 IGO, so this feed is a reference layer: it reproduces no text (licence watch-list, PLAN §4.7).
Epidemiological Alert (a new regional risk) → MODERATE, Epidemiological Update → MINOR, a PHEIC note → SEVERE.
Region-wide items ("… in the Americas Region") have no single country and stay unmapped, tagged `regional`; a named
country is placed at its centroid, one event per country.

Countries from the alert's own text (2026-12-04, PULSE Web defects note §5.2: 83 of the backfill's 89 PAHO items named no
country, so the yellow fever alert of 26 Mar 2025 could not count): for a region-wide item the fetcher reads the item's
own document page once (cached by link in data/documents.json, which holds only the countries found, never PAHO's text)
and takes, conservatively, the countries of the Americas named there by their exact English names (no aliases, no
adjectives, "New Mexico" is not Mexico) in a sentence that also speaks of cases, deaths, detection or transmission. Each
becomes one more event at that country's centroid, tagged `countries-from-text`; the region-wide event stays as it was.
The text read is the page's description meta tags and its body field. NOT YET RUN LIVE: no PAHO document page was
fetched for this change (no network from the development machine); check documents.json after the first run (a `status`
of no-text everywhere means the page markup differs).
"""
import html
import os
import re
import time
from hf import get_text, write_if_changed, envelope, parse_date, log, fail, HFError, read_json, iso, now, DATA
import events, geocode, pathogens

URL = 'https://www.paho.org/en/epidemiological-alerts-and-updates'
CREDIT = 'Pan American Health Organization (PAHO/WHO), Epidemiological Alerts and Updates'
LICENCE = 'PAHO documents CC BY-NC-SA 3.0 IGO; title, date and link only (no text reproduced)'
ITEM = re.compile(r'<time datetime="([^"]+)"[^>]*>.*?views-field-title.*?<a href="(/en/documents/[^"]+)"[^>]*>(.*?)</a>', re.S)
PREFIX = re.compile(r'^(?:epidemiological (?:alert|update)|public health emergency of international concern \(pheic\))\s*[:\-–]?\s*', re.I)
DATE_SUFFIX = re.compile(r'\s*[-–,]?\s*\d{1,2} \w+ \d{4}\s*$')
DOCUMENTS = 'documents.json'
MAX_DOCS_PER_RUN = 6
SPACING_S = 2.0
MAX_DOC_TRIES = 3
# The countries and territories of PAHO's region, by the exact English names PAHO's documents use. Nothing else counts.
AMERICAS = {
    'Anguilla': 'AI', 'Antigua and Barbuda': 'AG', 'Argentina': 'AR', 'Aruba': 'AW', 'Bahamas': 'BS', 'Barbados': 'BB',
    'Belize': 'BZ', 'Bermuda': 'BM', 'Bolivia': 'BO', 'Brazil': 'BR', 'British Virgin Islands': 'VG', 'Canada': 'CA',
    'Cayman Islands': 'KY', 'Chile': 'CL', 'Colombia': 'CO', 'Costa Rica': 'CR', 'Cuba': 'CU', 'Curaçao': 'CW', 'Dominica': 'DM',
    'Dominican Republic': 'DO', 'Ecuador': 'EC', 'El Salvador': 'SV', 'Falkland Islands': 'FK', 'French Guiana': 'GF',
    'Grenada': 'GD', 'Guadeloupe': 'GP', 'Guatemala': 'GT', 'Guyana': 'GY', 'Haiti': 'HT', 'Honduras': 'HN', 'Jamaica': 'JM',
    'Martinique': 'MQ', 'Mexico': 'MX', 'Montserrat': 'MS', 'Nicaragua': 'NI', 'Panama': 'PA', 'Paraguay': 'PY', 'Peru': 'PE',
    'Puerto Rico': 'PR', 'Saint Barthélemy': 'BL', 'Saint Kitts and Nevis': 'KN', 'Saint Lucia': 'LC', 'Saint Martin': 'MF',
    'Saint Pierre and Miquelon': 'PM', 'Saint Vincent and the Grenadines': 'VC', 'Sint Maarten': 'SX', 'Suriname': 'SR',
    'Trinidad and Tobago': 'TT', 'Turks and Caicos Islands': 'TC', 'United States': 'US', 'United States of America': 'US',
    'United States Virgin Islands': 'VI', 'Uruguay': 'UY', 'Venezuela': 'VE',
}
_AMERICAS_RX = re.compile(r'(?<![\w-])(' + '|'.join(re.escape(n) for n in sorted(AMERICAS, key=len, reverse=True)) + r')(?![\w-])')
_SIGNAL_WORDS = re.compile(r'\b(cases?|deaths?|confirmed|reported|notified|outbreaks?|detected|detections?|circulation|'
                           r'transmission|infections?|epizootics?)\b', re.I)
_SENTENCE = re.compile(r'(?<=[.;!?])\s+')
_META = re.compile(r'<meta\s[^>]*>', re.I)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*"([^"]*)"')
_BODY = re.compile(r'<div[^>]*class="[^"]*field--name-(?:body|field-summary)[^"]*"[^>]*>(.*?)</div>', re.I | re.S)


def document_text(page: str) -> str:
    """The text an alert's own page gives about it: its description meta tags and its body field (tags stripped)."""
    parts = []
    for tag in _META.findall(page or ''):
        a = {k.lower(): v for k, v in _ATTR.findall(tag)}
        if (a.get('name') or a.get('property') or '').lower() in ('description', 'og:description') and a.get('content'):
            parts.append(html.unescape(a['content']))
    for m in _BODY.finditer(page or ''):
        parts.append(html.unescape(re.sub(r'<[^>]+>', ' ', m.group(1))))
    return re.sub(r'\s+', ' ', ' '.join(parts)).strip()[:6000]


def countries_in_text(text: str) -> list:
    """ISO2 codes of the countries of the Americas named, by exact name, in a sentence that also speaks of cases, deaths,
    detection or transmission; in order of first mention."""
    out = []
    for sentence in _SENTENCE.split(text or ''):
        if not _SIGNAL_WORDS.search(sentence):
            continue
        for m in _AMERICAS_RX.finditer(sentence):
            if m.group(1) == 'Mexico' and sentence[max(0, m.start() - 4):m.start()] == 'New ':
                continue
            iso2 = AMERICAS[m.group(1)]
            if iso2 not in out and geocode.country(iso2):
                out.append(iso2)
    return out


def regional_links(page: str) -> list:
    """(link, date) of the list's items whose title names no country: the ones whose own page is read."""
    out = []
    for m in ITEM.finditer(page):
        title = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', m.group(3)))).strip()
        when = parse_date(m.group(1))
        if title and when and not geocode.find_countries(title):
            out.append((m.group(2), when))
    return out


def decode(page: str, limit: int = 40, named=None) -> list:
    """named: {link: [ISO2, …]} countries read from each region-wide item's own page (documents.json)."""
    out = []
    n_base = 0
    named = named or {}
    for m in ITEM.finditer(page):
        when = parse_date(m.group(1))
        href = m.group(2)
        title = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', m.group(3)))).strip()
        if not title or not when:
            continue
        low = title.lower()
        if 'epidemiological alert' in low:
            severity, label = events.MODERATE, 'Epidemiological Alert'
        elif 'epidemiological update' in low:
            severity, label = events.MINOR, 'Epidemiological Update'
        elif 'public health emergency of international concern' in low or 'pheic' in low:
            severity, label = events.SEVERE, 'PHEIC'
        else:
            severity, label = events.INFO, 'Document'
        subject = DATE_SUFFIX.sub('', PREFIX.sub('', title)).strip(' .')
        pathogen = pathogens.primary(title)
        countries = geocode.find_countries(title)
        tags = ['americas'] + ([] if countries else ['regional'])
        for c in (countries or [None]):
            out.append(events.make(
                source='PAHO', source_tier='official', kind='alert', severity=severity, title=title, headline=subject,
                pathogen=pathogen, country_code=c['iso2'] if c else None, countries=[x['iso2'] for x in countries],
                updated=when, onset=when, url='https://www.paho.org' + href,
                facts=[['Type', label], ['Published', when.strftime('%d %b %Y')]], credit=CREDIT, licence=LICENCE,
                tags=tags, source_id=f"{href}|{c['iso2'] if c else ''}"))
            n_base += 1
        from_text = (named.get(href) or []) if not countries else []
        for iso2 in from_text:                                     # not counted against `limit`: the list's items stay as before
            out.append(events.make(
                source='PAHO', source_tier='official', kind='alert', severity=severity, title=title, headline=subject,
                pathogen=pathogen, country_code=iso2, countries=list(from_text), updated=when, onset=when,
                url='https://www.paho.org' + href,
                facts=[['Type', label], ['Published', when.strftime('%d %b %Y')], ['Countries', "named in the alert's own summary"]],
                credit=CREDIT, licence=LICENCE, tags=['americas', 'countries-from-text'], source_id=f'{href}|{iso2}'))
        if n_base >= limit:
            break
    return out


def read_documents(get=None, sleep=None, cache=None, links=(), max_fetch=MAX_DOCS_PER_RUN):
    """Read up to max_fetch uncached region-wide pages; returns (cache, fetched, failed). cache: {link: {countries, status,
    checked, tries}}; a page that fails is tried again on a later run, up to MAX_DOC_TRIES times."""
    get, sleep = get or get_text, sleep or time.sleep
    cache = dict(cache or {})
    fetched = failed = 0
    for link in links:
        entry = cache.get(link) or {}
        if entry.get('status') in ('ok', 'no-text') or entry.get('tries', 0) >= MAX_DOC_TRIES:
            continue
        if fetched + failed >= max_fetch:
            break
        sleep(SPACING_S)                                           # after the list page, and between pages
        try:
            text = document_text(get('https://www.paho.org' + link, timeout=40))
            cache[link] = {'countries': countries_in_text(text), 'status': 'ok' if text else 'no-text',
                           'checked': iso(now()), 'tries': entry.get('tries', 0) + 1}
            fetched += 1
        except HFError as e:
            cache[link] = {'countries': [], 'status': 'failed', 'error': str(e)[:160], 'checked': iso(now()),
                           'tries': entry.get('tries', 0) + 1}
            failed += 1
    return cache, fetched, failed


def main():
    try:
        page = get_text(URL, timeout=40)
    except HFError as e:
        fail(str(e))
    prev = (read_json(os.path.join(DATA, DOCUMENTS)) or {}).get('documents') or {}
    links = [link for link, _ in regional_links(page)]
    docs, fetched, failed = read_documents(cache=prev, links=links)
    docs = {k: v for k, v in docs.items() if k in links}            # only the items on the list today
    if fetched or failed:
        log(f'PAHO: read {fetched} region-wide alert pages ({failed} failed)')
    write_if_changed(DOCUMENTS, {'generated_at': iso(now()), 'note': "countries named in each region-wide alert's own page "
                                 '(exact names, sentences about cases); no PAHO text is kept', 'count': len(docs), 'documents': docs})
    items = decode(page, named={k: v['countries'] for k, v in docs.items()})
    if not items:
        fail('PAHO alerts page decoded to zero items (markup changed?)')
    log(f'PAHO: {len(items)} alert/update events')
    write_if_changed('alerts.json', envelope(items, upstream=URL, credit=CREDIT, licence=LICENCE))


if __name__ == '__main__':
    main()
