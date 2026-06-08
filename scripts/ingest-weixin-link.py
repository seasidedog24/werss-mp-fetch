#!/usr/bin/env python3
"""
Ingest a WeChat article URL via local WeRSS: parse, ensure MP is monitored,
resolve WeChat fakeid via search when adding, trigger full-text fetch, score relevance.

Uses stdlib only. Configure with WERSS_BASE_URL, WERSS_USERNAME, WERSS_PASSWORD.

The filename contains a hyphen, so import as a module with importlib, for example::

    import importlib.util
    p = "scripts/ingest-weixin-link.py"
    spec = importlib.util.spec_from_file_location("ingest_weixin_link", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.process_url("https://mp.weixin.qq.com/s/...")
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE = "http://127.0.0.1:8001"
DEFAULT_USER = "admin"
DEFAULT_PASS = "werss2026"

RELEVANCE_KEYWORDS: List[str] = [
    "面壁", "ModelBest", "MiniCPM", "OpenBMB", "EdgeClaw", "SafeClaw",
    "VoxCPM", "CPM", "小钢炮", "露卡", "松果派", "SuperMate", "面壁智舱",
    "端侧大模型", "端侧推理", "端侧AI", "端侧模型", "手机跑模型", "本地跑",
    "on-device LLM", "on-device AI", "on-device model",
    "李大海", "刘知远",
]


def _env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return v if v is not None and v != "" else default


def _deep_get(obj: Any, *keys: str, default: Any = None) -> Any:
    cur = obj
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return cur if cur is not None else default


def _first_dict(obj: Any) -> Optional[Dict[str, Any]]:
    if isinstance(obj, dict):
        return obj
    return None


def _extract_list_payload(data: Any) -> List[Dict[str, Any]]:
    """Normalize list endpoints: data may be list or { items: [...] } / { mps: [...] }."""
    if data is None:
        return []
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("items", "mps", "data", "list", "records"):
            inner = data.get(key)
            if isinstance(inner, list):
                return [x for x in inner if isinstance(x, dict)]
        # Single object wrapper
        if "id" in data or "biz" in data:
            return [data]
    return []


def _biz_key(biz: Optional[str]) -> str:
    if not biz:
        return ""
    return str(biz).strip().lower()


def _mp_id(mp: Dict[str, Any]) -> Optional[str]:
    for k in ("id", "mp_id", "mpId"):
        v = mp.get(k)
        if v is not None and str(v) != "":
            return str(v)
    return None


def _has_faker_id(mp: Dict[str, Any]) -> bool:
    for k in ("faker_id", "fakeid", "fake_id", "fakerId"):
        v = mp.get(k)
        if v is not None and str(v).strip() != "":
            return True
    return False


def _get_faker_id(obj: Dict[str, Any]) -> Optional[str]:
    for k in ("fakeid", "faker_id", "fake_id", "fakerId"):
        v = obj.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None


def _apply_wechat_fakeid(payload: Dict[str, Any], fakeid: str) -> None:
    """WeRSS accepts WeChat fakeid as mp_id and/or faker_id depending on build."""
    payload["mp_id"] = fakeid
    payload["faker_id"] = fakeid


def score_relevance(title: str, description: str) -> Tuple[str, List[str]]:
    text = f"{title or ''}\n{description or ''}"
    matched: List[str] = []
    for kw in RELEVANCE_KEYWORDS:
        if not kw:
            continue
        if kw.isascii():
            if re.search(re.escape(kw), text, flags=re.IGNORECASE):
                matched.append(kw)
        else:
            if kw in text:
                matched.append(kw)
    rel = "high" if matched else "low"
    return rel, matched


class WerssError(Exception):
    def __init__(self, message: str, *, status: Optional[int] = None, body: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.body = body


class WerssClient:
    def __init__(self, base_url: str, username: str, password: str):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self._token: Optional[str] = None

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        form_body: Optional[Dict[str, str]] = None,
        query: Optional[Dict[str, str]] = None,
        auth: bool = True,
    ) -> Any:
        url = self._url(path)
        if query:
            q = urllib.parse.urlencode(query)
            url = f"{url}?{q}"

        headers: Dict[str, str] = {}
        data: Optional[bytes] = None

        if form_body is not None:
            data = urllib.parse.urlencode(form_body).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        if auth:
            if not self._token:
                raise WerssError("Not logged in (missing token)")
            headers["Authorization"] = f"Bearer {self._token}"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
            raise WerssError(
                f"HTTP {e.code} {method} {path}: {raw[:500]}",
                status=e.code,
                body=raw,
            ) from e
        except urllib.error.URLError as e:
            raise WerssError(
                f"Connection failed ({e.reason}). Is WeRSS running at {self.base_url}?",
            ) from e

        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    def login(self) -> None:
        resp = self.request(
            "POST",
            "/api/v1/wx/auth/login",
            form_body={"username": self.username, "password": self.password},
            auth=False,
        )
        token = _deep_get(resp, "data", "access_token")
        if not token and isinstance(resp, dict):
            token = resp.get("access_token")
        if not token:
            raise WerssError(f"Login failed: unexpected response: {resp!r}")
        self._token = str(token)

    def parse_by_article(self, url: str) -> Dict[str, Any]:
        try:
            return self.request("POST", "/api/v1/wx/mps/by_article", json_body={"url": url})
        except WerssError as e:
            # Some WeRSS builds require `url` as query param, not JSON body.
            if e.status != 422:
                raise
            enc = urllib.parse.quote(url, safe="")
            return self.request("POST", f"/api/v1/wx/mps/by_article?url={enc}")

    def list_mps_page(self, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        # Try offset; if API ignores it, caller only gets first page.
        for q in (
            {"limit": str(limit), "offset": str(offset)},
            {"limit": str(limit), "skip": str(offset)},
        ):
            try:
                resp = self.request("GET", "/api/v1/wx/mps", query=q)
            except WerssError as e:
                if e.status == 422 and "skip" in q:
                    continue
                raise
            data = _deep_get(resp, "data", default=resp)
            return _extract_list_payload(data)
        return []

    def list_all_mps(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        offset = 0
        limit = 100
        for _ in range(50):
            page = self.list_mps_page(limit=limit, offset=offset)
            if not page:
                break
            out.extend(page)
            if len(page) < limit:
                break
            offset += limit
        return out

    def add_mp(self, payload: Dict[str, Any]) -> Any:
        return self.request("POST", "/api/v1/wx/mps", json_body=payload)

    def search_mp(self, keyword: str, limit: int = 5) -> Any:
        enc = urllib.parse.quote(keyword, safe="")
        return self.request("GET", f"/api/v1/wx/mps/search/{enc}", query={"limit": str(limit)})

    def update_mp_fetch(self, mp_id: str) -> Any:
        return self.request("GET", f"/api/v1/wx/mps/update/{mp_id}")

    def fetch_article_content(self, article_id: str) -> Any:
        return self.request("POST", f"/api/v1/wx/articles/{article_id}/fetch_content", json_body={})

    def patch_mp_faker(self, mp_id: str, faker_id: str) -> None:
        last_err: Optional[Exception] = None
        bodies = [
            {"faker_id": faker_id},
            {"fakeid": faker_id},
        ]
        paths = [
            f"/api/v1/wx/mps/{mp_id}",
            f"/api/v1/wx/mps/{mp_id}/faker",
        ]
        methods = ["PATCH", "PUT"]
        for path in paths:
            for method in methods:
                for body in bodies:
                    try:
                        self.request(method, path, json_body=body)
                        return
                    except WerssError as e:
                        last_err = e
                        if e.status in (404, 405):
                            continue
                        # 422 might mean wrong field name; try next
                        if e.status == 422:
                            continue
                        raise
        if last_err:
            raise WerssError(
                f"Could not update faker_id for mp {mp_id} (tried PATCH/PUT). Last error: {last_err}"
            ) from last_err


def _normalize_parse_response(parse_raw: Any) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[str], str, str]:
    """
    Returns (mp_info, article_blob, article_id, title, description_for_score).
    article_blob is best-effort dict for fulltext detection.
    """
    data = _deep_get(parse_raw, "data", default=parse_raw)
    if not isinstance(data, dict):
        data = {}

    mp_info = data.get("mp_info")
    if not isinstance(mp_info, dict):
        mp_info = {}
        for key in ("mp", "account", "public_account"):
            nested = data.get(key)
            if isinstance(nested, dict):
                mp_info = nested
                break

    article = data.get("article")
    if not isinstance(article, dict):
        article = {}
        for key in ("article_info", "item", "post"):
            nested = data.get(key)
            if isinstance(nested, dict):
                article = nested
                break

    title = (
        article.get("title")
        or data.get("title")
        or article.get("msg_title")
        or ""
    )
    if not isinstance(title, str):
        title = str(title)

    desc = (
        mp_info.get("description")
        or mp_info.get("signature")
        or article.get("digest")
        or article.get("description")
        or data.get("description")
        or ""
    )
    if not isinstance(desc, str):
        desc = str(desc)

    article_id = None
    for cand in (
        article.get("id"),
        article.get("article_id"),
        data.get("article_id"),
        data.get("id"),
    ):
        if cand is not None and str(cand).strip() != "":
            article_id = str(cand).strip()
            break

    return mp_info, article, article_id, title, desc


def _article_has_fulltext(article: Dict[str, Any]) -> bool:
    for key in ("content", "full_content", "html", "body", "text", "fulltext"):
        v = article.get(key)
        if isinstance(v, str) and len(v.strip()) > 80:
            return True
    return False


def _pick_faker_from_search(search_raw: Any, mp_name: str) -> Optional[str]:
    data = _deep_get(search_raw, "data", default=search_raw)
    items = _extract_list_payload(data)
    if not items and isinstance(data, dict):
        # Sometimes single hit
        fd = _get_faker_id(data)
        if fd:
            return fd
    name_l = (mp_name or "").strip().lower()
    for it in items:
        fd = _get_faker_id(it)
        if not fd:
            continue
        n = str(
            it.get("mp_name") or it.get("name") or it.get("nickname") or ""
        ).strip().lower()
        if not name_l or not n or name_l in n or n in name_l:
            return fd
    for it in items:
        fd = _get_faker_id(it)
        if fd:
            return fd
    return None


def _extract_mp_from_add_response(resp: Any) -> Dict[str, Any]:
    data = _deep_get(resp, "data", default=resp)
    if isinstance(data, dict):
        return data
    return {}


def ingest(url: str, client: WerssClient, *, skip_login: bool = False) -> Dict[str, Any]:
    if not url or not url.strip():
        raise WerssError("Empty URL")
    url = url.strip()
    if "mp.weixin.qq.com" not in url:
        raise WerssError("URL does not look like a WeChat article (expected mp.weixin.qq.com)")

    if not skip_login:
        client.login()
    parse_raw = client.parse_by_article(url)
    mp_info, article, article_id, title, desc = _normalize_parse_response(parse_raw)

    already_has_fulltext = _article_has_fulltext(
        _deep_get(parse_raw, "data", default=parse_raw) or {}
    )

    mp_name = str(mp_info.get("mp_name") or mp_info.get("name") or "").strip()
    biz = str(mp_info.get("biz") or "").strip() or None
    logo = mp_info.get("logo") or mp_info.get("avatar") or ""
    mp_description = str(mp_info.get("description") or mp_info.get("signature") or "").strip()

    relevance, matched = score_relevance(title, mp_description or desc)

    mps = client.list_all_mps()
    existing: Optional[Dict[str, Any]] = None
    bkey = _biz_key(biz)
    for m in mps:
        if bkey and _biz_key(m.get("biz")) == bkey:
            existing = m
            break
    if existing is None and mp_name:
        for m in mps:
            if str(m.get("mp_name") or m.get("name") or "").strip() == mp_name:
                existing = m
                break

    action = "existing_mp"
    mp_row = existing

    if existing is None:
        add_payload: Dict[str, Any] = {
            "mp_name": mp_name or "未知公众号",
        }
        if biz:
            add_payload["biz"] = biz
        if logo:
            add_payload["logo"] = str(logo)
        if mp_description:
            add_payload["description"] = mp_description

        if not _has_faker_id(add_payload) and mp_name:
            try:
                sr = client.search_mp(mp_name, limit=5)
                fd = _pick_faker_from_search(sr, mp_name)
                if fd:
                    _apply_wechat_fakeid(add_payload, fd)
            except WerssError:
                pass

        add_resp = client.add_mp(add_payload)
        mp_row = _extract_mp_from_add_response(add_resp)
        if not mp_row.get("id") and not mp_row.get("mp_id"):
            mp_row = {**add_payload, **mp_row}
        action = "added_mp"
    else:
        mp_row = existing
        mid = _mp_id(mp_row)
        if mid and not _has_faker_id(mp_row) and mp_name:
            try:
                sr = client.search_mp(mp_name, limit=5)
                fd = _pick_faker_from_search(sr, mp_name)
                if fd:
                    try:
                        client.patch_mp_faker(mid, fd)
                    except WerssError:
                        pass
                    mp_row = {**mp_row, "faker_id": fd}
            except WerssError:
                pass

    mid = _mp_id(mp_row)
    if mid and action == "added_mp":
        try:
            client.update_mp_fetch(mid)
        except WerssError:
            pass

    fulltext_status = "unknown"
    had_fulltext = already_has_fulltext or _article_has_fulltext(article)
    if had_fulltext:
        fulltext_status = "already_have"
    elif mid:
        try:
            client.update_mp_fetch(mid)
            fulltext_status = "mp_sync_triggered"
        except WerssError:
            fulltext_status = "no_fulltext_yet"
    else:
        fulltext_status = "no_fulltext_yet"

    mp_follow = "已关注" if action == "existing_mp" else "新增关注"

    return {
        "ok": True,
        "title": title,
        "mp_name": mp_name or str(mp_row.get("mp_name") or mp_row.get("name") or ""),
        "url": url,
        "relevance": relevance,
        "matched_keywords": matched,
        "action": action,
        "fulltext_status": fulltext_status,
        "article_id": article_id,
        "mp_id": mid,
        "biz": biz,
        "mp_follow": mp_follow,
    }


def process_url(url: str) -> Dict[str, Any]:
    """
    Parse one WeChat article URL via WeRSS: ensure MP tracked, trigger fetch, score keywords.
    Uses WERSS_BASE_URL, WERSS_USERNAME, WERSS_PASSWORD from the environment.
    Raises WerssError on failure.
    """
    client = WerssClient(
        _env("WERSS_BASE_URL", DEFAULT_BASE),
        _env("WERSS_USERNAME", DEFAULT_USER),
        _env("WERSS_PASSWORD", DEFAULT_PASS),
    )
    return ingest(url, client, skip_login=False)


def _print_human(summary: Dict[str, Any]) -> None:
    rel_cn = "高" if summary["relevance"] == "high" else "低"
    kw = summary.get("matched_keywords") or []
    kw_s = ", ".join(kw) if kw else "无"

    ft = summary.get("fulltext_status", "unknown")
    if ft == "already_have":
        ft_human = "已有全文"
    elif ft == "fetching" or ft == "mp_sync_triggered":
        ft_human = "已触发同步"
    elif isinstance(ft, str) and ft.startswith("fetch_error:"):
        ft_human = f"失败 ({ft})"
    elif ft == "no_fulltext_yet":
        ft_human = "等待后台抓取"
    else:
        ft_human = str(ft)

    print("✓ 文章已入库")
    print(f"  标题: {summary.get('title') or '(无)'}")
    print(
        f"  公众号: {summary.get('mp_name') or '(无)'} "
        f"({summary.get('mp_follow', '已关注')})"
    )
    print(f"  关联性: {rel_cn} (匹配: {kw_s})")
    print(f"  全文抓取: {ft_human}")


def _read_stdin_urls() -> List[str]:
    lines: List[str] = []
    for line in sys.stdin:
        u = line.strip()
        if u and not u.startswith("#"):
            lines.append(u)
    return lines


def main() -> int:
    p = argparse.ArgumentParser(
        description="Ingest WeChat article URL(s) via WeRSS (mp.weixin.qq.com)"
    )
    p.add_argument(
        "urls",
        nargs="*",
        help="One or more WeChat article URLs",
    )
    p.add_argument(
        "--stdin",
        action="store_true",
        help="Read additional URLs from stdin, one per line",
    )
    p.add_argument(
        "--json",
        action="store_true",
        dest="json_out",
        help="Machine-readable JSON (one object per line if multiple URLs)",
    )
    args = p.parse_args()

    url_list: List[str] = []
    url_list.extend(args.urls)
    if args.stdin:
        url_list.extend(_read_stdin_urls())

    if not url_list:
        p.error("Provide at least one URL, or use --stdin with piped input")

    base = _env("WERSS_BASE_URL", DEFAULT_BASE)
    user = _env("WERSS_USERNAME", DEFAULT_USER)
    password = _env("WERSS_PASSWORD", DEFAULT_PASS)
    client = WerssClient(base, user, password)

    try:
        client.login()
    except WerssError as e:
        err_obj = {"ok": False, "error": str(e), "url": None}
        if args.json_out:
            print(json.dumps(err_obj, ensure_ascii=False, indent=2))
        else:
            print(f"✗ 登录失败: {e}", file=sys.stderr)
        return 1

    exit_code = 0
    for i, raw_u in enumerate(url_list):
        if i > 0 and not args.json_out:
            print()

        try:
            summary = ingest(raw_u, client, skip_login=True)
        except WerssError as e:
            exit_code = 1
            err_obj = {
                "ok": False,
                "error": str(e),
                "url": raw_u.strip(),
            }
            if args.json_out:
                print(json.dumps(err_obj, ensure_ascii=False))
            else:
                print(f"✗ [{raw_u}] {e}", file=sys.stderr)
            continue

        out = {
            "ok": summary["ok"],
            "title": summary["title"],
            "mp_name": summary["mp_name"],
            "url": summary["url"],
            "relevance": summary["relevance"],
            "matched_keywords": summary["matched_keywords"],
            "action": summary["action"],
            "fulltext_status": summary["fulltext_status"],
            "mp_follow": summary.get("mp_follow"),
        }

        if args.json_out:
            if len(url_list) == 1:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(out, ensure_ascii=False))
        else:
            _print_human({**summary, **out})

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
