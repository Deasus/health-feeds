#!/usr/bin/env python3
"""FDA recall announcements (same day) → data/notices.json + data/events.json.

Why (owner, 2026-12-08, a Citizen alert "Berry Crunch Cereals Recalled Over Choking Hazard"): the `fda` feed reads
openFDA enforcement reports, which arrive weeks after a recall is announced and keep only recalls naming a pathogen.
FDA posts each company's recall announcement the day it is made, whatever the hazard: choking or foreign objects,
undeclared allergens, undeclared drugs, sterility, pathogens.

Upstream (verified 2026-12-08):
  RSS  https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/recalls/rss.xml  (the newest 20, about 3 weeks)
  each item's page on www.fda.gov carries a summary list: Company Announcement Date, FDA Publish Date, Product Type,
  Reason for Announcement, Company Name, Brand Name, Product Description, a consumer contact, then the announcement.
A page is fetched once, when its item first appears; the parsed record is carried forward from data/notices.json.
FDA posts these "as a public service"; the announcements are the companies' own words, so only the facts and a
short excerpt are kept, with the FDA page as provenance. US Government site; the facts are public.

notices.json  every announcement of the last KEEP_DAYS days, own item schema (not HealthEvents): hazard, allergens,
              pathogen, product types, brands, distribution (nationwide, states), consumer line. Not merged as is:
              PULSE 1.3.x labels an event with no pathogen "Undiagnosed illness", so choking and allergen recalls wait
              for clients that draw notices.json (PULSE Web's food card, PULSE Mobile's next version).
events.json   HealthEvents for the announcements that name a pathogen (they render correctly in every client), merged
              by extract/build_events.py; one is dropped once the `fda` feed carries an enforcement report for the same
              firm and pathogen (that report has FDA's class).
"""
import html as H
import os
import re
import time
from datetime import timedelta
from hf import (get_text, get_xml, rss_items, write_if_changed, envelope, parse_date, read_json, sibling_data,
                log, fail, HFError, now, iso, strip_html, first_sentence)
import events, geocode, pathogens

RSS = 'https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/recalls/rss.xml'
CREDIT = 'US FDA, Recalls, Market Withdrawals, & Safety Alerts (company announcements)'
LICENCE = 'US Government site; facts with a short excerpt of the company announcement, FDA page linked'
KEEP_DAYS = 60
MAX_PAGES = 25            # page fetches per run (the first run needs about 20)
PAGE_GAP_S = 2.0

ALLERGENS = [('peanut', r'peanuts?'), ('milk', r'milk|dairy'), ('egg', r'eggs?'), ('wheat', r'wheat|gluten'),
             ('soy', r'soy(?:bean)?s?'), ('tree nuts', r'tree nuts?|almonds?|cashews?|walnuts?|pecans?|hazelnuts?|pistachios?|coconut'),
             ('sesame', r'sesame'), ('fish', r'fish|anchov(?:y|ies)'), ('shellfish', r'shellfish|shrimp|crab|lobster'),
             ('sulfites', r'sulfites?|sulphites?')]
_ALLERGEN_RX = [(name, re.compile(rf'\b(?:{rx})\b', re.I)) for name, rx in ALLERGENS]
FOREIGN = re.compile(r'chok|foreign (?:material|object|matter|body)|\b(?:metal|glass|plastic|rubber|wood|stone|rock|bone)\b'
                     r'(?: (?:fragments?|pieces?|shavings?))?|hard (?:clumps?|pieces?)|sharp', re.I)
UNDECLARED_DRUG = re.compile(r'undeclared (?:drug|ingredient|sildenafil|tadalafil|dmaa|sibutramine|phenolphthalein|'
                             r'diclofenac|dexamethasone|\w+fil\b|\w+amine)|\bdmaa\b|sildenafil|tadalafil', re.I)
STERILITY = re.compile(r'sterility|non-?sterile|microbial contamination|particulate', re.I)
CHEMICAL = re.compile(r'\blead\b|arsenic|cadmium|mercury|elevated levels|excess(?:ive)? levels|high enough|toxin|benzene|'
                      r'methanol|ethylene oxide|cyanide|aflatoxin|scombrotoxin|histamine|uneviscerated|muscimol|amanita|'
                      r'urea|non-protein nitrogen|\bnpn\b', re.I)
