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
Pacing (2026-12-09, owner's yes): www.fda.gov's robots.txt asks every agent for "Crawl-delay: 30", so every read here
(the RSS and each page) is 30 s after the last, a failed page is not retried until the next hourly run, and a run stops
starting reads before the feed's 300 s timeout. A record parsed before `products` existed is read once more, a few an hour.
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
                log, fail, HFError, now, iso, strip_html)
import events, geocode, pathogens

RSS = 'https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/recalls/rss.xml'
CREDIT = 'US FDA, Recalls, Market Withdrawals, & Safety Alerts (company announcements)'
LICENCE = 'US Government site; facts with a short excerpt of the company announcement, FDA page linked'
KEEP_DAYS = 60
MAX_PAGES = 8             # page reads per run; new items first, then older records read once more for `products`
PAGE_GAP_S = 30.0         # www.fda.gov robots.txt (read 2026-12-08): "Crawl-delay: 30", for the RSS read too
TIME_BUDGET_S = 230.0     # no read starts after this; the conductor's timeout for this feed is 300 s
REREAD_PER_RUN = 3        # records from an older parser (`parser` < PARSER) are read again, oldest parser first
MAX_PRODUCTS = 40
# 1 = 564d013, 2 = 9e039fe (`products`), 3 = 2026-12-10: Office <style>/<link> debris, every Consumers <dd>, states read
# after the distribution words only; 4 = 2026-12-10: sentences never end at "Inc." / "Minn." / initials, the excerpt
# skips a dateline; 5 = 2026-12-10 (PULSE Web, Gland Pharma): "Nationwide" in the title, "distribution partner" is not
# a distribution sentence, a non-food product's shattering or injury is "physical injury". A record carries the version
# that parsed it; older ones are re-read a few a run. 6 = 2026-12-10 (CATALYST): `consumer_action`, the notice's own
# sentence telling consumers what to do; 7 = 2026-12-10 (PULSE Web, Gland Pharma): a sentence addressed only to the trade
# (wholesalers, distributors, retailers, hospitals) is not the consumer's, so a hospital-level recall has none.
PARSER = 7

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
# 2026-12-10 (PULSE Web, Gland Pharma's phytonadione ampuls "breaking and shattering upon opening", "user injury"): glass
# that cuts the user of a drug or device is not a choking or foreign-object hazard. Read only for non-food products.
INJURY = re.compile(r'shatter|\bbreak(?:s|ing)?\b|breakage|\binjur(?:y|ies|ed|e)\b|lacerations?|\bcuts?\b', re.I)
NATIONWIDE = re.compile(r'nationwide|nationally|across the (?:united states|u\.s\.|us|country)|all 50 states|'
                        r'throughout the (?:united states|u\.s\.|country)', re.I)


# 2026-12-10 (PULSE Web, Dechra's page): text pasted from Word brings <meta>, <link> and <style>undefined</style> into
# FDA's HTML; a style or script block's content is not text, and neither is a comment.
NOT_TEXT = re.compile(r'<(style|script)\b.*?</\1\s*>|<!--.*?-->', re.S | re.I)


def clean(s) -> str:
    return re.sub(r'\s+', ' ', H.unescape(re.sub(r'<[^>]+>', ' ', NOT_TEXT.sub(' ', s or '')))).strip()


# A heading, paragraph, list item or table row ends a sentence even with no period ("Distribution" as a heading, a
# product table): the announcement's text keeps one line per block, and sentences never run across lines.
BLOCK_END = re.compile(r'</(?:p|li|h[1-6]|tr|div|dd|dt|ul|ol|table|blockquote)\s*>|<br\s*/?>', re.I)


def text_lines(s) -> str:
    s = BLOCK_END.sub('\n', NOT_TEXT.sub(' ', s or ''))
    lines = (re.sub(r'\s+', ' ', H.unescape(re.sub(r'<[^>]+>', ' ', ln))).strip() for ln in s.split('\n'))
    return '\n'.join(ln for ln in lines if ln)


