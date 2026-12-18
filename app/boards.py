"""Shared collector and strict validation for locally stored and remote data."""
import re
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup

PERIODS = ('daily', 'weekly', 'monthly')
LANGUAGES = {'': '全部语言', 'python': 'Python', 'typescript': 'TypeScript', 'javascript': 'JavaScript', 'go': 'Go', 'rust': 'Rust', 'java': 'Java', 'c++': 'C++', 'shell': 'Shell'}
REPO_NAME = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')


def timestamp(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        raise ValueError('时间必须包含时区')
    return date.timestamp()


def validate_board(board, since, language):
    if not isinstance(board, dict) or board.get('since') != since or board.get('language') != language:
        raise ValueError('榜单筛选信息不匹配')
    try:
        fetched = timestamp(board['synced_at'])
        if fetched < 1577836800 or fetched > datetime.now(timezone.utc).timestamp() + 300:
            raise ValueError('榜单时间无效')
        items = board['items']
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise ValueError('榜单内容为空或过大')
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('项目格式无效')
            for key in ('name', 'url', 'description', 'language', 'stars', 'forks', 'gain'):
                if not isinstance(item.get(key), str) or len(item[key]) > 10000:
                    raise ValueError('项目字段无效')
            if not REPO_NAME.fullmatch(item['name']) or item['url'] != 'https://github.com/' + item['name']:
                raise ValueError('项目链接无效')
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError('榜单格式无效') from error
    return board


def parse_trending(html):
    soup = BeautifulSoup(html, 'html.parser')
    result = []
    for row in soup.select('article.Box-row'):
        link = row.select_one('h2 a')
        if not link:
            continue
        href = link.get('href', '')
        if not href.startswith('/') or not REPO_NAME.fullmatch(href[1:]):
            continue
        language = row.select_one('[itemprop="programmingLanguage"]')
        description = row.select_one('p')
        counts = []
        for suffix in ('/stargazers', '/forks'):
            element = row.select_one(f'a[href="{href}{suffix}"]')
            counts.append(element.get_text(' ', strip=True) if element else '—')
        gain = row.select_one('.float-sm-right')
        result.append(dict(name=href[1:], url='https://github.com' + href,
                           description=description.get_text(' ', strip=True) if description else '',
                           language=language.get_text(strip=True) if language else '',
                           stars=counts[0], forks=counts[1],
                           gain=gain.get_text(' ', strip=True) if gain else ''))
    if not result:
        raise ValueError('GitHub 返回的页面没有可识别的榜单，未覆盖已有缓存。')
    return result


async def fetch(since, language):
    path = '/trending' + ('/' + language if language else '')
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8), follow_redirects=True, trust_env=False) as client:
        response = await client.get('https://github.com' + path, params={'since': since},
                                    headers={'User-Agent': 'TrendingRadar/0.2', 'Accept': 'text/html'})
        response.raise_for_status()
    return validate_board({'items': parse_trending(response.text),
                           'synced_at': datetime.now(timezone.utc).isoformat(),
                           'source': str(response.url), 'since': since, 'language': language}, since, language)