# A reason that says nothing ("Potential Health Risk"): only then is the announcement's own text read for the hazard.
GENERIC = re.compile(r'^\W*(?:due to\s+)?(?:an?\s+)?(?:potential|possible)?\s*(?:health\s+risks?|risk to health)?\W*$', re.I)
NATIONWIDE = re.compile(r'nationwide|nationally|across the (?:united states|u\.s\.|us|country)|all 50 states|'
                        r'throughout the (?:united states|u\.s\.|country)', re.I)


def clean(s) -> str:
    return re.sub(r'\s+', ' ', H.unescape(re.sub(r'<[^>]+>', ' ', s or ''))).strip()


def parse_page(page: str) -> dict:
    """The summary list (dt/dd pairs) and the announcement text of one FDA recall page."""
    out = {}
    for k, v in re.findall(r'<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>', page, re.S):
        key = clean(k).rstrip(':').strip().lower()
        val = clean(v)
        for label in ('Recall Reason Description', 'Brand Name(s)', 'Product Description'):
            if val.startswith(label):
                val = val[len(label):].strip()
        out[key] = val
        out[key + ' list'] = [x for x in (clean(y) for y in re.split(r'<br\s*/?>|</p>|</li>', v)) if x]
    m = re.search(r'Company Announcement</h2>(.*?)(?:<h2|Company Contact Information|\Z)', page, re.S)
    out['_text'] = clean(m.group(1)) if m else ''
    return out


def _classify(s: str):
    p = pathogens.primary(s)
    if p and p['slug'] != 'unknown':
        return 'pathogen', [], p
    if re.search(r'undeclared|allerg', s, re.I):
        found = [name for name, rx in _ALLERGEN_RX if rx.search(s)]
        if found or re.search(r'allerg', s, re.I):
            return 'allergen', found, None
    for rx, hz in ((UNDECLARED_DRUG, 'undeclared drug'), (FOREIGN, 'choking or foreign object'),
                   (STERILITY, 'sterility or particulate'), (CHEMICAL, 'chemical or toxin')):
        if rx.search(s):
            return hz, [], None
    return None


def hazard_of(reason: str, title: str, text: str):
    """(hazard, allergens, pathogen) from FDA's stated reason and the title. The announcement's own text is read only
    when the reason says nothing more than "potential health risk": a drug name like Coly-Mycin must not become E. coli."""
    return (_classify(f'{reason} {title}')
            or (_classify(text[:1500]) if GENERIC.match(reason or '') else None)
            or ('other', [], None))


def distribution(text: str):
    """(nationwide, [state codes], the sentence) from the announcement's distribution sentence."""
    sents = re.split(r'(?<=[.!?])\s+', text)
    pick = next((s for s in sents if re.search(r'distribut|sold (?:at|in|through)|shipped|available (?:at|in)', s, re.I)), '')
    nationwide = bool(NATIONWIDE.search(pick) or NATIONWIDE.search(text[:2000]))
    states = [] if nationwide else [s['code'] for s in geocode.find_us_states(pick)]
    return nationwide, states, pick[:300]


def notice_from(item: dict, page: dict) -> dict:
    title = clean(item.get('title'))
    reason = page.get('reason for announcement') or ''
    text = page.get('_text') or clean(item.get('description'))
    hazard, allergens, p = hazard_of(reason, title, text)
    nationwide, states, dist = distribution(text)
    published = parse_date(page.get('fda publish date')) or parse_date(item.get('pubDate'))
    announced = parse_date(page.get('company announcement date')) or published
    types = page.get('product type list') or [t.strip() for t in re.split(r',|;', page.get('product type') or '') if t.strip()]
    brands = [b.strip() for b in re.split(r',(?![^()]*\))', page.get('brand name') or '') if b.strip()]
    return {
        'id': (item.get('link') or '').rstrip('/').rsplit('/', 1)[-1][:120],
        'title': title,
        'published': iso(published) if published else None,
        'announced': iso(announced) if announced else None,
        'company': page.get('company name') or None,
        'brands': brands[:20],
        'product': page.get('product description') or None,
        'product_types': types,
        'reason': reason or None,
        'hazard': hazard,
        'allergens': allergens,
        'pathogen': p['slug'] if p else None,
        'pathogen_name': p['name'] if p else None,
        'nationwide': nationwide,
        'states': states,
        'distribution': dist or None,
        'consumer_contact': (page.get('consumers') or '')[:160] or None,
        'excerpt': first_sentence(text, 300) if text else None,
        'url': (item.get('link') or '').replace('http://', 'https://', 1),
        'parsed': bool(page.get('_text') or reason),
    }