# 2026-12-09 (owner's yes; PULSE Web could not find "Berry Crunch"): FDA's summary says only "Cereal"; the product names
# are in the announcement's own table or list. A table's product column is its first header naming a product, item,
# description, flavour, variety or name, and not a code, date, size or place. A row is read only when it has every
# column (a rowspan row would shift the cells). A list item is kept only when it names a size, code or UPC (has a digit),
# so instructions ("Do not eat it") are not. Names of products are facts; the announcement's prose is not copied.
PRODUCT_COL = re.compile(r'product|item|description|flavou?r|variety|name|presentation', re.I)
NOT_PRODUCT_COL = re.compile(r'upc|gtin|sku|lot\b|date|code|size|weight|qty|quantity|case|count|#|where|state|expir|'
                             r'best|use by|packag|price', re.I)
NOT_PRODUCT_LINE = re.compile(r'^\W*(?:call|contact|consumers?|customers?|return|discard|do not|don\'t|visit|e-?mail|please|'
                              r'for (?:more|further|questions)|if you|questions|phone|tel(?:ephone)?|fax|toll[- ]free|'
                              r'web\s?site|online|hours|monday)\b', re.I)


def products_of(body: str) -> list:
    """Product lines named in the announcement's HTML (its tables' product column, else its list items)."""
    out = []
    body = NOT_TEXT.sub(' ', body)
    for table in re.findall(r'<table\b.*?</table>', body, re.S | re.I):
        rows = [[clean(c) for c in re.findall(r'<t[hd]\b[^>]*>(.*?)</t[hd]>', r, re.S | re.I)]
                for r in re.findall(r'<tr\b[^>]*>(.*?)</tr>', table, re.S | re.I)]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2:
            continue
        head = rows[0]
        col = next((i for i, h in enumerate(head) if PRODUCT_COL.search(h) and not NOT_PRODUCT_COL.search(h)), None)
        if col is None:
            continue
        out += [r[col] for r in rows[1:] if len(r) == len(head) and r[col]]
    if not out:
        for li in re.findall(r'<li\b[^>]*>(.*?)</li>', body, re.S | re.I):     # \b: never <link>
            t = clean(li)
            if 3 <= len(t) and re.search(r'\d', t) and not NOT_PRODUCT_LINE.search(t):
                out.append(t)
    seen, keep = set(), []
    for t in out:
        t = t[:120]
        if t.lower() not in seen:
            seen.add(t.lower())
            keep.append(t)
    return keep[:MAX_PRODUCTS]


# 2026-12-09 (owner's yes): FDA's "Consumers" line is sometimes a person's name, and this repository is public. Only the
# phone numbers on it are kept (a company's consumer line); a line with no number is dropped.
PHONE = re.compile(r'\+?\(?\d[\d\s().-]{5,}\d(?:,?\s*(?:ext\.?|extension|x)\s*\d{1,6})?', re.I)


def consumer_line(s):
    phones = [re.sub(r'\s+', ' ', m.group(0)).strip() for m in PHONE.finditer(s or '')
              if len(re.sub(r'\D', '', m.group(0))) >= 7]
    return '; '.join(dict.fromkeys(phones))[:80] or None


def parse_page(page: str) -> dict:
    """The summary list (dt/dd pairs) and the announcement text of one FDA recall page."""
    out = {}
    for k, v in re.findall(r'<dt\b[^>]*>(.*?)</dt>\s*((?:<dd\b[^>]*>.*?</dd>\s*)+)', page, re.S):
        key = clean(k).rstrip(':').strip().lower()       # every <dd> of the <dt>: Consumers puts the phone on the second
        v = re.sub(r'</dd>\s*<dd\b[^>]*>', '<br>', v.strip())
        val = clean(v)
        for label in ('Recall Reason Description', 'Brand Name(s)', 'Product Description'):
            if val.startswith(label):
                val = val[len(label):].strip()
        out[key] = val
        out[key + ' list'] = [x for x in (clean(y) for y in re.split(r'<br\s*/?>|</p>|</li>', v)) if x]
    m = re.search(r'Company Announcement</h2>(.*?)(?:<h2|Company Contact Information|\Z)', page, re.S)
    out['_text'] = text_lines(m.group(1)) if m else ''
    out['_products'] = products_of(m.group(1)) if m else []
    return out


