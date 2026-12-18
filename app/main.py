import asyncio
import json
import logging
import os
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.boards import LANGUAGES, fetch, parse_trending, timestamp, validate_board
from app.cloud import CloudSnapshot

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('TRENDING_DB', str(ROOT.parent / 'data/cache.sqlite3')))
INTERVAL = max(60, int(os.environ.get('SYNC_INTERVAL_SECONDS', '600')))
CLOUD_MAX_AGE = 12 * 3600
cloud = CloudSnapshot(os.environ.get('CLOUD_REPOSITORY', ''), os.environ.get('CLOUD_BRANCH', 'data'), INTERVAL)
locks: dict[str, asyncio.Lock] = {}
failures: dict[str, float] = {}
refresh_tasks: dict[str, asyncio.Task] = {}
log = logging.getLogger('uvicorn.error')


def now():
    return datetime.now(timezone.utc).timestamp()


@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=10)
    try:
        with con:
            con.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            yield con
    finally:
        con.close()


def read_cache(key):
    with connection() as con:
        row = con.execute('SELECT payload FROM cache WHERE key=?', (key,)).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row[0])
        since, language = key.split(':', 1)
        return validate_board(data, since, language)
    except (ValueError, TypeError):
        log.warning('Ignoring invalid cached board: %s', key)
        return None


def write_cache(key, payload):
    with connection() as con:
        con.execute('INSERT OR REPLACE INTO cache VALUES (?, ?)', (key, json.dumps(payload)))


def view(payload, refreshing=False):
    age = now() - timestamp(payload['synced_at'])
    warning = payload.get('warning')
    if age > CLOUD_MAX_AGE:
        warning = warning or '榜单已超过 12 小时未更新，正在显示上次成功的数据。'
    return dict(payload, stale=bool(warning), warning=warning, refreshing=refreshing,
                delivery=payload.get('delivery', 'direct'))


def recently_checked(cached):
    try:
        age = now() - timestamp(cached.get('checked_at', cached['synced_at']))
        return 0 <= age < INTERVAL
    except (ValueError, TypeError):
        return False


def persist_cloud_boards(snapshot):
    # Save every validated filter, so an unread language is available offline too.
    for key, board in snapshot['boards'].items():
        cached = read_cache(key)
        if cached is None or timestamp(board['synced_at']) > timestamp(cached['synced_at']):
            write_cache(key, dict(board, delivery='cloud'))


async def refresh_board(since, language):
    key = since + ':' + language
    async with locks.setdefault(key, asyncio.Lock()):
        cached = read_cache(key)
        if cached and recently_checked(cached):
            return view(cached)
        if now() - failures.get(key, 0) < 60:
            if cached:
                return view(cached)
            raise HTTPException(503, '暂时无法更新榜单，尚无缓存，请稍后重试。')
        snapshot, cloud_error = await cloud.get()
        if snapshot:
            persist_cloud_boards(snapshot)
        remote = snapshot['boards'].get(key) if snapshot else None
        candidate = None
        reason = cloud_error
        if remote and not cloud_error and now() - timestamp(remote['synced_at']) <= CLOUD_MAX_AGE:
            candidate = dict(remote, delivery='cloud')
        else:
            reason = reason or ('云端榜单已过期' if remote else '云端暂未提供此榜单')
            try:
                candidate = dict(await fetch(since, language), delivery='direct')
                validate_board(candidate, since, language)
                # Unconfigured cloud is an expected local-only mode, not a sync error.
                reason = (reason + '；已通过本机直连更新。') if cloud.repo else None
            except (httpx.HTTPError, ValueError) as error:
                log.warning('Direct sync failed for %s: %s', key, type(error).__name__)
                options = [dict(remote, delivery='cloud')] if remote else []
                if cached:
                    options.append(cached)
                if options:
                    candidate = max(options, key=lambda board: timestamp(board['synced_at']))
                reason = f'{reason}；本机直连也失败，正在显示最近一次成功的数据。'
                failures[key] = now()
                if not candidate:
                    raise HTTPException(503, '云端与本机通道均无可用数据，且暂无本地缓存。请稍后重试。') from error
        # Never replace a newer locally collected board with an older cloud snapshot.
        if cached and timestamp(cached['synced_at']) > timestamp(candidate['synced_at']):
            candidate = cached
        payload = dict(candidate, checked_at=datetime.now(timezone.utc).isoformat(), warning=reason)
        write_cache(key, payload)
        return view(payload)


def start_refresh(since, language):
    key = since + ':' + language
    task = refresh_tasks.get(key)
    if task is None or task.done():
        task = asyncio.create_task(refresh_board(since, language))
        refresh_tasks[key] = task
        task.add_done_callback(report_refresh)
    return task


def report_refresh(task):
    if not task.cancelled():
        error = task.exception()
        if error:
            log.warning('Background board refresh failed: %s', type(error).__name__)


async def get_board(since, language):
    cached = read_cache(since + ':' + language)
    if cached:
        if recently_checked(cached):
            return view(cached)
        # Return persisted data immediately; a failed or slow network must not block reading.
        start_refresh(since, language)
        result = view(cached, refreshing=True)
        result['warning'] = result['warning'] or '正在后台检查更新，当前显示上次成功的数据。'
        return result
    return await asyncio.shield(start_refresh(since, language))


async def sync_loop():
    while True:
        try:
            with connection() as con:
                keys = [row[0] for row in con.execute('SELECT key FROM cache')]
            keys = list(dict.fromkeys(['daily:', 'weekly:', 'monthly:'] + keys))
            # Limit load; a single unreachable board must not block every other filter.
            semaphore = asyncio.Semaphore(3)

            async def sync(key):
                async with semaphore:
                    try:
                        await asyncio.shield(start_refresh(*key.split(':', 1)))
                    except HTTPException:
                        pass

            await asyncio.gather(*(sync(key) for key in keys))
        except Exception:
            log.exception('Periodic sync failed; will retry next interval')
        await asyncio.sleep(INTERVAL)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(sync_loop())
    try:
        yield
    finally:
        task.cancel()
        tasks = [task, *refresh_tasks.values()]
        for pending in tasks:
            pending.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        refresh_tasks.clear()


app = FastAPI(title='Trending Radar', lifespan=lifespan)
app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')


@app.get('/')
def index():
    return FileResponse(ROOT / 'static/index.html')


@app.get('/api/trending')
async def trending(since: Literal['daily', 'weekly', 'monthly'] = 'daily', language: str = Query('', max_length=20)):
    if language not in LANGUAGES:
        raise HTTPException(422, '不支持的编程语言')
    return await get_board(since, language)


@app.get('/api/status')
def status():
    return {'cloud_configured': bool(cloud.repo), 'cloud_repository': cloud.repo or None,
            'cloud_branch': cloud.branch, 'cloud_error': cloud.error,
            'check_interval_seconds': INTERVAL, 'cloud_max_age_hours': CLOUD_MAX_AGE // 3600}


@app.get('/health')
def health():
    return {'status': 'ok'}
