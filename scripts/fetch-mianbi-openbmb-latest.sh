#!/usr/bin/env bash
# 抓取「面壁智能」+「OpenBMB开源社区」两个公众号的最新文章。
#
# 思路（账号优先 → 增量入库）：
#   1. 校验 WeRSS 服务 + 微信 session（session 失效必须先人工扫码，见 docs/SOP.md）
#   2. 触发这两个号的 WeRSS update，让 WeRSS 去微信侧发现「新发布」的文章
#   3. 用 export-mp-corpus 增量导出（manifest 去重，只落新文章）
#
# 用法：
#   ./scripts/fetch-mianbi-openbmb-latest.sh            # 正常增量抓取
#   ./scripts/fetch-mianbi-openbmb-latest.sh --dry-run  # 只统计不写文件
set -euo pipefail

cd "$(dirname "$0")/.."

WERSS_BASE_URL="${WERSS_BASE_URL:-http://localhost:8001}"
WERSS_USERNAME="${WERSS_USERNAME:-admin}"
WERSS_PASSWORD="${WERSS_PASSWORD:-werss2026}"

# WeRSS 里的 mp_id（用 `python3 scripts/export-mp-corpus.py --list-mps` 核对）
MIANBI_MP_ID="MP_WXS_3873861865"   # 面壁智能
OPENBMB_MP_ID="MP_WXS_3947379767"  # OpenBMB开源社区
ACCOUNTS="面壁智能,OpenBMB开源社区"

DRY_RUN=""
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN="--dry-run"

echo "==> [1/3] 校验 WeRSS 服务 + 微信 session"
if ! curl -sf -m 5 "${WERSS_BASE_URL}/api/health" >/dev/null; then
  echo "FAIL: WeRSS 服务不可达（${WERSS_BASE_URL}）。先确认容器存活：docker ps | grep werss" >&2
  exit 1
fi
# exit 0 = session 有效；exit 1 = 需扫码（打开 ${WERSS_BASE_URL} 用手机微信扫码）
if ! python3 scripts/werss_health.py; then
  echo "FAIL: 微信 session 可能已过期。打开 ${WERSS_BASE_URL}（admin/${WERSS_PASSWORD}）点红色二维码扫码授权后重试。" >&2
  exit 1
fi

echo "==> [2/3] 触发两个号的 WeRSS update（发现新文章）"
TOKEN=$(curl -sf -X POST "${WERSS_BASE_URL}/api/v1/wx/auth/token" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d "username=${WERSS_USERNAME}&password=${WERSS_PASSWORD}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

for mp in "${MIANBI_MP_ID}" "${OPENBMB_MP_ID}"; do
  echo "    update ${mp} ..."
  curl -sf -H "Authorization: Bearer ${TOKEN}" \
    "${WERSS_BASE_URL}/api/v1/wx/mps/update/${mp}" >/dev/null || \
    echo "    WARN: update ${mp} 返回非 0，继续（可能只是无新文章）" >&2
done
# update 是异步的，给后台线程一点时间逐页抓取
echo "    等待后台抓取（15s）..."
sleep 15

echo "==> [3/3] 增量导出（manifest 去重，只落新文章）"
python3 scripts/export-mp-corpus.py --accounts "${ACCOUNTS}" --out data/corpus ${DRY_RUN}

echo "==> 完成。输出：data/corpus/面壁智能/ 与 data/corpus/OpenBMB开源社区/"
