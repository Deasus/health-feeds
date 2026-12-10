#!/usr/bin/env python3
"""USDA FSIS meat, poultry and egg-product recalls and public health alerts, the day FSIS announces them.

2026-12-10 (owner: "build: USDA meat, poultry and egg recalls"). FSIS is the one US recall source PULSE could not see:
FDA's feeds never carry meat, poultry or egg products.

Where the records come from, in order:
  1. FSIS's own e-mail bulletins (GovDelivery account USFSIS). Every FSIS recall and public health alert is sent as a
     bulletin whose web copy lives at content.govdelivery.com/accounts/USFSIS/bulletins/<id> (that host has no
     robots.txt, so nothing is disallowed; we still wait BULLETIN_GAP_S between reads). The bulletin addresses come from
     the inbox list on the `fsis-inbox` branch (inbox.json), filled from the FSIS e-mails our support mailbox receives.
     Some bulletins carry the whole release (class, health risk, establishments, where it was shipped, what consumers
     should do); many carry only the lead sentence and a link to fsis.usda.gov. `full_text` says which.
  2. FSIS's Recall API (www.fsis.usda.gov/fsis/api/recall/v/1), through our relay. FSIS allows API clients by one
     fixed IP address of the calling server, not by User-Agent (FSIS API Request Team, 2026-12-10), and this feed runs
     on shared runners. So the call is made by Deasus/fsis-relay, one Lightsail server with a static IP, at most every
     6 hours; it publishes FSIS's last good answer (recalls.json, unchanged) and status.json on its `data` branch, and
     this feed reads those. Until FSIS allows the relay's address the status is a 403 and nothing is lost.

An empty, error or number-less answer never empties the file: the previous records are kept (CATALYST's lesson from
saferproducts.gov on 2026-12-10: an error row read as "no recalls" dropped everything).

Output `notices.json`, the same shape as `fdanotices/notices.json` where the fields mean the same thing.
"""
import html as H
import os
import re
import time
from datetime import datetime, timedelta, timezone

from hf import (get_text, get_json, write_if_changed, envelope, parse_date, read_json, sibling_data, log, now, iso,
                HFError)
import fetch_fda_notices as F

BULLETIN_BASE = 'https://content.govdelivery.com/accounts/USFSIS/bulletins/'
BULLETIN_URL = re.compile(r'^https://content\.govdelivery\.com/accounts/USFSIS/bulletins/([0-9a-f]{5,10})$')
API = 'https://www.fsis.usda.gov/fsis/api/recall/v/1'
CREDIT = 'USDA Food Safety and Inspection Service (FSIS), recalls and public health alerts'
LICENCE = 'US Government work; facts with a short excerpt of FSIS\'s release, FSIS page or bulletin named'
KEEP_DAYS = 120           # FSIS issues about 60–120 a year; four months covers the open ones
MAX_BULLETINS = 8         # bulletin reads per run
BULLETIN_GAP_S = 5.0      # content.govdelivery.com has no robots.txt; one read every 5 s all the same
TIME_BUDGET_S = 200.0     # the conductor's timeout for this feed is 300 s
RELAY = 'https://raw.githubusercontent.com/Deasus/fsis-relay/data/'   # never fsis.usda.gov from here: see above
# The API field names come from public clients of the API, never from an answer we have seen. Records from it stay out
# of the file until the first real answer has been checked against notice_from_api and CATALYST and PULSE Web have
# been told; the api block reports the relay all the same.
API_RECORDS_ON = False
PARSER = 1
PRODUCT_TYPES = ['Meat, Poultry & Egg Products']

# FSIS reasons the FDA rules don't name. Read after pathogen and allergen (FDA's rules, food order).
NOT_INSPECTED = re.compile(r'without (?:the )?benefit of (?:federal )?(?:re-?)?inspection|not (?:federally )?inspected|'
                           r'uninspected|without (?:a |the )?(?:usda )?mark of inspection|false (?:usda )?(?:mark|inspection)|'
                           r'ineligible for import|not presented for (?:import )?re-?inspection', re.I)
