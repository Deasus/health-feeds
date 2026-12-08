#!/usr/bin/env python3
"""Merge every feed into data/events.json, the one file the app reads for the map, board and SITREP.

Reads each sibling feed's output (../<feed>/data/<file> on the same runner, else the published
branch), then:
  1. keeps events updated within WINDOW_DAYS (WHO DONs can be months old; the map wants recent), and every State
     Department advisory, which is in force whatever the date it was issued;
  2. counts corroboration: distinct non-news sources naming the same pathogen in the same country, each from its own
     date (an undated event never corroborates); a ReliefWeb report that only carries WHO, PAHO, ECDC or WOAH counts as
     that agency, not as a second source (corroboration_key);
  3. applies the news rule: a GDELT headline is mapped (country centroid) and lifted to MINOR only
     when at least one non-news source corroborates it; otherwise it stays INFO and unmapped;
  4. assigns a cluster key (pathogen | country | ISO week) so the app can collapse duplicates;
  5. sorts by severity, then recency.

Before step 2 the curator pass runs (llm_extract.py, Haiku, cached 72 h, only with ANTHROPIC_API_KEY): headlines
that are not outbreak news are dropped, pathogen/country/counts are filled where stated, and a stated place becomes a
state (admin1), a US county (counties.json, when the headline names the state) or a city point (gazetteer.py, GeoNames)
once the item is corroborated; a state is tried before a city of the same name. Official country-level events whose text names a city
are placed at that city too.
"""
import re
from collections import Counter, defaultdict
from datetime import timedelta
from hf import sibling_data, write_if_changed, envelope, parse_date, log, fail, now
import events, geocode, gazetteer, pathogens
import llm_extract

SOURCES = [
    ('who', 'don.json'), ('cdc', 'travel_notices.json'), ('cdc', 'nndss.json'), ('cdc', 'nwss.json'),
    ('travel', 'state.json'), ('ecdc', 'cdtr.json'), ('hdx', 'datasets.json'), ('fda', 'recalls.json'), ('fdanotices', 'events.json'),
    ('reliefweb', 'disasters.json'), ('reliefweb', 'reports.json'), ('gdelt', 'articles.json'), ('gnews', 'articles.json'),
    ('paho', 'alerts.json'), ('wahis', 'events.json'), ('aphis', 'hpai.json'), ('whispers', 'events.json'),
]
WINDOW_DAYS = 45
CORROBORATION_DAYS = 21
# Feeds that list only what is in force, dated when it was issued: kept on the map whatever their date (2026-11-25). State
# Department advisories carried no date before then, so the window never removed them; with their own date it must not either.
IN_FORCE_SOURCES = {'US State Department'}


def corroboration_key(ev):
    """The source an event counts as for corroboration: its `source`, except a ReliefWeb report that only carries an agency
    the merge already reads (`corroborates_as`, set by fetch_reliefweb: WHO's own report reposted on ReliefWeb counts as
    WHO, so it never corroborates WHO's notice or adds a second source to news WHO already backs; 2026-12-04)."""
    return ev.get('corroborates_as') or ev['source']


def signal_time(ev):
    """When an event counts for corroboration: its own date, or None. An undated event never corroborates (2026-11-25,
    EVIDENCE.md defect 12): stamped with the run time, an undated State advisory whose first-named pathogen was Ebola
    corroborated Ebola news in Uganda and South Sudan for as long as it was carried. An advisory counts from the date it
    was issued, like every other source."""
    return parse_date(ev.get('updated'))


# A curator place that names a US county ("Chippewa County", "Orleans Parish"): resolved through counties.json when the
# headline also names exactly one state (2026-11-02; before this, such items fell back to the country centroid).
COUNTY_RX = re.compile(r'\b(county|parish|borough|census area)\b', re.I)
STATE_SUFFIX_RX = re.compile(r'\s+state$', re.I)          # "Washington state" → "Washington"


def load():
    items, loaded, missing = [], [], []
    for feed, name in SOURCES:
        d = sibling_data(feed, name)
        if not d:
            missing.append(f'{feed}/{name}')
            continue
        loaded.append({'feed': feed, 'file': name, 'generated_at': d.get('generated_at'), 'count': d.get('count', len(d.get('items', [])))})
        items.extend(d.get('items', []))
    return items, loaded, missing


