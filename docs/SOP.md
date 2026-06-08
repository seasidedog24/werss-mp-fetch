# 微信公众号内容抓取 SOP（WeRSS）

> 核心脚本：`scripts/export-mp-corpus.py` · 输出：`data/corpus/<公众号名>/`
> 一键入口（面壁/OpenBMB）：`scripts/fetch-mianbi-openbmb-latest.sh`

整条链路的核心思路是 **「账号优先 + 增量幂等导出」**：先盯住目标号，触发 WeRSS 去微信侧发现新文章，再用 `manifest.jsonl` 去重落盘——重跑只落新文章。下面是按顺序执行、不可跳步的 5 个阶段，每阶段都附踩坑记录。

---

## Phase 0: 前置检查（每次必做）

```bash
# 1. WeRSS 服务是否在跑？
curl -sf http://localhost:8001/api/health && echo "OK" || echo "FAIL: WeRSS 未启动"

# 2. 微信 session 是否有效？（exit 0 = 正常；exit 1 = 需扫码或服务不可达）
python3 scripts/werss_health.py
```

**判断规则**：**exit 0** → session 有效，跳到 **Phase 2**；**exit 1** 或输出含「session 过期」「不可达」→ 必须先完成 **Phase 1**。

---

## Phase 1: 微信扫码授权（阻塞项，需人工）

**这一步无法自动完成，必须由用户用手机微信扫码。** 这是微信平台的安全机制，无技术绕过方案。

```bash
# 用浏览器打开 WeRSS 登录页（账号 admin / werss2026）
open 'http://localhost:8001'   # macOS；其他系统手动打开
```

登录后：页面会弹出「微信授权」二维码（没弹则点顶栏红色二维码图标）→ **手机微信扫码确认** → 显示「授权成功」后回来重新检查：

```bash
python3 scripts/werss_health.py   # 期望：exit 0
```

### 踩坑记录
- WeRSS 的「微信 session」和「WeRSS 管理后台登录」是两回事。后台用 admin/werss2026 登录后，还需要**微信扫码**才能让 WeRSS 调微信公众平台 API。
- session 有效期不固定（约 24–48h，最长一两周），过期后所有涉及微信平台的操作（搜索公众号、拉新文章、同步历史）都会失败。
- 建议把 `python3 scripts/werss_health.py` 挂定时任务 + 失败时推个提醒（飞书/钉钉/邮件），把链路做成「半自动」：平时不用盯，过期时被提醒去扫码即可。

---

## Phase 2: 确认目标公众号已订阅

```bash
python3 scripts/export-mp-corpus.py --list-mps
```

若目标号不在列表中，用任意一篇文章链接添加订阅：

```bash
python3 scripts/ingest-weixin-link.py "https://mp.weixin.qq.com/s/xxxxx"
```

添加后再 `--list-mps` 确认新号出现。示例两个号：

| 公众号 | WeRSS `mp_id` |
|--------|---------------|
| 面壁智能 | `MP_WXS_3873861865` |
| OpenBMB开源社区 | `MP_WXS_3947379767` |

> `mp_id` 是你自己 WeRSS 实例里的 ID，换实例后需用 `--list-mps` 重新核对。

### 踩坑记录
- `ingest-weixin-link.py` 返回 `added_mp` ≠ 号一定出现在 `--list-mps`。**session 过期时 `add_mp` 会「假成功」**——API 返回 ok 但没真正建 Feed。必须 session 有效时操作。
- 公众号在 WeRSS 中的**显示名**可能与预期不同。以 `--list-mps` 的 `mp_name` 为准。
- `--accounts` 用**子串匹配**（忽略大小写），`--accounts "面壁"` 能命中 `面壁智能`。

---

## Phase 3: 文章同步（含深度拉取）

默认同步只拉最新几页（`MAX_PAGE=3`），且遇到 3 篇已存在就停止。**抓最新**通常直接触发 update 即可：

```bash
TOKEN=$(curl -sf -X POST http://localhost:8001/api/v1/wx/auth/token \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'username=admin&password=werss2026' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# 触发同步（$MP_ID 换成 --list-mps 拿到的 ID）
curl -sf -H "Authorization: Bearer $TOKEN" "http://localhost:8001/api/v1/wx/mps/update/$MP_ID"
```

**需要全量历史**时，要 patch 容器解除两个深翻限制（改后必须 `docker restart werss`）：