def ingested(types) -> bool:
    """Food, supplement or animal product (or FDA gave no type): the order of the rules below is the food one."""
    return not types or any(re.match(r'food|dietary|animal', t, re.I) for t in types)


def _classify(s: str, food: bool = True):
    p = pathogens.primary(s)
    if p and p['slug'] != 'unknown':
        return 'pathogen', [], p
    if re.search(r'undeclared|allerg', s, re.I):
        found = [name for name, rx in _ALLERGEN_RX if rx.search(s)]
        if found or re.search(r'allerg', s, re.I):
            return 'allergen', found, None
    rules = ((UNDECLARED_DRUG, 'undeclared drug'), (FOREIGN, 'choking or foreign object'),
             (STERILITY, 'sterility or particulate'), (CHEMICAL, 'chemical or toxin'))
    if not food:    # a drug or device: glass particles in a vial are particulate; glass that breaks and cuts is an injury
        rules = ((UNDECLARED_DRUG, 'undeclared drug'), (STERILITY, 'sterility or particulate'),
                 (INJURY, 'physical injury'), (FOREIGN, 'choking or foreign object'), (CHEMICAL, 'chemical or toxin'))
    for rx, hz in rules:
        if rx.search(s):
            return hz, [], None
    return None


def hazard_of(reason: str, title: str, text: str, types=()):
    """(hazard, allergens, pathogen) from FDA's stated reason and the title. The announcement's own text is read only
    when the reason says nothing more than "potential health risk": a drug name like Coly-Mycin must not become E. coli."""
    food = ingested(types)
    return (_classify(f'{reason} {title}', food)
            or (_classify(text[:1500], food) if GENERIC.match(reason or '') else None)
            or ('other', [], None))


# 2026-12-10 (PULSE Web, Dechra): "at the wholesale, distributor, and veterinary clinic level" is the recall's depth, not
# where it went, and a sentence's dateline ("BOSTON, Massachusetts, December 1, 2026:") or "X of Nogales, Sonora is
# recalling" is the firm's home. So the sentence is the first with a distribution word (never "distributor", never
# "distributed by", which names a firm, never "distribution partner": Gland Pharma's was a complaint sentence), and
# states are read only from the words after that word. FDA's title saying "Nationwide" counts as nationwide. "Available
# in" or "at" before a number or a web address is a dose or a link, not a place ("available in 800 mg tablets").
DIST_WORDS = re.compile(r'\bdistribut(?:ed|ion|ing)\b(?!\s+by\b)(?!\s+(?:partners?|agreements?|rights)\b)|\bsold (?:at|in|through|to|nationwide)\b|\bshipped\b|'
                        r'\bavailable (?:at|in|for purchase)\b(?!\s+(?:\d|the following|\S*(?:https?:|www\.|\.(?:gov|com|org|net)\b)))', re.I)
_MONTH = r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}'
DATELINE = re.compile(rf'^\s*(?:FOR IMMEDIATE RELEASE\s*[-–—:]+\s*)?(?:[A-Z][\w.\'’ -]{{1,40}}(?:,\s*[A-Z][\w.\'’ ]{{1,30}}){{0,2}}'
                      rf'\s*(?:,|[-–—]+)\s*)?(?:{_MONTH})(?:\s*/PRNewswire/)?\s*(?:[-–—:,]+|--)\s*'
                      rf'|^\s*(?:FOR IMMEDIATE RELEASE\s*[-–—:]+\s*)?[A-Z][\w.\'’ -]{{1,40}},\s*[A-Z][\w.\'’ ]{{1,30}}\s*[-–—]+\s*')


def strip_dateline(s: str) -> str:
    return DATELINE.sub('', s or '', count=1)