TEMPERATURE = re.compile(r'temperature abuse|improperly (?:stored|refrigerated)|undercook|under-?process', re.I)
EXTRANEOUS = re.compile(r'extraneous|foreign matter', re.I)
SENT = re.compile(r'sent this bulletin at (\d{1,2})/(\d{1,2})/(\d{4}) (\d{1,2}):(\d{2}) ([AP]M) (E[SD]T|C[SD]T|M[SD]T|P[SD]T)')
TZ_H = {'EST': -5, 'EDT': -4, 'CST': -6, 'CDT': -5, 'MST': -7, 'MDT': -6, 'PST': -8, 'PDT': -7}
FIRM = re.compile(r'^(.+?),\s+an?\s+([A-Z][\w.\'’ -]+?,\s*[A-Z][\w. ]+?)\s*,?\s+(?:establishment|firm|importer|company|'
                  r'distributor|retailer|business)\b')
POUNDS = re.compile(r'approximately\s+([\d,]+)\s+pounds', re.I)
EST_NO = re.compile(r'\bEST\.?\s*((?:M/P|M|P|V|G|I)?\s*\d{1,6}[A-Z]?)\b')
RECALL_NO = re.compile(r'\b(?:Recall|PHA)[\s_-]*(\d{3}-\d{4})\b', re.I)
FSIS_PAGE = re.compile(r'https?://www\.fsis\.usda\.gov/recalls-alerts/([a-z0-9-]+)')
QUESTIONS = re.compile(r'questions?|contact', re.I)
HEADER_END = ('Stay Connected', 'Subscriber Services', 'Powered by')
SHIPPED = re.compile(r'\b(?:were|was|are|is|been)\s+(?:shipped|distributed|sold)\b|\bshipped to\b', re.I)
PACKAGE = re.compile(r'\b(?:oz|lb|lbs|pounds?|packages?|trays?|cases?|containers?|packs?|bags?|boxes|cans?|jars?|cartons?|'
                     r'chubs?|links?|pieces?)\b', re.I)


def products_in(page: str) -> list:
    """FSIS lists products as bullet points ("16-oz. packages containing …") or in a linked PDF; only bullets that
    name a package are taken: the bulletin's layout tables are not product tables."""
    out = []
    for li in re.findall(r'<li\b[^>]*>(.*?)</li>', F.NOT_TEXT.sub(' ', page), re.S | re.I):
        t = F.clean(li)
        if 8 <= len(t) <= 300 and PACKAGE.search(t) and t not in out:
            out.append(t)
    return out[:F.MAX_PRODUCTS]


def where_shipped(text: str, title: str):
    """FSIS's own sentence ("These items were shipped to retail locations in …") first, else FDA's rule."""
    pick = next((s for s in F.sentences(text) if SHIPPED.search(s)), None)
    if pick:
        nationwide, states, _ = F.distribution(pick, title)
        return nationwide or bool(F.NATIONWIDE.search(text[:2000])), ([] if nationwide else states), F.strip_dateline(pick)[:300]
    return F.distribution(text, title)


def bulletin_id(url: str):
    m = BULLETIN_URL.match((url or '').strip())
    return m.group(1) if m else None


def sent_at(text: str):
    m = SENT.search(text)
    if not m:
        return None
    mo, d, y, hh, mm, ap, tz = m.groups()
    h = int(hh) % 12 + (12 if ap == 'PM' else 0)
    local = datetime(int(y), int(mo), int(d), h, int(mm), tzinfo=timezone(timedelta(hours=TZ_H[tz])))
    return local.astimezone(timezone.utc)


def is_notice(title: str) -> bool:
    """A recall or public health alert, not a Constituent Update or a meeting notice."""
    return bool(re.search(r'\brecall|public health alert', title or '', re.I))


def hazard(title: str, text: str):
    hz, allergens, p = F.hazard_of(title, title, text, ['Food'])
    if hz in ('other', 'choking or foreign object') or hz is None:
        head = f'{title} {F.sentences(text)[0] if text else ""}'
        for rx, name in ((NOT_INSPECTED, 'not inspected'), (TEMPERATURE, 'temperature abuse'),
                         (EXTRANEOUS, 'choking or foreign object')):
            if rx.search(head):
                return name, allergens, p
    return hz, allergens, p