def enrich_news(items, ref, call=None):
    """The curator pass (PLAN §4.6): Haiku reads every news headline once; the result fills pathogen, country and a
    city-level point (via the gazetteer) where the headline states them, and drops items that are not outbreak news."""
    news = [e for e in items if e['source_tier'] == 'news']
    if not news:
        return items
    results = llm_extract.enrich([e['title'] for e in news], call=call)
    kept = []
    dropped = filled = placed = overridden = 0
    for e in items:
        if e['source_tier'] != 'news':
            kept.append(e)
            continue
        r = results.get(e['title'])
        if r is None:
            kept.append(e)
            continue
        if not r['outbreak']:
            dropped += 1
            continue
        if r['pathogen'] and e['pathogen'] == 'unknown':
            p = pathogens.BY_SLUG[r['pathogen']]
            e['pathogen'], e['pathogen_name'], e['pathogen_class'] = p['slug'], p['name'], p['cls']
            filled += 1
        if r['country'] and r['country'] != e.get('country_code') and geocode.country(r['country']):
            # The curator's country wins (2026-11-25): it is asked for the place where the cases are, never the outlet's
            # country, and it reads the whole headline. When it disagrees with the headline rules, their list is dropped.
            if e.get('country_code'):
                overridden += 1
            e['country_code'] = r['country']
            e['countries'] = [r['country']]
            e['region'] = geocode.area_of(r['country'])
            e['area'] = geocode.country(r['country'])['name']
            filled += 1
        if r['place']:
            place, cc = r['place'], e.get('country_code')
            st = cty = hit = None
            if cc in ('US', 'CA', 'AU') and not place.lower().endswith('city'):
                # A state before a city of the same name (2026-11-02): "Washington" is the state; only "Washington, D.C."
                # is the capital. Before this, "Washington resident dies of bird flu" was pinned to the District.
                st = geocode.state(STATE_SUFFIX_RX.sub('', place), cc)
            if st is None and cc == 'US' and COUNTY_RX.search(place):
                head, _, tail = place.partition(',')             # "Chippewa County, Wisconsin" names its state; "Stanislaus County"
                in_place = geocode.state(tail.strip(), 'US') if tail.strip() else None    # borrows the one the headline names
                named = [in_place] if in_place else geocode.find_us_states(e.get('title') or '')
                if len(named) == 1:
                    cty = geocode.county(head.strip(), named[0]['code'])
                    if cty:
                        st = named[0]
            if st is None and cty is None:
                hit = gazetteer.city(place, cc) or (gazetteer.find_places(place, cc) or [None])[0]
                if hit and cc and hit['country'] != cc:
                    hit = None
            if cty:
                e['admin1'], e['admin1_code'] = st['name'], st['code']
                e['_county'] = cty                            # applied only once corroborated (merge step)
                placed += 1
            elif hit:
                e['_city'] = hit
                placed += 1
            elif st:
                e['admin1'], e['admin1_code'] = st['name'], st['code']
                e['_state'] = st
                placed += 1
        if r['cases'] is not None and e.get('cases') is None:
            e['cases'], e['deaths'], e['cases_quote'] = r['cases'], r['deaths'], r['quote']
        e['tags'] = sorted(set(e.get('tags', [])) | {'llm-extracted'})
        kept.append(e)
    log(f'  curator: {len(news)} headlines, {dropped} not outbreak news, {filled} fields filled ({overridden} countries corrected), '
        f'{placed} city places found')
    return kept


def upgrade_official_places(items):
    """Official country-level events whose text names a city get a city point (WHO DON summaries name the district)."""
    n = 0
    for e in items:
        if (e['source_tier'] == 'official' and e.get('kind') in ('outbreak', 'alert') and e.get('geo_precision') == 'country'
                and e.get('country_code') and (e.get('body') or e.get('headline'))):   # DONs name districts; advisories name embassies
            hits = gazetteer.find_places(f"{e.get('headline') or ''} {e.get('body') or ''}", e['country_code'], limit=1)
            if hits:
                h = hits[0]
                e['lat'], e['lng'], e['geo_precision'], e['geo_radius_km'] = h['lat'], h['lng'], 'point', gazetteer.CITY_RADIUS_KM
                e['area'] = f"{h['name']}, {e.get('area') or geocode.country(e['country_code'])['name']}"
                e['tags'] = sorted(set(e.get('tags', [])) | {'city-from-text'})
                n += 1
    if n:
        log(f'  places: {n} official events placed at a named city')
    return items


