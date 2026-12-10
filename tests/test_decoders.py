"""Decoder tests on captured fixtures (no network). Run: python3 -m unittest discover -s tests -q"""
import importlib
import json
import os
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEEDS = os.path.join(ROOT, 'feeds')
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
for d in ['_shared', 'who', 'cdc', 'travel', 'ecdc', 'hdx', 'gdelt', 'gnews', 'fda', 'fdanotices', 'fsis', 'reliefweb', 'paho', 'wahis', 'aphis', 'whispers', 'extract']:
    sys.path.insert(0, os.path.join(FEEDS, d))
os.environ['HF_OFFLINE'] = '1'

hf = importlib.import_module('hf')
geocode = importlib.import_module('geocode')
pathogens = importlib.import_module('pathogens')
events = importlib.import_module('events')
NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


def fixture(name):
    return os.path.join(FIX, name)


def load_json(name):
    with open(fixture(name), encoding='utf-8') as f:
        return json.load(f)


class HTTPErrorTests(unittest.TestCase):
    """2026-12-04 (PULSE Web defects note §5): an answer that is not JSON says its HTTP status and content type."""

    class Answer:
        def __init__(self, body, status=200, ctype='text/html; charset=utf-8'):
            self.body, self.status, self.headers = body, status, {'Content-Type': ctype}

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def test_not_json_names_status_and_content_type(self):
        from unittest import mock
        page = b'<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>challenge</body></html>'
        with mock.patch.object(hf.urllib.request, 'urlopen', lambda req, timeout=None: self.Answer(page, 200)):
            with self.assertRaises(hf.HFError) as cm:
                hf.get_json('https://data.humdata.org/api/3/action/package_activity_list?id=x', retries=0)
            with self.assertRaises(hf.HFError) as cm2:
                hf.post_json('https://example.org/list', {'a': 1}, retries=0)
        e = cm.exception
        self.assertEqual((e.status, e.content_type), (200, 'text/html; charset=utf-8'))
        self.assertIn('(HTTP 200, text/html; charset=utf-8, 94 bytes, title "Just a moment..."): Expecting value', str(e))
        self.assertEqual(cm2.exception.status, 200)
        with mock.patch.object(hf.urllib.request, 'urlopen', lambda req, timeout=None: self.Answer(b'', 202, None)):
            with self.assertRaises(hf.HFError) as cm:
                hf.get_json('https://data.humdata.org/x', retries=0)
        self.assertIn('(HTTP 202, no content type, 0 bytes)', str(cm.exception))
        with mock.patch.object(hf.urllib.request, 'urlopen', lambda req, timeout=None: self.Answer(b'{"ok": 1}', 200, 'application/json')):
            self.assertEqual(hf.get_json('https://data.humdata.org/x', retries=0), {'ok': 1})

    def test_http_errors_carry_the_status(self):
        from unittest import mock
        import urllib.error

        def refuse(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {'Content-Type': 'application/json'}, None)
        with mock.patch.object(hf.urllib.request, 'urlopen', refuse):
            with self.assertRaises(hf.HFError) as cm:
                hf.get('https://wahis.example/report/1', retries=0)
        self.assertEqual((cm.exception.status, cm.exception.content_type), (404, 'application/json'))
        self.assertTrue(str(cm.exception).startswith('HTTP 404 for '))
        self.assertIsNone(hf.HFError('plain').status)


class GeocodeTests(unittest.TestCase):
    def test_titles(self):
        cases = {
            'Middle East respiratory syndrome coronavirus - Kingdom of Saudi Arabia': ['SA'],
            'Level 1 - Ebola Bundibugyo Virus Disease in Kenya': ['KE'],
            'Cholera in the Democratic Republic of the Congo and Uganda': ['CD', 'UG'],
            'Level 2 - Chikungunya in French Guiana': ['GF'],
            'Malaria in Mayotte': ['YT'],
            'Measles outbreak in Georgia reported by CDC in Atlanta': [],
            'Bird flu found in Niger and Nigeria': ['NE', 'NG'],
            'Yellow fever - Global': [],
        }
        for text, want in cases.items():
            self.assertEqual([c['iso2'] for c in geocode.find_countries(text)], want, text)

    def test_codes_and_area(self):
        self.assertEqual(geocode.country('COD')['iso2'], 'CD')
        self.assertEqual(geocode.country('us')['name'], 'United States')
        self.assertEqual(geocode.state('MI')['name'], 'Michigan')
        self.assertEqual(geocode.area_of('SA'), 'middleEast')
        self.assertEqual(geocode.area_of('KE'), 'africa')
        self.assertEqual(geocode.area_of('US'), 'unitedStates')
        self.assertEqual(geocode.country('SO')['name'], 'Somalia')          # not Somaliland, which shares the code in Natural Earth
        self.assertEqual(geocode.country('CY')['name'], 'Cyprus')


class PathogenTests(unittest.TestCase):
    def test_find(self):
        self.assertEqual(pathogens.primary('Ebola disease caused by Bundibugyo virus')['slug'], 'ebola')
        self.assertEqual(pathogens.primary('Pneumonia of undetermined etiology - the Russian Federation')['slug'], 'unknown')
        self.assertEqual(pathogens.primary('Chapare haemorrhagic fever - Bolivia')['slug'], 'chapare')
        self.assertEqual([p['slug'] for p in pathogens.find('bird flu and seasonal flu')], ['h5n1', 'influenza'])
        self.assertIsNone(pathogens.primary('Traffic safety in France'))

    def test_avian_influenza_a_subtypes(self):
        """WHO titles name the avian subtype after the word influenza: DON629 "Influenza A(H5N1) - United States of America"
        was filed as seasonal influenza and paired with seasonal-flu wastewater (EVIDENCE.md defect 11; fixed 2026-11-25)."""
        for t in ('Influenza A(H5N1) - United States of America', 'Influenza A (H5N1) – Cambodia', 'Influenza A(H9N2) - China',
                  'Avian Influenza A(H7N9) - China', 'human infections with influenza A(H5) virus', 'Influenza A(H10N3) - China'):
            self.assertEqual(pathogens.primary(t)['slug'], 'h5n1', t)
        for t in ('Influenza A(H1N1)pdm09 - Brazil', 'Influenza A(H3N2) variant virus - USA', 'Seasonal influenza - Global'):
            self.assertEqual(pathogens.primary(t)['slug'], 'influenza', t)
        self.assertEqual([p['slug'] for p in pathogens.find('bird flu and seasonal flu')], ['h5n1', 'influenza'])
        who = importlib.import_module('fetch_who')
        ev = who.decode(load_json('who_don629.json'))[0]
        self.assertEqual((ev['pathogen'], ev['pathogen_class'], ev['country_code']), ('h5n1', 'zoonotic', 'US'))
        row = importlib.import_module('fetch_who_archive').compact(load_json('who_don629.json')['value'][0])
        self.assertEqual((row['pathogen'], row['countries']), ('h5n1', ['US']))
        self.assertEqual(pathogens.primary('Melioidosis cluster linked to aromatherapy spray')['slug'], 'melioidosis')
        self.assertEqual(pathogens.primary('Glanders in horses: Burkholderia mallei confirmed')['slug'], 'glanders')
        don623 = importlib.import_module('fetch_who').decode(load_json('who_don623.json'))[0]     # EVIDENCE.md defect 10
        self.assertEqual((don623['pathogen'], don623['pathogen_class'], don623['country_code']), ('shamonda', 'vectorBorne', 'FR'))

    def test_counts(self):
        cases, deaths, quote = events.counts_from_text(
            'Between 1 January and 5 October 2026, Saudi Arabia reported eight laboratory-confirmed cases of MERS-CoV, including one death.')
        self.assertEqual((cases, deaths), (8, 1))
        cases, deaths, _ = events.counts_from_text('a total of 3,605 confirmed cases including 1587 deaths; 1 new case was reported')
        self.assertEqual((cases, deaths), (3605, 1587))
        self.assertEqual(events.counts_from_text('no figures here'), (None, None, None))

    def test_counts_with_a_space_as_thousands_separator(self):
        """WHO DON625 wrote "10 668 confirmed cases"; the merge stored 668 (defect found 2026-11-14, fixed 2026-11-25)."""
        sentence = ('As of 3 November 2026, a total of 10 668 confirmed cases, including 5198 deaths (crude case fatality ratio: '
                    '48.7%), have been reported across 67 health zones in eight provinces')
        self.assertEqual(events.counts_from_text(sentence), (10668, 5198, '10 668 confirmed cases'))
        for sep in (' ', ' ', ' '):                        # no-break, thin and narrow no-break spaces
            cases, deaths, quote = events.counts_from_text(sentence.replace('10 668', f'10{sep}668').replace('5198', f'5{sep}198'))
            self.assertEqual((cases, deaths, quote), (10668, 5198, f'10{sep}668 confirmed cases'))
        self.assertEqual(events.counts_from_text('In 2024 1 234 cases were reported, including 1 001 deaths')[:2], (1234, 1001))
        self.assertEqual(events.counts_from_text('In epidemiological week 44 210 cases were reported')[:2], (210, None))
        self.assertEqual(events.counts_from_text('From 1 to 7 January 2026, 120 cases and 2 deaths')[:2], (120, 2))
        who = importlib.import_module('fetch_who')
        items = who.decode(load_json('who_don625.json'))
        self.assertEqual([i['country_code'] for i in items], ['CD', 'KE', 'NG'])
        self.assertTrue(all((i['cases'], i['deaths'], i['cases_quote']) == (10668, 5198, '10 668 confirmed cases') for i in items))
        self.assertIn(['Cases', '10,668'], items[0]['facts'])
        self.assertEqual(who.newest(load_json('who_don.json')['value'] + load_json('who_don629.json')['value']),
                         '2026-DON629 published 2026-11-24T10:52:39Z')       # the per-run log line (defect 14)
        self.assertEqual(who.newest([]), 'none')
        archive = importlib.import_module('fetch_who_archive')
        row = archive.compact(load_json('who_don625.json')['value'][0])
        self.assertEqual((row['cases'], row['deaths']), (10668, 5198))


class WHOTests(unittest.TestCase):
    def test_decode(self):
        who = importlib.import_module('fetch_who')
        items = who.decode(load_json('who_don.json'))
        self.assertEqual(len(items), 2)
        mers = items[0]
        self.assertEqual((mers['pathogen'], mers['country_code'], mers['severity_label'], mers['kind']), ('mers', 'SA', 'SEVERE', 'outbreak'))
        self.assertEqual((mers['cases'], mers['deaths']), (8, 1))
        self.assertTrue(mers['url'].startswith('https://www.who.int/emergencies/disease-outbreak-news/item/'))
        self.assertEqual(mers['geo_precision'], 'country')
        self.assertIsNotNone(mers['lat'])


class CDCTravelTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_cdc_travel')
        items = mod.decode(ET.parse(fixture('cdc_travel_notices.xml')).getroot())
        self.assertGreaterEqual(len(items), 20)
        kenya = next(i for i in items if 'Kenya' in i['title'])
        self.assertEqual((kenya['pathogen'], kenya['country_code'], kenya['severity_label']), ('ebola', 'KE', 'MINOR'))
        self.assertEqual(kenya['facts'][0], ['Level', '1'])


class StateDeptTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_state')
        advisories, items = mod.decode(ET.parse(fixture('state_advisories.xml')).getroot())
        self.assertGreaterEqual(len(advisories), 12)
        kenya = next(a for a in advisories if a['country'] == 'Kenya')
        self.assertEqual((kenya['iso2'], kenya['level'], kenya['health']), ('KE', 3, True))
        france = next(a for a in advisories if a['country'] == 'France')
        self.assertFalse(france['health'])
        ev = next(i for i in items if i['country_code'] == 'KE')
        self.assertEqual(ev['severity_label'], 'MODERATE')
        self.assertIn('travel to Kenya', ev['headline'])           # strip_html keeps the space across <p>

    def test_dated_by_pubdate(self):
        """Each advisory keeps its own RSS date ('Mon, 19 Oct 2026', no time). Before 2026-11-25 all were updated: null."""
        self.assertEqual(hf.parse_date('Wed, 21 Oct 2026'), datetime(2026, 10, 21, tzinfo=timezone.utc))
        self.assertEqual(hf.parse_date('19 Oct 2026'), datetime(2026, 10, 19, tzinfo=timezone.utc))
        mod = importlib.import_module('fetch_state')
        advisories, items = mod.decode(ET.parse(fixture('state_advisories.xml')).getroot())
        self.assertTrue(all(a['updated'] for a in advisories) and all(i['updated'] for i in items))
        kenya = next(a for a in advisories if a['country'] == 'Kenya')
        self.assertEqual(kenya['updated'], '2026-10-19')
        self.assertEqual(next(i for i in items if i['country_code'] == 'KE')['updated'], '2026-10-19T00:00:00Z')
        france = next(a for a in advisories if a['country'] == 'France')
        self.assertEqual(france['updated'], '2026-10-21')


class ECDCTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_ecdc')
        items = mod.decode(ET.parse(fixture('ecdc_cdtr.xml')).getroot())
        self.assertGreaterEqual(len(items), 5)
        wk42 = items[0]
        self.assertIn('ebola', wk42['tags'])
        self.assertIn('mpox', wk42['tags'])
        self.assertGreaterEqual(len([f for f in wk42['facts'] if f[0] == 'Topic']), 5)
        self.assertEqual(wk42['severity_label'], 'INFO')


class GDELTTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_gdelt')
        arts = load_json('gdelt_articles.json')['articles']
        for a in arts:
            a['_q'] = ['outbreak-theme']
        evs, rows = mod.decode(arts, NOW)
        self.assertEqual(len(rows), len(arts))
        self.assertTrue(all(e['source_tier'] == 'news' and e['lat'] is None and e['severity'] == 0 for e in evs))
        self.assertEqual(mod.clean_title('Where are Kenyans seeing  misleading Ebola information ? '), 'Where are Kenyans seeing misleading Ebola information?')
        flu_only, _ = mod.decode([{'title': 'Flu season tips for families', 'url': 'u1', 'seendate': '20261022T150000Z'}], NOW)
        self.assertEqual(flu_only, [])
        flu_outbreak, _ = mod.decode([{'title': 'Flu outbreak closes three schools in Ohio', 'url': 'u2', 'seendate': '20261022T150000Z'}], NOW)
        self.assertEqual(flu_outbreak[0]['pathogen'], 'influenza')

    def test_wrong_country_placements(self):
        """The eight wrong-country board alerts of the 2026-11-14 review (fixed 2026-11-25): none of them may come back."""
        mod = importlib.import_module('fetch_gdelt')
        arts = load_json('gdelt_wrong_country.json')['articles']
        evs, _ = mod.decode(arts, NOW)
        self.assertEqual(len(evs), len(arts))
        for a, e in zip(arts, evs):
            self.assertEqual(e['countries'], a['want'], a['title'])
            self.assertEqual(e['country_code'], (a['want'] or [None])[0], a['title'])

    def test_wrong_country_placements_m8(self):
        """The M8 review's wrong-country headlines that a rule can settle, "Guinea - Bissau" first (defect 13, 2026-11-25)."""
        mod = importlib.import_module('fetch_gdelt')
        arts = load_json('gdelt_wrong_country_m8.json')['articles']
        evs, _ = mod.decode(arts, NOW)
        got = {e['title']: e['countries'] for e in evs}
        for a in arts:
            self.assertEqual(got.get(a['title'], []), a['want'], a['title'])
        fc = lambda t: [c['iso2'] for c in geocode.find_countries(t)]
        self.assertEqual(fc('Cholera in Guinea – Bissau and Senegal'), ['GW', 'SN'])                # every source
        self.assertEqual(fc('Guinea-Bissau - Level 3: Reconsider Travel'), ['GW'])
        self.assertEqual(fc('Ebola in Guinea'), ['GN'])
        nc = lambda t: [c['iso2'] for c in geocode.news_countries(t)]
        self.assertEqual(nc('Measles in Nigeria, Niger and Chad - WHO says'), ['NG', 'NE', 'TD'])   # a list is not a speaker
        self.assertEqual(nc('Mpox in Kenya and Uganda, the Africa CDC says'), ['KE', 'UG'])

    def test_headline_rules(self):
        strip = geocode.strip_outlet
        self.assertEqual(strip('Nigeria Ebola case matches DR Congo strain - Jamaica Observer', 'www.jamaicaobserver.com'),
                         'Nigeria Ebola case matches DR Congo strain')
        self.assertEqual(strip('Why our continent has no vaccine for latest Ebola strain – Africa CDC – The Sun Nigeria', 'thesun.ng'),
                         'Why our continent has no vaccine for latest Ebola strain – Africa CDC')
        self.assertEqual(strip('Cholera cases climb in Malawi - Kenya News Agency'), 'Cholera cases climb in Malawi')   # no domain: a newspaper word
        keep = ['Measles outbreak in Texas - 12 new cases confirmed',                       # not a name: kept
                'पाकिस्तान: पोलियो का नौवां मामला | Pakistan: Ninth polio case reported from Khyber Pakhtunkhwa',
                'Ebola - Uganda']                                                        # under three words of headline: kept
        for t in keep:
            self.assertEqual(strip(t, 'example.com'), t)
        nc = lambda t, d=None: [c['iso2'] for c in geocode.news_countries(t, d)]
        self.assertEqual(nc('Turkey farm in Minnesota hit by bird flu'), [])
        self.assertEqual(nc('Michigan turkey growers fight diseases'), [])
        self.assertEqual(nc('Turkey reports first H5N1 case in humans'), ['TR'])
        self.assertEqual(nc('Georgia sees 3 new measles cases as state triples total from last year'), [])
        self.assertEqual(nc('Anthrax outbreak in Georgia: Tbilisi hospital treats 4'), ['GE'])
        self.assertEqual(nc('Cholera kills 12 in the north, Malawi says'), ['MW'])           # the only country: a speaker stays
        self.assertEqual(nc('Crimean-Congo haemorrhagic fever cases rise in Iraq'), ['IQ'])
        # every source: names that contain a country's name but never mean it
        fc = lambda t: [c['iso2'] for c in geocode.find_countries(t)]
        self.assertEqual(fc('Sudan virus disease - Uganda'), ['UG'])
        self.assertEqual(fc('Measles in New Mexico and New Jersey'), [])
        self.assertEqual(fc('Dengue in New South Wales, Australia'), ['AU'])
        self.assertEqual(fc('Cholera - Sudan'), ['SD'])
        self.assertEqual(fc('Middle East respiratory syndrome coronavirus - Turkey'), ['TR'])   # official text: unchanged


class FDATests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_fda')
        items = mod.decode(load_json('fda_enforcement.json')['results'], NOW)
        self.assertEqual(len(items), 1)                    # the allergen recall is not an event
        ev = items[0]
        self.assertEqual((ev['pathogen'], ev['severity_label'], ev['admin1_code'], ev['country_code']), ('listeria', 'MODERATE', 'MI', 'US'))
        self.assertEqual(ev['geo_precision'], 'admin1')


