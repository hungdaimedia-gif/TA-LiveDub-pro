// TA-LiveDub — content script cho Facebook (Video, Watch, Reels).
// - Tự nhận diện thẻ <video> đang xem và lấy link bài/Reel/Watch gửi sang app TA-LiveDub.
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

  function send(msg) {
    try { if (port) port.postMessage(msg); } catch (_) {}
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

  function extractId(urlStr) {
    if (isBili) {
      const m = urlStr.match(/\/video\/(BV[0-9A-Za-z]+|av\d+)/i)
        || urlStr.match(/\/bangumi\/play\/([a-z]+\d+)/i)
        || urlStr.match(/\/play\/(\d+(?:\/\d+)?)/i);
      const p = urlStr.match(/[?&]p=(\d+)/);
      return m ? `bili_${m[1]}${p ? '_p' + p[1] : ''}` : hashId(urlStr.split('#')[0]).replace(/^fb_/, 'bili_');
    }
    const m = urlStr.match(/\/(?:reel|videos)\/(\d+)/)
      || urlStr.match(/[?&](?:v|fbid)=(\d+)/)
      || urlStr.match(/\/share\/[rv]\/([A-Za-z0-9_-]+)/);
    return m ? `fb_${m[1]}` : hashId(urlStr.split('#')[0]);
  }

  function resolveVideoInfo(v) {
    const href = location.href;
    if (isBili) {
      const u = new URL(href);
      const p = u.searchParams.get('p');
      const path = u.pathname.replace(/^\/[a-z]{2}(?:-[a-z]{2})?\/video\//i, '/video/');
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
    if (base !== null) ramp(base, 250);
  }

  async function startDub() {
    const v = pickVideo();
    if (!v) return { ok: false, text: 'Chưa thấy video nào đang mở.' };
    activeVideo = v;
    bindVideo(v);
    const info = resolveVideoInfo(v);
    videoId = info.videoId;
    dubbing = true;
    progress = { phase: 'model', hold: true };
    if (!v.paused) v.pause();
    send({ type: 'video_url', payload: info });
    sendState();
    flash(isBili ? 'Đang tạm dừng clip để tách audio & dịch…' : 'Đang tạm dừng clip để tách audio & dịch…', 5000);
    uiUpdate();
    return { ok: true, mode: 'url', cues: 0 };
  }

  function stopDub() {
    if (!dubbing) return;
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
        ramp(clamp(base * duck.factor), 120);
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
      `;
      document.documentElement.appendChild(style);
      const wrap = document.createElement('div');
      wrap.id = 'tld-fb-wrap';
      uiPanel = document.createElement('div');
      uiPanel.id = 'tld-fb-panel';
      uiBtn = document.createElement('button');
      uiBtn.id = 'tld-fb-btn';
      uiBtn.textContent = isBili ? 'Lồng tiếng Bili' : 'Lồng tiếng FB';
      uiBtn.addEventListener('click', () => {
        if (dubbing) stopDub();
        else startDub();
      });
      wrap.appendChild(uiPanel);
      wrap.appendChild(uiBtn);
      document.documentElement.appendChild(wrap);
    }
    uiBtn.style.display = (hasVideo || dubbing) ? '' : 'none';
    uiUpdate();
  }

  function uiUpdate() {
    if (!uiBtn || !uiPanel) return;
    uiBtn.classList.toggle('on', dubbing);
    let label = dubbing ? 'Dừng lồng tiếng' : (isBili ? 'Lồng tiếng Bili' : 'Lồng tiếng FB');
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

  async function maybeAuto() {
    if (!autoDub || dubbing || document.visibilityState !== 'visible') return;
    const v = pickVideo();
    if (!v) return;
    const onVideoPage = isVideoUrl(location.href);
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
    chrome.storage.local.get(['autoDub']).then((r) => {
      autoDub = r.autoDub !== false;
      maybeAuto();
    });
    chrome.storage.onChanged.addListener((ch) => {
      if (ch.autoDub) {
        autoDub = ch.autoDub.newValue !== false;
        if (autoDub) { autoTried = ''; maybeAuto(); }
      }
    });
  } catch (_) {}
  document.addEventListener('visibilitychange', maybeAuto);

  setInterval(() => {
    const pageId = isVideoUrl(location.href) ? extractId(location.href) : location.pathname;
    if (lastPageId && pageId !== lastPageId) {
      if (dubbing) stopDub();
      activeVideo = null;
      autoTried = '';
    }
    lastPageId = pageId;
    const v = pickVideo();
    if (v) bindVideo(v);
    ensureUI();
    maybeAuto();
    sendState();
  }, 250);

  connect();
})();

