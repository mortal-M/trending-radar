"""One shared, rate-limited GitHub API reader for all filter combinations."""
import asyncio
import base64
import json
import re
import time

import httpx

from app.boards import LANGUAGES, PERIODS, validate_board


def validate_snapshot(data):
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('boards'), dict):
        raise ValueError('云端快照格式无效')
    if not data['boards'] or len(data['boards']) > len(PERIODS) * len(LANGUAGES):
        raise ValueError('云端快照榜单数量无效')
    for key, board in data['boards'].items():
        since, sep, language = key.partition(':')
        if not sep or since not in PERIODS or language not in LANGUAGES:
            raise ValueError('云端快照筛选无效')
        validate_board(board, since, language)
    return data


class CloudSnapshot:
    def __init__(self, repo='', branch='data', interval=600):
        if repo and not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
            raise ValueError('CLOUD_REPOSITORY 应为 owner/repo')
        self.repo = repo
        self.branch = branch
        self.interval = max(600, interval)
        self.lock = asyncio.Lock()
        self.last_check = None
        self.data = None
        self.etag = None
        self.error = None

    async def get(self):
        if not self.repo:
            return None, '云端仓库尚未配置'
        async with self.lock:
            if self.last_check is not None and time.monotonic() - self.last_check < self.interval:
                return self.data, self.error
            try:
                headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                           'User-Agent': 'TrendingRadar/0.2'}
                if self.etag:
                    headers['If-None-Match'] = self.etag
                async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(12, connect=6)) as client:
                    response = await client.get(f'https://api.github.com/repos/{self.repo}/contents/snapshot.json',
                                                params={'ref': self.branch}, headers=headers)
                    if response.status_code != 304:
                        response.raise_for_status()
                        envelope = response.json()
                        if envelope.get('encoding') != 'base64' or envelope.get('size', 0) > 900000:
                            raise ValueError('云端文件编码或大小不受支持')
                        content = base64.b64decode(''.join(envelope['content'].split()), validate=True)
                        if len(content) > 900000:
                            raise ValueError('云端快照过大')
                        data = validate_snapshot(json.loads(content))
                        self.data = data
                        self.etag = response.headers.get('etag')
                    elif self.data is None:
                        raise ValueError('没有可复用的云端快照')
                self.error = None
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
                self.error = f'云端快照读取失败（{type(error).__name__}）'
            finally:
                self.last_check = time.monotonic()
            return self.data, self.error
