import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import HTTPException
from app import main

HTML = '''<article class="Box-row"><h2><a href="/openai/example">openai / example</a></h2><p>A useful &amp; open project.</p><span itemprop="programmingLanguage">Python</span><a href="/openai/example/stargazers">1,234</a><a href="/openai/example/forks">56</a><span class="float-sm-right">123 stars today</span></article>'''

class ParserTests(unittest.TestCase):
    def test_realistic_row(self):
        row = main.parse_trending(HTML)[0]
        self.assertEqual(row['name'], 'openai/example')
        self.assertEqual(row['stars'], '1,234')
        self.assertEqual(row['description'], 'A useful & open project.')
        self.assertEqual(row['gain'], '123 stars today')

    def test_error_page_rejected(self):
        with self.assertRaises(ValueError):
            main.parse_trending('<html>Please sign in</html>')

class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(main, 'DB', Path(self.tmp.name)/'cache.db')
        self.db_patch.start()
        main.locks.clear()
        main.failures.clear()

    async def asyncTearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_fresh_cache_avoids_upstream(self):
        from datetime import datetime, timezone
        payload = dict(items=main.parse_trending(HTML),synced_at=datetime.now(timezone.utc).isoformat())
        main.write_cache('daily:', payload)
        with patch.object(main,'fetch',new_callable=AsyncMock) as fetch:
            result = await main.get_board('daily','')
            fetch.assert_not_called()
        self.assertFalse(result['stale'])

    async def test_stale_survives_failure(self):
        payload = dict(items=main.parse_trending(HTML),synced_at='2020-01-01T00:00:00+00:00')
        main.write_cache('daily:',payload)
        with patch.object(main,'fetch',side_effect=httpx.ConnectError('offline')):
            result = await main.get_board('daily','')
        self.assertTrue(result['stale'])
        self.assertEqual(main.read_cache('daily:'),payload)

    async def test_no_cache_returns_unavailable(self):
        with patch.object(main,'fetch',side_effect=httpx.ConnectError('offline')):
            with self.assertRaises(HTTPException) as error:
                await main.get_board('daily','')
        self.assertEqual(error.exception.status_code,503)
