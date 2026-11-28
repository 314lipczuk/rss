// ==UserScript==
// @name         Send to rss
// @version      1.1
// @match        https://www.youtube.com/*
// @match        https://music.youtube.com/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// ==/UserScript==
// One button per thing the page can send: the video, the playlist, or both
// when a video is playing inside a playlist.
(() => {
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:9999;display:flex;gap:6px';
  const send = (kind, b) => {
    b.textContent = '…';
    GM_xmlhttpRequest({
      method: 'POST', url: 'http://127.0.0.1:5050/yt/add',
      headers: { 'Content-Type': 'application/json' },
      data: JSON.stringify({ url: location.href, kind, title: document.title.replace(/ - YouTube( Music)?$/, '') }),
      onload: r => { const j = JSON.parse(r.responseText); b.textContent = j.error ? '✗ ' + j.error : `✓ ${kind} ${j.status}`; },
      onerror: () => { b.textContent = '✗ rss offline'; },
    });
  };
  const btn = (kind, label) => {
    const b = document.createElement('button');
    b.textContent = label;
    b.style.cssText = 'padding:8px 12px;border:0;border-radius:6px;background:#c00;color:#fff;font:600 13px sans-serif;cursor:pointer';
    b.onclick = () => send(kind, b);
    return b;
  };
  let last;
  setInterval(() => {
    if (location.href === last) return;
    last = location.href;
    const p = location.pathname, list = new URLSearchParams(location.search).has('list');
    const kinds = p === '/playlist' ? ['playlist'] : /^\/(watch|shorts\/)/.test(p) ? (list ? ['video', 'playlist'] : ['video']) : [];
    box.replaceChildren(...kinds.map(k => btn(k, k === 'video' ? '⬇ song' : '⬇ playlist')));
    kinds.length ? document.body.append(box) : box.remove();
  }, 500);
})();
