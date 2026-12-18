# Trending Radar

本地中文 GitHub Trending 阅读器，支持今天／本周／本月、8 种编程语言及全部语言，显示简介、Stars、Forks 和区间新增 Stars，沿用 GitHub 官方榜单顺序。

## 推荐运行：本机 Docker

需要 Docker Desktop 已启动。终端进入本项目，然后执行：

```sh
bash scripts/start.sh
```

首次运行会创建本地 `.env`（不入 Git）、构建镜像并启动容器。打开 <http://localhost:8000>。没有云端仓库时可先以本机直连模式使用；页面底部会明确显示当前模式。

若 Docker Hub 下载超时，可在 `.env` 设置 `PYTHON_IMAGE=public.ecr.aws/docker/library/python:3.11-slim`，通过 Amazon ECR Public 的 Docker Library 镜像入口构建，再重跑启动脚本。这只是基础镜像下载地址，不是运行时的数据通道，也不改变 Docker 全局配置。不同网络下可用性可能不同。

若依赖安装出现 `files.pythonhosted.org` 下载超时，可在 `.env` 设置 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`，使用清华 TUNA 的 PyPI 镜像。保持依赖锁定版本不变，不关闭 HTTPS 验证。

脚本会自动寻找 Docker Desktop 内的 CLI，即使 `docker` 不在 PATH 也能使用。首次构建需要下载 Python 镜像及依赖，可能受镜像仓库和 PyPI 的网络影响。

若终端中已有 `docker` 命令，日常管理可使用：

```sh
docker compose ps
docker compose logs --tail=100 radar
docker compose stop
docker compose up -d
```

否则将 `docker` 替换为 `/Applications/Docker.app/Contents/Resources/bin/docker`。容器设置 `restart: unless-stopped`，Docker 重启后会恢复之前未主动停止的容器；在 Docker Desktop 设置里开启登录时启动，可减少手动操作。电脑休眠或 Docker 退出期间本地更新暂停。

只监听本机 `127.0.0.1:8000`，使用非 root 用户，限制日志大小，SQLite 保存在 Compose 命名卷 `trending-radar_trending-data`。普通容器重启、重建或 `docker compose down` 不删除数据；**不要运行 `docker compose down -v`，它会删除数据卷。** 原先非 Docker 模式的 `data/cache.sqlite3` 不会被修改或自动导入；两者各自保存缓存。

端口占用时在 `.env` 修改 `RADAR_PORT=8001`，再执行启动脚本，访问相应端口。

## 数据通道与降级行为

1. 有可用本地缓存时立即展示，并在到期后后台刷新，网络超时不阻塞阅读。
2. 配置云端后，通过 GitHub Contents API 读取 `data` 分支的 `snapshot.json`。所有筛选共享快照、ETag 和至少 10 分钟的 API 检查间隔，无需用户 Token。成功读取后把全部筛选持久化，离线时也能查看此前未点开的语言；不会覆盖更新的本地数据。
3. 云端榜单采集不超过 12 小时则优先使用。云端未配置、读取失败、榜单缺失或过旧时，本机尝试直接抓取 GitHub Trending。
4. 本机也失败时，从已验证的云端及本地榜单中选择较新结果，并提示降级。失败和旧结果不会覆盖较新的成功数据。首次两路都失败且无缓存时返回 503。

页面的“数据采集于”表示实际抓取时间，读取快照、刷新页面及重启不会伪造该时间。采集来源显示“云端采集”或“本机直连”。后端默认每 10 分钟检查 3 个默认榜单及已缓存的筛选，浏览器每分钟向本机查询一次，刷新按钮遵循相同的缓存窗口。刷新时可能先返回旧结果，下一次轮询显示后台更新结果。

所有上游 HTTP 请求显式禁用环境代理。Docker 仍运行在本机网络环境中，不提供代理或跨网连通保证；系统级 VPN/透明网络路由不由应用控制。GitHub API 和榜单网页都不可达时，只能阅读已有缓存。点进 GitHub 仓库页面仍取决于浏览器网络。本应用不下载项目代码或代理 GitHub 详情页。

## 配置免费云端抓取（尚需公开仓库）

代码已提供工作流；只有将其发布到你自己的公开 GitHub 仓库并成功运行后，云端功能才真正上线。

1. 创建或选择一个公开仓库，将项目提交并推送到默认分支。`data` 分支专门保存快照，请不要用于其他代码；项目自己的 `.env`、虚拟环境和 SQLite 缓存不要上传。
2. 在 GitHub 的 Actions 页面确认允许 Actions 运行。工作流声明 `contents: write` 权限；若组织策略禁止，需要仓库管理员放开相应权限。手动运行 **Collect Trending boards**。
3. 成功后检查 `data` 分支出现 `snapshot.json`，以及任务 Summary 中的成功/失败榜单数。首次应争取 27 个组合全部成功；部分失败会明确告警并保留已有榜单，全失败则不发布。独立榜单保留真实采集时间。
4. 在本地 `.env` 设置 `CLOUD_REPOSITORY=你的账号/仓库名`，保留 `CLOUD_BRANCH=data`。执行启动脚本以重建配置；下一次刷新会尝试云端快照。通过 `/api/status` 确认仓库已配置，通过 `/api/trending` 的 `delivery` 确认实际选源。
5. 预期每 6 小时执行一次（北京时间约 04:23、10:23、16:23、22:23），支持手动触发。GitHub 的调度可能延迟，不能当作准点服务。公开仓库长期不活跃可能停用定时任务，应定期检查 Actions 页面并按平台提示重新启用；不要把“本机能打开缓存”误认为云端一直在运行。

标准公开仓库托管 runner 按现行政策可免费运行，本项目不创建付费资源。免费政策、Actions 权限及匿名 API 限额以 GitHub 实际规则为准。默认 API 请求量约每小时 6 次，筛选共享一次请求；其他应用可能共用出口 IP 的匿名配额，遇到限流会降级。

云端采集覆盖 3 × 9 = 27 个组合，最多并发 2 个、每榜最多 3 次尝试，成功间隔 1 秒。输出单一小于 900KB 的快照，避免 GitHub Contents API 大文件限制。历史 `data` 分支提交可用于排查；不会不断增加快照文件。

## 本地开发与验证

Python 3.11，建立 `.venv` 后：

```sh
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

