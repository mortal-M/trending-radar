"""Run with: python -m scripts.collect --output /path/to/snapshot.json."""
import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.boards import LANGUAGES, PERIODS, fetch, validate_board
from app.cloud import validate_snapshot


async def collect(previous=None, concurrency=2):
    boards = dict(validate_snapshot(previous)['boards']) if previous else {}
    semaphore = asyncio.Semaphore(concurrency)
    succeeded, failed = [], []

    async def one(since, language):
        key = since + ':' + language
        async with semaphore:
            for attempt in range(3):
                try:
                    board = validate_board(await fetch(since, language), since, language)
                    boards[key] = board
                    succeeded.append(key)
                    await asyncio.sleep(1)
                    return
                except (httpx.HTTPError, ValueError) as error:
                    if attempt < 2:
                        await asyncio.sleep(2 ** (attempt + 1))
                    else:
                        failed.append(key)
                        print(f'FAILED {key}: {type(error).__name__}; keeping previous successful data', flush=True)
            await asyncio.sleep(1)

    await asyncio.gather(*(one(since, language) for since in PERIODS for language in LANGUAGES))
    if not succeeded:
        raise RuntimeError('所有榜单抓取失败；不发布或覆盖已有快照')
    result = {'schema_version': 1, 'generated_at': datetime.now(timezone.utc).isoformat(),
              'boards': boards, 'collection': {'succeeded': succeeded, 'failed': failed}}
    return validate_snapshot(result)


async def run(output):
    previous = json.loads(output.read_text()) if output.exists() else None
    result = await collect(previous)
    content = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if len(content.encode()) > 900000:
        raise ValueError('快照超过 API 安全读取大小，不发布')
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.tmp')
    temporary.write_text(content)
    os.replace(temporary, output)
    ok = len(result['collection']['succeeded'])
    failed = len(result['collection']['failed'])
    summary = f'Collected {ok} boards; {failed} failed (previous results retained where available).'
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write(summary + '\n')
            for key in result['collection']['failed']:
                stream.write(f'- Failed: `{key}`\n')
    if failed:
        print('::warning::Partial collection failure; see job summary for affected boards.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.output))