# 2026-12-10 (PULSE Web: 6 of 21 excerpts were "Larbi Inc.", "Mankato, Minn.", "Novacab S.A.P.I."): a period ends a
# sentence only when the next word starts with a capital, a digit or a quote, and the word it closes is not a firm,
# state, month or unit abbreviation, an initial or a dotted acronym (U.S., S.A.P.I., C.V.).
ABBR = set('inc ltd co corp llc plc cos bros jr sr st mt dr mr mrs ms no nos vs etc oz fl lb lbs pkg ct approx ave blvd rd '
           'ste dept intl mfg assn ala ariz ark calif colo conn del fla ga ill ind kan kans ky la md mass mich minn miss mo '
           'mont neb nev okla ore pa penn tenn tex va vt wash wis wyo jan feb mar apr jun jul aug sep sept oct nov dec est'.split())
BOUNDARY = re.compile(r'[.!?]["”’)\]]?(?=\s+["“‘(\[]?[A-Z0-9])')
EXCERPT_MIN, EXCERPT_MAX = 60, 300


def sentences(text: str) -> list:
    out = []
    for line in (text or '').split('\n'):
        start = 0
        for m in BOUNDARY.finditer(line):
            if line[m.start()] == '.':
                w = re.search(r'([^\s(“"]+)$', line[start:m.start() + 1])
                tok = w.group(1).rstrip('.').lower() if w else ''
                if tok in ABBR or re.fullmatch(r'(?:[a-z]\.)*[a-z]', tok):
                    continue
            out.append(line[start:m.end()].strip())
            start = m.end()
        if line[start:].strip():
            out.append(line[start:].strip())
    return [x for x in out if x]


# 2026-12-10 (CATALYST shows it as each notice's remedy): the notice's own sentence telling consumers what to do with the
# product (do not eat / use / feed it, return it, throw it away), plus the next sentence when it gives a phone number or
# carries the instruction on ("They should dispose of it…", "Please dispose…"). E-mail addresses are cut; the media
# contact sits outside the announcement text and is never read.
WHO_ACTS = re.compile(r'\b(?:consumers?|customers?|patients?|pet owners?|owners|users)\b', re.I)   # never the trade alone
ACTION = re.compile(r'\b(?:not|never)\s+(?:to\s+)?(?:eat|consume|use|feed|drink|give|serve|administer)\b|\bto not\s+(?:eat|consume|use|feed)\b|'
                    r'\breturn(?:ed)?\s+(?:it|them|the|this|these|any|to)\b|\bdiscard|\bdispose|\bthrow\b|\bthrown away\b|'
                    r'\bstop\s+(?:using|feeding|eating|taking|giving|selling)\b|\bdiscontinue|\bdestroy\b', re.I)
IMPERATIVE = re.compile(r'^(?:\w+:\s*)?(?:do not|don.t|stop|discard|return|throw|dispose)\b', re.I)
GOES_ON = re.compile(r'^(?:they|it|please|instead|these products should|this product should|(?:consumers|customers) (?:are|should) '
                     r'(?:also|instead))\b', re.I)
US_PHONE = re.compile(r'(?:\b1[\s.-]*)?\(?\b\d{3}\)?[\s.-]*\d{3}[\s.-]+\d{4}\b')
EMAIL = re.compile(r'\s*(?:\b(?:at|via|e-?mail(?:ing)?|by e-?mail(?: at)?)\s*:?\s*)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+\s*', re.I)


def _no_email(s: str) -> str:
    s = EMAIL.sub(' ', s)
    s = re.sub(r'[,;]?\s+(?:or|and)\s*(?=[.;,]|$)', '', s)           # "…Eastern Time, or <e-mail>." → "…Eastern Time."
    return re.sub(r'\s+([.,;])', r'\1', s).strip()


