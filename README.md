# werss-mp-fetch

通过 [WeRSS](https://github.com/cooderl/wewe-rss) 抓取**微信公众号最新文章**的一套小工具 + SOP。
开箱即用的示例是「面壁智能 + OpenBMB开源社区」两个号，但脚本对任意已订阅公众号通用。

> 核心思路：**账号优先 + 增量幂等导出**——先盯住目标号，触发 WeRSS 去微信侧发现新文章，
> 再用 `manifest.jsonl` 去重落盘，重跑只落新文章。

## 这个仓库有什么

```
scripts/
  werss-setup.sh                   # 一键部署/管理 WeRSS（Docker）
  fetch-mianbi-openbmb-latest.sh   # 一键入口：健康检查 → 触发 update → 增量导出
  export-mp-corpus.py              # 导出主脚本（分页 + by_article 补全文 + manifest 去重，纯标准库）
  ingest-weixin-link.py            # 用一篇文章链接解析并订阅新公众号（纯标准库）
  werss_health.py                  # WeRSS 健康 + 微信 session 新鲜度自检（纯标准库）
docs/
  部署WeRSS.md                      # 从零部署 WeRSS（前置条件）
  SOP.md                           # 完整 5 阶段操作手册 + 全部踩坑点
  思路与交接.md                     # 设计思路、范式（账号优先）、扫码自动化的边界
```

无第三方 Python 依赖（全部标准库）；可选 `markdownify`（Markdown 导出）和 `defuddle`（正文兜底）。

## 前置条件

1. 本机已部署并运行 WeRSS（默认 `http://localhost:8001`，跑在 Docker 里）。
   还没部署？→ 一键 `./scripts/werss-setup.sh`，步骤见 **[docs/部署WeRSS.md](docs/部署WeRSS.md)**。
2. 已用手机微信扫码授权过 WeRSS（**session 会过期，约 24–48h，需重新扫码**，详见 `docs/SOP.md`）。

环境变量（有默认值，按需覆盖）：`WERSS_BASE_URL` / `WERSS_USERNAME` / `WERSS_PASSWORD`。

## 快速开始

```bash
# 0. 自检（exit 0 = 可用；exit 1 = 服务不可达或需扫码）
python3 scripts/werss_health.py

# 1. 看 WeRSS 里已订阅哪些号 + 各自 mp_id
python3 scripts/export-mp-corpus.py --list-mps

# 2. 一键抓「面壁 + OpenBMB」最新（增量，只落新文章）
./scripts/fetch-mianbi-openbmb-latest.sh
./scripts/fetch-mianbi-openbmb-latest.sh --dry-run   # 只统计不写文件

# 3. 抓任意已订阅的号
python3 scripts/export-mp-corpus.py --accounts "量子位,机器之心" --out data/corpus
```

完整流程、深度历史拉取、defuddle 正文兜底、排障速查 → 见 **[docs/SOP.md](docs/SOP.md)**。
设计思路与「扫码为什么无法全自动」→ 见 **[docs/思路与交接.md](docs/思路与交接.md)**。

## 关键认知（一句话）

- 「**发现新文章列表**」必须微信 session（扫码，微信安全机制，无技术绕过）；
- 「**拿已知文章正文**」可用 defuddle 直连文章页绕过 WeRSS（不依赖 session）；
- 扫码只卡前者，所以现实形态是「**过期提醒 + 半自动**」，而非全自动。