def body_lines(page: str, title: str) -> tuple:
    """(header lines, release lines) of one bulletin: the release starts after the last line that repeats the title
    (FSIS sets it again in capitals after the press-office block, which is never read); the footer is cut."""
    lines = F.text_lines(page).split('\n')
    for i, ln in enumerate(lines):
        if ln.startswith(HEADER_END):
            lines = lines[:i]
            break
    key = re.sub(r'\W+', ' ', title).strip().casefold()
    idx = max((i for i, ln in enumerate(lines) if re.sub(r'\W+', ' ', ln).strip().casefold() == key), default=None)
    if idx is None:
        idx = max((i for i, ln in enumerate(lines) if 'View it as a Web page' in ln or 'sent this bulletin' in ln), default=-1)
    return lines[:idx + 1], [ln for ln in lines[idx + 1:] if ln]


def notice_from_bulletin(url: str, page: str) -> dict:
    bid = bulletin_id(url)
    m = re.search(r'<title>(.*?)</title>', page, re.S | re.I)
    title = F.clean(m.group(1)) if m else ''
    head, rel = body_lines(page, title)
    head_txt = '\n'.join(head)
    text = '\n'.join(rel)
    published = sent_at(head_txt) or sent_at(F.clean(page))
    lead = F.strip_dateline(F.sentences(text)[0]) if text else ''
    firm = FIRM.match(lead)
    pounds = POUNDS.search(lead)
    cls = re.search(r'^CLASS (I{1,3}) RECALL$', head_txt, re.M)
    risk = re.search(r'^HEALTH RISK:\s*(HIGH|LOW|MARGINAL)$', head_txt, re.M | re.I)
    kind = 'public health alert' if re.search(r'public health alert', f'{title}\n{head_txt}', re.I) else 'recall'
    full = len(F.sentences(text)) > 3
    hz, allergens, p = hazard(title, text)
    nationwide, states, dist = where_shipped(text, title) if full else (bool(F.NATIONWIDE.search(title)), [], '')
    page_link = FSIS_PAGE.search(page)
    rec_no = RECALL_NO.search(text) or RECALL_NO.search(page)
    questions = next((s for s in F.sentences(text) if QUESTIONS.search(s) and F.US_PHONE.search(s)   # never the media
                      and not re.search(r'hotline|askusda|mphotline|\bmedia\b|reporters?', s, re.I)), '')
    ests = list(dict.fromkeys(re.sub(r'\s+', ' ', e).strip() for e in EST_NO.findall(text)))
    return {
        'id': 'fsis-' + (rec_no.group(1) if rec_no else page_link.group(1)[:80] if page_link else bid),
        'title': title,
        'kind': kind,
        'class': f'Class {cls.group(1)}' if cls else None,
        'health_risk': risk.group(1).capitalize() if risk else None,
        'recall_number': rec_no.group(1) if rec_no else None,
        'published': iso(published) if published else None,
        'announced': iso(published) if published else None,
        'company': firm.group(1).strip() if firm else None,
        'firm_location': firm.group(2).strip() if firm else None,       # where the firm is, never where it shipped
        'pounds': int(pounds.group(1).replace(',', '')) if pounds else None,
        'establishments': ests[:12],
        'products': products_in(page) if full else [],
        'product_types': PRODUCT_TYPES,
        'reason': title,
        'hazard': hz,
        'allergens': allergens,
        'pathogen': p['slug'] if p else None,
        'pathogen_name': p['name'] if p else None,
        'nationwide': nationwide,
        'states': states,
        'distribution': dist or None,
        'consumer_action': F.consumer_action_of(text) if full else None,
        'consumer_contact': F.consumer_line(questions),
        'excerpt': F.excerpt_of(text) if text else None,
        'full_text': full,
        'url': f'{BULLETIN_BASE}{bid}',
        'fsis_url': page_link.group(0).replace('http://', 'https://', 1) if page_link else None,
        'source': 'bulletin',
        'bulletin': bid,
        'parser': PARSER,
    }


