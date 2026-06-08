#!/usr/bin/env bash
# WeRSS 一键部署/管理脚本（macOS，依赖 Docker Desktop）
#
# 用法：
#   ./scripts/werss-setup.sh          # 首次部署
#   ./scripts/werss-setup.sh start    # 启动已部署的服务
#   ./scripts/werss-setup.sh stop     # 停止服务
#   ./scripts/werss-setup.sh status   # 查看状态
#   ./scripts/werss-setup.sh logs     # 查看日志
#
# 说明：WeRSS 把「微信公众号 → 标准 HTTP API」桥接出来。部署后还需用手机微信
# 扫码授权（session 会过期，约 24-48h，详见 docs/SOP.md）。

set -euo pipefail

WERSS_REPO="${WERSS_REPO:-https://github.com/wang-h/werss.git}"
WERSS_DIR="${WERSS_DIR:-$HOME/werss}"
WERSS_PORT="${WERSS_PORT:-8001}"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
log()  { echo -e "${GREEN}[werss]${NC} $*"; }
warn() { echo -e "${YELLOW}[werss]${NC} $*"; }
err()  { echo -e "${RED}[werss]${NC} $*" >&2; }

check_docker() {
    if ! command -v docker &>/dev/null; then
        err "Docker 未安装。请先安装 Docker Desktop。"
        exit 1
    fi
    if ! docker info &>/dev/null 2>&1; then
        err "Docker 未运行。请先启动 Docker Desktop。"
        exit 1
    fi
    log "Docker 就绪 ✓"
}

cmd_deploy() {
    check_docker

    if [ -d "$WERSS_DIR" ]; then
        warn "$WERSS_DIR 已存在，执行 git pull 更新..."
        cd "$WERSS_DIR" && git pull
    else
        log "克隆 WeRSS 源码..."
        git clone "$WERSS_REPO" "$WERSS_DIR"
    fi

    cd "$WERSS_DIR"

    if [ ! -f .env ]; then
        log "创建 .env 配置..."
        cat > .env <<'ENVEOF'
# WeRSS 环境变量
DB=sqlite:///data/db.db
WERSS_USERNAME=admin
WERSS_PASSWORD=werss2026
PORT=8001
ENABLE_JOB=True
THREADS=2
MAX_PAGE=3
SPAN_INTERVAL=30
DEBUG=False
BROWSER_TYPE=firefox
INSTALL=True

# 二维码/Token 过期提醒 Webhook（可选，填入后生效）
# FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx

# AI 标签提取（可选）
# OPENAI_API_KEY=sk-xxx
# OPENAI_BASE_URL=https://api.deepseek.com
# OPENAI_MODEL=deepseek-chat
# ARTICLE_TAG_AUTO_EXTRACT=True
# ARTICLE_TAG_EXTRACT_METHOD=ai
ENVEOF
        warn ".env 已创建，请务必修改默认密码：$WERSS_DIR/.env"
    fi

    log "构建并启动 WeRSS..."
    if [ -f Dockerfile.cn ]; then
        docker build -f Dockerfile.cn -t werss:latest .   # 国内网络优先
    else
        docker build -t werss:latest .
    fi

    docker run -d \
        --name werss \
        --restart unless-stopped \
        -p "${WERSS_PORT}:8001" \
        --env-file .env \
        -v "$WERSS_DIR/data:/app/data" \
        werss:latest

    log "WeRSS 已启动！"
    log "  前端界面: http://localhost:${WERSS_PORT}"
    log "  API 文档: http://localhost:${WERSS_PORT}/api/docs"
    log "  登录账号: 见 .env 中的 WERSS_USERNAME / WERSS_PASSWORD"
    echo ""
    warn "下一步：浏览器打开上述地址登录 → 点红色二维码 → 手机微信扫码授权 → 在前端添加目标公众号。"
    warn "微信 session 会过期，需重新扫码。可配置 FEISHU_WEBHOOK 接收过期提醒（见 docs/思路与交接.md）。"
}

cmd_start() {
    check_docker
    if docker ps -a --format '{{.Names}}' | grep -q '^werss$'; then
        docker start werss
        log "WeRSS 已启动: http://localhost:${WERSS_PORT}"
    else
        err "WeRSS 容器不存在，请先运行 $0 deploy"
        exit 1
    fi
}

cmd_stop() {
    if docker ps --format '{{.Names}}' | grep -q '^werss$'; then
        docker stop werss
        log "WeRSS 已停止"
    else
        warn "WeRSS 未在运行"
    fi
}

cmd_status() {
    if docker ps --format '{{.Names}}' | grep -q '^werss$'; then
        log "WeRSS 运行中"
        docker ps --filter name=werss --format "table {{.Status}}\t{{.Ports}}"
        echo ""
        curl -sf "http://localhost:${WERSS_PORT}/api/health" && log " API 可达 ✓" || warn "API 未响应"
    else
        warn "WeRSS 未在运行"
    fi
}

cmd_logs() { docker logs -f --tail 100 werss; }

case "${1:-deploy}" in
    deploy)  cmd_deploy ;;
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    status)  cmd_status ;;
    logs)    cmd_logs ;;
    *)
        echo "用法: $0 {deploy|start|stop|status|logs}"
        exit 1
        ;;
esac