class FDANoticeTests(unittest.TestCase):
    """2026-12-08 (owner, a Citizen alert on a cereal choking recall): FDA's same-day recall announcements, every hazard."""

    def setUp(self):
        self.mod = importlib.import_module('fetch_fda_notices')
        root = hf.ET.fromstring(open(fixture('fda_notices_rss.xml'), 'rb').read())
        self.rss = {i['link'].rsplit('/', 1)[-1]: i for i in hf.rss_items(root)}

    def notice(self, slug_part, name):
        item = next(v for k, v in self.rss.items() if slug_part in k)
        with open(fixture(f'fda_notice_{name}.html'), encoding='utf-8') as f:
            return self.mod.notice_from(item, self.mod.parse_page(f.read()))

    def test_choking_recall_is_a_notice_not_an_event(self):
        n = self.notice('post-consumer-brands', 'post')
        self.assertEqual((n['hazard'], n['company'], n['nationwide'], n['states']), ('choking or foreign object', 'Post Consumer Brands', True, []))
        self.assertEqual(n['product_types'], ['Food & Beverages'])
        self.assertIn('Malt-O-Meal', n['brands'])
        self.assertEqual(n['published'][:10], '2026-12-07')
        self.assertEqual(n['consumer_contact'], '1-800-431-7678')
        self.assertEqual(self.mod.to_events([n], []), [])          # no pathogen: 1.3.x would call it "Undiagnosed illness"

    def test_product_names_come_from_the_announcement_table(self):
        """2026-12-09: FDA's summary says only "Cereal"; "Berry Crunch" is in the announcement's table."""
        n = self.notice('post-consumer-brands', 'post')
        self.assertEqual(n['product'], 'Cereal')
        self.assertIn('Great Value Berry Crunch 21 oz (48868)', n['products'])
        self.assertTrue(all(len(x) <= 120 for x in n['products']) and len(n['products']) <= self.mod.MAX_PRODUCTS)
        self.assertFalse(any(x.isdigit() for x in n['products']))  # never the UPC column

    def test_product_column_skips_codes_and_counters(self):
        body = ('<table><tr><th>#</th><th>Flavor</th><th>SKU</th></tr><tr><td>1</td><td>Tres Leches</td><td>1335</td></tr>'
                '<tr><td>2</td><td>Tres Leches</td><td>1336</td></tr><tr><td>Chocolate</td></tr></table>')
        self.assertEqual(self.mod.products_of(body), ['Tres Leches'])   # deduplicated; a short (rowspan) row is skipped
        body = '<ul><li>Do not eat it; return it for a refund.</li><li>Kale Chips, 2 oz bag, UPC 813104021</li></ul>'
        self.assertEqual(self.mod.products_of(body), ['Kale Chips, 2 oz bag, UPC 813104021'])
        self.assertEqual(self.mod.products_of('<ul><li>Call 1-800-555-0100 with questions</li></ul>'), [])

    def test_consumer_line_keeps_phone_numbers_only(self):
        """2026-12-09: the Consumers line is sometimes a person's name; this repository is public."""
        f = self.mod.consumer_line
        self.assertIsNone(f('E.J. Adams'))
        self.assertIsNone(f('Customer Service'))
        self.assertIsNone(f(None))
        self.assertEqual(f('(800) 284-8633, ext. 116'), '(800) 284-8633, ext. 116')
        self.assertEqual(f('Jane Doe 1-682-309- 9664'), '1-682-309- 9664')
        self.assertEqual(f('+86 21 39900977'), '+86 21 39900977')
        self.assertEqual(f(f('1-800-431-7678')), '1-800-431-7678')     # idempotent on carried records

    def test_pacing_follows_robots_crawl_delay(self):
        self.assertGreaterEqual(self.mod.PAGE_GAP_S, 30)
        self.assertLessEqual(self.mod.TIME_BUDGET_S + 40, 300)          # the last read ends inside the feed's timeout

    def test_reads_new_items_first_then_a_few_old_records(self):
        items = list(self.rss.values())[:2]
        ids = [i['link'].rstrip('/').rsplit('/', 1)[-1] for i in items]
        cur = self.mod.PARSER
        prev = {ids[0]: {'id': ids[0], 'parsed': True, 'parser': cur, 'published': '2026-11-25T00:00:00Z', 'url': 'https://www.fda.gov/0'},
                'old-a': {'id': 'old-a', 'parsed': True, 'published': '2026-11-20T00:00:00Z', 'url': 'https://www.fda.gov/a'},
                'old-b': {'id': 'old-b', 'parsed': True, 'parser': cur - 1, 'published': '2026-11-21T00:00:00Z', 'url': 'https://www.fda.gov/b'},
                'old-c': {'id': 'old-c', 'parsed': True, 'parser': 1, 'published': '2026-11-19T00:00:00Z', 'url': 'https://www.fda.gov/c'},
                'old-d': {'id': 'old-d', 'parsed': True, 'parser': 1, 'published': '2026-11-18T00:00:00Z', 'url': 'https://www.fda.gov/d'},
                'old-x': {'id': 'old-x', 'parsed': True, 'published': '2026-11-22T00:00:00Z', 'url': 'https://example.com/x'}}
        plan = self.mod.to_read(items, prev)                         # ids[0] has the current parser: not read again
        # the oldest parser first (none, then 1, then cur - 1), newest first within one; 3 a run
        self.assertEqual([(p[0], p[2]) for p in plan], [(ids[1], False), ('old-a', True), ('old-c', True), ('old-d', True)])
        self.assertEqual(plan[1][1]['link'], 'https://www.fda.gov/a')

    def test_gland_pharma_nationwide_title_partner_sentence_and_injury(self):
        """2026-12-10 (PULSE Web): Gland Pharma's phytonadione ampuls. The title says "Voluntary Nationwide Recall"; the
        only "distribution" sentence was a complaint from the "U.S. distribution partner"; the ampuls shatter and cut users
        (FDA's product type: Medical Devices), which is not a choking or foreign-object hazard."""
        m = self.mod
        title = ('Gland Pharma Ltd. Issues Voluntary Nationwide Recall for Phytonadione Injectable Emulsion, USP 10 mg/mL, '
                 'Single-Dose Ampul, 1 mL Due To Ampuls Breaking And Shattering Upon Opening')
        reason = ('Difficulty breaking open the Phytonadione Injectable Emulsion resulting in reported instances of glass '
                  'shattering and user injury.')
        partner = ('Gland’s U.S. distribution partner, Glenmark Pharmaceuticals Inc., USA, has received customer complaints '
                   'regarding difficulty breaking open the ampuls, resulting in reported instances of glass shattering.')
        self.assertEqual(m.distribution(partner, title), (True, [], ''))
        self.assertEqual(m.distribution(partner, 'Firm Recalls Ampuls'), (False, [], ''))
        both = partner + '\nThe product was distributed to hospitals in Ohio and Texas.'
        self.assertEqual(m.distribution(both), (False, ['OH', 'TX'], 'The product was distributed to hospitals in Ohio and Texas.'))
        dose = ('Ibuprofen, a nonsteroidal anti-inflammatory drug (NSAID), is available in 800 mg tablets for oral administration.'
                '\nA list of affected lots is available at https://example.com/recall.'
                '\nInformation on disposal is available at FDA.gov/DrugDisposal .\nThe lot has been sold to McKesson.')
        self.assertEqual(m.distribution(dose)[2], 'The lot has been sold to McKesson.')
        self.assertEqual(m.hazard_of(reason, title, '', ['Medical Devices'])[0], 'physical injury')
        self.assertEqual(m.hazard_of(reason, title, '', ['Drugs'])[0], 'physical injury')
        # a food keeps the food order: glass is a foreign object, injury or not
        self.assertEqual(m.hazard_of('Pieces of glass that may cause injury', 'Firm Recalls Salsa', '', ['Food & Beverages'])[0],
                         'choking or foreign object')
        self.assertEqual(m.hazard_of('Pieces of glass that may cause injury', 'Firm Recalls Salsa', '', [])[0],
                         'choking or foreign object')
        # a drug: glass particles in the vial are particulate, not an injury and not choking
        self.assertEqual(m.hazard_of('Presence of glass particulate matter', 'Firm Recalls Injection', '', ['Drugs'])[0],
                         'sterility or particulate')
        self.assertEqual(m.hazard_of('Presence of metal fragments', 'Firm Recalls Tablets', '', ['Drugs'])[0],
                         'choking or foreign object')

    def test_consumer_action_is_the_notice_own_instruction(self):
        """2026-12-10 (CATALYST): the sentence telling consumers what to do, the next one when it has the phone or goes on;
        no e-mail address; a distributor's instruction is not the consumer's."""
        ca = self.mod.consumer_action_of
        self.assertEqual(ca('Post recalls cereal.\nConsumers who have purchased affected products should not consume them and can '
                            'return the product to the retailer where it was purchased for a full refund. Consumers can contact the '
                            'company at 1-800-431-7678, Monday-Friday, 8 am to 4 pm CST for more information.'),
                         'Consumers who have purchased affected products should not consume them and can return the product to the '
                         'retailer where it was purchased for a full refund. Consumers can contact the company at 1-800-431-7678, '
                         'Monday-Friday, 8 am to 4 pm CST for more information.')
        self.assertEqual(ca('Consumers who have purchased the affected product are urged not to consume it. They should dispose of it '
                            'safely or return it to the place of purchase for a full refund. ABOUT US'),
                         'Consumers who have purchased the affected product are urged not to consume it. They should dispose of it '
                         'safely or return it to the place of purchase for a full refund.')
        self.assertEqual(ca('Consumers with peanut allergies should not eat the impacted Granola. Consumers are instead urged to discard '
                            'the product and contact KIND Consumer Care at customerservice@kindsnacks.com .'),
                         'Consumers with peanut allergies should not eat the impacted Granola. Consumers are instead urged to discard '
                         'the product and contact KIND Consumer Care.')
        self.assertEqual(ca('Consumers who have this product should not consume it and should discard it, or with questions, contact '
                            'Customer Care at 914-713-5226, Monday through Friday, or info@example.com.'),
                         'Consumers who have this product should not consume it and should discard it, or with questions, contact '
                         'Customer Care at 914-713-5226, Monday through Friday.')
        self.assertEqual(ca('What Consumers Should Do\nStop using Natural Fuel with Lot Number GL01'), 'Stop using Natural Fuel with Lot Number GL01')
        self.assertIsNone(ca('McKesson sites are instructed to stop distribution and return the recalled product to GSMS, inc. They '
                             'are also instructed to tell their customers, i.e., pharmacies and consumers.'))
        self.assertIsNone(ca('Consumers exhibiting these signs should contact their healthcare providers.'))
        # Parser 7 (Gland Pharma, a recall to the user/hospital level): an instruction to the trade alone is not the consumer's.
        self.assertIsNone(ca('Wholesalers, distributors, and retailers and hospitals that have the recalled product should discontinue '
                             'distribution of the recalled Phytonadione Injectable Emulsion lots immediately and follow the instructions.'))
        self.assertEqual(ca('Retailers and consumers should not sell or consume the product and should discard it.'),
                         'Retailers and consumers should not sell or consume the product and should discard it.')
        self.assertIsNone(ca('Consumers with questions may contact the representative, E.J. Adams, at ej@example.com.'))

    def test_word_debris_and_every_consumers_line(self):
        """2026-12-10 (PULSE Web): Dechra's page carries <link>s and <style>undefined</style> pasted from Word; the
        Consumers phone is on the entry's second <dd>; "distributor level" is the recall's depth, not where it went."""
        item = {'title': 'Dechra Veterinary Products, LLC Recalls Eighteen Lots of Tzed® Due to Potential Presence of Particulate Matter',
                'link': 'https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts/dechra-veterinary-products-llc-recalls-eighteen-lots-tzedr',
                'pubDate': 'Mon, 01 Dec 2026 05:00:00 +0000', 'description': ''}
        with open(fixture('fda_notice_dechra.html'), encoding='utf-8') as f:
            n = self.mod.notice_from(item, self.mod.parse_page(f.read()))
        blob = json.dumps(n)
        self.assertNotIn('undefined', blob)
        self.assertNotIn('Users/', blob)
        self.assertEqual(n['products'], [])                          # a lot table and a contact list: no product names
        self.assertTrue(n['excerpt'].startswith('Dechra Veterinary Products, LLC is recalling eighteen lots'))   # dateline cut
        self.assertTrue(n['distribution'].startswith('The affected lots of Tzed® were distributed nationwide'))
        self.assertEqual((n['nationwide'], n['states']), (True, []))
        self.assertEqual(n['consumer_contact'], '866-933-2472')
        self.assertEqual((n['hazard'], n['product_types'], n['parser']), ('sterility or particulate', ['Animal & Veterinary'], self.mod.PARSER))
        self.assertEqual(self.mod.products_of('<p><link rel="x" href="y"><style>undefined</style></p><ul><li>Phone: 866-933-2472</li></ul>'), [])

    def test_excerpt_is_a_whole_sentence(self):
        """2026-12-10 (PULSE Web): 6 of 21 excerpts had stopped at "Larbi Inc.", "Mankato, Minn.", "Novacab S.A.P.I."."""
        e = self.mod.excerpt_of
        self.assertEqual(e('Larbi Inc. of Valley Cottage, NY, is recalling three lots of Yellow Dock Root because of Salmonella. More text.'),
                         'Larbi Inc. of Valley Cottage, NY, is recalling three lots of Yellow Dock Root because of Salmonella.')
        self.assertEqual(e('Mankato, Minn. - Ridley Block Operations is voluntarily recalling one batch of Crystalyx HE-20%. The product has urea.'),
                         'Ridley Block Operations is voluntarily recalling one batch of Crystalyx HE-20%.')
        self.assertTrue(e('Novacab S.A.P.I. de C.V. of Nogales, Sonora, Mexico is issuing a recall of cakes. Next.').startswith(
            'Novacab S.A.P.I. de C.V. of Nogales'))
        self.assertEqual(e('OCPP, LLC is removing 144 lbs. of Freeze Dried Chicken Hearts from the market. Salmonella.'),
                         'OCPP, LLC is removing 144 lbs. of Freeze Dried Chicken Hearts from the market.')
        self.assertEqual(e('Acme recalls jam. It may contain glass, the firm said on Monday.'),
                         'Acme recalls jam. It may contain glass, the firm said on Monday.')   # under 60 characters: the next one too
        self.assertTrue(len(e('word ' * 200)) <= self.mod.EXCERPT_MAX)
        n = self.notice('post-consumer-brands', 'post')
        self.assertTrue(n['excerpt'].startswith('Post Consumer Brands (Post), Lakeville, MN, is initiating'))   # no dateline

    def test_states_are_read_after_the_distribution_words(self):
        d = self.mod.distribution
        self.assertEqual(d('BOSTON, Massachusetts, December 1, 2026: X is recalling Y at the wholesale, distributor, and clinic level. '
                           'Y was distributed to stores in Arizona and California.'),
                         (False, ['AZ', 'CA'], 'Y was distributed to stores in Arizona and California.'))
        self.assertEqual(d('X of Austin, Texas is recalling Y, distributed by Z of Chicago, Illinois, and sold in Oregon.')[:2],
                         (False, ['OR']))
        self.assertEqual(d('LAKEVILLE, Minn., December 4, 2026 -- Y was shipped to Ohio.'), (False, ['OH'], 'Y was shipped to Ohio.'))
        self.assertEqual(d('X of Valley Cottage, NY, is recalling Y.'), (False, [], ''))
        self.assertEqual(d('Distribution\nThe recalled products were distributed to stores in the following states: AL, AR, CA and NY.\n'
                           'Reason for Recall\nTesting by the New York Department of Agriculture found it.')[:2],
                         (False, ['AL', 'AR', 'CA', 'NY']))                # a bare heading is skipped; sentences end at a line
        self.assertEqual(d('Products were sold in stores. IN THE EVENT OF questions, call.')[:2], (False, []))
        strip = self.mod.strip_dateline
        for lead in ('Brooklyn, NY – ', 'Chicago, November 27, 2026 – ', 'FOR IMMEDIATE RELEASE - ROCHESTER, MI– November 23, 2026 – ',
                     'Longs, SC – 11/19/2026 – ', 'COSTA MESA, Calif., Nov. 19, 2026 /PRNewswire/ -- '):
            self.assertEqual(strip(lead + 'Acme is recalling'), 'Acme is recalling')
        for keep in ('Larbi Inc. of Valley Cottage, NY, is recalling', 'Novacab S.A.P.I. de C.V. of Nogales, Sonora, Mexico is issuing'):
            self.assertEqual(strip(keep), keep)

    def test_allergen_and_product_type_list(self):
        n = self.notice('kind-voluntarily', 'kind')
        self.assertEqual((n['hazard'], n['allergens']), ('allergen', ['peanut']))
        self.assertEqual(n['product_types'][:2], ['Food & Beverages', 'Nuts & Nut Products'])

    def test_pathogen_notice_becomes_an_event_until_enforcement_covers_it(self):
        n = self.notice('novacab', 'novacab')
        self.assertEqual((n['hazard'], n['pathogen'], n['states']), ('pathogen', 'listeria', ['AZ', 'CA']))
        ev = self.mod.to_events([n], [])
        self.assertEqual(len(ev), 1)
        e = ev[0]
        self.assertEqual((e['kind'], e['source'], e['severity_label'], e['country_code'], e['geo_precision']),
                         ('recall', 'FDA recalls', 'MODERATE', 'US', 'country'))
        self.assertIn('fda-notice', e['tags'])
        covered = [{'pathogen': 'listeria', 'facts': [['Class', 'Class I'], ['Firm', 'NOVACAB S.A.P.I. de C.V.']]}]
        self.assertEqual(self.mod.to_events([n], covered), [])     # FDA's enforcement report has the class: keep that one

    def test_a_drug_name_is_not_a_pathogen(self):
        n = self.notice('par-health', 'parhealth')                 # the text names Coly-Mycin; the reason is particulate
        self.assertEqual((n['hazard'], n['pathogen']), ('sterility or particulate', None))

    def test_feed_chemistry_is_chemical(self):
        self.assertEqual(self.notice('ridley-block', 'ridley')['hazard'], 'chemical or toxin')

    def test_generic_reason_reads_the_announcement(self):
        hz = self.mod.hazard_of('Potential Health Risk', 'X Recalls Y Due to Potential Health Risk',
                                'X is recalling Y because it may contain small pieces of metal.')
        self.assertEqual(hz[0], 'choking or foreign object')
        hz = self.mod.hazard_of('Undeclared sulfites', 'Z recalls', 'the product contains salmonella-free ingredients')
        self.assertEqual((hz[0], hz[1]), ('allergen', ['sulfites']))


class HDXTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_hdx')
        res = load_json('hdx_search.json')['result']['results']
        items = mod.decode(res, NOW - timedelta(days=3650))
        titles = [i['title'] for i in items]
        self.assertTrue(any('Yemen' in t for t in titles))
        self.assertFalse(any('vaccine' in t for t in titles))
        yemen = next(i for i in items if 'Yemen' in i['title'])
        self.assertEqual((yemen['pathogen'], yemen['country_code'], yemen['severity_label']), ('cholera', 'YE', 'INFO'))

    def test_catalogue_entries_are_tagged(self):
        """2026-12-04 (PULSE Web defects note §5.3): every entry keeps `dataset` and gains hdx:outbreak or hdx:catalogue."""
        mod = importlib.import_module('fetch_hdx')
        items = mod.decode(load_json('hdx_search.json')['result']['results'], NOW - timedelta(days=3650))
        tag = {i['title']: [t for t in i['tags'] if t.startswith('hdx:')] for i in items}
        self.assertEqual(tag['Yemen: Cholera Outbreak Epidemiology Update Data'], ['hdx:outbreak'])
        self.assertEqual(tag['World Health Organization (WHO)  Cholera Data'], ['hdx:catalogue'])
        self.assertEqual(tag['Ethiopia - Cholera Cases by Region'], ['hdx:catalogue'])
        self.assertTrue(all(i['tags'][0] == 'dataset' for i in items))                 # the existing tag stays first
        self.assertEqual([mod.entry_tag(t) for t in ('Cholera Outbreaks in Central and West Africa : 2016 Regional Update',
                                                     'Épidémie de choléra - Haïti', 'Brote de dengue en Honduras',
                                                     'Number of Ebola Cases and Deaths in Affected Countries',
                                                     'Ethiopia: Epidemiological bulletin data')],
                         ['hdx:outbreak', 'hdx:outbreak', 'hdx:outbreak', 'hdx:catalogue', 'hdx:catalogue'])


class ReliefWebDisasterTests(unittest.TestCase):
    def test_status_current_is_ongoing(self):
        """apidoc.reliefweb.int lists a disaster's status as current/alert/past; the website says "ongoing". Both are MODERATE.
        SYNTHETIC payload in the documented v2 shape."""
        mod = importlib.import_module('fetch_reliefweb')
        def payload(status):
            return {'data': [{'id': 1, 'fields': {'name': 'Uganda: Ebola Outbreak - Jan 2025', 'status': status,
                                                  'date': {'created': '2025-01-30T00:00:00+00:00'},
                                                  'country': [{'iso3': 'uga'}], 'primary_country': {'iso3': 'uga'}}}]}
        self.assertEqual([mod.decode(payload(s))[0]['severity_label'] for s in ('current', 'ongoing', 'alert', 'past')],
                         ['MODERATE', 'MODERATE', 'MINOR', 'INFO'])