def norm_firm(s: str) -> str:
    s = re.sub(r'[^a-z0-9 ]', ' ', (s or '').lower())
    s = re.sub(r'\b(inc|llc|ltd|co|corp|corporation|company|companies|the|dba|l l c|s a|de|c v)\b', ' ', s)
    return ' '.join(s.split()[:2])


def to_events(notices: list, enforcement: list) -> list:
    """HealthEvents for notices naming a pathogen, minus those an enforcement report already covers."""
    covered = {(norm_firm(e.get('facts') and dict(e['facts']).get('Firm')), e.get('pathogen')) for e in enforcement}
    out = []
    for n in notices:
        if n['hazard'] != 'pathogen' or not n.get('published'):
            continue
        if (norm_firm(n.get('company')), n['pathogen']) in covered:
            continue
        one = n['states'][0] if len(n['states']) == 1 else None
        st = geocode.state(one, 'US') if one else None
        food = any(t.startswith('Food') for t in n['product_types'])
        where = 'Nationwide' if n['nationwide'] else (', '.join(n['states']) if n['states'] else '—')
        product = n.get('product') or n['title']
        out.append(events.make(
            source='FDA recalls', source_tier='official', kind='recall', severity=events.MODERATE,
            title=f'{n["pathogen_name"]} recall: {product[:70]}{"…" if len(product) > 70 else ""}',
            headline=f'{n.get("company") or "A company"} announced a recall: {n.get("reason") or n["title"]}'[:240],
            body=events.clip(f'{n["title"]}\n{n.get("excerpt") or ""}\nDistribution: {n.get("distribution") or where}', 600),
            pathogen=n['pathogen'], country_code='US', admin1=st['name'] if st else None, admin1_code=st['code'] if st else None,
            updated=parse_date(n['published']), onset=parse_date(n.get('announced')), url=n['url'],
            facts=[['Company', n.get('company') or '—'], ['Brands', ', '.join(n['brands'][:6]) or '—'],
                   ['Announced', parse_date(n['announced']).strftime('%d %b %Y') if n.get('announced') else '—'],
                   ['Distribution', where[:120]], ['Consumers', n.get('consumer_contact') or '—']],
            credit=CREDIT, licence=LICENCE, tags=['food-recall' if food else 'recall', 'fda-notice'], source_id=n['id']))
    return out


def main():
    try:
        items = rss_items(get_xml(RSS, timeout=40))
    except HFError as e:
        fail(str(e))
    prev = {n['id']: n for n in (read_json(os.path.join('data', 'notices.json')) or {}).get('items', [])}
    t = now()
    keep_after = t - timedelta(days=KEEP_DAYS)
    fetched = failed = 0
    notices = dict(prev)
    for it in items:
        nid = (it.get('link') or '').rstrip('/').rsplit('/', 1)[-1][:120]
        if not nid or (nid in prev and prev[nid].get('parsed')):
            continue
        page = {}
        if fetched < MAX_PAGES:
            try:
                if fetched:
                    time.sleep(PAGE_GAP_S)
                page = parse_page(get_text(it['link'].replace('http://', 'https://', 1), timeout=40))
                fetched += 1
            except HFError as e:
                failed += 1
                log(f'  page failed, RSS fields only for now: {nid}: {e}')
        notices[nid] = notice_from(it, page)
    kept = sorted((n for n in notices.values() if n.get('published') and parse_date(n['published']) >= keep_after),
                  key=lambda n: n['published'], reverse=True)
    by = {}
    for n in kept:
        by[n['hazard']] = by.get(n['hazard'], 0) + 1
    log(f'FDA notices: {len(items)} in the RSS, {fetched} pages read, {failed} failed, {len(kept)} kept ({by})')
    write_if_changed('notices.json', envelope(kept, upstream=RSS, credit=CREDIT, licence=LICENCE, keep_days=KEEP_DAYS,
                                              by_hazard=by))
    enforcement = (sibling_data('fda', 'recalls.json') or {}).get('items', [])
    ev = to_events(kept, enforcement)
    log(f'  {len(ev)} naming a pathogen become events')
    write_if_changed('events.json', envelope(ev, upstream=RSS, credit=CREDIT, licence=LICENCE))


if __name__ == '__main__':
    main()
