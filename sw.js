/**
 * アプリ本体を端末にキャッシュし、サーバーが落ちていても起動できるようにする。
 *
 * レスのデータは IndexedDB（offline.ts）が持つので、ここで面倒を見るのは
 * HTML・JS・CSS・アイコンだけ。API は素通しにして、失敗はアプリ側で扱う。
 */
const CACHE = "watchscope-shell-v4";

// 置き場所の階層。ルート配信（Mac）でも /watch/ の下でも同じ扱いにする
const SHELL = new URL("./", self.location).href;

/** 繋がらなかったと見なす応答。
 *  Tailscale 越しだと WatchScope が落ちていてもプロキシが 502 を返すため、
 *  fetch は成功扱いになる。これを失敗として扱わないと、サーバー停止中に
 *  画面が真っ白になる（実際になった）。 */
function isDown(res) {
  return !res || !res.ok || res.status >= 500;
}

self.addEventListener("install", (e) => {
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)));
      await self.clients.claim();
    })()
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // API はキャッシュしない（古い結果を掴ませない）
  if (url.pathname.startsWith("/api/")) return;
  // 置き場所のデータも素通し。目次を掴むと「新しいレスがある」の判定が
  // 1 回遅れるし、本体（約 7MB）を二重に抱えることになる。
  // 中身は IndexedDB（offline.ts）が持つ
  if (url.pathname.includes("/data/")) return;

  // 画面遷移はネットワーク優先。繋がらなければ保存済みの本体を返す
  if (req.mode === "navigate") {
    e.respondWith(
      (async () => {
        const cache = await caches.open(CACHE);
        try {
          const res = await fetch(req);
          if (isDown(res)) {
            const hit = await cache.match(SHELL);
            if (hit) return hit;
            return res;
          }
          cache.put(SHELL, res.clone());
          return res;
        } catch {
          return (await cache.match(SHELL)) || Response.error();
        }
      })()
    );
    return;
  }

  // それ以外（JS/CSS/アイコン）はキャッシュ優先。裏で更新しておく
  e.respondWith(
    (async () => {
      const cache = await caches.open(CACHE);
      const hit = await cache.match(req);
      const net = fetch(req)
        .then((res) => {
          if (!isDown(res)) cache.put(req, res.clone());
          return res;
        })
        .catch(() => null);
      if (hit) return hit;
      const res = await net;
      return isDown(res) ? Response.error() : res;
    })()
  );
});