def consumer_action_of(text: str):
    sents = sentences(text)
    for i, s in enumerate(sents):
        act, who = ACTION.search(s), WHO_ACTS.search(s)
        if not act or not ((who and who.start() < act.start()) or IMPERATIVE.match(s)):
            continue        # the consumer is the one told: "McKesson sites are instructed to … return" is not
        out = [s]
        if i + 1 < len(sents) and (US_PHONE.search(sents[i + 1]) or GOES_ON.match(sents[i + 1])):
            out.append(sents[i + 1])
        txt = _no_email(' '.join(out))
        return (txt[:497] + '…') if len(txt) > 500 else txt
    return None


def excerpt_of(text: str):
    """The announcement's lead, without a dateline, at least EXCERPT_MIN characters when the text has them."""
    ss = sentences(strip_dateline((text or '').strip()))
    out, i = (ss[0] if ss else ''), 1
    while len(out) < EXCERPT_MIN and i < len(ss):
        out, i = out + ' ' + ss[i], i + 1
    return (out if len(out) <= EXCERPT_MAX else out[:EXCERPT_MAX - 1].rstrip() + '…') or None


# "distributed to … stores in the following states: AL, AR, CA, …": two or more postal codes in a list (a lone
# capitalised "IN" or "OK" is a word, not a state).
CODE_LIST = re.compile(r'\b[A-Z]{2}\b(?:\s*(?:,|;|/|&|\band\b)\s*[A-Z]{2}\b)+')


def states_in(where: str) -> list:
    out = [s['code'] for s in geocode.find_us_states(where)]
    for run in CODE_LIST.finditer(where):
        for c in re.findall(r'\b[A-Z]{2}\b', run.group(0)):
            st = geocode.state(c, 'US')
            if st and st['code'] not in out:
                out.append(st['code'])
    return out


def distribution(text: str, title: str = ''):
    """(nationwide, [state codes], the sentence) from the announcement's distribution sentence: the first with a
    distribution word followed by a word (a bare "Distribution" heading is skipped)."""
    sents = sentences(text)
    pick, m = next(((s, mm) for s in sents for mm in [DIST_WORDS.search(s)] if mm and re.search(r'[A-Za-z]', s[mm.end():])),
                   ('', None))
    where = pick[m.start():] if m else ''
    nationwide = bool(NATIONWIDE.search(where) or NATIONWIDE.search(text[:2000]) or NATIONWIDE.search(title))
    states = [] if nationwide else states_in(where)
    return nationwide, states, strip_dateline(pick)[:300]