class ReliefWebReportTests(unittest.TestCase):
    """tests/fixtures/reliefweb_reports.json is SYNTHETIC, in the documented /v2/reports shape (no request reached ReliefWeb)."""

    def test_body_is_one_call_for_the_last_72_hours(self):
        mod = importlib.import_module('fetch_reliefweb')
        b = mod.reports_body(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(b['filter'], {'operator': 'AND', 'conditions': [
            {'field': 'disaster_type.name', 'value': 'Epidemic'},
            {'field': 'date.created', 'value': {'from': '2026-12-01T12:00:00+00:00'}}]})
        self.assertEqual((b['sort'], b['limit']), (['date.created:desc', 'id:desc'], 300))
        self.assertNotIn('body', b['fields']['include'])                         # report bodies are never requested

    def test_calls_per_day_stay_at_what_reliefweb_was_told(self):
        """The app-name request (2 Dec 2026) told ReliefWeb 48 calls a day; a run makes two calls (disasters, reports)."""
        sys.path.insert(0, ROOT)
        feeds = importlib.import_module('feeds')
        self.assertEqual(86400 // feeds.FEEDS['reliefweb']['every'] * 2, 48)

    def test_decode(self):
        mod = importlib.import_module('fetch_reliefweb')
        rows, evs = mod.decode_reports(load_json('reliefweb_reports.json'))
        self.assertEqual(len(rows), 6)                                           # every report is a row
        self.assertEqual([r['pathogen'] for r in rows], ['ebola', 'cholera', None, 'yellow_fever', 'mpox', 'cholera'])
        r = rows[1]
        self.assertEqual((r['primary_country'], r['countries'], r['date_created'], r['date_original']),
                         ('SDN', ['SDN', 'SSD'], '2025-02-03T09:05:00Z', '2025-02-02T00:00:00Z'))
        self.assertEqual([s['shortname'] for s in r['sources']], ['UNICEF', 'OCHA'])
        self.assertEqual(r['disasters'], [{'name': 'Sudan: Cholera Outbreak - Aug 2024', 'glide': 'EP-2024-000140-SDN', 'status': 'ongoing'}])
        self.assertEqual((r['format'], r['language'], r['url']), (['Situation Report'], ['English'],
                                                                  'https://reliefweb.int/report/sudan/sudan-cholera-flash-update-7'))
        self.assertEqual(len(evs), 5)                                            # the multi-disease bulletin is a row only
        by = {e['report']['id']: e for e in evs}
        ug = by[4123001]
        self.assertEqual((ug['source'], ug['source_tier'], ug['kind'], ug['severity_label']), ('ReliefWeb', 'aggregator', 'outbreak', 'INFO'))
        self.assertEqual((ug['pathogen'], ug['country_code'], ug['geo_precision'], ug['updated']), ('ebola', 'UG', 'country', '2025-02-03T14:20:00Z'))
        self.assertIsNone(ug['body'])                                            # no report text republished
        self.assertEqual(ug['corroborates_as'], 'WHO DON')                       # WHO's own report: not a second source for WHO
        sd = by[4123002]
        self.assertEqual((sd['country_code'], sd['countries'], sd['corroborates_as']), ('SD', ['SD', 'SS'], 'ReliefWeb'))
        self.assertIn(['Published by', 'UNICEF, OCHA'], sd['facts'])
        self.assertIn(['Disaster', 'Sudan: Cholera Outbreak - Aug 2024 (EP-2024-000140-SDN)'], sd['facts'])
        self.assertTrue(sd['credit'].endswith('UNICEF, OCHA'))
        self.assertEqual((by[4123004]['country_code'], by[4123004]['corroborates_as'], by[4123004]['report']['language']), ('BR', 'PAHO', ['Spanish']))
        self.assertEqual((by[4123005]['country_code'], by[4123005]['lat']), (None, None))   # "World": unmapped
        self.assertEqual((by[4123006]['pathogen'], by[4123006]['country_code']), ('cholera', 'CD'))  # from its one disaster
        self.assertTrue(all('report' in e['tags'] and 'format:situation-report' in e['tags'] for e in evs))
        self.assertEqual(len({e['id'] for e in evs}), 5)

    def test_main_makes_two_calls_and_writes_both_files(self):
        mod = importlib.import_module('fetch_reliefweb')
        calls = []

        def post(url, body):
            calls.append(url.split('?')[0])
            self.assertIn('appname=test-app', url)
            return load_json('reliefweb_reports.json') if url.startswith(mod.REPORTS) else {'count': 0, 'data': []}
        with tempfile.TemporaryDirectory() as tmp:
            saved = (mod.post_json, hf.DATA, os.environ.get('RELIEFWEB_APPNAME'), mod.time.sleep)
            mod.post_json, hf.DATA, mod.time.sleep = post, tmp, (lambda s: None)
            os.environ['RELIEFWEB_APPNAME'] = 'test-app'
            try:
                mod.main()
            finally:
                mod.post_json, hf.DATA, mod.time.sleep = saved[0], saved[1], saved[3]
                if saved[2] is None:
                    os.environ.pop('RELIEFWEB_APPNAME', None)
                else:
                    os.environ['RELIEFWEB_APPNAME'] = saved[2]
            self.assertEqual(calls, [mod.BASE, mod.REPORTS])                     # exactly two calls per run
            with open(os.path.join(tmp, 'reports.json'), encoding='utf-8') as f:
                env = json.load(f)
            self.assertEqual((env['count'], len(env['reports']), env['window_hours'], env['truncated']), (5, 6, 72, False))
            self.assertTrue(os.path.exists(os.path.join(tmp, 'disasters.json')))


class NNDSSTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_cdc_nndss')
        rows = load_json('nndss_week.json')
        items, table = mod.decode(rows, '2026', 41, NOW)
        self.assertTrue(table)
        self.assertTrue(all(i['tags'] == ['new-52-week-high'] for i in items))
        self.assertTrue(all('chronic' not in i['title'].lower() for i in items))
        self.assertTrue(all(i['admin1'] or i['country_code'] for i in items))
        self.assertFalse(any(i['area'] in ('U.S. Residents', 'New England') for i in items))
        synthetic = [{'states': 'Michigan', 'label': 'Measles, Confirmed', 'm1': '12', 'm2': '3', 'm3': '40', 'm4': '2',
                      'geocode': {'type': 'Point', 'coordinates': [-84.55, 42.73]}},
                     {'states': 'New England', 'label': 'Measles, Confirmed', 'm1': '12', 'm2': '3'},
                     {'states': 'Ohio', 'label': 'Hepatitis C, chronic, Probable', 'm1': '99', 'm2': '1'}]
        items, _ = mod.decode(synthetic, '2026', 41, NOW)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]['pathogen'], items[0]['severity_label'], items[0]['admin1_code'], items[0]['lat']), ('measles', 'MODERATE', 'MI', 42.73))


class NWSSTests(unittest.TestCase):
    def test_summarize_and_events(self):
        mod = importlib.import_module('fetch_cdc_nwss')
        rows = load_json('nwss_measles.json')
        per_site, by_state = mod.summarize(rows)
        self.assertTrue(per_site)
        self.assertTrue(any(s['detect14'] for s in per_site))
        evs = mod.to_events('measles', per_site, by_state, NOW)
        self.assertTrue(evs)
        self.assertTrue(all(e['severity_label'] == 'MODERATE' and e['admin1_code'] for e in evs))
        self.assertFalse(any(r.get('source') == 'WastewaterSCAN' for r in rows))

    def test_trend(self):
        mod = importlib.import_module('fetch_cdc_nwss')
        base = datetime(2026, 10, 1, tzinfo=timezone.utc)
        rows = []
        for d in range(0, 21, 3):
            conc = 1000 if d < 14 else 10000           # ten-fold jump in the last week
            rows.append({'site': 'A', 'state_territory': 'mi', 'source': 'State_Territory', 'county_fips': '26081', 'counties_served': 'Kent',
                         'population_served': '100000', 'sample_collect_date': (base + timedelta(days=d)).strftime('%Y-%m-%d'),
                         'pcr_target': 'sars-cov-2', 'pcr_target_avg_conc': str(conc), 'pcr_target_detect': 'yes'})
        per_site, by_state = mod.summarize(rows)
        self.assertEqual(per_site[0]['trend'], 'rising')
        self.assertEqual(by_state['MI']['rising'], 1)


class ExtractTests(unittest.TestCase):
    def test_merge_rules(self):
        mod = importlib.import_module('build_events')
        who = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Ebola - DRC', updated=NOW - timedelta(days=2),
                          pathogen='ebola', country_code='CD', severity=events.SEVERE, source_id='don1')
        news_corr = events.make(source='GDELT', source_tier='news', kind='news', title='Ebola spreads in Congo', updated=NOW - timedelta(days=1),
                                pathogen='ebola', country_code='CD', lat=None, lng=None, geo_precision='none', source_id='n1')
        news_alone = events.make(source='GDELT', source_tier='news', kind='news', title='Measles case in Peru', updated=NOW,
                                 pathogen='measles', country_code='PE', lat=None, lng=None, geo_precision='none', source_id='n2')
        old = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Old cholera DON', updated=NOW - timedelta(days=200),
                          pathogen='cholera', country_code='YE', source_id='don0')
        # a State Department advisory is in force whatever the date it was issued: never cut by the 45-day window
        state = events.make(source='US State Department', source_tier='official', kind='advisory', title='Yemen - Level 4: Do Not Travel',
                            updated=NOW - timedelta(days=200), pathogen='cholera', country_code='YE', severity=events.SEVERE, source_id='sd1')
        merged = mod.merge([who, news_corr, news_alone, old, state], NOW)
        by_id = {e['id']: e for e in merged}
        self.assertNotIn(old['id'], by_id)
        self.assertEqual(by_id[state['id']]['updated'], state['updated'])
        self.assertEqual(by_id[state['id']]['cluster'], events.dedupe_key(state))              # its own week
        yemen_news = events.make(source='GDELT', source_tier='news', kind='news', title='Cholera cases rise in Yemen', updated=NOW,
                                 pathogen='cholera', country_code='YE', lat=None, lng=None, geo_precision='none', source_id='n3')
        self.assertEqual(next(e for e in mod.merge([state, yemen_news], NOW) if e['source'] == 'GDELT')['corroboration'], 0)
        self.assertEqual(by_id[news_corr['id']]['corroboration'], 1)
        self.assertEqual(by_id[news_corr['id']]['severity_label'], 'MINOR')
        self.assertIsNotNone(by_id[news_corr['id']]['lat'])
        self.assertEqual(by_id[news_alone['id']]['corroboration'], 0)
        self.assertIsNone(by_id[news_alone['id']]['lat'])
        self.assertEqual(merged[0]['id'], who['id'])                 # SEVERE first
        self.assertTrue(all('cluster' in e for e in merged))


if __name__ == '__main__':
    unittest.main()


class AdvisoryCorroborationTests(unittest.TestCase):
    def test_advisories_corroborate_from_their_own_date(self):
        """EVIDENCE.md defect 12 (2026-11-25): undated, State advisories were stamped with the run time and corroborated news
        for as long as they were carried (Ebola in Uganda and South Sudan). Now an advisory counts within 21 days of the date
        it was issued, and an undated item never corroborates. Advisories from tests/fixtures/state_advisories.xml."""
        mod = importlib.import_module('build_events')
        _, items = importlib.import_module('fetch_state').decode(ET.parse(fixture('state_advisories.xml')).getroot())
        ke = next(i for i in items if i['country_code'] == 'KE')
        self.assertEqual(ke['updated'], '2026-10-19T00:00:00Z')

        def news(day, sid):
            return events.make(source='GDELT', source_tier='news', kind='news', title=f'{ke["pathogen_name"]} cases in Kenya', updated=day,
                               pathogen=ke['pathogen'], country_code='KE', lat=None, lng=None, geo_precision='none', source_id=sid)
        near, late = news(datetime(2026, 10, 25, tzinfo=timezone.utc), 'k1'), news(datetime(2026, 11, 20, tzinfo=timezone.utc), 'k2')
        ref = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        out = {e['id']: e for e in mod.merge([dict(ke), dict(near), dict(late)], ref)}
        self.assertEqual((out[near['id']]['corroboration'], out[late['id']]['corroboration']), (1, 0))    # 6 days vs 32 days after it
        self.assertIn(ke['id'], out)                                           # still on the map: in force whatever its age
        undated = dict(ke, updated=None)
        out = {e['id']: e for e in mod.merge([undated, dict(near)], ref)}
        self.assertEqual(out[near['id']]['corroboration'], 0)                  # undated: never corroborates


class CorroborationWindowTests(unittest.TestCase):
    def test_each_source_counts_only_within_21_days_of_the_item(self):
        """2026-12-04: a WHO notice 40 days before an HDX entry and a headline corroborated neither (before, the HDX entry's
        own date made the pair "recent", so WHO counted too: HDX 1, WHO 1, the headline 2)."""
        mod = importlib.import_module('build_events')
        ref = datetime(2026, 11, 20, tzinfo=timezone.utc)
        who = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Cholera - Sudan', updated=ref - timedelta(days=40),
                          pathogen='cholera', country_code='SD', source_id='d1')
        hdx = events.make(source='HDX', source_tier='aggregator', kind='surveillance', title='Sudan cholera data', updated=ref,
                          pathogen='cholera', country_code='SD', source_id='h1')
        news = events.make(source='GDELT', source_tier='news', kind='news', title='Cholera in Sudan', updated=ref, pathogen='cholera',
                           country_code='SD', lat=None, lng=None, geo_precision='none', source_id='n1')
        out = {e['source']: e['corroboration'] for e in mod.merge([who, hdx, news], ref)}
        self.assertEqual(out, {'WHO DON': 0, 'HDX': 0, 'GDELT': 1})
        old = events.make(source='GDELT', source_tier='news', kind='news', title='Cholera in Sudan', updated=ref - timedelta(days=35),
                          pathogen='cholera', country_code='SD', lat=None, lng=None, geo_precision='none', source_id='n0')
        out = {e['id']: e['corroboration'] for e in mod.merge([dict(who), dict(hdx), old], ref)}
        self.assertEqual(out[old['id']], 1)                                     # WHO 5 days before it; HDX 35 days after it