def merge(items, ref):
    cutoff = ref - timedelta(days=WINDOW_DAYS)
    kept = []
    for ev in items:
        when = parse_date(ev.get('updated'))
        if when and when < cutoff and ev.get('source') not in IN_FORCE_SOURCES:
            continue
        kept.append(ev)
    # corroboration index over non-news events: each source's own dates, so a source counts only within 21 days of the item
    stamps = defaultdict(list)        # (pathogen, country) -> [(source, date)]
    for ev in kept:
        if ev['source_tier'] == 'news' or ev['pathogen'] == 'unknown' or not ev.get('country_code'):
            continue
        if 'animal' in (ev.get('tags') or []) and ev['pathogen'] != 'h5n1':
            continue            # an animal rabies or anthrax report is its own layer; only HPAI in animals corroborates "bird flu" headlines
        when = signal_time(ev)
        if when is None:
            continue            # undated: shown, but never corroborates
        key = (ev['pathogen'], ev['country_code'])
        stamps[key].append((corroboration_key(ev), when))
    for ev in kept:
        key = (ev['pathogen'], ev.get('country_code'))
        when = signal_time(ev) or ref
        # 2026-12-04: the 21-day test is per source. Before, one item of any source inside 21 days (the item itself, for an
        # official one) let every other source on the pair count, however far apart their dates were.
        own = corroboration_key(ev)
        others = {s for s, t in stamps.get(key, []) if s != own and abs((when - t).days) <= CORROBORATION_DAYS} if key[1] else set()
        ev['corroboration'] = len(others)
        if ev['source_tier'] == 'news':
            city = ev.pop('_city', None)
            state = ev.pop('_state', None)
            county = ev.pop('_county', None)
            if ev['corroboration'] >= 1 and ev.get('country_code'):
                c = geocode.country(ev['country_code'])
                if county:
                    ev['lat'], ev['lng'], ev['geo_precision'], ev['geo_radius_km'] = county['lat'], county['lng'], 'point', county['radius_km']
                    ev['area'] = f"{county['name']}, {ev.get('admin1') or county['state']}"
                elif city:
                    ev['lat'], ev['lng'], ev['geo_precision'], ev['geo_radius_km'] = city['lat'], city['lng'], 'point', gazetteer.CITY_RADIUS_KM
                    ev['area'] = f"{city['name']}, {c['name'] if c else ev['country_code']}"
                elif state:
                    ev['lat'], ev['lng'], ev['geo_precision'], ev['geo_radius_km'] = state['lat'], state['lng'], 'admin1', geocode.radius_km(state['bbox'])
                    ev['area'] = f"{state['name']}, {c['name'] if c else ev['country_code']}"
                elif c:
                    ev['lat'], ev['lng'], ev['geo_precision'] = c['lat'], c['lng'], 'country'
                    ev['geo_radius_km'] = geocode.radius_km(c.get('bbox'))
                if c:
                    ev['severity'] = max(ev['severity'], events.MINOR)
                    ev['severity_label'] = events.SEVERITY_LABEL[ev['severity']]
                    ev['tags'] = sorted(set(ev.get('tags', [])) | {'corroborated'})
            else:
                ev['lat'] = ev['lng'] = None
                ev['geo_precision'] = 'none'
                ev['geo_radius_km'] = None
        ev['cluster'] = events.dedupe_key(ev)
    kept.sort(key=lambda e: e.get('updated') or '', reverse=True)     # newest first …
    kept.sort(key=lambda e: -e['severity'])                              # … within severity, high to low (stable)
    return kept


def main():
    items, loaded, missing = load()
    if not items:
        fail(f'no sibling data at all (missing: {", ".join(missing)})')
    items = enrich_news(items, now())
    items = upgrade_official_places(items)
    merged = merge(items, now())
    by_source = Counter(e['source'] for e in merged)
    by_tier = Counter(e['source_tier'] for e in merged)
    by_sev = Counter(e['severity_label'] for e in merged)
    mapped = sum(1 for e in merged if e.get('lat') is not None)
    log(f'events: {len(merged)} in the last {WINDOW_DAYS} days ({mapped} mapped); sources {dict(by_source)}; missing {missing}')
    write_if_changed('events.json', envelope(
        merged, upstream='health-feeds (every feed in this repository)', credit='see each event', licence='see each event',
        window_days=WINDOW_DAYS, mapped=mapped, by_source=dict(by_source), by_tier=dict(by_tier), by_severity=dict(by_sev),
        feeds=loaded, missing=missing))


if __name__ == '__main__':
    main()
