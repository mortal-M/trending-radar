# Trending Radar

中文 GitHub Trending 阅读器。支持今天、本周、本月与编程语言筛选，显示项目简介、Stars、Forks 和区间新增 Stars。沿用官方排名，并非按项目创建时间排序的“新仓库榜”。

## 本地运行

```sh
cd /Users/mt/Developer/personal/trending-radar
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000 。停止服务按 Ctrl+C。

重新安装依赖：Python 3.11 创建 `.venv` 后执行 `.venv/bin/python -m pip install -r requirements.lock.txt`。

## 同步方式与网络边界

- 后端直接抓取 GitHub 官方 Trending HTML，无需 Token，不读取本机代理环境变量。浏览器只访问本应用；页面无外部字体、头像或脚本依赖。
- 后端每 10 分钟检查默认三个榜单及已缓存的筛选组合。首次查询筛选组合时同步抓取；页面每分钟查询服务端，刷新按钮也遵循 10 分钟缓存窗口。
- 时间范围与 GitHub 的 daily/weekly/monthly 对应，排名更新取决于 GitHub。没有官方 Trending 实时 API，因此不能保证秒级同步，也不承诺每日固定更新时间。
- 成功结果持久化于 `data/cache.sqlite3`。抓取失败保留原数据并显示缓存提示；从未成功获取时显示错误。页面结构变化可能导致解析失败，需维护解析器。
- **本机不能直连 GitHub 时，首次同步无法成功。** 若要在不开代理的国内网络使用，需把后端部署在同时满足“可访问 GitHub”和“用户可直连”的服务器上。链接到 GitHub 的项目详情仍取决于用户网络；本项目不代理仓库详情或代码下载。

## 部署

提供 Dockerfile。云服务器创建后，可构建并运行：

```sh
docker build -t trending-radar .
docker run -d --name trending-radar --restart unless-stopped -p 8000:8000 -v trending-data:/app/data trending-radar
```

服务容器使用非 root 用户。正式公网部署需配置域名、HTTPS 和访问策略。`/health` 仅代表服务存活，不代表已成功同步 GitHub。`/api/trending?since=weekly&language=python` 返回榜单及同步时间。

可通过 `SYNC_INTERVAL_SECONDS` 调整同步间隔（默认 600，最低 60 秒），通过 `TRENDING_DB` 指定 SQLite 路径。初期采用单进程运行；多 worker 会分别启动定时器，不建议直接开启。

## 验证

```sh
.venv/bin/python -m unittest discover -s tests -v
```

测试覆盖解析、空榜单保护、缓存复用与过期数据回退；真实上游可用性需另外联网验证。尚未部署公网、未配置 GitHub 远程仓库。
