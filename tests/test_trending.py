import asyncio
import base64
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from app import main
from app.boards import parse_trending, validate_board
from app.cloud import CloudSnapshot, validate_snapshot
from scripts import collect as collector

HTML = '''<article class="Box-row"><h2><a href="/openai/example">openai / example</a></h2><p>A useful &amp; open project.</p><span itemprop="programmingLanguage">Python</span><a href="/openai/example/stargazers">1,234</a><a href="/openai/example/forks">56</a><span class="float-sm-right">123 stars today</span></article>'''


def board(hours=0, since='daily', language=''):
    return dict(items=parse_trending(HTML), since=since, language=language,
                synced_at=(datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat())


def snapshot(payload=None):
    return dict(schema_version=1, boards={'daily:': payload or board()})


class ParserTests(unittest.TestCase):
    def test_realistic_row(self):
        row = parse_trending(HTML)[0]
        self.assertEqual(row['name'], 'openai/example')
        self.assertEqual(row['stars'], '1,234')
        self.assertEqual(row['description'], 'A useful & open project.')
        self.assertEqual(row['gain'], '123 stars today')

    def test_error_page_rejected(self):
        with self.assertRaises(ValueError):
            parse_trending('<html>Please sign in</html>')

    def test_bad_remote_link_rejected(self):
        payload = board()
        payload['items'][0]['url'] = 'https://example.com/phishing'
        with self.assertRaises(ValueError):
            validate_board(payload, 'daily', '')

    def test_future_or_naive_timestamp_rejected(self):
        for date in ('2099-01-01T00:00:00+00:00', '2026-01-01T00:00:00', None):
            payload = board()
            payload['synced_at'] = date
            with self.assertRaises(ValueError):
                validate_board(payload, 'daily', '')

    def test_corrupt_snapshot_rejected(self):
        for data in ({}, {'schema_version': 1, 'boards': {}}, {'schema_version': 1, 'boards': {'oops': board()}}):
            with self.assertRaises(ValueError):
                validate_snapshot(data)


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(main, 'DB', Path(self.tmp.name) / 'cache.db')
        self.db_patch.start()
        self.cloud_patch = patch.object(main, 'cloud', CloudSnapshot())
        self.cloud_patch.start()
        main.locks.clear()
        main.failures.clear()
        main.refresh_tasks.clear()

    async def asyncTearDown(self):
        for task in main.refresh_tasks.values():
            task.cancel()
        await asyncio.gather(*main.refresh_tasks.values(), return_exceptions=True)
        main.refresh_tasks.clear()
        self.cloud_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_fresh_cache_avoids_upstream(self):
        main.write_cache('daily:', board())
        with patch.object(main, 'fetch', new_callable=AsyncMock) as fetch:
            result = await main.get_board('daily', '')
            fetch.assert_not_called()
        self.assertFalse(result['stale'])

    async def test_stale_survives_failure(self):
        payload = board(hours=24)
        main.write_cache('daily:', payload)
        with patch.object(main, 'fetch', side_effect=httpx.ConnectError('offline')):
            result = await main.refresh_board('daily', '')
        self.assertTrue(result['stale'])
        self.assertEqual(main.read_cache('daily:')['items'], payload['items'])
        self.assertEqual(result['synced_at'], payload['synced_at'])

    async def test_no_cache_returns_unavailable_and_throttles(self):
        with patch.object(main, 'fetch', side_effect=httpx.ConnectError('offline')) as fetch:
            for _ in range(2):
                with self.assertRaises(HTTPException) as error:
                    await main.refresh_board('daily', '')
                self.assertEqual(error.exception.status_code, 503)
            self.assertEqual(fetch.call_count, 1)

    async def test_cloud_preferred_and_actual_collection_time_preserved(self):
        payload = board(hours=2)
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(snapshot(payload), None))), \
                patch.object(main, 'fetch', new_callable=AsyncMock) as fetch:
            result = await main.refresh_board('daily', '')
            fetch.assert_not_called()
        self.assertEqual(result['delivery'], 'cloud')
        self.assertEqual(result['synced_at'], payload['synced_at'])
        self.assertFalse(result['stale'])
        self.assertTrue(main.recently_checked(main.read_cache('daily:')))

    async def test_expired_cloud_falls_back_to_direct(self):
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(snapshot(board(hours=13)), None))), \
                patch.object(main, 'fetch', AsyncMock(return_value=board())) as fetch:
            result = await main.refresh_board('daily', '')
        fetch.assert_awaited_once()
        self.assertEqual(result['delivery'], 'direct')

    async def test_api_failure_uses_direct_even_with_in_memory_snapshot(self):
        main.cloud.repo = 'owner/repo'
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(snapshot(), 'API unavailable'))), \
                patch.object(main, 'fetch', AsyncMock(return_value=board())):
            result = await main.refresh_board('daily', '')
        self.assertEqual(result['delivery'], 'direct')
        self.assertIn('API unavailable', result['warning'])

    async def test_both_fail_choose_newer_remote_over_local(self):
        main.write_cache('daily:', board(hours=48))
        remote = board(hours=24)
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(snapshot(remote), 'offline'))), \
                patch.object(main, 'fetch', side_effect=httpx.ConnectError('offline')):
            result = await main.refresh_board('daily', '')
        self.assertEqual(result['synced_at'], remote['synced_at'])
        self.assertTrue(result['stale'])

    async def test_newer_local_not_overwritten_by_cloud(self):
        local = board(hours=1)
        main.write_cache('daily:', local)
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(snapshot(board(hours=2)), None))):
            result = await main.refresh_board('daily', '')
        self.assertEqual(result['synced_at'], local['synced_at'])

    async def test_all_cloud_filters_persist_for_offline_reading(self):
        data = snapshot()
        data['boards']['weekly:python'] = board(since='weekly', language='python')
        with patch.object(main.cloud, 'get', AsyncMock(return_value=(data, None))):
            await main.refresh_board('daily', '')
        saved = main.read_cache('weekly:python')
        self.assertEqual(saved['delivery'], 'cloud')
        self.assertEqual(saved['items'], data['boards']['weekly:python']['items'])

    async def test_stale_cache_returns_immediately_and_refresh_is_shared(self):
        main.write_cache('daily:', board(hours=24))
        event = asyncio.Event()

        async def blocked(*args):
            await event.wait()
            return board()

        with patch.object(main, 'fetch', side_effect=blocked) as fetch:
            results = await asyncio.wait_for(asyncio.gather(*(main.get_board('daily', '') for _ in range(8))), .5)
            self.assertTrue(all(result['refreshing'] for result in results))
            self.assertEqual(len(main.refresh_tasks), 1)
            event.set()
            await asyncio.gather(*main.refresh_tasks.values())
            self.assertEqual(fetch.call_count, 1)

    async def test_invalid_persisted_json_ignored(self):
        with main.connection() as con:
            con.execute('INSERT INTO cache VALUES (?, ?)', ('daily:', 'broken'))
        self.assertIsNone(main.read_cache('daily:'))

    async def test_api_parameters_and_status(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            self.assertEqual((await client.get('/health')).status_code, 200)
            self.assertFalse((await client.get('/api/status')).json()['cloud_configured'])
            self.assertEqual((await client.get('/api/trending?since=yearly')).status_code, 422)
            self.assertEqual((await client.get('/api/trending?language=unknown')).status_code, 422)


class CloudTests(unittest.IsolatedAsyncioTestCase):
    async def request(self, cloud, handler):
        original = httpx.AsyncClient
        with patch('app.cloud.httpx.AsyncClient', side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)):
            return await cloud.get()

    def response(self, request, payload=None):
        content = json.dumps(snapshot(payload)).encode()
        return httpx.Response(200, request=request, headers={'etag': 'v1'},
                              json={'encoding': 'base64', 'size': len(content),
                                    'content': base64.b64encode(content).decode()})

    async def test_shared_cache_and_etag(self):
        cloud = CloudSnapshot('owner/repo')
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) == 2:
                self.assertEqual(request.headers['if-none-match'], 'v1')
                return httpx.Response(304, request=request)
            return self.response(request)

        data, error = await self.request(cloud, handler)
        self.assertIsNone(error)
        for _ in range(27):
            await self.request(cloud, handler)
        self.assertEqual(len(requests), 1)
        cloud.last_check = time.monotonic() - 601
        same, error = await self.request(cloud, handler)
        self.assertEqual(data, same)
        self.assertIsNone(error)
        self.assertEqual(len(requests), 2)

    async def test_rate_limit_preserves_snapshot_and_backs_off(self):
        cloud = CloudSnapshot('owner/repo')
        await self.request(cloud, self.response)
        previous = cloud.data
        cloud.last_check = time.monotonic() - 601
        calls = []

        def limited(request):
            calls.append(request)
            return httpx.Response(403, request=request)

        data, error = await self.request(cloud, limited)
        await self.request(cloud, limited)
        self.assertEqual(data, previous)
        self.assertIn('HTTPStatusError', error)
        self.assertEqual(len(calls), 1)

    async def test_malformed_data_never_replaces_valid_snapshot(self):
        cloud = CloudSnapshot('owner/repo')
        await self.request(cloud, self.response)
        previous = cloud.data
        cloud.last_check = time.monotonic() - 601
        data, error = await self.request(cloud, lambda request: httpx.Response(200, request=request, json={'encoding': 'base64', 'content': '%%%'}))
        self.assertEqual(data, previous)
        self.assertIsNotNone(error)

    async def test_connect_timeout_is_reported_and_throttled(self):
        cloud = CloudSnapshot('owner/repo')
        calls = []

        def timeout(request):
            calls.append(request)
            raise httpx.ConnectTimeout('offline', request=request)

        data, error = await self.request(cloud, timeout)
        await self.request(cloud, timeout)
        self.assertIsNone(data)
        self.assertIn('ConnectTimeout', error)
        self.assertEqual(len(calls), 1)


class CollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_failure_retains_previous_board_and_timestamp(self):
        previous = snapshot(board(hours=24))

        async def fetch(since, language):
            if since == 'daily':
                raise httpx.ConnectError('offline')
            return board(since=since, language=language)

        async def no_sleep(*args):
            pass

        with patch.object(collector, 'PERIODS', ('daily', 'weekly')), \
                patch.object(collector, 'LANGUAGES', {'': 'all'}), \
                patch.object(collector, 'fetch', side_effect=fetch), \
                patch('scripts.collect.asyncio.sleep', side_effect=no_sleep):
            result = await collector.collect(previous)
        self.assertEqual(result['boards']['daily:'], previous['boards']['daily:'])
        self.assertEqual(result['collection']['failed'], ['daily:'])
        self.assertIn('weekly:', result['boards'])

    async def test_total_failure_does_not_write_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'snapshot.json'
            original = json.dumps(snapshot(board(hours=24)))
            path.write_text(original)
            with patch.object(collector, 'PERIODS', ('daily',)), \
                    patch.object(collector, 'LANGUAGES', {'': 'all'}), \
                    patch.object(collector, 'fetch', side_effect=httpx.ConnectError('offline')), \
                    patch('scripts.collect.asyncio.sleep', new_callable=AsyncMock):
                with self.assertRaises(RuntimeError):
                    await collector.run(path)
            self.assertEqual(path.read_text(), original)