直接运行 Python 不会自动读取 `.env`；需要在进程环境中显式设置 `CLOUD_REPOSITORY` 等变量。默认数据库 `data/cache.sqlite3`。

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m scripts.collect --output data/cloud-validation/snapshot.json
```

测试使用临时数据库、Mock HTTP 和故障注入，不依赖真实 GitHub。第二条命令会真实联网抓取全部榜单，结果放入已忽略的 `data/` 目录，不自动推送。

环境变量：

| 变量 | 默认值 | 含义 |
|---|---|---|
| `CLOUD_REPOSITORY` | 空 | 公开仓库 `owner/repo`；空为本机直连模式 |
| `CLOUD_BRANCH` | `data` | 快照分支 |
| `SYNC_INTERVAL_SECONDS` | `600` | 后端检查间隔，最低 60 秒；云端 API 最低 600 秒 |
| `TRENDING_DB` | `data/cache.sqlite3` | SQLite 文件路径；Compose 固定到数据卷 |
| `RADAR_PORT` | `8000` | Compose 本机端口 |
| `PYTHON_IMAGE` | `python:3.11-slim` | 构建使用的基础镜像，可显式切换 ECR Public 入口 |
| `PIP_INDEX_URL` | `https://pypi.org/simple` | 构建使用的 Python 包安装入口 |

`/health` 只表示服务存活；`/api/status` 返回当前配置和云端错误；`/api/trending?since=weekly&language=python` 返回榜单、时间、来源和状态。使用单 worker，多个 worker 会重复运行定时器与 API 请求。

完整实施状态、失败原因和实测结果见 [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)。