# The keys the PULSE iPhone app reads from each event, and the values its lenient enums know.
APP_KEYS = ('id', 'kind', 'pathogen', 'pathogen_name', 'pathogen_class', 'severity', 'severity_label', 'source', 'source_tier', 'title',
            'headline', 'body', 'instruction', 'area', 'country_code', 'countries', 'admin1', 'admin1_code', 'lat', 'lng', 'geo_precision',
            'geo_radius_km', 'region', 'cases', 'deaths', 'cases_quote', 'onset', 'updated', 'expires', 'url', 'facts', 'credit',
            'licence', 'tags', 'corroboration', 'cluster')
ENVELOPE_KEYS = ('generated_at', 'upstream', 'credit', 'licence', 'count', 'window_days', 'mapped', 'by_source', 'by_tier',
                 'by_severity', 'feeds', 'missing', 'items')


def reliefweb_report_events(created):
    """The SYNTHETIC reports fixture decoded, every report re-dated to `created` (so it sits inside the merge's window)."""
    payload = load_json('reliefweb_reports.json')
    for d in payload['data']:
        d['fields']['date']['created'] = hf.iso(created)
    return importlib.import_module('fetch_reliefweb').decode_reports(payload)[1]


class ReliefWebMergeTests(unittest.TestCase):
    def test_reports_are_events_and_corroborate_from_their_own_date(self):
        mod = importlib.import_module('build_events')
        reports = reliefweb_report_events(NOW - timedelta(days=1))
        who = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Ebola - Uganda', updated=NOW - timedelta(days=3),
                          pathogen='ebola', country_code='UG', severity=events.SEVERE, source_id='don-ug')

        def news(title, pathogen, cc, when, sid):
            return events.make(source='GDELT', source_tier='news', kind='news', title=title, updated=when, pathogen=pathogen,
                               country_code=cc, lat=None, lng=None, geo_precision='none', source_id=sid)
        ebola = news('Ebola cases rise in Uganda', 'ebola', 'UG', NOW, 'n-ug')
        cholera = news('Cholera spreads in Sudan', 'cholera', 'SD', NOW, 'n-sd')
        late = news('Cholera spreads in Sudan again', 'cholera', 'SD', NOW + timedelta(days=30), 'n-sd2')
        out = {e['id']: e for e in mod.merge([who, ebola, cholera, late] + reports, NOW)}
        rw = [e for e in out.values() if e['source'] == 'ReliefWeb']
        self.assertEqual(len(rw), 5)
        self.assertTrue(all(e['source_tier'] == 'aggregator' and e['report']['sources'] for e in rw))   # originating organisations kept
        self.assertEqual(out[who['id']]['corroboration'], 0)          # WHO's own report on ReliefWeb is not a second source for WHO
        self.assertEqual(out[ebola['id']]['corroboration'], 1)        # WHO DON and WHO-via-ReliefWeb are one source
        self.assertEqual((out[cholera['id']]['corroboration'], out[cholera['id']]['severity_label']), (1, 'MINOR'))   # UNICEF/OCHA report
        self.assertIsNotNone(out[cholera['id']]['lat'])
        self.assertEqual(out[late['id']]['corroboration'], 0)         # 31 days after the report: outside 21 days
        sd = next(e for e in rw if e['country_code'] == 'SD')
        self.assertEqual((sd['corroboration'], sd['updated']), (0, hf.iso(NOW - timedelta(days=1))))   # news never corroborates

    def test_the_app_fields_are_unchanged(self):
        """Adding ReliefWeb reports adds events and fields; it never removes or renames a field the iPhone app reads, and an
        existing event changes only in what corroboration decides, and only on a (pathogen, country) the reports name."""
        mod = importlib.import_module('build_events')
        base = importlib.import_module('fetch_who').decode(load_json('who_don.json'))
        base += importlib.import_module('fetch_state').decode(ET.parse(fixture('state_advisories.xml')).getroot())[1]
        with open(fixture('paho_alerts.html'), encoding='utf-8') as f:
            base += importlib.import_module('fetch_paho').decode(f.read())
        base += importlib.import_module('fetch_hdx').decode(load_json('hdx_search.json')['result']['results'], NOW - timedelta(days=3650))
        arts = load_json('gdelt_articles.json')['articles']
        for a in arts:
            a['_q'] = ['outbreak-theme']
        base += importlib.import_module('fetch_gdelt').decode(arts, NOW)[0]
        base += importlib.import_module('fetch_ecdc').decode(ET.parse(fixture('ecdc_cdtr.xml')).getroot())
        reports = reliefweb_report_events(NOW - timedelta(days=2))
        without = {e['id']: e for e in mod.merge(json.loads(json.dumps(base)), NOW)}
        with_rw = {e['id']: e for e in mod.merge(json.loads(json.dumps(base + reports)), NOW)}
        self.assertTrue(len(without) >= 15 and set(without) < set(with_rw))
        named = {(e['pathogen'], e['country_code']) for e in reports}
        by_corroboration = {'corroboration', 'severity', 'severity_label', 'lat', 'lng', 'geo_precision', 'geo_radius_km', 'area', 'tags'}
        for i, old in without.items():
            new = with_rw[i]
            self.assertEqual(set(new), set(old), old['title'])
            changed = {k for k in old if old[k] != new[k]}
            if (old['pathogen'], old.get('country_code')) in named:
                self.assertLessEqual(changed, by_corroboration if old['source_tier'] == 'news' else {'corroboration'}, old['title'])
            else:
                self.assertEqual(changed, set(), old['title'])
        for e in with_rw.values():                                   # every event, old and new, still decodes in the app
            self.assertLessEqual(set(APP_KEYS), set(e), e['title'])
            self.assertIn(e['kind'], ('outbreak', 'alert', 'advisory', 'recall', 'surveillance', 'news'))
            self.assertIn(e['source_tier'], ('official', 'aggregator', 'news'))
            self.assertIn(e['geo_precision'], ('point', 'admin1', 'country', 'none'))
            self.assertIn(e['pathogen_class'], ('viral', 'bacterial', 'vectorBorne', 'foodborne', 'zoonotic', 'fungal', 'unknown'))
            self.assertTrue(isinstance(e['severity'], int) and 0 <= e['severity'] <= 4 and isinstance(e['corroboration'], int))
            self.assertTrue(all(isinstance(c, str) for c in e['countries']) and all(isinstance(t, str) for t in e['tags']))
            self.assertTrue(all(len(f) == 2 and all(isinstance(x, str) for x in f) for f in e['facts']), e['facts'])
            for k in ('title', 'source', 'id', 'pathogen', 'pathogen_name', 'region'):
                self.assertIsInstance(e[k], str)

    def test_events_file_keeps_its_envelope(self):
        mod = importlib.import_module('build_events')
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'extract', 'data'))
            os.makedirs(os.path.join(tmp, 'reliefweb', 'data'))
            reports = reliefweb_report_events(hf.now() - timedelta(hours=5))
            with open(os.path.join(tmp, 'reliefweb', 'data', 'reports.json'), 'w', encoding='utf-8') as f:
                json.dump(hf.envelope(reports, upstream='u', credit='c', licence='l'), f)
            cwd, data = os.getcwd(), hf.DATA
            os.chdir(os.path.join(tmp, 'extract'))
            hf.DATA = os.path.join(tmp, 'extract', 'data')
            try:
                mod.main()
            finally:
                os.chdir(cwd)
                hf.DATA = data
            with open(os.path.join(tmp, 'extract', 'data', 'events.json'), encoding='utf-8') as f:
                env = json.load(f)
        self.assertEqual(tuple(env), ENVELOPE_KEYS)
        self.assertEqual((env['by_source'], env['count']), ({'ReliefWeb': 5}, 5))
        self.assertEqual(env['feeds'][0]['feed'] + '/' + env['feeds'][0]['file'], 'reliefweb/reports.json')
        self.assertIn('reliefweb/disasters.json', env['missing'])


class StateDeptCodeTests(unittest.TestCase):
    def test_fips_tag_is_not_iso(self):
        mod = importlib.import_module('fetch_state')
        import html as _html
        desc = _html.escape('Exercise increased caution<p>in <b>China</b> due to <b>health</b> risks.</p>')   # the feed escapes its HTML
        rss = ('<rss><channel><item><title>China - Level 2: Exercise Increased Caution</title><link>https://x/china</link>'
               f'<description>{desc}</description>'
               '<category domain="Threat-Level">Level 2: Exercise Increased Caution</category>'
               '<category domain="Country-Tag">CH</category><guid>https://x/china</guid></item></channel></rss>')
        advisories, items = mod.decode(ET.fromstring(rss))
        self.assertEqual(advisories[0]['iso2'], 'CN')                   # CH is FIPS for China, not Switzerland
        self.assertEqual(items[0]['country_code'], 'CN')
        self.assertEqual(geocode.country_from_fips('SZ')['iso2'], 'CH')  # and FIPS SZ is Switzerland


class RadiusAndDatesTests(unittest.TestCase):
    def test_radius(self):
        ev = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Ebola - DRC', updated=NOW, pathogen='ebola', country_code='CD', source_id='r1')
        self.assertGreater(ev['geo_radius_km'], 800)
        mi = events.make(source='CDC NWSS', source_tier='official', kind='surveillance', title='x', updated=NOW, pathogen='measles',
                         country_code='US', admin1='Michigan', admin1_code='MI', source_id='r2')
        self.assertTrue(100 < mi['geo_radius_km'] < 500)
        pt = events.make(source='CDC NNDSS', source_tier='official', kind='surveillance', title='x', updated=NOW, pathogen='measles',
                         lat=42.7, lng=-84.5, source_id='r3')
        self.assertEqual(pt['geo_radius_km'], 0.0)

    def test_mmwr_week_end(self):
        mod = importlib.import_module('fetch_cdc_nndss')
        self.assertEqual(mod.mmwr_week_end('2026', 41).strftime('%Y-%m-%d %a'), '2026-10-17 Sat')   # 2026 week 1 ends 10 Jan
        self.assertEqual(mod.mmwr_week_end('2026', 1).strftime('%Y-%m-%d %a'), '2026-01-10 Sat')


class GazetteerTests(unittest.TestCase):
    def test_find_places(self):
        gazetteer = importlib.import_module('gazetteer')
        hits = gazetteer.find_places('Ebola cases rise in Bunia and Goma', 'CD')
        self.assertEqual([h['name'] for h in hits], ['Bunia', 'Goma'])
        self.assertEqual(gazetteer.find_places('Mobile phone app tracks outbreaks'), [])          # stop-word without a hint
        lansing = gazetteer.find_places('Measles outbreak in Lansing schools', 'US')[0]
        self.assertEqual((lansing['country'], lansing['admin1']), ('US', 'MI'))
        self.assertEqual(gazetteer.city('Nairobi')['country'], 'KE')


class GoogleNewsTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_gnews')
        root = ET.parse(fixture('gnews_measles.xml')).getroot()
        rows = []
        for it in hf.rss_items(root):
            outlet = it['extra'].get('source') or ''
            rows.append({'title': mod.clean_title(it['title'], outlet), 'url': it['link'], 'domain': outlet, 'seendate': it['pubDate'], '_q': ['measles outbreak']})
        evs, out = mod.decode(rows, NOW)
        self.assertEqual(len(out), 12)
        self.assertTrue(all(not r['title'].endswith(' - ' + (r['domain'] or '')) for r in out))
        self.assertTrue(evs and all(e['source'] == 'Google News' and e['pathogen'] == 'measles' and e['lat'] is None for e in evs))