def notice_from_api(r: dict):
    """One record of FSIS's Recall API (field names as public clients of the API read them). English records only."""
    if not isinstance(r, dict) or not r.get('field_recall_number') or str(r.get('langcode', 'English')).lower() not in ('english', 'en'):
        return None
    title = F.clean(r.get('field_title'))
    text = F.text_lines(r.get('field_summary') or '')
    hz, allergens, p = hazard(f'{title} {F.clean(r.get("field_recall_reason"))}', text)
    states = []
    for name in re.split(r',|;|\band\b', F.clean(r.get('field_states'))):
        states += F.states_in(name.strip())
    nationwide = bool(re.search(r'nationwide', F.clean(r.get('field_states')), re.I))
    risk = re.match(r'\s*(high|low|marginal)\b', str(r.get('field_risk_level') or ''), re.I)   # never "Public Health Alert"
    cls = re.search(r'class\s*(i{1,3})\b', f"{r.get('field_recall_classification') or ''} {r.get('field_risk_level') or ''}", re.I)
    published = parse_date(r.get('field_recall_date'))
    kind = 'public health alert' if re.search(r'public health alert', f'{r.get("field_recall_type")} {title}', re.I) else 'recall'
    est = F.clean(r.get('field_establishment'))
    lbs = POUNDS.search(text) if text else None
    page = F.clean(r.get('field_recall_url'))
    page = 'https://www.fsis.usda.gov' + page if page.startswith('/') else page
    return {
        'id': f'fsis-{r["field_recall_number"]}', 'title': title, 'kind': kind,
        'class': f'Class {cls.group(1).upper()}' if cls else None,
        'health_risk': risk.group(1).capitalize() if risk else None,
        'recall_number': r['field_recall_number'],
        'published': iso(published) if published else None, 'announced': iso(published) if published else None,
        'company': est or None, 'firm_location': None,
        'pounds': int(lbs.group(1).replace(',', '')) if lbs else None,      # recalled, never field_qty_recovered (recovered)
        'establishments': [], 'products': [x for x in re.split(r'\n|;', F.clean(r.get('field_product_items'))) if x][:F.MAX_PRODUCTS],
        'product_types': PRODUCT_TYPES, 'reason': F.clean(r.get('field_recall_reason')) or title,
        'hazard': hz, 'allergens': allergens, 'pathogen': p['slug'] if p else None, 'pathogen_name': p['name'] if p else None,
        'nationwide': nationwide, 'states': [] if nationwide else list(dict.fromkeys(states)),
        'distribution': F.clean(r.get('field_states')) or None,
        'consumer_action': F.consumer_action_of(text) if text else None, 'consumer_contact': None,
        'excerpt': F.excerpt_of(text) if text else None, 'full_text': bool(text),
        'url': page or 'https://www.fsis.usda.gov/recalls', 'fsis_url': page or None,
        'source': 'api', 'bulletin': None, 'parser': PARSER,
    }


def merge(old: dict, new: dict) -> dict:
    """Two records of one recall: a full release beats a lead sentence; then the newer; empty fields filled from the other."""
    a, b = (new, old) if (new.get('full_text'), new.get('published') or '') >= (old.get('full_text'), old.get('published') or '') else (old, new)
    out = dict(a)
    for k, v in b.items():
        if out.get(k) in (None, [], '') and v not in (None, [], ''):
            out[k] = v
    out['announced'] = min(x for x in (old.get('announced'), new.get('announced'), a.get('announced')) if x) if (old.get('announced') or new.get('announced')) else None
    out['id'] = old.get('id') or out.get('id')          # id and url stay what they were when the recall was first held
    out['url'] = old.get('url') or out.get('url')
    return out


def page_slug(u):
    m = re.search(r'/recalls-alerts/([a-z0-9-]+)', u or '')
    return m.group(1) if m else None


def put(notices: dict, n: dict):
    """Hold n under the id this recall already has: the same id, FSIS recall number or FSIS page."""
    k = n['id'] if n['id'] in notices else None
    slug = page_slug(n.get('fsis_url'))
    for i, o in notices.items():
        if k:
            break
        if (n.get('recall_number') and o.get('recall_number') == n['recall_number']) or (slug and page_slug(o.get('fsis_url')) == slug):
            k = i
    notices[k or n['id']] = merge(notices[k], n) if k else n


