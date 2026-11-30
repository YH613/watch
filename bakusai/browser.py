"""Playwright 経由の爆サイスレッド取得。

爆サイは表示中のページをサーバー側セッション（bakusai_session Cookie）で
保持しており、requests では URL の p= を変えても同じページしか返らない
（Cookie をブラウザからコピーしても同様）。実ブラウザで goto すると
p=1 が最新・p が増えるほど過去、という順で正しくページを移動できる。

全スレの全ページを毎回取りに行くのは重いので、DB に既にあるレス番号を
stop_at_res_no として渡し、既知の領域に達したら打ち切る。
初回は全ページ、以降は通常 1 ページで済む。
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from bakusai.core import (
    BASE,
    PostInfo,
    _parse_posts,
    _parse_thread_title,
    _thread_page_count,
)


class BakusaiBrowserSession:
    """1 回の index 実行を通してブラウザを共有するスレッド取得セッション。"""

    def __init__(
        self,
        *,
        rate_limit_sec: float = 1.5,
        wait_ms: int = 400,
        max_pages: int = 200,
        headless: bool = True,
    ) -> None:
        self.rate_limit_sec = rate_limit_sec
        self.wait_ms = wait_ms
        self.max_pages = max_pages
        self.headless = headless
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pw: Any = None
        self._browser: Any = None
        self._page: Any = None

    # --- 同期 API ---------------------------------------------------------

    def fetch_thread_posts(
        self,
        thread_url: str,
        *,
        stop_at_res_no: int = 0,
    ) -> tuple[str, list[PostInfo]]:
        return self._run(self._fetch(thread_url, stop_at_res_no))

    def close(self) -> None:
        if self._loop is None:
            return
        try:
            self._run(self._shutdown())
        finally:
            self._loop.close()
            self._loop = None

    def __enter__(self) -> "BakusaiBrowserSession":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- 内部 -------------------------------------------------------------

    def _run(self, coro: Any) -> Any:
        # ブラウザは生成時のイベントループに紐づくため同じループを使い続ける
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(coro)

    async def _ensure_page(self) -> Any:
        if self._page is None:
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=self.headless)
            ctx = await self._browser.new_context(locale="ja-JP")
            # 画像・フォント・広告は本文解析に不要なので落として高速化する
            await ctx.route(
                "**/*",
                lambda route: asyncio.ensure_future(
                    route.abort()
                    if route.request.resource_type in ("image", "media", "font")
                    else route.continue_()
                ),
            )
            self._page = await ctx.new_page()
        return self._page

    async def _shutdown(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
        self._page = None

    async def _soup(self, url: str) -> BeautifulSoup:
        page = await self._ensure_page()
        await page.goto(url, wait_until="domcontentloaded")
        if self.wait_ms:
            await page.wait_for_timeout(self.wait_ms)
        return BeautifulSoup(await page.content(), "html.parser")

    async def _fetch(
        self, thread_url: str, stop_at_res_no: int
    ) -> tuple[str, list[PostInfo]]:
        if not thread_url.startswith("http"):
            thread_url = urljoin(BASE, thread_url)
        if not thread_url.endswith("/"):
            thread_url += "/"

        title = ""
        all_posts: list[PostInfo] = []
        seen_res: set[int] = set()
        page_cap = self.max_pages

        for page_no in range(1, page_cap + 1):
            soup = await self._soup(f"{thread_url}p={page_no}/tp=1/")
            if page_no == 1:
                title = _parse_thread_title(soup)
                # ページャは窓表示なので実際より小さく出ることがある。上限の目安に留める
                page_cap = min(self.max_pages, max(_thread_page_count(soup) + 2, 1))

            posts = _parse_posts(soup)
            if not posts:
                break  # 末尾を越えると 0 件になる

            for post in posts:
                if post.res_no in seen_res:
                    continue
                seen_res.add(post.res_no)
                all_posts.append(post)

            # p=1 が最新で p が増えるほど過去。既知のレス番号まで遡ったら打ち切る
            if stop_at_res_no and min(p.res_no for p in posts) <= stop_at_res_no:
                break

            if page_no < page_cap and self.rate_limit_sec:
                await asyncio.sleep(self.rate_limit_sec)

        all_posts.sort(key=lambda p: p.res_no)
        return title, all_posts