class CuratorTests(unittest.TestCase):
    def fake_call(self, batch):
        arr = []
        for h in batch:
            t = h['title'].lower()
            if 'opinion' in t:
                arr.append({'i': h['i'], 'outbreak': False})
            elif 'pennsylvania' in t:
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'measles', 'country': 'US', 'place': 'Pennsylvania', 'cases': 1317, 'deaths': 5, 'quote': '1,317 Measles Cases, 5 Deaths'})
            elif 'bunia' in t:
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'ebola', 'country': 'CD', 'place': 'Bunia', 'cases': 12, 'deaths': None, 'quote': '12 new cases'})
            elif 'washington, d.c.' in t:
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'measles', 'country': 'US', 'place': 'Washington, D.C.', 'cases': None, 'deaths': None, 'quote': None})
            elif 'washington resident' in t:
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'h5n1', 'country': 'US', 'place': 'Washington', 'cases': None, 'deaths': 1, 'quote': 'resident dies'})
            elif 'chippewa' in t:        # Haiku's real answer on 2026-11-02: the county with its state
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'measles', 'country': 'US', 'place': 'Chippewa County, Wisconsin', 'cases': 33, 'deaths': None, 'quote': 'Cases Reach 33'})
            elif 'stanislaus' in t:      # and the county alone, the state only in the headline
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'mpox', 'country': 'US', 'place': 'Stanislaus County', 'cases': None, 'deaths': None, 'quote': None})
            elif 'lebanon, ohio' in t:   # the headline rules read Lebanon; the curator says where the cases are
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': 'measles', 'country': 'US', 'place': None, 'cases': None, 'deaths': None, 'quote': None})
            else:
                arr.append({'i': h['i'], 'outbreak': True, 'pathogen': None, 'country': None, 'place': None, 'cases': None, 'deaths': None, 'quote': None})
        return arr, {'input_tokens': 10, 'output_tokens': 10}

    def test_curator_country_wins(self):
        """2026-11-25: the curator's country replaces the one the headline rules read; without one, the rules' list stays."""
        llm = importlib.import_module('llm_extract'); be = importlib.import_module('build_events')
        saved = llm.CACHE_FILE
        try:
            llm.CACHE_FILE = os.path.join(tempfile.mkdtemp(), 'llm_cache.json')
            mk = lambda title, sid: events.make(source='GDELT', source_tier='news', kind='news', title=title, updated=NOW, pathogen='measles',
                                                country_code=(geocode.news_countries(title) or [{'iso2': None}])[0]['iso2'],
                                                countries=[c['iso2'] for c in geocode.news_countries(title)], lat=None, lng=None,
                                                geo_precision='none', source_id=sid)
            oh = mk('Measles case confirmed in Lebanon, Ohio school district', 'g1')
            ng = mk('Measles outbreak spreads in Nigeria and Niger', 'g2')
            self.assertEqual((oh['countries'], ng['countries']), (['LB'], ['NG', 'NE']))
            items = be.enrich_news([oh, ng], NOW, call=self.fake_call)
            oh, ng = items
            self.assertEqual((oh['country_code'], oh['countries'], oh['area']), ('US', ['US'], 'United States'))
            self.assertEqual((ng['country_code'], ng['countries']), ('NG', ['NG', 'NE']))      # the curator gave none: unchanged
        finally:
            llm.CACHE_FILE = saved

    def test_enrich_and_merge(self):
        import os, tempfile
        llm = importlib.import_module('llm_extract'); be = importlib.import_module('build_events')
        tmp = tempfile.mkdtemp(); llm.CACHE_FILE = os.path.join(tmp, 'llm_cache.json')
        who = events.make(source='WHO DON', source_tier='official', kind='outbreak', title='Ebola - DRC', updated=NOW - timedelta(days=1),
                          pathogen='ebola', country_code='CD', severity=events.SEVERE, source_id='w1',
                          body='Cases were reported from Bunia health zone in Ituri province.')
        news = events.make(source='GDELT', source_tier='news', kind='news', title='Unknown illness: 12 new cases in Bunia', updated=NOW,
                           pathogen='unknown', lat=None, lng=None, geo_precision='none', source_id='n1')
        opinion = events.make(source='GDELT', source_tier='news', kind='news', title='Opinion: measles and the politics of fear', updated=NOW,
                              pathogen='measles', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n2')
        nndss = events.make(source='CDC NNDSS', source_tier='official', kind='surveillance', title='Measles - Pennsylvania', updated=NOW,
                            pathogen='measles', country_code='US', admin1='Pennsylvania', admin1_code='PA', source_id='s1')
        pa_news = events.make(source='Google News', source_tier='news', kind='news', title='Pennsylvania Reports 1,317 Measles Cases, 5 Deaths', updated=NOW,
                              pathogen='measles', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n3')
        # 2026-11-02: a place that is both a state and a city is the state; a county resolves through the state in the headline
        cdc = events.make(source='CDC', source_tier='official', kind='surveillance', title='H5N1 - United States', updated=NOW,
                          pathogen='h5n1', country_code='US', source_id='c1')
        wa_news = events.make(source='Google News', source_tier='news', kind='news', title='Washington resident dies in first U.S. bird flu fatality of 2026',
                              updated=NOW, pathogen='h5n1', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n4')
        dc_news = events.make(source='Google News', source_tier='news', kind='news', title='Washington, D.C. confirms a measles case at a school',
                              updated=NOW, pathogen='measles', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n5')
        wi_news = events.make(source='Google News', source_tier='news', kind='news', title='Chippewa County Measles Cases Reach 33 as Wisconsin Confirms Local Spread',
                              updated=NOW, pathogen='measles', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n6')
        ca_news = events.make(source='Google News', source_tier='news', kind='news', title='California: Clade 1 mpox cases reported in Stanislaus County',
                              updated=NOW, pathogen='mpox', country_code='US', lat=None, lng=None, geo_precision='none', source_id='n7')
        items = be.enrich_news([who, news, opinion, nndss, pa_news, cdc, wa_news, dc_news, wi_news, ca_news], NOW, call=self.fake_call)
        self.assertEqual(len(items), 9)                                   # the opinion piece is dropped
        by_title = lambda rows, start: next(e for e in rows if e['title'].startswith(start))
        pa = by_title(items, 'Pennsylvania')
        self.assertEqual((pa['admin1_code'], pa['cases'], pa['deaths']), ('PA', 1317, 5))
        wa = by_title(items, 'Washington resident')
        self.assertEqual(wa['admin1_code'], 'WA')                         # the state, not the capital
        self.assertNotIn('_city', wa)
        self.assertEqual(by_title(items, 'Washington, D.C.')['admin1_code'], 'DC')
        wi = by_title(items, 'Chippewa')
        self.assertEqual((wi['admin1_code'], wi['_county']['fips'], wi['cases']), ('WI', '55017', 33))
        ca = by_title(items, 'California: Clade')
        self.assertEqual((ca['admin1_code'], ca['_county']['fips']), ('CA', '06099'))
        n = next(e for e in items if e['source'] == 'GDELT')
        self.assertEqual((n['pathogen'], n['country_code'], n['cases']), ('ebola', 'CD', 12))
        self.assertIn('llm-extracted', n['tags'])
        items = be.upgrade_official_places(items)
        w = next(e for e in items if e['source'] == 'WHO DON')
        self.assertEqual((w['geo_precision'], w['geo_radius_km']), ('point', 15.0))      # DON placed at Bunia from its text
        merged = be.merge(items, NOW)
        n = next(e for e in merged if e['source'] == 'GDELT')
        self.assertEqual(n['corroboration'], 1)
        self.assertEqual(n['geo_precision'], 'point')                     # corroborated news lands on the stated city
        self.assertTrue(all('_city' not in e and '_state' not in e and '_county' not in e for e in merged))
        self.assertAlmostEqual(n['lat'], 1.559, places=2)
        pa = by_title(merged, 'Pennsylvania')
        self.assertEqual(pa['geo_precision'], 'admin1')                   # state named by the curator, corroborated by NNDSS
        self.assertTrue(100 < pa['geo_radius_km'] < 500)
        self.assertNotIn('_city', n)
        wa = by_title(merged, 'Washington resident')                      # corroborated by CDC: Washington State's centroid, not 38.9 N
        self.assertEqual((wa['geo_precision'], wa['admin1_code']), ('admin1', 'WA'))
        self.assertAlmostEqual(wa['lat'], 47.29, places=1)
        dc = by_title(merged, 'Washington, D.C.')
        self.assertEqual((dc['geo_precision'], dc['admin1_code']), ('admin1', 'DC'))
        self.assertAlmostEqual(dc['lat'], 38.91, places=1)
        wi = by_title(merged, 'Chippewa')                                 # county centroid with the county's own radius
        self.assertEqual((wi['geo_precision'], wi['geo_radius_km'], wi['area']), ('point', 26.0, 'Chippewa County, Wisconsin'))
        self.assertAlmostEqual(wi['lat'], 45.07, places=1)
        # second call hits the cache: no model call needed
        r2 = llm.enrich(['Unknown illness: 12 new cases in Bunia'], call=lambda b: (_ for _ in ()).throw(AssertionError('should be cached')))
        self.assertEqual(r2['Unknown illness: 12 new cases in Bunia']['pathogen'], 'ebola')


# ── 2026-10-30: the HealthMap delta (PLAN §11) ─────────────────────────────────

class WAHISTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_wahis')
        lst = load_json('wahis_list.json')['list']
        rep = load_json('wahis_report.json')                       # Germany, HPAI in poultry, immediate notification
        reports = {str(rep['report']['reportId']): mod.compact(rep)}
        germany = dict(lst[0])
        germany.update(reportId=rep['report']['reportId'], eventId=rep['event']['eventId'], country='Germany', reportType='IN',
                       reportNumber=0, disease=rep['event']['disease']['name'], submissionDate=rep['report']['reportedOn'])
        evs = mod.decode([germany] + lst, reports, datetime(2026, 10, 30, 12, tzinfo=timezone.utc))
        self.assertTrue(evs and all('animal' in e['tags'] and e['source'] == 'WOAH WAHIS' and e['cases'] is None for e in evs))
        self.assertFalse(any(re.search(r'lumpy|swine|typhoid', e['title'], re.I) for e in evs))     # animal-only diseases and fowl typhoid stay out
        de = [e for e in evs if e['country_code'] == 'DE'][0]
        self.assertEqual((de['pathogen'], de['severity_label']), ('h5n1', 'MINOR'))
        # two farms ~190 km apart: the point is their midpoint, the ring covers both, so the precision drops to admin1
        self.assertEqual(de['geo_precision'], 'point' if de['geo_radius_km'] <= 60 else 'admin1')
        self.assertTrue(53.0 < de['lat'] < 55.0 and de['geo_radius_km'] >= 10)
        self.assertTrue('Immediate notification' in de['headline'] and 'poultry' in de['title'] and '2 outbreaks' in de['headline'])
        self.assertTrue(any(e['pathogen'] == 'screwworm' and e['country_code'] == 'US' for e in evs))
        self.assertTrue(any(e['pathogen'] == 'west_nile' and e['country_code'] == 'BE' for e in evs))
        self.assertTrue(any(e['pathogen'] == 'anthrax' and e['country_code'] == 'GR' for e in evs))
        lv = [e for e in evs if e['country_code'] == 'LV' and e['pathogen'] == 'h5n1']
        self.assertTrue(lv and all(e['geo_precision'] == 'country' for e in lv))     # no detail cached yet → country centroid
        ceuta = dict(lst[0], reportId=999001, eventId=999001, country='Ceuta', disease='Rabies virus (Inf. with)', reportType='IN',
                     submissionDate='2026-10-29T10:00:00Z')
        ce = mod.decode([ceuta], {}, datetime(2026, 10, 30, 12, tzinfo=timezone.utc))[0]
        self.assertEqual((ce['country_code'], ce['geo_precision'], ce['pathogen']), ('ES', 'point', 'rabies'))
        self.assertTrue(35 < ce['lat'] < 36 and -6 < ce['lng'] < -5 and 'Ceuta' in ce['title'])
        self.assertIsNone(mod.pathogen_for('Fowl typhoid'))
        self.assertIsNone(mod.pathogen_for('African swine fever virus (Inf. with)'))
        self.assertEqual(mod.pathogen_for('Influenza A viruses of high pathogenicity (Inf. with) (non-poultry including wild birds) (2017-)')['slug'], 'h5n1')

    def test_time_budget(self):
        """A slow API: once the budget is spent no detail is fetched, events still publish at country precision, the cache is saved."""
        mod = importlib.import_module('fetch_wahis')
        lst = load_json('wahis_list.json')['list']
        rep = load_json('wahis_report.json')
        calls = []

        def fake_get_json(url, **kw):
            calls.append(url)
            return rep
        names = ('fetch_list', 'get_json', 'DATA', 'TIME_BUDGET_S', 'MAX_REPORT_FETCHES', 'SPACING_S', 'now')
        saved = {n: getattr(mod, n) for n in names}
        saved_hf_data = hf.DATA
        try:
            with tempfile.TemporaryDirectory() as tmp:
                mod.fetch_list = lambda ref: lst
                mod.get_json = fake_get_json
                mod.DATA = hf.DATA = tmp
                mod.SPACING_S = 0
                mod.now = lambda: datetime(2026, 10, 30, 12, tzinfo=timezone.utc)
                mod.TIME_BUDGET_S = -1                                   # budget already spent
                mod.main()
                self.assertEqual(calls, [])
                with open(os.path.join(tmp, 'events.json'), encoding='utf-8') as f:
                    out = json.load(f)
                self.assertTrue(out['items'] and all(e['geo_precision'] == 'country' for e in out['items']))
                self.assertEqual((out['details_fetched'], out['details_cached']), (0, 0))
                self.assertTrue(os.path.exists(os.path.join(tmp, 'reports.json')))
                mod.TIME_BUDGET_S = 600
                mod.MAX_REPORT_FETCHES = 2                                 # budget open: the count cap applies
                mod.main()
                self.assertEqual(len(calls), 2)
                with open(os.path.join(tmp, 'events.json'), encoding='utf-8') as f:
                    out = json.load(f)
                self.assertEqual((out['details_fetched'], out['details_cached']), (2, 2))
        finally:
            for n, v in saved.items():
                setattr(mod, n, v)
            hf.DATA = saved_hf_data


class APHISTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_aphis')
        ref = datetime(2026, 10, 28, tzinfo=timezone.utc)
        with open(fixture('aphis_wild_birds.csv'), encoding='utf-8') as f:
            wild = mod.decode('wild_birds', mod.rows_of(f.read()), ref)
        self.assertGreater(len(wild), 20)
        self.assertTrue(all(e['pathogen'] == 'h5n1' and e['country_code'] == 'US' and 'wild-bird' in e['tags'] and e['cases'] is None for e in wild))
        pts = [e for e in wild if e['geo_precision'] == 'point']
        self.assertGreater(len(pts) / len(wild), 0.9)                 # nearly every county resolves in the Census gazetteer
        self.assertTrue(all(e['geo_radius_km'] and e['geo_radius_km'] > 0 and e['admin1_code'] for e in pts))
        self.assertTrue(all(int(e['facts'][0][1]) >= 1 for e in wild))
        with open(fixture('aphis_mammals.csv'), encoding='utf-8') as f:
            rows = mod.rows_of(f.read())
        mam = mod.decode('mammals', rows, ref)
        self.assertTrue(mam and all('mammal' in e['tags'] and e['title'].startswith('HPAI in mammals: ') for e in mam))
        self.assertEqual(mod.decode('mammals', rows, datetime(2027, 6, 1, tzinfo=timezone.utc)), [])     # nothing in the window


class WHISPersTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_whispers')
        res = load_json('whispers_events.json')['results']
        evs = mod.decode(res, datetime(2026, 10, 30, tzinfo=timezone.utc))
        ids = {e['url'].rsplit('/', 1)[1] for e in evs}
        self.assertIn('205473', ids)            # HPAI suspect, Calumet County WI
        self.assertIn('205497', ids)            # 409 coots and teal, diagnosis pending → undiagnosed die-off
        self.assertNotIn('205304', ids)         # duck plague: wildlife-only (and older than the window)
        self.assertNotIn('15312', ids)          # no start date
        self.assertNotIn('205437', ids)         # West Nile on 19 Aug: outside 45 days of 30 Oct
        hp = [e for e in evs if e['url'].endswith('/205473')][0]
        self.assertEqual((hp['pathogen'], hp['severity_label'], hp['geo_precision'], hp['source']), ('h5n1', 'MINOR', 'point', 'USGS WHISPers'))
        self.assertTrue('suspect' in hp['tags'] and 'Calumet County' in hp['area'] and hp['geo_radius_km'] > 0 and hp['cases'] is None)
        die = [e for e in evs if e['url'].endswith('/205497')][0]
        self.assertEqual(die['pathogen'], 'unknown')
        self.assertTrue('undiagnosed' in die['tags'] and die['severity_label'] == 'INFO' and die['title'].startswith('Wildlife die-off'))
        self.assertIn(die['geo_precision'], ('point', 'admin1'))
        wnv = [e for e in mod.decode(res, datetime(2026, 9, 20, tzinfo=timezone.utc)) if e['pathogen'] == 'west_nile']
        self.assertTrue(wnv and wnv[0]['country_code'] == 'US')


class PAHOTests(unittest.TestCase):
    def test_decode(self):
        mod = importlib.import_module('fetch_paho')
        with open(fixture('paho_alerts.html'), encoding='utf-8') as f:
            evs = mod.decode(f.read())
        self.assertGreaterEqual(len(evs), 10)
        my = [e for e in evs if 'Myiasis' in e['title']][0]
        self.assertEqual((my['pathogen'], my['severity_label'], my['kind'], my['source']), ('screwworm', 'MODERATE', 'alert', 'PAHO'))
        self.assertTrue('regional' in my['tags'] and my['lat'] is None and my['updated'].startswith('2026-10-16'))
        eb = [e for e in evs if 'Bundibugyo' in e['title'] and e['country_code'] == 'CD']
        self.assertTrue(eb and eb[0]['pathogen'] == 'ebola' and eb[0]['lat'] is not None)
        self.assertTrue(all(e['body'] is None for e in evs))                     # no PAHO text is reproduced
        upd = [e for e in evs if e['facts'][0][1] == 'Epidemiological Update']
        self.assertTrue(upd and all(e['severity_label'] == 'MINOR' for e in upd))


class PAHOCountriesFromTextTests(unittest.TestCase):
    """2026-12-04 (PULSE Web defects note §5.2): a region-wide PAHO alert takes the countries its own page names, by exact
    name, in a sentence about cases. Fixtures: paho_yellow_fever_2025-03-26_list.html (the stored title, link and date of
    the yellow fever alert of 26 Mar 2025) and paho_document_synthetic.html, both SYNTHETIC (no PAHO page was fetched)."""

    def read(self, name):
        with open(fixture(name), encoding='utf-8') as f:
            return f.read()

    def test_exact_names_in_sentences_about_cases(self):
        mod = importlib.import_module('fetch_paho')
        text = mod.document_text(self.read('paho_document_synthetic.html'))
        self.assertNotIn('<', text)
        self.assertEqual(mod.countries_in_text(text), ['BO', 'BR', 'CO', 'EC', 'PE'])     # not Spain, New Mexico, US, Canada, Argentina
        self.assertEqual(mod.countries_in_text('Cases were reported in Dominica and the Dominican Republic.'), ['DM', 'DO'])
        self.assertEqual(mod.countries_in_text('Cases rose. Brazilian and Peruvian authorities met.'), [])

    def test_the_yellow_fever_alert_of_26_march_2025(self):
        mod = importlib.import_module('fetch_paho')
        page = self.read('paho_yellow_fever_2025-03-26_list.html')
        link = '/en/documents/epidemiological-alert-yellow-fever-americas-region-26-march-2025'
        self.assertEqual([l for l, _ in mod.regional_links(page)], [link])                 # "Measles in Mexico" names its country
        calls = []

        def get(url, timeout=None):
            calls.append(url)
            return self.read('paho_document_synthetic.html')
        docs, fetched, failed = mod.read_documents(get=get, sleep=lambda s: None, links=[link])
        self.assertEqual((calls, fetched, failed, docs[link]['countries'], docs[link]['status']),
                         (['https://www.paho.org' + link], 1, 0, ['BO', 'BR', 'CO', 'EC', 'PE'], 'ok'))
        self.assertEqual(mod.read_documents(get=no_call, sleep=lambda s: None, cache=docs, links=[link])[1:], (0, 0))  # read once
        before = mod.decode(page)
        after = mod.decode(page, named={link: docs[link]['countries']})
        self.assertEqual([e for e in after if 'countries-from-text' not in e['tags']], before)   # every list event as it was
        regional = [e for e in before if e['url'].endswith(link)]
        self.assertEqual((len(regional), regional[0]['country_code'], regional[0]['tags']), (1, None, ['americas', 'regional']))
        added = [e for e in after if 'countries-from-text' in e['tags']]
        self.assertEqual([e['country_code'] for e in added], ['BO', 'BR', 'CO', 'EC', 'PE'])
        self.assertTrue(all(e['pathogen'] == 'yellow_fever' and e['severity_label'] == 'MODERATE' and e['updated'] == '2025-03-26T23:32:35Z'
                            and e['tags'] == ['americas', 'countries-from-text'] and e['lat'] is not None and e['body'] is None for e in added))
        self.assertEqual(len({e['id'] for e in after}), len(after))

    def test_a_page_that_fails_is_tried_three_times_then_left_regional(self):
        mod = importlib.import_module('fetch_paho')
        link = '/en/documents/x'

        def refuse(url, timeout=None):
            raise hf.HFError('HTTP 403 for x', status=403)
        docs = {}
        for _ in range(4):
            docs, fetched, failed = mod.read_documents(get=refuse, sleep=lambda s: None, cache=docs, links=[link])
        self.assertEqual((docs[link]['status'], docs[link]['tries'], docs[link]['countries'], failed), ('failed', 3, [], 0))

    def test_main_reads_each_page_once_and_keeps_no_text(self):
        mod = importlib.import_module('fetch_paho')
        lst, doc = self.read('paho_yellow_fever_2025-03-26_list.html'), self.read('paho_document_synthetic.html')
        calls = []

        def get(url, timeout=None):
            calls.append(url)
            return lst if url == mod.URL else doc
        with tempfile.TemporaryDirectory() as tmp:
            saved = (mod.get_text, mod.DATA, hf.DATA, mod.SPACING_S)
            mod.get_text, mod.DATA, hf.DATA, mod.SPACING_S = get, tmp, tmp, 0
            try:
                mod.main()
                mod.main()
            finally:
                mod.get_text, mod.DATA, hf.DATA, mod.SPACING_S = saved
            with open(os.path.join(tmp, 'documents.json'), encoding='utf-8') as f:
                docs = json.load(f)
            with open(os.path.join(tmp, 'alerts.json'), encoding='utf-8') as f:
                alerts = json.load(f)
        self.assertEqual(len([c for c in calls if '/documents/' in c]), 1)                 # read once, then cached
        entry = docs['documents']['/en/documents/epidemiological-alert-yellow-fever-americas-region-26-march-2025']
        self.assertEqual((entry['countries'], entry['status']), (['BO', 'BR', 'CO', 'EC', 'PE'], 'ok'))
        self.assertNotIn('yellow fever', json.dumps(docs['documents']).lower())             # no PAHO text kept
        self.assertEqual(alerts['count'], 7)                                               # 1 region-wide + 5 named + Mexico

    def test_the_live_list_is_unchanged_without_pages(self):
        mod = importlib.import_module('fetch_paho')
        page = self.read('paho_alerts.html')
        self.assertEqual(mod.decode(page), mod.decode(page, named={}))
        self.assertEqual(len(mod.decode(page, named={l: ['BR'] for l, _ in mod.regional_links(page)})) - len(mod.decode(page)),
                         len([e for e in mod.decode(page) if 'regional' in e['tags']]))       # one more event per region-wide item


def no_call(*a, **k):
    raise AssertionError('no request expected')


class WHOArchiveTests(unittest.TestCase):
    def test_compact(self):
        mod = importlib.import_module('fetch_who_archive')
        rows = [mod.compact(v) for v in load_json('who_archive_page.json')['value']]
        self.assertEqual(len(rows), 100)
        self.assertEqual(len({r['id'] for r in rows}), 100)              # UrlName is the identity; DonId repeats across migrated notices
        self.assertTrue(all(r['id'] and r['title'] and r['date'] and r['url'].startswith('https://www.who.int/') for r in rows))
        self.assertGreater(sum(1 for r in rows if r['pathogen']), 80)
        self.assertGreater(sum(1 for r in rows if r['countries']), 70)
        self.assertTrue(all('summary' not in r and 'body' not in r for r in rows))

    def test_rows_are_rederived_once_after_a_rule_change(self):
        """A complete archive written before ROWS_VERSION is walked to the end once more, so old rows get the new counts;
        after that a run stops at the first page of known notices again."""
        mod = importlib.import_module('fetch_who_archive')
        page = load_json('who_archive_page.json')['value']                  # 100 notices, all already known
        don625 = load_json('who_don625.json')['value'][0]                  # the end of the archive (a short page)
        calls = []

        def fake_get_json(url, **kw):
            calls.append(url)
            return {'value': page if '$filter' not in url else [don625]}
        saved = {n: getattr(mod, n) for n in ('get_json', 'DATA', 'SPACING_S')}
        saved_hf_data = hf.DATA
        try:
            with tempfile.TemporaryDirectory() as tmp:
                mod.get_json, mod.DATA, hf.DATA, mod.SPACING_S = fake_get_json, tmp, tmp, 0
                known = [mod.compact(v) for v in page] + [dict(mod.compact(don625), cases=668)]     # as stored before the fix
                with open(os.path.join(tmp, 'archive.json'), 'w', encoding='utf-8') as f:
                    json.dump({'complete': True, 'items': known}, f)
                mod.main()
                with open(os.path.join(tmp, 'archive.json'), encoding='utf-8') as f:
                    out = json.load(f)
                self.assertEqual(len(calls), 2)                               # walked past the known first page
                row = next(r for r in out['items'] if r['id'] == '2026-DON625')
                self.assertEqual((out['rows_version'], row['cases'], row['deaths'], out['complete']), (mod.ROWS_VERSION, 10668, 5198, True))
                mod.main()
                self.assertEqual(len(calls), 3)                               # re-derived once: back to one page per run
        finally:
            for n, v in saved.items():
                setattr(mod, n, v)
            hf.DATA = saved_hf_data


class MultilingualNewsTests(unittest.TestCase):
    def test_spanish_headlines_become_events(self):
        mod = importlib.import_module('fetch_gnews')
        root = ET.parse(fixture('gnews_es.xml')).getroot()
        rows = []
        for it in hf.rss_items(root):
            outlet = it['extra'].get('source') or ''
            rows.append({'title': mod.clean_title(it['title'], outlet), 'url': it['link'], 'domain': outlet, 'seendate': it['pubDate'],
                         '_q': ['brote sarampión'], '_lang': 'Spanish'})
        evs, out = mod.decode(rows, NOW)
        self.assertEqual(len(out), 12)
        self.assertTrue(all(r['language'] == 'Spanish' for r in out))
        self.assertTrue(evs and {e['pathogen'] for e in evs} & {'measles', 'dengue', 'cholera'})
        self.assertTrue(all('lang:spanish' in e['tags'] and e['lat'] is None and e['facts'][1] == ['Language', 'Spanish'] for e in evs))

    def test_aliases(self):
        cases = {'تفشي الكوليرا في السودان': 'cholera', '麻疹疫情爆发 北京': 'measles', 'вспышка кори в Москве': 'measles',
                 'Surto de dengue em São Paulo': 'dengue', 'Épidémie de choléra au Tchad': 'cholera', 'wabah campak di Jawa': 'measles',
                 'Gusano barrenador: nuevo caso en Nuevo León': 'screwworm', 'الحصبة الألمانية': 'rubella', '德国麻疹 病例': 'rubella',
                 'Crimean Congo haemorrhagic fever': 'cchf', 'Highly Pathogenic Avian Influenza (AI virus H5N1) suspect': 'h5n1'}
        for text, slug in cases.items():
            self.assertEqual(pathogens.primary(text)['slug'], slug, text)
        self.assertTrue(pathogens.is_outbreak_language('疫情 爆发') and pathogens.is_outbreak_language('brote de dengue'))
        self.assertTrue(pathogens.is_outbreak_language('тысячи случаев заболевания'))
        self.assertFalse(pathogens.is_outbreak_language('new hospital opens'))


class FDANoticeRereadTests(unittest.TestCase):
    def test_a_reread_that_fails_is_kept_and_marked(self):
        # CATALYST waits for every record on the newest parser: a page that no longer loads says so.
        mod = importlib.import_module('fetch_fda_notices')
        rec = {'id': 'old-a', 'parsed': True, 'parser': 1, 'published': (datetime.now(timezone.utc) - timedelta(days=3)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'url': 'https://www.fda.gov/a',
               'title': 'A recalls B', 'hazard': 'allergen', 'excerpt': 'x'}
        def refuse(*a, **k):
            raise hf.HFError('HTTP 404 from https://www.fda.gov/a')
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'data'))
            with open(os.path.join(tmp, 'data', 'notices.json'), 'w') as f:
                json.dump({'items': [rec]}, f)
            saved = (mod.get_xml, mod.rss_items, mod.get_text, mod.PAGE_GAP_S, hf.DATA, os.environ.get('HF_OFFLINE'), os.getcwd())
            mod.get_xml, mod.rss_items, mod.get_text, mod.PAGE_GAP_S = (lambda *a, **k: None), (lambda x: []), refuse, 0
            hf.DATA, os.environ['HF_OFFLINE'] = os.path.join(tmp, 'data'), '1'
            os.chdir(tmp)
            try:
                mod.main()
                with open(os.path.join(tmp, 'data', 'notices.json')) as f:
                    out = json.load(f)['items']
            finally:
                mod.get_xml, mod.rss_items, mod.get_text, mod.PAGE_GAP_S, hf.DATA = saved[:5]
                os.environ.pop('HF_OFFLINE') if saved[5] is None else os.environ.__setitem__('HF_OFFLINE', saved[5])
                os.chdir(saved[6])
        self.assertEqual((len(out), out[0]['parser'], out[0]['hazard']), (1, 1, 'allergen'))
        self.assertTrue(out[0]['reread_failed'].endswith('Z'))


class FSISTests(unittest.TestCase):
    """2026-12-10 (owner: "build: USDA meat, poultry and egg recalls"): FSIS e-mail bulletins, the API when FSIS allows it."""

    def setUp(self):
        self.mod = importlib.import_module('fetch_fsis')

    def bulletin(self, bid, name):
        with open(fixture(f'fsis_bulletin_{name}.html'), encoding='utf-8') as f:
            return self.mod.notice_from_bulletin(self.mod.BULLETIN_BASE + bid, f.read())

    def test_full_release_bulletin(self):
        n = self.bulletin('42f8d37', 'kayem')
        self.assertEqual((n['id'], n['kind'], n['class'], n['health_risk'], n['recall_number']),
                         ('fsis-026-2026', 'recall', 'Class I', 'High', '026-2026'))
        self.assertEqual((n['company'], n['firm_location'], n['pounds']), ('Kayem Foods Inc.', 'Chelsea, Mass.', 1584361))
        self.assertEqual(n['establishments'], ['M/P 7839', 'P 20935A', 'M 9520'])
        self.assertEqual((n['hazard'], n['pathogen'], n['nationwide'], n['states']), ('temperature abuse', None, True, []))
        self.assertTrue(n['distribution'].startswith('These items were shipped to retail and foodservice locations Nationwide'))
        self.assertEqual(n['consumer_action'], 'Consumers who have purchased these products are urged not to consume them. These '
                                               'products should be thrown away or returned to the place of purchase.')
        self.assertEqual(n['consumer_contact'], '800-426-6100')
        self.assertTrue(n['excerpt'].startswith('Kayem Foods Inc., a Chelsea, Mass. establishment, is recalling'))   # dateline cut
        self.assertEqual((n['published'], n['full_text'], n['products']), ('2026-10-17T22:27:00Z', True, []))
        blob = json.dumps(n)
        for never in ('Press Officer', 'Spokesperson', 'example.gov', 'Congressional'):    # press and media blocks unread
            self.assertNotIn(never, blob)

    def test_lead_sentence_bulletin(self):
        n = self.bulletin('401c27f', 'mountainwest')
        self.assertTrue(n['id'].startswith('fsis-mountain-west-food-group-llc-recalls-ground-beef'))
        self.assertEqual((n['full_text'], n['hazard'], n['pathogen']), (False, 'pathogen', 'ecoli'))
        self.assertEqual((n['company'], n['firm_location'], n['pounds']), ('Mountain West Food Group, LLC', 'Heyburn, Idaho', 2855))
        self.assertEqual((n['nationwide'], n['states'], n['distribution'], n['consumer_action']), (False, [], None, None))
        self.assertTrue(n['fsis_url'].startswith('https://www.fsis.usda.gov/recalls-alerts/mountain-west-food-group'))
        self.assertEqual(n['published'], '2025-12-27T23:43:00Z')                                   # 06:43 PM EST

    def test_what_counts_and_hazards(self):
        m = self.mod
        self.assertFalse(m.is_notice('Constituent Update - March 20, 2026'))
        self.assertTrue(m.is_notice('FSIS Issues Public Health Alert for Headcheese Deli Meat Products'))
        self.assertEqual(m.hazard('A&D Foods Recalls Meat Products Produced Without Benefit of Federal Inspection', '')[0], 'not inspected')
        self.assertEqual(m.hazard('Fontanini Foods Recalls Pork Sausage Due to Possible Foreign Matter Contamination', '')[0],
                         'choking or foreign object')
        self.assertEqual(m.hazard('Brett Anthony Foods Recalls Cheeseburger Products Due to Misbranding and Undeclared Allergens', '')[0],
                         'allergen')
        self.assertEqual(m.hazard('City Foods Recalls Pastrami Due to Possible Listeria Contamination', '')[2]['slug'], 'listeria')
        self.assertEqual(m.bulletin_id('https://content.govdelivery.com/accounts/USFSIS/bulletins/42f8d37'), '42f8d37')
        self.assertIsNone(m.bulletin_id('https://content.govdelivery.com/accounts/MIDARD/bulletins/429be11'))
        self.assertIsNone(m.bulletin_id('http://content.govdelivery.com/accounts/USFSIS/bulletins/42f8d37'))

    def test_api_records_and_merge(self):
        m = self.mod
        en = {'field_recall_number': '022-2026', 'langcode': 'English', 'field_title': 'A&D Foods Recalls Meat Products',
              'field_recall_reason': 'Produced Without Benefit of Inspection', 'field_recall_classification': 'Public Health Alert',
              'field_risk_level': 'High - Class I', 'field_recall_date': '2026-11-29', 'field_states': 'Arizona, California',
              'field_establishment': 'A&D Foods', 'field_recall_url': 'https://www.fsis.usda.gov/recalls-alerts/a-d-foods'}
        n = m.notice_from_api(en)
        self.assertEqual((n['id'], n['hazard'], n['states'], n['nationwide'], n['health_risk']),
                         ('fsis-022-2026', 'not inspected', ['AZ', 'CA'], False, 'High'))
        self.assertTrue(m.notice_from_api(dict(en, field_states='Nationwide'))['nationwide'])
        pha = m.notice_from_api(dict(en, field_risk_level='Public Health Alert', field_recall_url=''))
        self.assertEqual((pha['health_risk'], pha['class'], pha['url'], pha['fsis_url']), (None, None, 'https://www.fsis.usda.gov/recalls', None))
        self.assertIsNone(m.notice_from_api(dict(en, langcode='Spanish')))
        self.assertIsNone(m.notice_from_api(dict(en, field_qty_recovered='1,200'))['pounds'])     # recovered is not recalled
        self.assertEqual(m.notice_from_api(dict(en, field_summary='<p>A&D Foods is recalling approximately 4,210 pounds of '
                                                'pork.</p>'))['pounds'], 4210)
        self.assertIsNone(m.notice_from_api({'field_title': 'Error retrieving recalls'}))          # no number: not a record
        lead = {'id': 'x', 'full_text': False, 'published': '2026-11-30T01:00:00Z', 'announced': '2026-11-30T01:00:00Z', 'pounds': 5}
        full = {'id': 'x', 'full_text': True, 'published': '2026-11-29T23:00:00Z', 'announced': '2026-11-29T23:00:00Z', 'pounds': None}
        out = m.merge(lead, full)
        self.assertEqual((out['full_text'], out['pounds'], out['announced']), (True, 5, '2026-11-29T23:00:00Z'))

    def test_a_recall_keeps_its_first_id_and_url(self):
        # CATALYST and PULSE Web key on id and url: the API's record of a recall held from a bulletin joins it.
        m = self.mod
        lead = self.bulletin('401c27f', 'mountainwest')
        slug = lead['fsis_url'].rsplit('/', 1)[-1]
        api = m.notice_from_api({'field_recall_number': '031-2025', 'langcode': 'English', 'field_title': lead['title'],
                                 'field_recall_reason': 'Product Contamination', 'field_recall_date': '2025-12-27',
                                 'field_states': 'Idaho, Utah', 'field_recall_url': '/recalls-alerts/' + slug,
                                 'field_summary': '<p>Mountain West Food Group recalls ground beef.</p>'})
        self.assertEqual(api['fsis_url'], lead['fsis_url'])                                  # a relative page made whole
        held = {lead['id']: lead}
        m.put(held, api)
        self.assertEqual(list(held), [lead['id']])
        n = held[lead['id']]
        self.assertEqual((n['id'], n['url'], n['recall_number'], n['full_text'], n['source']),
                         (lead['id'], lead['url'], '031-2025', True, 'api'))
        kayem = self.bulletin('42f8d37', 'kayem')                                            # joined by recall number
        held = {kayem['id']: kayem}
        m.put(held, dict(api, id='fsis-026-2026', recall_number='026-2026', fsis_url=None, url='https://www.fsis.usda.gov/x'))
        self.assertEqual((list(held), held['fsis-026-2026']['url']), (['fsis-026-2026'], kayem['url']))
        m.put(held, lead)                                                                    # another recall: its own row
        self.assertEqual(len(held), 2)

    def test_the_api_is_read_through_the_fixed_address_relay(self):
        # FSIS allows one fixed IP only (2026-12-10): the feed never calls fsis.usda.gov; it reads Deasus/fsis-relay.
        m, asked = self.mod, []
        rec = {'field_recall_number': '022-2026', 'langcode': 'English', 'field_title': 'A&D Foods Recalls Meat Products',
               'field_recall_reason': 'Produced Without Benefit of Inspection', 'field_recall_date': '2026-11-29',
               'field_states': 'Arizona', 'field_recall_url': 'https://www.fsis.usda.gov/recalls-alerts/a-d-foods'}
        answers = {}
        def fake(url, **k):
            asked.append(url)
            self.assertTrue(url.startswith(m.RELAY))
            if url not in answers:
                raise hf.HFError(f'HTTP 404 from {url}')
            return answers[url]
        real, gate = m.get_json, m.API_RECORDS_ON
        m.get_json, m.API_RECORDS_ON = fake, True
        try:
            refused = {'tried_at': '2026-12-10T17:09:59Z', 'ok': False, 'status': 'HTTP 403 (Reference #18.c6f8da17)',
                       'last_ok_at': None, 'records_held': 0}
            answers[m.RELAY + 'status.json'] = refused
            recs, block = m.read_relay({})
            self.assertEqual((recs, block['tried_at'], block['status'], block['last_ok_at']),
                             (None, '2026-12-10T17:09:59Z', 'HTTP 403 (Reference #18.c6f8da17)', None))
            self.assertEqual(asked, [m.RELAY + 'status.json'])                       # no records file while refused
            answers[m.RELAY + 'status.json'] = dict(refused, ok=True, status='ok, 2 records', last_ok_at='2026-12-11T00:20:01Z')
            answers[m.RELAY + 'recalls.json'] = [rec, dict(rec, langcode='Spanish')]
            m.API_RECORDS_ON = False                                               # until a real answer is checked
            recs, shut = m.read_relay({'api': refused})
            self.assertEqual((recs, shut['last_ok_at'], shut['records_read_from']), (None, '2026-12-11T00:20:01Z', None))
            m.API_RECORDS_ON = True
            recs, block = m.read_relay({'api': shut})
            self.assertEqual(([r['id'] for r in recs], recs[0]['source'], block['last_ok_at'], block['records_read_from']),
                             (['fsis-022-2026'], 'api', '2026-12-11T00:20:01Z', '2026-12-11T00:20:01Z'))
            asked.clear()
            recs, _ = m.read_relay({'api': block})                                   # the same answer: not read again
            self.assertEqual((recs, asked), (None, [m.RELAY + 'status.json']))
            del answers[m.RELAY + 'status.json']                                      # relay unreadable: the block stays
            self.assertEqual(m.read_relay({'api': block}), (None, block))
        finally:
            m.get_json, m.API_RECORDS_ON = real, gate

    def test_inbox_takes_only_fsis_bulletin_addresses(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'fsis-inbox', 'data'))
            os.makedirs(os.path.join(d, 'fsis'))
            with open(os.path.join(d, 'fsis-inbox', 'data', 'inbox.json'), 'w') as f:
                json.dump({'bulletins': [{'url': 'https://content.govdelivery.com/accounts/USFSIS/bulletins/42f8d37'},
                                         'https://content.govdelivery.com/accounts/USFSIS/bulletins/42f8d37',
                                         {'url': 'https://example.com/accounts/USFSIS/bulletins/42f8d37'},
                                         {'url': 'https://content.govdelivery.com/accounts/USFSIS/bulletins/401c27f'}]}, f)
            here = os.getcwd()
            os.chdir(os.path.join(d, 'fsis'))
            try:
                self.assertEqual([u[-7:] for u in self.mod.inbox_urls()], ['42f8d37', '401c27f'])
            finally:
                os.chdir(here)