def inbox_urls() -> list:
    d = sibling_data('fsis-inbox', 'inbox.json') or {}
    rows = d.get('bulletins') if isinstance(d, dict) else None
    out = []
    for r in rows or []:
        u = r.get('url') if isinstance(r, dict) else r
        if bulletin_id(u) and u not in out:
            out.append(u)
    return out


def read_relay(prev_env: dict):
    """(records or None, api block) from Deasus/fsis-relay. The records are read only when the relay holds an answer
    newer than the one this file was last built from (`last_ok_at`); the block always says what the relay last saw."""
    last = (prev_env.get('api') or {}) if isinstance(prev_env, dict) else {}
    try:
        st = get_json(RELAY + 'status.json', timeout=30, retries=1)
    except HFError as e:
        log(f'  relay status not readable (kept what we hold): {e}')
        return None, last
    if not isinstance(st, dict) or not st.get('tried_at'):
        return None, last
    block = {'tried_at': st['tried_at'], 'status': F.clean(str(st.get('status') or ''))[:160] or None,
             'last_ok_at': st.get('last_ok_at'), 'via': 'Deasus/fsis-relay (one fixed address, at most every 6 h)',
             'records_read_from': last.get('records_read_from')}     # the relay answer whose records are in this file
    if not API_RECORDS_ON or not st.get('last_ok_at') or st.get('last_ok_at') == last.get('records_read_from'):
        return None, block
    try:
        data = get_json(RELAY + 'recalls.json', timeout=90, retries=1)
    except HFError as e:
        log(f'  relay records not readable (next run): {e}')
        return None, block
    recs = [x for x in (notice_from_api(r) for r in (data if isinstance(data, list) else [])) if x]
    if not recs:
        log('  relay answer has no usable record: kept what we hold')
        return None, block
    log(f'  FSIS API via the relay: {len(recs)} English records (answer of {st["last_ok_at"]})')
    return recs, dict(block, records_read_from=st['last_ok_at'])


def main():
    t0 = time.monotonic()
    prev_env = read_json(os.path.join('data', 'notices.json')) or {}
    prev = {n['id']: n for n in prev_env.get('items', [])}
    read_before = set(prev_env.get('bulletins_read') or [])
    notices = dict(prev)
    api_recs, api_status = read_relay(prev_env)
    for r in api_recs or []:
        put(notices, r)
    todo = [u for u in inbox_urls() if bulletin_id(u) not in read_before]
    fetched = failed = skipped = 0
    last = 0.0
    for u in todo[:MAX_BULLETINS]:
        wait = BULLETIN_GAP_S - (time.monotonic() - last)
        if time.monotonic() - t0 + max(wait, 0) > TIME_BUDGET_S:
            log('  time budget reached: the rest next run')
            break
        if wait > 0:
            time.sleep(wait)
        try:
            page = get_text(u, timeout=40, retries=0)
        except HFError as e:
            failed += 1
            log(f'  bulletin failed, next run: {u}: {e}')
            last = time.monotonic()
            continue
        last = time.monotonic()
        fetched += 1
        read_before.add(bulletin_id(u))
        n = notice_from_bulletin(u, page)
        if not is_notice(n['title']) or not n['published']:
            skipped += 1
            continue
        put(notices, n)
    keep_after = now() - timedelta(days=KEEP_DAYS)
    kept = sorted((n for n in notices.values() if n.get('published') and parse_date(n['published']) >= keep_after),
                  key=lambda n: n['published'], reverse=True)
    if prev and not kept:
        log('  nothing would be kept although records were held: keeping the previous file')
        return
    by = {}
    for n in kept:
        by[n['hazard']] = by.get(n['hazard'], 0) + 1
    log(f'FSIS: {len(todo)} new bulletins in the inbox, {fetched} read, {failed} failed, {skipped} not a recall; '
        f'{len(kept)} kept ({by}); API: {api_status.get("status", "not tried")}')
    write_if_changed('notices.json', envelope(kept, upstream=f'{BULLETIN_BASE} (FSIS e-mail bulletins); {API} (through Deasus/fsis-relay)', credit=CREDIT,
                                              licence=LICENCE, keep_days=KEEP_DAYS, by_hazard=by, api=api_status,
                                              bulletins_read=sorted(read_before)))


if __name__ == '__main__':
    main()
