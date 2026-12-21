// HDS-Play — content script cho Facebook (Video, Watch, Reels).
// - Tự nhận diện thẻ <video> đang xem và lấy link bài/Reel/Watch gửi sang app HDS-Play.
// - Đồng bộ vị trí phát ~4 lần/giây và thực thi lệnh hạ tiếng, tạm dừng, phát, tua, tốc độ từ app.
(() => {
  let port = null;
  let dubbing = false;
  let autoDub = true;
  let autoTried = '';
  let videoId = '';
  let activeVideo = null;
  let duck = null;
  let base = null;
  let expected = null;
  let rampTimer = null;
  let progress = null;
  let appPlayAt = 0;
  let lastPageId = '';
  let uiBtn = null;
  let uiPanel = null;
  let uiWrap = null, uiStyle = null;
  let uiCc = null, uiLine = null;
  let showSubs = true;   // hiện câu tiếng Việt đang đọc trên video
  let autoFb = false;    // Facebook: tự lồng tiếng reel / video mở ra (mặc định TẮT — bảng tin quá loạn)
  let uiAuto = null;
  let line = null;       // câu app đang đọc: { text, source }
  let flashText = '';
  let flashTimer = null;
  let hooked = new WeakSet();
  let bgSeq = 0;
  const bgPending = new Map();

  function askBg(type) {
    return new Promise((resolve) => {
      const reqId = ++bgSeq;
      bgPending.set(reqId, resolve);
      send({ type, reqId });
      setTimeout(() => { if (bgPending.has(reqId)) { bgPending.delete(reqId); resolve(null); } }, 3000);
    });
  }

  function connect() {
    try {
      port = chrome.runtime.connect({ name: 'fb' });
    } catch (_) {
      return;
    }
    port.onMessage.addListener(onCommand);
    port.onDisconnect.addListener(() => {
      port = null;
      setTimeout(connect, 1000);
    });
    if (dubbing && videoId) send({ type: 'resume', videoId });
  }

  // Extension vừa nạp lại (cập nhật) → script cũ trên trang này mất liên lạc: báo người dùng tải lại trang
  const stale = () => { try { return !chrome.runtime || !chrome.runtime.id; } catch (_) { return true; } };

  function send(msg) {
    try { if (port) { port.postMessage(msg); return true; } } catch (_) {}
    return false;
  }

  function pickVideo() {
    if (activeVideo && document.contains(activeVideo) && !activeVideo.ended) {
      const r = activeVideo.getBoundingClientRect();
      if (r.width > 80 && r.height > 80 && r.bottom > 0 && r.top < window.innerHeight) {
        return activeVideo;
      }
    }
    const vids = [...document.querySelectorAll('video')].filter((v) => {
      const r = v.getBoundingClientRect();
      return r.width > 80 && r.height > 80 && r.bottom > 0 && r.top < window.innerHeight;
    });
    if (!vids.length) return activeVideo && document.contains(activeVideo) ? activeVideo : null;
    const playing = vids.find((v) => !v.paused && !v.ended && v.readyState >= 2);
    if (playing) return playing;
    vids.sort((a, b) => {
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      return (rb.width * rb.height) - (ra.width * ra.height);
    });
    return vids[0];
  }

  function hashId(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return 'fb_' + (h >>> 0).toString(16);
  }

  const isBili = /(?:^|\.)bilibili\.(?:com|tv)$/i.test(location.hostname);
  const isRedNote = /(?:^|\.)(?:rednote|xiaohongshu)\.com$/i.test(location.hostname);
  const SITE = isBili ? 'Bilibili' : isRedNote ? 'RedNote' : 'FB';   // tên hiện trên nút

  function extractId(urlStr) {
    if (isBili) {
      const m = urlStr.match(/\/video\/(BV[0-9A-Za-z]+|av\d+)/i)
        || urlStr.match(/\/bangumi\/play\/([a-z]+\d+)/i)
        || urlStr.match(/\/play\/(\d+(?:\/\d+)?)/i);
      const p = urlStr.match(/[?&]p=(\d+)/);
      return m ? `bili_${m[1]}${p ? '_p' + p[1] : ''}` : hashId(urlStr.split('#')[0]).replace(/^fb_/, 'bili_');
    }
    if (isRedNote) {
      const m = urlStr.match(/\/(?:discovery\/item|explore)\/([0-9a-zA-Z]+)/i);
      return m ? `xhs_${m[1]}` : hashId(urlStr.split('#')[0]).replace(/^fb_/, 'xhs_');
    }
    const m = urlStr.match(/\/(?:reel|videos)\/(\d+)/)
      || urlStr.match(/[?&](?:v|fbid)=(\d+)/)
      || urlStr.match(/\/share\/[rv]\/([A-Za-z0-9_-]+)/);
    return m ? `fb_${m[1]}` : hashId(urlStr.split('#')[0]);
  }

  function resolveVideoInfo(v) {
    const href = location.href;
    if (isRedNote) {
      const cleanTitle = (document.title || 'RedNote Video')
        .replace(/\s*[-|]\s*(?:rednote|小红书).*$/i, '')
        .trim();
      // RedNote phát thẳng file mp4 (không phải blob): gửi kèm để app khỏi cần yt-dlp (yt-dlp bị RedNote bắt đăng nhập)
      const src = v && /^https?:/.test(v.currentSrc || '') ? v.currentSrc : '';
      return { url: href, videoId: extractId(href), title: cleanTitle || 'RedNote Video', ...(src ? { mediaUrl: src } : {}) };
    }
    if (isBili) {
      const u = new URL(href);
      const p = u.searchParams.get('p');
      const path = u.pathname.replace(/^\/[a-z]{2}(?:-[a-z]{2,4})?\/video\//i, '/video/');
      const cleanUrl = u.origin + path + (p ? `?p=${p}` : '');
      const cleanTitle = (document.title || 'Bilibili Video')
        .replace(/_哔哩哔哩_bilibili$/i, '')
        .replace(/_Bilibili$/i, '')
        .replace(/\s*[-|]\s*Bilibili$/i, '')
        .trim();
      return { url: cleanUrl, videoId: extractId(cleanUrl), title: cleanTitle || 'Bilibili Video' };
    }
    if (/\/(?:reel|watch|videos|share\/[rv])\b/.test(href) || /[?&](?:v|fbid)=/.test(href)) {
      return { url: href, videoId: extractId(href), title: (document.title || 'Facebook Video').replace(/\s*\|\s*Facebook\s*$/i, '') };
    }
    if (v) {
      const box = v.closest('[role="article"]') || v.closest('[data-pagelet]') || v.parentElement?.parentElement;
      if (box) {
        const links = [...box.querySelectorAll('a[href]')];
        for (const a of links) {
          const u = a.href || '';
          if (/\/(?:reel|videos|watch)\b|[?&](?:v|fbid)=/.test(u)) {
            const cleanUrl = u.split('&__cft__')[0].split('?__cft__')[0];
            return { url: cleanUrl, videoId: extractId(cleanUrl), title: (document.title || 'Facebook Video').replace(/\s*\|\s*Facebook\s*$/i, '') };
          }
        }
      }
    }
    return { url: href, videoId: extractId(href), title: (document.title || 'Facebook Video').replace(/\s*\|\s*Facebook\s*$/i, '') };
  }

  function bindVideo(v) {
    if (!v || hooked.has(v)) return;
    hooked.add(v);
    const holdCheck = () => {
      if (dubbing && progress && progress.hold && Date.now() - appPlayAt >= 1500) {
        if (!v.paused) v.pause();
        flash('Đang tách lời & dịch, video sẽ tự phát…', 2500);
        return true;
      }
      return false;
    };
    v.addEventListener('play', () => {
      if (holdCheck()) return;
      sendState();
    });
    v.addEventListener('playing', () => {
      if (holdCheck()) return;
      sendState();
    });
    for (const ev of ['seeked', 'seeking', 'pause', 'ratechange', 'waiting']) {
      v.addEventListener(ev, sendState);
    }
  }

  function state() {
    const v = activeVideo || pickVideo();
    if (!v) return null;
    return {
      type: 'state',
      videoId,
      time: v.currentTime,
      playing: !v.paused && !v.ended && v.readyState >= 2,
      rate: v.playbackRate,
      volume: v.volume,
    };
  }

  function sendState() {
    if (!dubbing || !videoId) return;
    const s = state();
    if (s) send(s);
  }

  const clamp = (x) => Math.min(1, Math.max(0, x));

  function ramp(target, ms) {
    const v = activeVideo || pickVideo();
    if (!v) return;
    clearInterval(rampTimer);
    target = clamp(target);
    expected = target;
    const from = v.volume;
    const steps = Math.max(1, Math.round(ms / 20));
    let k = 0;
    rampTimer = setInterval(() => {
      k += 1;
      v.volume = clamp(from + (target - from) * k / steps);
      if (k >= steps) { clearInterval(rampTimer); rampTimer = null; }
    }, ms / steps);
  }

  function unduck() {
    if (!duck) return;
    duck = null;
    if (base !== null) ramp(base, 600);   // trả tiếng gốc từ từ, không bật to đột ngột
  }

  async function startDub() {
    if (stale()) { flash('Extension HDS-Play vừa được cập nhật: bấm F5 tải lại trang này rồi bấm Lồng tiếng lại.', 8000); return { ok: false, text: 'Extension HDS-Play vừa được cập nhật: bấm F5 tải lại trang này rồi bấm Lồng tiếng lại.' }; }
    const v = pickVideo();
    if (!v) return { ok: false, text: 'Chưa thấy video nào đang mở.' };
    activeVideo = v;
    bindVideo(v);
    const info = resolveVideoInfo(v);
    videoId = info.videoId;
    dubbing = true;
    progress = { phase: 'model', hold: true };
    if (!v.paused) v.pause();
    if (isBili) {
      // Bilibili có phụ đề sẵn (CC của người đăng hoặc phụ đề AI ai-zh / ai-en…): lấy luôn trong trình duyệt
      // (đã đăng nhập) → dịch ngay, khỏi tách tiếng bằng máy. Không có mới để app tự nghe lời.
      flash('Đang tìm phụ đề có sẵn của Bilibili…', 3000);
      const subs = await biliSubtitles(info).catch(() => null);
      if (!dubbing || videoId !== info.videoId) return { ok: false, text: 'Đã chuyển video.' };
      if (subs && subs.cues.length) {
        send({ type: 'video', payload: { videoId: info.videoId, url: info.url, title: info.title,
          durationSec: v.duration || 0, lang: subs.lang, kind: 'manual', cues: subs.cues } });
        sendState();
        flash(`Dùng phụ đề có sẵn (${subs.label}): ${subs.cues.length} câu, dịch ngay…`, 5000);
        uiUpdate();
        return { ok: true, mode: 'subs', cues: subs.cues.length };
      }
    }
    send({ type: 'video_url', payload: info });
    sendState();
    flash(isBili ? 'Đang tạm dừng clip để tách audio & dịch…' : 'Đang tạm dừng clip để tách audio & dịch…', 5000);
    uiUpdate();
    return { ok: true, mode: 'url', cues: 0 };
  }

  /** Phụ đề Bilibili qua API của chính trang (cookie đăng nhập đi kèm). Ưu tiên CC, rồi phụ đề AI. */
  async function biliSubtitles(info) {
    const m = info.url.match(/\/video\/(BV[0-9A-Za-z]+)/);
    if (!m) return null;
    const get = (u) => fetch(u, { credentials: 'include' }).then((r) => r.json());
    const p = Number(new URL(info.url).searchParams.get('p') || 1);
    const view = await get(`https://api.bilibili.com/x/web-interface/view?bvid=${m[1]}`);
    const pages = view?.data?.pages || [];
    const cid = (pages[p - 1] || pages[0] || {}).cid || view?.data?.cid;
    const aid = view?.data?.aid;
    if (!cid || !aid) return null;
    let subs = [];
    for (const api of [`https://api.bilibili.com/x/player/wbi/v2?aid=${aid}&cid=${cid}`,
                       `https://api.bilibili.com/x/player/v2?aid=${aid}&cid=${cid}`]) {
      const pl = await get(api).catch(() => null);
      subs = pl?.data?.subtitle?.subtitles || [];
      if (subs.length) break;
    }
    if (!subs.length) return null;
    const rank = (s) => {
      const l = (s.lan || '').toLowerCase();
      const ai = l.startsWith('ai-') ? 10 : 0;
      const base = l.replace(/^ai-/, '');
      const pref = base.startsWith('zh') ? 0 : base.startsWith('en') ? 1 : base.startsWith('ja') ? 2 : base.startsWith('ko') ? 3 : 5;
      return ai + pref;
    };
    subs.sort((a, b) => rank(a) - rank(b));
    for (const s of subs) {
      let u = s.subtitle_url || '';
      if (!u) continue;
      if (u.startsWith('//')) u = 'https:' + u;
      const j = await fetch(u).then((r) => r.json()).catch(() => null);
      const body = j?.body || [];
      const cues = body.filter((x) => (x.content || '').trim())
        .map((x) => ({ start: Number(x.from) || 0, end: Number(x.to) || 0, text: String(x.content).trim() }));
      if (cues.length) {
        return { cues, lang: (s.lan || 'zh').replace(/^ai-/, ''), label: s.lan_doc || s.lan || 'phụ đề' };
      }
    }
    return null;
  }

  /** Câu tiếng Việt đang đọc, đặt sát đáy video đang lồng tiếng (cỡ chữ theo bề rộng video). */
  function renderLine() {
    if (!uiLine) return;
    const v = activeVideo;
    const on = showSubs && dubbing && !!line && !!line.text && !!v && document.contains(v);
    uiLine.classList.toggle('show', on);
    if (!on) return;
    const r = v.getBoundingClientRect();
    uiLine.style.left = `${r.left + r.width / 2}px`;
    uiLine.style.bottom = `${Math.max(8, window.innerHeight - r.bottom + Math.max(10, r.height * 0.06))}px`;
    uiLine.style.fontSize = `${Math.round(Math.min(30, Math.max(15, r.width / 32)))}px`;
    uiLine.style.maxWidth = `${Math.round(r.width * 0.9)}px`;
    uiLine.firstChild.textContent = line.text;
    uiLine.lastChild.textContent = line.source || '';
  }

  function stopDub() {
    if (!dubbing) return;
    line = null;
    renderLine();
    dubbing = false;
    unduck();
    send({ type: 'gone', videoId });
    progress = null;
    flash('');
    uiUpdate();
  }

  function onCommand(m) {
    const v = activeVideo || pickVideo();
    switch (m.type) {
      case 'duck':
        if (!v || !dubbing) return;
        if (base === null || (!duck && !rampTimer && expected === null)) base = v.volume;
        duck = { factor: clamp(Number(m.volume)) };
        ramp(clamp(base * duck.factor), 200);
        break;
      case 'unduck': unduck(); break;
      case 'pause': if (v && dubbing) v.pause(); break;
      case 'play':
        appPlayAt = Date.now();
        if (progress) progress = { ...progress, hold: false };
        if (v && dubbing) {
          const p = v.play();
          if (p && typeof p.catch === 'function') {
            p.catch(() => {
              try { v.click(); } catch (_) {}
              setTimeout(() => {
                if (v.paused && dubbing) flash('Bấm nút Phát (▶) trên video để bắt đầu nghe lồng tiếng.', 5000);
              }, 150);
            });
          }
          setTimeout(() => {
            if (v.paused && dubbing && !(progress && progress.hold)) {
              v.play().catch(() => {});
            }
          }, 120);
        }
        break;
      case 'seek': if (v && dubbing) v.currentTime = Number(m.time) || 0; break;
      case 'rate': if (v && dubbing) v.playbackRate = Number(m.rate) || 1; break;
      case 'dub':
        startDub().then((r) => send({ type: 'reply', reqId: m.reqId, result: r }));
        break;
      case 'stop':
        stopDub();
        if (!m.reqId) autoTried = '';   // bị dừng vì tab khác lồng tiếng → quay lại tab này thì tự lồng tiếng lại
        send({ type: 'reply', reqId: m.reqId, result: { ok: true } });
        break;
      case 'resend':
        if (dubbing) startDub();
        break;
      case 'progress':
        if (m.phase === 'idle') return;
        progress = m;
        uiUpdate();
        break;
      case 'answer': {
        const r = bgPending.get(m.reqId);
        if (r) { bgPending.delete(m.reqId); r(m.result); }
        break;
      }
      case 'line':
        if (m.videoId && m.videoId !== videoId) return;
        line = m.text ? { text: m.text, source: m.source } : null;
        renderLine();
        break;
      case 'tracks':
        send({ type: 'reply', reqId: m.reqId, result: { tracks: [], want: '', dubbing } });
        break;
    }
  }

  function flash(text, ms = 4000) {
    flashText = text;
    clearTimeout(flashTimer);
    if (text && ms) flashTimer = setTimeout(() => { flashText = ''; uiUpdate(); }, ms);
    uiUpdate();
  }

  function ensureUI() {
    const hasVideo = !!pickVideo();
    if (!uiBtn) {
      const style = document.createElement('style');
      style.textContent = `
        #tld-fb-wrap { position: fixed; right: 18px; bottom: 18px; z-index: 2147483647; font-family: system-ui, -apple-system, sans-serif; display: flex; flex-direction: column; align-items: flex-end; gap: 8px; }
        #tld-fb-btn { background: #141414e6; color: #fff; border: 1px solid #ffffff30; border-radius: 999px; padding: 8px 14px; font-size: 13px; font-weight: 600; cursor: pointer; box-shadow: 0 4px 14px #00000055; backdrop-filter: blur(8px); }
        #tld-fb-btn.on { background: #0f766ee6; border-color: #2dd4bf88; }
        #tld-fb-panel { background: #141414eb; color: #f3f4f6; border: 1px solid #ffffff26; border-radius: 10px; padding: 8px 12px; font-size: 12px; max-width: 280px; box-shadow: 0 4px 14px #00000055; display: none; }
        #tld-fb-panel.show { display: block; }
        #tld-fb-row { display: flex; gap: 6px; align-items: center; }
        #tld-fb-cc { background: #141414e6; color: #ffffff99; border: 1px solid #ffffff40; border-radius: 999px; padding: 8px 11px; font-size: 12px; font-weight: 700; cursor: pointer; }
        #tld-fb-cc.on { background: #f0a24a; border-color: #f0a24a; color: #111; }
        #tld-fb-auto { background: #141414e6; color: #ffffff99; border: 1px solid #ffffff40; border-radius: 999px; padding: 8px 11px; font-size: 12px; font-weight: 600; cursor: pointer; }
        #tld-fb-auto.on { background: #0f766ee6; border-color: #2dd4bf88; color: #fff; }
        #tld-fb-line { position: fixed; z-index: 2147483646; pointer-events: none; transform: translateX(-50%); max-width: 80vw; padding: .35em .8em .4em; border-radius: 12px;
          background: rgba(0,0,0,.82); border-left: 3px solid #f0a24a; color: #fff; text-align: center; font: 500 22px/1.35 'Segoe UI', system-ui, sans-serif;
          text-shadow: 0 1px 3px rgba(0,0,0,.8); opacity: 0; transition: opacity .18s ease; }
        #tld-fb-line.show { opacity: 1; }
        #tld-fb-line .s { display: block; margin-top: .2em; font-size: .58em; font-weight: 400; color: rgba(242,243,245,.62); }
      `;
      document.documentElement.appendChild(style);
      uiStyle = style;
      const wrap = document.createElement('div');
      wrap.id = 'tld-fb-wrap';
      uiPanel = document.createElement('div');
      uiPanel.id = 'tld-fb-panel';
      uiBtn = document.createElement('button');
      uiBtn.id = 'tld-fb-btn';
      uiBtn.textContent = `Lồng tiếng ${SITE}`;
      uiBtn.addEventListener('click', () => {
        if (dubbing) stopDub();
        else startDub();
      });
      uiCc = document.createElement('button');
      uiCc.id = 'tld-fb-cc';
      uiCc.textContent = 'VI';
      uiCc.title = 'HDS-Play: ẩn / hiện phụ đề tiếng Việt';
      uiCc.classList.toggle('on', showSubs);
      uiCc.addEventListener('click', () => { try { chrome.storage.local.set({ showSubs: !showSubs }); } catch (_) {} });
      const row = document.createElement('div');
      row.id = 'tld-fb-row';
      if (!isBili && !isRedNote) {
        // Facebook: nút Tự động riêng. Bật: tự lồng tiếng khi mở Reel / trang video (bảng tin KHÔNG bao giờ tự chạy).
        uiAuto = document.createElement('button');
        uiAuto.id = 'tld-fb-auto';
        uiAuto.title = 'Facebook: tự lồng tiếng khi mở Reel / video. Bảng tin luôn phải bấm tay.';
        uiAuto.addEventListener('click', () => { try { chrome.storage.local.set({ autoDubFb: !autoFb }); } catch (_) {} });
        row.append(uiAuto);
      }
      row.append(uiCc, uiBtn);
      paintAuto();
      wrap.appendChild(uiPanel);
      wrap.appendChild(row);
      document.documentElement.appendChild(wrap);
      uiLine = document.createElement('div');
      uiLine.id = 'tld-fb-line';
      uiLine.append(document.createElement('span'), Object.assign(document.createElement('span'), { className: 's' }));
      document.documentElement.appendChild(uiLine);
      uiWrap = wrap;
    }
    uiBtn.style.display = (hasVideo || dubbing) ? '' : 'none';
    uiUpdate();
  }

  function uiUpdate() {
    if (!uiBtn || !uiPanel) return;
    uiBtn.classList.toggle('on', dubbing);
    let label = dubbing ? 'Dừng lồng tiếng' : `Lồng tiếng ${SITE}`;
    let msg = flashText;
    if (dubbing && progress) {
      const t = progress.total || 0, d = progress.translated || 0;
      if (progress.phase === 'model') { label = 'Đang xử lý…'; msg = msg || 'Đang tải audio & tách phụ đề…'; }
      else if (progress.phase === 'voice') { label = `Giọng ${progress.voiceReady || 0}/${progress.voiceNeed || 1}`; msg = `Đang chuẩn bị giọng đọc…`; }
      else if (progress.phase === 'translate' && t) { label = `Dịch ${Math.round(d * 100 / t)}%`; }
    }
    uiBtn.textContent = label;
    uiPanel.textContent = msg;
    uiPanel.classList.toggle('show', !!msg);
  }

  function isVideoUrl(href) {
    if (isBili) return /\/video\/(?:BV[0-9A-Za-z]+|av\d+)|\/bangumi\/play\/|\/play\/\d+/i.test(href);
    return /\/(?:reel|watch|videos|share\/[rv])\b|[?&](?:v|fbid)=/.test(href);
  }

  function paintAuto() {
    if (!uiAuto) return;
    uiAuto.classList.toggle('on', autoFb);
    uiAuto.textContent = autoFb ? 'Tự động: Bật' : 'Tự động: Tắt';
  }

  async function maybeAuto() {
    if (!autoDub || dubbing || document.visibilityState !== 'visible') return;
    const v = pickVideo();
    if (!v) return;
    const onVideoPage = isVideoUrl(location.href);
    if (!isBili && !isRedNote) {
      // Facebook: chỉ tự chạy khi bật nút Tự động VÀ đang ở Reel / trang video riêng; bảng tin luôn bấm tay.
      if (!autoFb || !onVideoPage) return;
    }
    const userPlaying = !v.paused && !v.ended && v.readyState >= 2 && !v.muted;
    if (!onVideoPage && !userPlaying) return;
    const info = resolveVideoInfo(v);
    if (!info.videoId || info.videoId === autoTried) return;
    autoTried = info.videoId;
    const h = await askBg('ask');
    if (!h || !h.online || !h.paired) return;
    if (!dubbing) startDub();
  }

  try {
    chrome.storage.local.get(['autoDub', 'showSubs', 'autoDubFb']).then((r) => {
      autoDub = r.autoDub !== false;
      autoFb = r.autoDubFb === true;
      paintAuto();
      showSubs = r.showSubs !== false;
      uiCc?.classList.toggle('on', showSubs);
      maybeAuto();
    });
    chrome.storage.onChanged.addListener((ch) => {
      if (ch.autoDubFb && !isBili && !isRedNote) {
        autoFb = ch.autoDubFb.newValue === true;
        paintAuto();
        flash(autoFb ? 'Tự lồng tiếng Reel / video Facebook: BẬT (bảng tin vẫn bấm tay)' : 'Tự lồng tiếng Facebook: TẮT — bấm nút để lồng tiếng', 2500);
        if (autoFb) { autoTried = ''; maybeAuto(); }
      }
      if (ch.showSubs) {
        showSubs = ch.showSubs.newValue !== false;
        uiCc?.classList.toggle('on', showSubs);
        flash(showSubs ? 'Hiện phụ đề tiếng Việt' : 'Ẩn phụ đề tiếng Việt', 1500);
        renderLine();
      }
      if (ch.autoDub) {
        autoDub = ch.autoDub.newValue !== false;
        if (autoDub) { autoTried = ''; maybeAuto(); }
      }
    });
  } catch (_) {}
  document.addEventListener('visibilitychange', maybeAuto);

  const tick = setInterval(() => {
    // Extension vừa cập nhật: bản này mất liên lạc → gỡ nút / khung của mình, bản mới (tự chèn lại) thay thế
    if (stale()) {
      clearInterval(tick);
      try { uiWrap?.remove(); uiStyle?.remove(); uiLine?.remove(); } catch (_) {}
      return;
    }
    const pageId = isVideoUrl(location.href) ? extractId(location.href) : location.pathname;
    if (lastPageId && pageId !== lastPageId) {
      if (dubbing) stopDub();
      activeVideo = null;
      autoTried = '';
    }
    // Bảng tin / lướt reel mà link không đổi: người dùng đã chuyển sang video khác (video cũ trôi khỏi màn hình
    // hoặc dừng, video khác đang phát có tiếng) → thôi video cũ, để maybeAuto() lồng tiếng video mới.
    if (dubbing && activeVideo && !isBili && !isRedNote) {
      const seen = (x) => { const r = x.getBoundingClientRect(); return r.width > 80 && r.height > 80 && r.bottom > 0 && r.top < window.innerHeight; };
      const gone = !document.contains(activeVideo) || !seen(activeVideo);
      const other = [...document.querySelectorAll('video')].find((x) => x !== activeVideo && seen(x) && !x.paused && !x.ended && x.readyState >= 2 && !x.muted);
      if (other && gone) {   // chỉ khi video cũ đã trôi khỏi màn hình (app tự dừng video khi chờ giọng)
        const id = resolveVideoInfo(other).videoId;
        if (id && id !== videoId) { stopDub(); activeVideo = null; autoTried = ''; }
      }
    }
    lastPageId = pageId;
    const v = pickVideo();
    if (v) bindVideo(v);
    ensureUI();
    maybeAuto();
    sendState();
    if (line) renderLine();   // video cuộn / đổi cỡ: phụ đề bám theo
  }, 250);

  connect();
})();