```bash
docker exec werss sed -i 's/max_consecutive_existing = 3/max_consecutive_existing = 999/' \
  /app/core/wx/model/app.py /app/core/wx/model/web.py
docker exec werss sed -i 's/return date(2025, 12, 1)/return date(2020, 1, 1)/' /app/core/wx/base.py
docker restart werss && sleep 15
# 再用 end_page=50 触发深度同步：.../update/$MP_ID?start_page=0&end_page=50
```

### 踩坑记录
- **默认行为**：从最新往回翻，连续 3 篇已存在就停（`max_consecutive_existing=3`），导致拉过一轮的号翻不到更早页。
- **`collect_start_date`**：默认 `2025-12-01`，更早的会被跳过。
- **补丁不持久**：`docker restart` 后补丁仍在，但 `docker rm` + `docker run` 重建会丢；需持久化用 `docker commit werss werss:patched`。
- **同步是异步的**：API 立即返回，后台逐页抓；用 `docker logs werss --tail 30` 看进度，等 `item end` 再查篇数。
- 抓最新通常不需要深翻补丁。

---

## Phase 4: 导出（增量幂等）

```bash
# 干跑（只统计不写文件）
python3 scripts/export-mp-corpus.py --accounts "面壁智能,OpenBMB开源社区" --dry-run

# 真实导出（纯文本）
python3 scripts/export-mp-corpus.py --accounts "面壁智能,OpenBMB开源社区" --out data/corpus

# Markdown 格式
python3 scripts/export-mp-corpus.py --accounts "面壁" --out data/corpus --format md   # 需 pip install markdownify
```

### 踩坑记录
- WeRSS 文章列表接口常**不返回正文**，脚本内置 `by_article` 逐篇补全文（每篇 3–5s，故首次较慢；增量只补新文章所以通常快）。
- **幂等**：重跑读 `manifest.jsonl` 跳过已导出，要强制重导需删对应 `manifest.jsonl`。
- 输出文件名 `{YYYYMMDD}_{标题}.txt`，特殊字符替换为下划线。

---

## Phase 4b: defuddle 兜底（WeRSS 拿不到正文时）

WeRSS 列表为空、`by_article` 也失败的文章，可用 **defuddle 直接抓微信文章页**绕过 WeRSS（不依赖 session）：

```bash
npm install -g defuddle   # 已装可跳过
defuddle parse "https://mp.weixin.qq.com/s/xxxxx"
```

> 关键区分：**「发现新文章列表」必须微信 session（扫码，无解）；「拿已知文章正文」可用 defuddle 这条不依赖 session 的备路。** 扫码只卡前者。

### 踩坑记录
- defuddle 不经过 WeRSS，直连微信文章页，不受 session 状态影响。
- 被删文章返回「该内容已被发布者删除」，无法恢复。
- 连续快速请求可能触发限流/验证码，每篇间隔 0.5–1s。

---

## Phase 5: 验证

```bash
ls data/corpus/
cat data/corpus/_meta.json | python3 -m json.tool
head -10 data/corpus/面壁智能/*.txt | head -30
```

---

## 排障速查

| 症状 | 原因 | 解法 |
|------|------|------|
| 一键脚本第 1 步就 FAIL 提示扫码 | 微信 session 过期（会反复发生） | 打开 `localhost:8001` 点红色二维码，手机微信扫码 |
| `--list-mps` 连接失败 | WeRSS 未启动 / URL 错 | `docker ps \| grep werss`；检查 `WERSS_BASE_URL` |
| `add_mp` 返回 ok 但号不出现 | session 过期假成功 | 先扫码再重新 `ingest-weixin-link.py` |
| 写出 0 篇 | 无 content 且 `by_article` 失败 | session 过期 → 扫码；仍不行用 defuddle |
| 文章数一直不涨 | `max_consecutive_existing=3` + `collect_start_date` 卡住 | Phase 3 深翻补丁 |
| 补丁后仍不变 | 容器未重启，旧 bytecache | `docker restart werss` 再触发 |
| 脚本报 `env: bash\r` / 语法错误 | 文件被改成 CRLF 换行 | `perl -i -pe 's/\r$//' <脚本>` |
| 导出内容是 CSS/JS 乱码 | `by_article` 触发反爬返回验证页 | 脚本已内置拦截；删坏文件 + 清 manifest 后重跑 |
| `搜索公众号失败,请重新扫码授权` | session 过期 | Phase 1 扫码 |
