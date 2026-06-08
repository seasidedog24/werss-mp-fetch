# 部署 WeRSS

本仓库的抓取脚本依赖一个本机运行的 WeRSS 实例。WeRSS 把「微信公众号 → 标准 HTTP API」
桥接出来，用 Docker + 无头浏览器 + 微信公众平台 API 实现。

## 前置

- Docker Desktop（已安装并运行）
- 一个用于扫码授权的手机微信

## 一键部署

```bash
# 首次部署（克隆源码 → 写 .env → 构建镜像 → 启动容器）
./scripts/werss-setup.sh

# 常用管理
./scripts/werss-setup.sh status   # 看运行状态 + API 可达性
./scripts/werss-setup.sh logs     # 跟日志
./scripts/werss-setup.sh stop     # 停
./scripts/werss-setup.sh start    # 启
```

可用环境变量覆盖默认：

| 变量 | 默认 | 说明 |
|------|------|------|
| `WERSS_REPO` | `https://github.com/wang-h/werss.git` | WeRSS 源码仓库 |
| `WERSS_DIR` | `$HOME/werss` | 本地克隆目录（含 `.env` 和 `data/`） |
| `WERSS_PORT` | `8001` | 对外端口 |

> ⚠️ `.env` 里 `WERSS_USERNAME/WERSS_PASSWORD` 默认是 `admin/werss2026`，
> **部署后请改掉默认密码**，再把抓取脚本侧的 `WERSS_USERNAME/WERSS_PASSWORD` 环境变量对齐。

## 部署后必做：扫码授权

1. 浏览器打开 `http://localhost:8001`，用 `.env` 里的账号密码登录后台。
2. 点顶栏**红色二维码图标**，用**手机微信扫码**并在手机上确认。
3. 在前端**添加目标公众号**（也可用 `python3 scripts/ingest-weixin-link.py <文章链接>`）。
4. 自检：`python3 scripts/werss_health.py`（exit 0 即就绪）。

## 关于 session 过期

微信登录态（session）约 24–48h 过期，过期后无法发现新文章，**需重新扫码**——这是微信平台
安全机制，无技术绕过。建议把 `werss_health.py` 挂定时任务 + 失败推提醒（可在 `.env` 配
`FEISHU_WEBHOOK`），做成「过期提醒 + 半自动」。详见 [docs/思路与交接.md](思路与交接.md)。

## 排障

| 症状 | 解法 |
|------|------|
| `docker build` 慢/失败（国内） | 脚本已优先用 `Dockerfile.cn`；或配置 Docker 镜像加速 |
| 端口被占 | `WERSS_PORT=8002 ./scripts/werss-setup.sh` |
| 容器起不来 | `./scripts/werss-setup.sh logs` 看日志；`docker rm werss` 后重部署 |
| API 不可达 | 确认容器 `Up`：`docker ps | grep werss` |

更多抓取层面的踩坑见 [docs/SOP.md](SOP.md)。
