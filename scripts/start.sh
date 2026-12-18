#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v docker >/dev/null 2>&1; then
  docker_bin=$(command -v docker)
elif [ -x /Applications/Docker.app/Contents/Resources/bin/docker ]; then
  docker_bin=/Applications/Docker.app/Contents/Resources/bin/docker
else
  echo '未找到 Docker，请先安装并启动 Docker Desktop。' >&2
  exit 1
fi
# Docker credential helpers also need to be discoverable.
export PATH="$(dirname "$docker_bin"):$PATH"
if ! "$docker_bin" info >/dev/null 2>&1; then
  echo 'Docker 引擎尚未就绪，请打开 Docker Desktop 后重试。' >&2
  exit 1
fi
if [ ! -f .env ]; then
  cp .env.example .env
fi
"$docker_bin" compose up -d --build --wait --wait-timeout 90
port=$("$docker_bin" compose port radar 8000)
printf 'Trending Radar 已启动： http://%s\n' "$port"
printf '首次获取可能需要几十秒；云端仓库配置状态请查看页面底部。\n'
