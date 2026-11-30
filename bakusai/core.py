"""Bakusai.com thread discovery and post fetching."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://bakusai.com"
THREAD_HREF_RE = re.compile(
    r"/thr_res/acode=\d+/ctgid=\d+/bid=\d+/tid=(\d+)/"
)
LIST_PAGE_RE = re.compile(r"/p=(\d+)/?")


@dataclass
class ThreadInfo:
    url: str
    title: str
    tid: str | None = None


@dataclass
class PostInfo:
    res_no: int
    author: str | None
    body: str
    posted_at: str | None


def _fetch_html(url: str, timeout: int = 20) -> str:
    resp = requests.get(
        url,
        timeout=timeout,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
        },
    )
    resp.raise_for_status()
    if resp.encoding and resp.encoding.lower() in ("iso-8859-1", "ascii"):
        resp.encoding = resp.apparent_encoding or "cp932"
    return resp.text


def _normalize_list_url(url: str) -> str:
    if not url.startswith("http"):
        url = urljoin(BASE, url)
    if not url.endswith("/"):
        url += "/"
    return url


def _list_page_url(base_url: str, page: int) -> str:
    base = _normalize_list_url(base_url)
    base = LIST_PAGE_RE.sub("/", base)
    if page <= 1:
        return base
    return f"{base}p={page}/"


# 検索結果のコンテナ。ページ上部のニュース枠にも /thr_res/ リンクがあり、
# ページ全体から拾うと無関係なニューススレを収集してしまう。しかもニュースは
# 入れ替わるので、sync のたびに別のスレが増え続ける。
RESULT_CONTAINER_SELECTORS = ("div.srcResultList", "div.thrList", "ul.thr_list")
EXCLUDED_ANCESTOR_SELECTOR = "div.container_header, td.headerNews, div.headerNewsWrap"


def _result_root(soup: BeautifulSoup):
    for sel in RESULT_CONTAINER_SELECTORS:
        node = soup.select_one(sel)
        if node is not None:
            return node
    return soup


def discover_threads(
    list_url: str,
    *,
    max_pages: int = 50,
    rate_limit_sec: float = 1.5,
) -> list[ThreadInfo]:
    """Collect thread URLs from sch_thr_thread (or similar) listing pages."""
    seen: set[str] = set()
    threads: list[ThreadInfo] = []

    for page in range(1, max_pages + 1):
        page_url = _list_page_url(list_url, page)
        html = _fetch_html(page_url)
        soup = BeautifulSoup(html, "html.parser")
        root = _result_root(soup)
        found_on_page = 0

        for a in root.find_all("a", href=True):
            # 結果コンテナが見つからずページ全体を走査した場合の保険
            if a.find_parent(
                lambda t: t.name == "div" and "container_header" in (t.get("class") or [])
            ):
                continue
            href = a["href"]
            m = THREAD_HREF_RE.search(href)
            if not m:
                continue
            full = urljoin(BASE, href.split("?")[0])
            if not full.endswith("/"):
                full += "/"
            if full in seen:
                continue
            seen.add(full)
            title = a.get_text(strip=True) or full
            threads.append(ThreadInfo(url=full, title=title, tid=m.group(1)))
            found_on_page += 1

        if found_on_page == 0 and page > 1:
            break
        if page < max_pages:
            time.sleep(rate_limit_sec)

    return threads


THREAD_PAGE_HREF_RE = re.compile(r"/tid=\d+/(?:ttgid=\d+/)?p=(\d+)/")


def _thread_page_count(soup: BeautifulSoup) -> int:
    """ページャのリンクから総ページ数を推定する。

    a.paging_numberlink は現在の爆サイには存在しない（実測 0 件）。
    ページャは class なしの <a href=".../p=N/tp=1/">N</a> なので href から拾う。
    """
    max_page = 1
    for a in soup.find_all("a", href=True):
        m = THREAD_PAGE_HREF_RE.search(a["href"])
        if m:
            max_page = max(max_page, int(m.group(1)))
    return max_page


POSTS_PER_PAGE = 50


def _parse_thread_title(soup: BeautifulSoup) -> str:
    """スレッド名を取る。

    h1 は板名（「新宿・渋谷周辺メンエス…」）でスレ名ではない。これを
    使っていたため、収集時に取れていた正しいスレ名が索引時に板名で
    上書きされ、検索結果がどれも同じ名前になっていた。
    og:title にスレ名がそのまま入っているのでこれを最優先にする。
    """
    og = soup.select_one('meta[property="og:title"]')
    if og and (t := (og.get("content") or "").strip()):
        return t

    # <title> は「スレ名 - 板名掲示板｜…｜爆サイ.com」の形
    node = soup.select_one("title")
    if node:
        t = node.get_text(strip=True).split(" - ")[0].strip()
        if t and t != "爆サイ.com":
            return t
    return ""


THR_RES_PATH_RE = re.compile(r"/thr_res/")


def post_page_url(thread_url: str, res_no: int, max_res_no: int = 0) -> str:
    """特定のレスへのパーマリンクを作る。

    爆サイ自身がレスの参照に使っている /thr_res_show/…/rrid=N/ を使う。
    以前はページ番号を逆算していたが、PC は 1 ページ 50 レス、スマホは
    約 10 レスとページ分割が違うため、スマホで開くと全く別のレスに
    着いていた（PC の p=11 は res 451-500、スマホの p=11 は res 922-930）。
    rrid 形式は端末に依存せず、スレが伸びてもずれない。
    """
    if not thread_url.endswith("/"):
        thread_url += "/"
    if res_no <= 0 or "/thr_res/" not in thread_url:
        return thread_url
    return f"{THR_RES_PATH_RE.sub('/thr_res_show/', thread_url, count=1)}rrid={res_no}/"


RES_ID_RE = re.compile(r"^res(\d+)$")


def _parse_posts(soup: BeautifulSoup) -> list[PostInfo]:
    """1 レス = div.article.res_list_article を単位に解析する。

    .resbody を直接列挙すると店舗広告や前スレリンクのブロックまで拾ってしまい、
    別々に select した時刻・名前とインデックスがずれる（実測で 53 body : 51 時刻）。
    レス番号はコンテナの id="res859" から取り、サイト上の番号（>>859）と一致させる。
    """
    posts: list[PostInfo] = []

    for i, article in enumerate(soup.select("div.article.res_list_article")):
        body_el = article.select_one(".resbody")
        if body_el is None:
            continue
        body = body_el.get_text("\n", strip=True)
        if not body:
            continue

        res_no = i + 1
        m = RES_ID_RE.match(article.get("id") or "")
        if m:
            res_no = int(m.group(1))
        else:
            num_el = article.select_one(".resnumb")
            if num_el:
                digits = re.sub(r"\D", "", num_el.get_text())
                if digits:
                    res_no = int(digits)

        time_el = article.select_one('[itemprop="commentTime"]')
        name_el = article.select_one("dd.name, .name-wapper .name")

        posts.append(
            PostInfo(
                res_no=res_no,
                author=name_el.get_text(strip=True) if name_el else None,
                body=body,
                posted_at=time_el.get_text(strip=True) if time_el else None,
            )
        )
    return posts


def fetch_thread_posts(
    thread_url: str,
    *,
    rate_limit_sec: float = 1.5,
    timeout: int = 20,
) -> tuple[str, list[PostInfo]]:
    """Fetch all pages of a thread. Returns (title, posts)."""
    if not thread_url.startswith("http"):
        thread_url = urljoin(BASE, thread_url)
    if not thread_url.endswith("/"):
        thread_url += "/"

    first_html = _fetch_html(thread_url, timeout=timeout)
    first_soup = BeautifulSoup(first_html, "html.parser")
    title = _parse_thread_title(first_soup)
    num_pages = _thread_page_count(first_soup)

    all_posts: list[PostInfo] = []
    seen_res: set[int] = set()

    for page in range(1, num_pages + 1):
        if page == 1:
            soup = first_soup
        else:
            page_url = f"{thread_url}p={page}/tp=1/"
            html = _fetch_html(page_url, timeout=timeout)
            soup = BeautifulSoup(html, "html.parser")
            time.sleep(rate_limit_sec)

        added = 0
        for post in _parse_posts(soup):
            if post.res_no in seen_res:
                continue
            seen_res.add(post.res_no)
            all_posts.append(post)
            added += 1

        # 爆サイは表示ページをサーバー側セッション（bakusai_session Cookie）で
        # 保持しており、URL の p= だけでは requests 経由でページを移動できない。
        # 同じページが返ってきたら以降も同じなので、無駄なリクエストを打たずに止める。
        if page > 1 and added == 0:
            break

    all_posts.sort(key=lambda p: p.res_no)
    return title, all_posts


def is_thread_list_url(url: str) -> bool:
    path = urlparse(url).path
    return "sch_thr_thread" in path or "sch_thr_res" in path
