#!/usr/bin/env python3
"""爆サイが Actions（データセンターの IP）から読めるかを確かめる。

なぜ先に測るのか:
  予約サイト（grow-appt）は wait_for_selector の時間切れとして現れたが、
  正体は 403 だった。「遅い」と誤診して半日使った。
  収集をクラウドへ移す前に、同じ轍を踏まないよう確かめる。

ここでは店名を含む URL は使わない。爆サイの一般のページだけを触り、
  1) 素の取得（requests）が通るか
  2) 実ブラウザでスレッドのレスまで解析できるか
を見る。公開リポジトリの注釈に出るのは件数と状態だけ。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

from bakusai.core import BASE, THREAD_HREF_RE, _fetch_html  # noqa: E402

# 店名と関係のない一般の板。IP で弾かれているかを見るだけなので中身は問わない
AREA_URL = f"{BASE}/areatop/acode=3/"


def gh(level: str, message: str) -> None:
    flat = message.replace("\r", " ").replace("\n", " ")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level}::{flat}", flush=True)
    print(flat, flush=True)


def main() -> int:
    # 1) 素の取得
    try:
        res = requests.get(
            AREA_URL,
            timeout=30,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "ja,en-US;q=0.9",
            },
        )
        gh(
            "warning",
            f"素の取得: {res.status_code} / server={res.headers.get('server', '?')} "
            f"/ {len(res.content)}B",
        )
        html = res.text if res.ok else ""
    except Exception as exc:  # noqa: BLE001
        gh("error", f"素の取得で失敗: {type(exc).__name__}")
        return 1

    # 2) スレッドの入口を 1 本だけ拾う
    found = THREAD_HREF_RE.search(html)
    if not found:
        gh("error", "スレッドへの入口が見つからない（403 のページか、構成の変更か）")
        return 1
    thread_url = BASE + found.group(0)
    gh("warning", f"スレッドの入口: tid={found.group(1)}")

    # 3) 実ブラウザでレスまで解析できるか
    try:
        from bakusai.browser import BakusaiBrowserSession

        with BakusaiBrowserSession(rate_limit_sec=1.5, wait_ms=400, max_pages=1) as sess:
            title, posts = sess.fetch_thread_posts(thread_url, stop_at_res_no=0)
        gh(
            "warning",
            f"ブラウザでの取得: レス {len(posts)} 件 / 題名の長さ {len(title or '')} 文字",
        )
        if not posts:
            gh("error", "レスが 1 件も解析できなかった（403 か、構成の変更か）")
            return 1
    except Exception as exc:  # noqa: BLE001
        gh("error", f"ブラウザでの取得で失敗: {type(exc).__name__}: {str(exc)[:120]}")
        return 1

    # 4) 念のため素の取得でスレッドページも見る
    try:
        page = _fetch_html(thread_url)
        gh("warning", f"スレッドの素の取得: {len(page)}文字")
    except Exception as exc:  # noqa: BLE001
        gh("warning", f"スレッドの素の取得は不可: {type(exc).__name__}")

    gh("warning", "判定: Actions から爆サイは読める")
    return 0


if __name__ == "__main__":
    sys.exit(main())