def notice_from(item: dict, page: dict) -> dict:
    title = clean(item.get('title'))
    reason = page.get('reason for announcement') or ''
    text = page.get('_text') or clean(item.get('description'))
    types = page.get('product type list') or [t.strip() for t in re.split(r',|;', page.get('product type') or '') if t.strip()]
    hazard, allergens, p = hazard_of(reason, title, text, types)
    nationwide, states, dist = distribution(text, title)
    published = parse_date(page.get('fda publish date')) or parse_date(item.get('pubDate'))
    announced = parse_date(page.get('company announcement date')) or published
    brands = [b.strip() for b in re.split(r',(?![^()]*\))', page.get('brand name') or '') if b.strip()]
    return {
        'id': (item.get('link') or '').rstrip('/').rsplit('/', 1)[-1][:120],
        'title': title,
        'published': iso(published) if published else None,
        'announced': iso(announced) if announced else None,
        'company': page.get('company name') or None,
        'brands': brands[:20],
        'product': page.get('product description') or None,
        'products': page.get('_products') or [],
        'product_types': types,
        'reason': reason or None,
        'hazard': hazard,
        'allergens': allergens,
        'pathogen': p['slug'] if p else None,
        'pathogen_name': p['name'] if p else None,
        'nationwide': nationwide,
        'states': states,
        'distribution': dist or None,
        'consumer_contact': consumer_line(page.get('consumers')),
        'excerpt': excerpt_of(text) if text else None,
        'consumer_action': consumer_action_of(text) if text else None,
        'url': (item.get('link') or '').replace('http://', 'https://', 1),
        'parsed': bool(page.get('_text') or reason),
        'parser': PARSER if (page.get('_text') or reason) else 0,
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


def to_read(items: list, prev: dict) -> list:
    """(id, RSS-like item, is_reread) to read this run: new or unparsed RSS items first, then up to REREAD_PER_RUN
    records an older parser wrote (`parser` < PARSER), the oldest parser first, then newest first; at most MAX_PAGES."""
    out, in_rss = [], set()
    for it in items:
        nid = (it.get('link') or '').rstrip('/').rsplit('/', 1)[-1][:120]
        in_rss.add(nid)
        if nid and not (nid in prev and prev[nid].get('parsed')):
            out.append((nid, it, False))
    old = sorted((n for n in prev.values() if n.get('parsed') and (n.get('parser') or 0) < PARSER
                  and (n.get('url') or '').startswith('https://www.fda.gov/')),
                 key=lambda n: (-(n.get('parser') or 0), n.get('published') or ''), reverse=True)[:REREAD_PER_RUN]
    for n in old:
        out.append((n['id'], {'title': n.get('title'), 'link': n['url'], 'description': n.get('excerpt'),
                              'pubDate': n.get('published')}, True))
    return out[:MAX_PAGES]


def main():
    t0 = time.monotonic()
    try:
        items = rss_items(get_xml(RSS, timeout=40, retries=0))
    except HFError as e:
        fail(str(e))
    last_read = time.monotonic()
    prev = {n['id']: n for n in (read_json(os.path.join('data', 'notices.json')) or {}).get('items', [])}
    for n in prev.values():                                          # carried records keep phone numbers only
        n['consumer_contact'] = consumer_line(n.get('consumer_contact'))
    t = now()
    keep_after = t - timedelta(days=KEEP_DAYS)
    fetched = failed = reread = 0
    notices = dict(prev)
    plan = to_read(items, prev)
    for nid, it, again in plan:
        wait = PAGE_GAP_S - (time.monotonic() - last_read)
        if time.monotonic() - t0 + max(wait, 0) > TIME_BUDGET_S:
            log(f'  time budget reached: {len(plan) - fetched - failed} reads left for the next run')
            break
        if wait > 0:
            time.sleep(wait)
        page = {}
        try:
            page = parse_page(get_text(it['link'].replace('http://', 'https://', 1), timeout=40, retries=0))
            fetched += 1
            reread += again
        except HFError as e:
            failed += 1
            log(f'  page failed, {"kept as it was" if again else "RSS fields only for now"}: {nid}: {e}')
        last_read = time.monotonic()
        if page or not again:
            notices[nid] = notice_from(it, page)
        elif again:                     # kept as it was, marked: its page did not load, so it stays on its older parser
            notices[nid] = dict(notices[nid], reread_failed=iso(now()))
    for it in items:                                                 # new items beyond this run's reads: RSS fields
        nid = (it.get('link') or '').rstrip('/').rsplit('/', 1)[-1][:120]
        if nid and nid not in notices:
            notices[nid] = notice_from(it, {})
    kept = sorted((n for n in notices.values() if n.get('published') and parse_date(n['published']) >= keep_after),
                  key=lambda n: n['published'], reverse=True)
    by = {}
    for n in kept:
        by[n['hazard']] = by.get(n['hazard'], 0) + 1
    log(f'FDA notices: {len(items)} in the RSS, {fetched} pages read ({reread} re-read for products), {failed} failed, '
        f'{len(kept)} kept ({by})')
    write_if_changed('notices.json', envelope(kept, upstream=RSS, credit=CREDIT, licence=LICENCE, keep_days=KEEP_DAYS,
                                              by_hazard=by))
    enforcement = (sibling_data('fda', 'recalls.json') or {}).get('items', [])
    ev = to_events(kept, enforcement)
    log(f'  {len(ev)} naming a pathogen become events')
    write_if_changed('events.json', envelope(ev, upstream=RSS, credit=CREDIT, licence=LICENCE))

if __name__ == '__main__':
    main()
