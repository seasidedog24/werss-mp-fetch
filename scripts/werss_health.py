#!/usr/bin/env python3
"""WeRSS 健康 + 微信 session 新鲜度自检（纯标准库，自包含）。

判断逻辑：
  1. 能否登录 WeRSS（服务存活）
  2. 最新文章距今多久（> 72h 视为微信 session 可能已过期）
  3. 探测 update 端点能否拿到 faker_id（微信平台 session 是否真有效）

退出码：
  0 = 健康（session 有效）
  1 = 异常（服务不可达 / 登录失败 / session 过期）—— 需人工扫码

用法：
  python3 scripts/werss_health.py            # 异常时打印原因
  python3 scripts/werss_health.py --quiet     # 静默，只靠退出码
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

WERSS_BASE_URL = os.environ.get("WERSS_BASE_URL", "http://localhost:8001")
WERSS_USERNAME = os.environ.get("WERSS_USERNAME", "admin")
WERSS_PASSWORD = os.environ.get("WERSS_PASSWORD", "werss2026")

EXPIRY_AGE_HOURS = 72


def _login() -> str | None:
    data = urllib.parse.urlencode(
        {"username": WERSS_USERNAME, "password": WERSS_PASSWORD}
    ).encode()
    req = urllib.request.Request(
        f"{WERSS_BASE_URL}/api/v1/wx/auth/login",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read())
    return (body.get("data") or {}).get("access_token") or body.get("access_token")


def check() -> dict:
    result: dict = {"status": "down"}
    try:
        token = _login()
    except Exception as e:
        result["error"] = f"WeRSS 登录失败/不可达: {str(e)[:120]}"
        return result
    if not token:
        result["error"] = "WeRSS 登录返回空 token"
        return result

    result["status"] = "up"
    headers = {"Authorization": f"Bearer {token}"}

    # 最新文章距今多久
    try:
        req = urllib.request.Request(
            f"{WERSS_BASE_URL}/api/v1/wx/articles?limit=1&offset=0", headers=headers
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            arts = json.loads(resp.read())
        items = (arts.get("data") or {}).get("list") or []
        if items:
            pt = items[0].get("publish_time") or 0
            if isinstance(pt, str) and pt.isdigit():
                pt = int(pt)
            if pt > 1e12:
                pt = pt // 1000
            if pt > 0:
                age_hours = (time.time() - pt) / 3600
                result["newest_article_age_hours"] = round(age_hours, 1)
                if age_hours > EXPIRY_AGE_HOURS:
                    result["status"] = "token_expired"
                    result["warning"] = (
                        f"最新文章距今 {age_hours:.0f}h，微信 session 可能已过期"
                    )
    except Exception:
        pass

    # 探测 update 端点能否拿到 faker_id（最权威的 session 判定）
    try:
        req = urllib.request.Request(
            f"{WERSS_BASE_URL}/api/v1/wx/mps?limit=1", headers=headers
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            mps = json.loads(resp.read())
        mp_list = (mps.get("data") or {}).get("list") or []
        if mp_list:
            mp_id = mp_list[0].get("id") or mp_list[0].get("mp_id")
            if mp_id:
                req = urllib.request.Request(
                    f"{WERSS_BASE_URL}/api/v1/wx/mps/update/{mp_id}", headers=headers
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    upd = json.loads(resp.read())
                faker_id = ((upd.get("data") or {}).get("mps") or {}).get("faker_id") or ""
                result["wechat_session_ok"] = bool(faker_id)
                if not faker_id:
                    result["status"] = "token_expired"
                    result["warning"] = "微信平台 session 已过期，无法拉新文章，需重新扫码"
    except Exception as e:
        result["wechat_session_ok"] = False
        result["probe_error"] = str(e)[:120]

    return result


def main() -> int:
    quiet = "--quiet" in sys.argv
    r = check()
    healthy = r.get("status") == "up"
    if not healthy and not quiet:
        msg = r.get("warning") or r.get("error") or "WeRSS 异常"
        print(f"[werss_health] {r.get('status')}: {msg}", file=sys.stderr)
        print(f"👉 打开 {WERSS_BASE_URL} 用手机微信扫码刷新 session", file=sys.stderr)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
