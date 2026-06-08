#!/usr/bin/env python3
"""
从 WeRSS 分页导出指定公众号的全文语料（纯文本或 Markdown），供训练等用途。

依赖：WeRSS 服务可访问（默认 http://localhost:8001），环境变量 WERSS_* 与 sentinel-monitor 一致。

用法示例：
  python3 scripts/export-mp-corpus.py --list-mps
  python3 scripts/export-mp-corpus.py --all-own --out data/corpus
  python3 scripts/export-mp-corpus.py --accounts "面壁智能,OpenBMB开源社区" --out data/corpus
  python3 scripts/export-mp-corpus.py --all-mps --exclude "面壁智能,OpenBMB开源社区,TsinghuaNLP" --out data/corpus
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

# 与 data/sentinel/entity_registry.json 的 own_mp_accounts 对齐（导出默认 --all-own）；此处含 THUNLP 子串别名
DEFAULT_OWN_MP_NAMES: frozenset[str] = frozenset({
    "面壁智能",
    "OpenBMB开源社区",
    "面壁小钢炮",
    # 清华 NLP：WeRSS 显示名多为 TsinghuaNLP；保留 THUNLP/语言与认知实验室 作子串别名
    "TsinghuaNLP",
    "语言与认知实验室",
    "THUNLP",
})

WERSS_BASE_URL = os.environ.get("WERSS_BASE_URL", "http://localhost:8001")
WERSS_USERNAME = os.environ.get("WERSS_USERNAME", "admin")
WERSS_PASSWORD = os.environ.get("WERSS_PASSWORD", "werss2026")

PAGE_LIMIT = 100


class _StripHTMLParser(HTMLParser):
    """将 HTML 转为纯文本（stdlib，无 bs4 依赖）。"""

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip = True
        elif t in ("br",):
            self._chunks.append("\n")
        elif t in ("p", "div", "section", "article", "h1", "h2", "h3", "h4", "li"):
            if self._chunks and not str(self._chunks[-1]).endswith("\n"):
                self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip = False
        elif t in ("p", "div", "section", "article", "h1", "h2", "h3", "h4", "li", "tr"):
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        raw = unescape(raw)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


_VERIFY_PAGE_MARKERS = (
    "secitptpage/verify",
    "PAGE_MID='mmbizwap:",
    "var cgiData",
    "cap_appid",
)


_JUNK_CONTENT_MARKERS = (
    "window.__ajaxTransferConfig",
    "window.logs.pagetime",
    "pass_ticket",
    "isInWeixinApp",
)


def _is_wechat_junk_content(html: str) -> bool:
    """检测微信返回的非正文内容：人机验证页、纯 JS 脚本、参数错误页等。"""
    if not html:
        return False
    snippet = html[:6000]
    if sum(1 for m in _VERIFY_PAGE_MARKERS if m in snippet) >= 2:
        return True
    if sum(1 for m in _JUNK_CONTENT_MARKERS if m in snippet) >= 2:
        return True
    stripped = snippet.strip()
    if stripped.startswith(("String.prototype.", "var ", "window.", "(function")):
        return True
    return False


def html_to_plain(html: str) -> str:
    if not html or not html.strip():
        return ""
    p = _StripHTMLParser()
    try:
        p.feed(html)
        p.close()
        return p.get_text()
    except Exception:
        # 兜底：粗暴去标签
        text = re.sub(r"<[^>]+>", " ", html)
        return unescape(re.sub(r"\s+", " ", text)).strip()


def html_to_markdown(html: str) -> str:
    try:
        from markdownify import markdownify as md  # type: ignore[import-untyped]
    except ImportError:
        print(
            "[export-mp-corpus] 未安装 markdownify，已退回纯文本。"
            " 安装: pip3 install markdownify",
            file=sys.stderr,
        )
        return html_to_plain(html)
    # 与 WeRSS content_format.markdown 思路类似
    return md(html, heading_style="ATX", bullets="-*+", strip=["script", "style"])


def _werss_login() -> str | None:
    form = f"username={WERSS_USERNAME}&password={WERSS_PASSWORD}"
    req = Request(
        f"{WERSS_BASE_URL}/api/v1/wx/auth/token",
        data=form.encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read())
        return str(body.get("access_token") or "")
    except (HTTPError, URLError, OSError, json.JSONDecodeError, ValueError) as e:
        print(f"[export-mp-corpus] 登录失败: {e}", file=sys.stderr)
        return None


def fetch_content_by_article_url(url: str) -> str:
    """列表接口常不返回 content 字段，用与 sentinel-monitor 相同的 by_article 补全文。"""
    if not url or "mp.weixin.qq.com" not in url:
        return ""
    token = _werss_login()
    if not token:
        return ""
    enc = quote(url, safe="")
    req = Request(
        f"{WERSS_BASE_URL}/api/v1/wx/mps/by_article?url={enc}",
        headers={"Authorization": f"Bearer {token}"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=90) as resp:
            body = json.loads(resp.read())
        data = body.get("data", {})
        if isinstance(data, dict):
            content = data.get("content") or ""
            if content and len(content.strip()) > 80:
                if _is_wechat_junk_content(content):
                    print("[export-mp-corpus] by_article 返回非正文内容，跳过", file=sys.stderr)
                    return ""
                return content
    except (HTTPError, URLError, OSError, json.JSONDecodeError, ValueError) as e:
        print(f"[export-mp-corpus] by_article 失败: {e}", file=sys.stderr)
    return ""


def _werss_get(path: str, params: dict[str, str]) -> Any | None:
    token = _werss_login()
    if not token:
        return None
    qs = "?" + urlencode(params)
    url = f"{WERSS_BASE_URL}{path}{qs}"
    req = Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())
    except (HTTPError, URLError, OSError, json.JSONDecodeError, ValueError) as e:
        print(f"[export-mp-corpus] GET {path} 失败: {e}", file=sys.stderr)
        return None


def _unwrap_data(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    if body.get("code") not in (0, None) and body.get("code") != "0":
        msg = body.get("message") or body.get("msg") or body
        print(f"[export-mp-corpus] API 业务码非 0: {msg}", file=sys.stderr)
    data = body.get("data")
    if isinstance(data, dict):
        return data
    return {}


def list_all_mps() -> list[dict[str, Any]]:
    """分页拉取全部公众号。"""
    out: list[dict[str, Any]] = []
    offset = 0
    total_expect: int | None = None
    while True:
        raw = _werss_get(
            "/api/v1/wx/mps",
            {"limit": str(PAGE_LIMIT), "offset": str(offset)},
        )
        if raw is None:
            break
        data = _unwrap_data(raw)
        if total_expect is None:
            t = data.get("total")
            if isinstance(t, int):
                total_expect = t
        items = data.get("list")
        if not isinstance(items, list):
            items = []
        out.extend([x for x in items if isinstance(x, dict)])
        if len(items) < PAGE_LIMIT:
            break
        offset += PAGE_LIMIT
        if total_expect is not None and offset >= total_expect:
            break
    return out


def normalize_publish_ts(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        pt = int(raw)
    except (TypeError, ValueError):
        return None
    if pt > 10_000_000_000:
        pt = pt // 1000
    return pt


def sanitize_filename_component(name: str, max_len: int = 80) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name.strip())
    s = re.sub(r"\s+", "_", s)
    if len(s) > max_len:
        s = s[:max_len]
    return s or "untitled"


def match_mp(mp: dict[str, Any], tokens: list[str]) -> bool:
    """tokens 任一与 mp_name 子串匹配（忽略大小写、空白）。"""
    name = (mp.get("mp_name") or mp.get("name") or "").strip()
    norm = re.sub(r"\s+", "", name.lower())
    for t in tokens:
        tt = re.sub(r"\s+", "", t.strip().lower())
        if not tt:
            continue
        if tt in norm or norm in tt:
            return True
        if tt in name.lower() or name.lower() in tt:
            return True
    return False


def fetch_articles_for_mp(mp_id: str) -> list[dict[str, Any]]:
    """拉取某公众号全部含正文文章（分页）。"""
    all_rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        raw = _werss_get(
            "/api/v1/wx/articles",
            {
                "mp_id": mp_id,
                "has_content": "true",
                "limit": str(PAGE_LIMIT),
                "offset": str(offset),
            },
        )
        if raw is None:
            break
        data = _unwrap_data(raw)
        items = data.get("list")
        if not isinstance(items, list):
            items = []
        for art in items:
            if isinstance(art, dict):
                all_rows.append(art)
        total = data.get("total")
        if len(items) < PAGE_LIMIT:
            break
        offset += PAGE_LIMIT
        if isinstance(total, int) and offset >= total:
            break
    return all_rows


def load_exported_ids(manifest_path: Path) -> set[str]:
    ids: set[str] = set()
    if not manifest_path.is_file():
        return ids
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            aid = row.get("article_id")
            if aid:
                ids.add(str(aid))
        except json.JSONDecodeError:
            continue
    return ids


def export_mp(
    mp: dict[str, Any],
    out_root: Path,
    fmt: str,
    *,
    dry_run: bool,
) -> tuple[int, int, int]:
    """返回 (写出篇数, 跳过篇数, 总字数)。"""
    mp_id = str(mp.get("id") or mp.get("mp_id") or "")
    mp_name = str(mp.get("mp_name") or mp.get("name") or "unknown")
    if not mp_id:
        print(f"[export-mp-corpus] 跳过无 mp_id: {mp_name}", file=sys.stderr)
        return 0, 0, 0

    safe_dir = sanitize_filename_component(mp_name, 60)
    target = out_root / safe_dir
    manifest_path = target / "manifest.jsonl"

    articles = fetch_articles_for_mp(mp_id)
    written = 0
    skipped = 0
    chars = 0

    if dry_run:
        print(f"  [dry-run] {mp_name} ({mp_id}): {len(articles)} 条含正文")
        return 0, 0, 0

    target.mkdir(parents=True, exist_ok=True)
    existing = load_exported_ids(manifest_path)

    for art in articles:
        aid = str(art.get("id") or art.get("article_id") or "")
        if aid and aid in existing:
            skipped += 1
            continue
        title = str(art.get("title") or "untitled")
        url = str(art.get("url") or art.get("link") or "")
        content = (art.get("content") or "").strip()
        if _is_wechat_junk_content(content):
            content = ""
        if not content and url:
            content = fetch_content_by_article_url(url).strip()
        if not content:
            skipped += 1
            continue

        if fmt == "md":
            body_out = html_to_markdown(content)
            ext = ".md"
        else:
            body_out = html_to_plain(content)
            ext = ".txt"

        ts = normalize_publish_ts(
            art.get("publish_time") or art.get("published_at") or art.get("created_at")
        )
        if ts:
            date_prefix = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m%d")
        else:
            date_prefix = "unknown_date"

        base = f"{date_prefix}_{sanitize_filename_component(title, 70)}"
        fname = base + ext
        fpath = target / fname
        n = 1
        while fpath.exists():
            fname = f"{base}_{n}{ext}"
            fpath = target / fname
            n += 1

        header = f"title: {title}\nurl: {url}\nmp_name: {mp_name}\narticle_id: {aid}\n\n"
        fpath.write_text(header + body_out + "\n", encoding="utf-8")

        wc = len(body_out)
        chars += wc
        rec = {
            "article_id": aid,
            "title": title,
            "url": url,
            "mp_id": mp_id,
            "mp_name": mp_name,
            "publish_ts": ts,
            "word_chars": wc,
            "file": str(fpath.relative_to(out_root)),
            "format": fmt,
            "exported_at": datetime.now(timezone.utc).isoformat(),
        }
        with manifest_path.open("a", encoding="utf-8") as mf:
            mf.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if aid:
            existing.add(aid)
        written += 1

    return written, skipped, chars


def cmd_list_mps() -> int:
    mps = list_all_mps()
    if not mps:
        print("[export-mp-corpus] 未获取到公众号列表（WeRSS 是否已启动？WERSS_BASE_URL 是否正确？）", file=sys.stderr)
        return 1
    print(f"{'mp_name':<40} {'mp_id':<28} {'articles':>8}")
    print("-" * 88)
    for mp in sorted(mps, key=lambda x: str(x.get("mp_name") or "")):
        name = str(mp.get("mp_name") or mp.get("name") or "?")
        mid = str(mp.get("id") or mp.get("mp_id") or "?")
        stats = mp.get("article_stats") or {}
        ac = mp.get("article_count", "?")
        print(f"{name:<40} {mid:<28} {str(ac):>8}")
    print(f"\n共 {len(mps)} 个公众号。")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="从 WeRSS 导出公众号全文语料")
    p.add_argument("--out", type=Path, default=Path("data/corpus"), help="输出根目录")
    p.add_argument(
        "--accounts",
        type=str,
        default="",
        help="逗号分隔的公众号名子串，用于匹配 WeRSS 中的 mp_name",
    )
    p.add_argument(
        "--all-own",
        action="store_true",
        help=f"导出默认自有号（集合大小 {len(DEFAULT_OWN_MP_NAMES)}，见脚本内 DEFAULT_OWN_MP_NAMES）",
    )
    p.add_argument(
        "--all-mps",
        action="store_true",
        help="导出 WeRSS 中全部已订阅公众号（可与 --exclude 联用排除若干 mp_name）",
    )
    p.add_argument(
        "--exclude",
        type=str,
        default="",
        help="逗号分隔子串，与 mp_name 子串匹配（同 --accounts）的公众号不导出",
    )
    p.add_argument("--format", choices=("txt", "md"), default="txt", help="正文格式")
    p.add_argument("--list-mps", action="store_true", help="仅列出 WeRSS 中全部公众号与 mp_id，然后退出")
    p.add_argument("--dry-run", action="store_true", help="只统计匹配到的公众号与文章数，不写文件")
    args = p.parse_args()

    if args.list_mps:
        return cmd_list_mps()

    if args.all_mps and (args.all_own or args.accounts.strip()):
        p.error("--all-mps 不能与 --all-own / --accounts 同时使用")

    exclude_tokens = [x.strip() for x in args.exclude.split(",") if x.strip()]

    tokens: list[str] = []
    if args.all_own:
        tokens.extend(sorted(DEFAULT_OWN_MP_NAMES))
    if args.accounts.strip():
        tokens.extend([x.strip() for x in args.accounts.split(",") if x.strip()])

    if not args.all_mps and not tokens:
        p.error("请指定 --accounts、--all-own 或 --all-mps")

    mps = list_all_mps()
    if not mps:
        print("[export-mp-corpus] 无法拉取公众号列表", file=sys.stderr)
        return 1

    selected: list[dict[str, Any]] = []
    if args.all_mps:
        for mp in mps:
            if exclude_tokens and match_mp(mp, exclude_tokens):
                continue
            selected.append(mp)
    else:
        for mp in mps:
            if match_mp(mp, tokens):
                selected.append(mp)

    if not selected:
        print(
            "[export-mp-corpus] 没有匹配的公众号。请先用 --list-mps 查看 WeRSS 中的准确名称，"
            "再调整 --accounts 子串；若尚未订阅，可运行 scripts/corpus-add-weixin-samples.sh "
            "或 scripts/ingest-weixin-link.py 添加样例链接以自动订阅。",
            file=sys.stderr,
        )
        return 1

    out_root: Path = args.out
    if not args.dry_run:
        out_root.mkdir(parents=True, exist_ok=True)

    req_label: list[str]
    if args.all_mps:
        req_label = ["__all_mps__"]
        if exclude_tokens:
            req_label.append("exclude:" + ",".join(exclude_tokens))
    else:
        req_label = tokens

    summary: dict[str, Any] = {
        "werss_base_url": WERSS_BASE_URL,
        "format": args.format,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "accounts_requested": req_label,
        "mps": [],
    }

    total_written = 0
    total_skipped = 0
    total_chars = 0

    for mp in selected:
        name = str(mp.get("mp_name") or "?")
        w, sk, ch = export_mp(mp, out_root, args.format, dry_run=args.dry_run)
        total_written += w
        total_skipped += sk
        total_chars += ch
        summary["mps"].append(
            {
                "mp_name": name,
                "mp_id": str(mp.get("id") or mp.get("mp_id") or ""),
                "written": w,
                "skipped_existing_or_empty": sk,
                "chars": ch,
            }
        )
        if not args.dry_run:
            print(f"  {name}: 写出 {w} 篇, 跳过 {sk}, 字数约 {ch}")

    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    summary["total_written"] = total_written
    summary["total_skipped"] = total_skipped
    summary["total_chars"] = total_chars

    meta_path = out_root / "_meta.json"
    if not args.dry_run:
        meta_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n完成。元数据: {meta_path}")
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))

    return 0


if __name__ == "__main__":
    sys.exit(main())
