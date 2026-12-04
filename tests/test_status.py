"""status.json checks written by the conductor (no network, no git). Run: python3 -m unittest discover -s tests -q"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import conductor  # noqa: E402

T = datetime(2026, 11, 3, 2, 27, tzinfo=timezone.utc)


def write_articles(path, *ages_h):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    items = [{'id': str(i), 'source': 'GDELT', 'updated': (T - timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ')}
             for i, h in enumerate(ages_h)]
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'generated_at': '2026-11-03T02:00:00Z', 'count': len(items), 'items': items}, f)


class NewsSilenceTests(unittest.TestCase):
    """2026-12-04 (PULSE Web defects note §2.4): GDELT gave no event for 4.86 days and nothing said so."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (conductor.WORK, conductor.status)
        conductor.WORK = self.tmp.name
        conductor.status = {'feeds': {'gdelt': {'ok': True}, 'gnews': {'ok': True}, 'who': {'ok': True}}}

    def tearDown(self):
        conductor.WORK, conductor.status = self.saved
        self.tmp.cleanup()

    def path(self, feed):
        return os.path.join(self.tmp.name, feed, 'data', 'articles.json')

    def test_the_news_feeds_are_watched_for_24_hours(self):
        watched = {f: s['news_watch'] for f, s in conductor.FEEDS.items() if s.get('news_watch')}
        self.assertEqual(watched, {'gdelt': {'file': 'articles.json', 'after': 86400}, 'gnews': {'file': 'articles.json', 'after': 86400}})

    def test_silence(self):
        write_articles(self.path('gdelt'), 30, 47)                     # newest item 30 h old
        write_articles(self.path('gnews'), 2, 20)
        buf = io.StringIO()
        with redirect_stdout(buf):
            alerts = conductor.watch_news(T.timestamp())
        self.assertEqual(alerts, [{'type': 'news-silence', 'feed': 'gdelt', 'since': '2026-11-01T20:27:00Z', 'hours': 30.0, 'after_hours': 24,
                                   'message': 'gdelt has published no item dated in the last 24 h (newest 2026-11-01T20:27:00Z, 30.0 h ago)'}])
        feeds = conductor.status['feeds']
        self.assertEqual((feeds['gdelt']['news_silence'], feeds['gnews']['news_silence'], feeds['gnews']['newest_item']),
                         ({'since': '2026-11-01T20:27:00Z', 'hours': 30.0}, None, '2026-11-03T00:27:00Z'))
        self.assertIn('::warning::news silence: gdelt', buf.getvalue())
        self.assertNotIn('who', [a['feed'] for a in alerts])           # only feeds with news_watch
        buf = io.StringIO()
        with redirect_stdout(buf):
            conductor.watch_news(T.timestamp())
        self.assertNotIn('::warning::', buf.getvalue())                # warned once, when the silence starts

    def test_an_empty_file_counts_from_the_last_item_seen(self):
        write_articles(self.path('gdelt'), 5)
        conductor.watch_news(T.timestamp())
        write_articles(self.path('gdelt'))                             # every row aged out of the 48 h window
        with redirect_stdout(io.StringIO()):
            self.assertEqual(conductor.watch_news((T + timedelta(hours=1)).timestamp()), [])   # 6 h since the last item
            alerts = conductor.watch_news((T + timedelta(hours=20)).timestamp())
        self.assertEqual([a['feed'] for a in alerts], ['gdelt'])
        self.assertEqual(conductor.status['feeds']['gdelt']['news_silence'], {'since': '2026-11-02T21:27:00Z', 'hours': 25.0})

    def test_recovers_and_skips_feeds_without_a_file(self):
        write_articles(self.path('gdelt'), 30)
        with redirect_stdout(io.StringIO()):
            conductor.watch_news(T.timestamp())
        write_articles(self.path('gdelt'), 1)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(conductor.watch_news(T.timestamp()), [])  # gnews has no file yet: not judged
        self.assertIsNone(conductor.status['feeds']['gdelt']['news_silence'])
        self.assertNotIn('newest_item', conductor.status['feeds']['gnews'])

    def test_status_json_keeps_its_shape(self):
        write_articles(self.path('gdelt'), 30)
        saved = conductor.publish
        conductor.publish = lambda *a, **k: False
        try:
            with redirect_stdout(io.StringIO()):
                conductor.write_status()
        finally:
            conductor.publish = saved
        with open(os.path.join(self.tmp.name, '_status', 'status.json'), encoding='utf-8') as f:
            st = json.load(f)
        self.assertEqual(sorted(st), ['alerts', 'feeds', 'generated_at'])
        self.assertTrue(all(isinstance(v, dict) for v in st['feeds'].values()))   # the app reads feeds as {name: object}
        self.assertEqual(st['alerts'][0]['feed'], 'gdelt')


if __name__ == '__main__':
    unittest.main()
