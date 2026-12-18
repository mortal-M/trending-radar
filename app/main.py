import asyncio
import json
import logging
import os
import re
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('TRENDING_DB', str(ROOT.parent / 'data/cache.sqlite3')))
INTERVAL = max(60, int(os.environ.get('SYNC_INTERVAL_SECONDS', '600')))
LANGUAGES = {'': '全部语言', 'python': 'Python', 'typescript': 'TypeScript', 'javascript': 'JavaScript', 'go': 'Go', 'rust': 'Rust', 'java': 'Java', 'c++': 'C++', 'shell': 'Shell'}
locks: dict[str, asyncio.Lock] = {}
failures: dict[str, float] = {}
log = logging.getLogger('uvicorn.error')


def parse_trending(html: str) -> list[dict]:
    soup = BeautifulSoup(html, 'html.parser')
    result = []
    for row in soup.select('article.Box-row'):
        link = row.select_one('h2 a')
        if not link:
            continue
        href = link.get('href', '')
        if not re.fullmatch(r'/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', href):
            continue
        language = row.select_one('[itemprop="programmingLanguage"]')
        description = row.select_one('p')
        counts = []
        for suffix in ('/stargazers', '/forks'):
            element = row.select_one(f'a[href="{href}{suffix}"]')
            counts.append(element.get_text(' ', strip=True) if element else '—')
        gain = row.select_one('.float-sm-right')
        result.append(dict(name=href.lstrip('/'), url='https://github.com' + href,
                           description=description.get_text(' ', strip=True) if description else '',
                           language=language.get_text(strip=True) if language else '',
                           stars=counts[0], forks=counts[1],
                           gain=gain.get_text(' ', strip=True) if gain else ''))
    if not result:
        raise ValueError('GitHub 返回的页面没有可识别的榜单，未覆盖已有缓存。')
    return result


@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    try:
        with con:
            con.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            yield con
    finally:
        con.close()


def read_cache(key):
    with connection() as con:
        row = con.execute('SELECT payload FROM cache WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def write_cache(key, payload):
    with connection() as con:
        con.execute('INSERT OR REPLACE INTO cache VALUES (?, ?)', (key, json.dumps(payload)))


async def fetch(since, language):
    path = '/trending' + ('/' + language if language else '')
    # Ignore local proxy environment variables: the collector must reach GitHub itself.
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, trust_env=False) as client:
        response = await client.get('https://github.com' + path, params={'since': since}, headers={'User-Agent': 'TrendingRadar/0.1', 'Accept': 'text/html'})
        response.raise_for_status()
    return {'items': parse_trending(response.text), 'synced_at': datetime.now(timezone.utc).isoformat(),
            'source': str(response.url), 'since': since, 'language': language}


async def get_board(since, language):
    key = since + ':' + language
    async with locks.setdefault(key, asyncio.Lock()):
        cached = read_cache(key)
        now = datetime.now(timezone.utc).timestamp()
        if cached and now - datetime.fromisoformat(cached['synced_at']).timestamp() < INTERVAL:
            return dict(cached, stale=False, warning=None)
        # Failed requests are throttled as well, so polling cannot hammer the upstream.
        if now - failures.get(key, 0) < 60:
            if cached:
                return dict(cached, stale=True, warning='GitHub 暂时无法同步，正在显示上次成功的数据。')
            raise HTTPException(503, '暂时无法连接 GitHub，尚无缓存，请稍后重试。')
        try:
            payload = await fetch(since, language)
            write_cache(key, payload)
            failures.pop(key, None)
            return dict(payload, stale=False, warning=None)
        except (httpx.HTTPError, ValueError) as error:
            failures[key] = now
            log.warning('Trending sync failed for %s: %s', key, type(error).__name__)
            if cached:
                return dict(cached, stale=True, warning='GitHub 暂时无法同步，正在显示上次成功的数据。')
            raise HTTPException(503, '无法同步 GitHub，且暂无缓存。请检查服务器网络，稍后重试。') from error


async def sync_loop():
    while True:
        with connection() as con:
            keys = [row[0] for row in con.execute('SELECT key FROM cache')]
        keys = list(dict.fromkeys(['daily:', 'weekly:', 'monthly:'] + keys))
        for key in keys:
            try:
                await get_board(*key.split(':', 1))
            except HTTPException:
                pass
        await asyncio.sleep(INTERVAL)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(sync_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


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


@app.get('/health')
def health():
    return {'status': 'ok'}
