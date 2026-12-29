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
  let wantPlay = false;  // lệnh cuối của app là phát (true) hay dừng (false)
  let playTimer = null;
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

  /** Video đang lồng tiếng. RedNote thay hẳn thẻ <video> khi phát lại sau lúc dừng (đổi trình phát): bám thẻ cũ thì
   *  app chỉ thấy "giây 0, đang dừng" và mọi lệnh phát / tua / âm lượng rơi vào chỗ trống → tự chuyển sang thẻ mới. */
  function current() {
    // Facebook: thẻ cũ mất là đã lướt sang video khác, không được coi là cùng video (nhịp 250 ms bên dưới lo).
    if (activeVideo && (document.contains(activeVideo) || !isRedNote)) return hdsPlayer(activeVideo);
    const v = pickVideo();
    if (!v || !document.contains(v)) return null;
    if (dubbing && activeVideo && v !== activeVideo) {
      activeVideo = v;
      bindVideo(v);
      expected = null;
      if (duck && base !== null) ramp(clamp(base * duck.factor), 200);      // thẻ mới mở với âm lượng đầy
    }
    return hdsPlayer(v);
  }

  /** App đã bảo phát: trang có thể đang thay thẻ video hoặc còn tải → kiểm tra lại vài lần cho tới khi chạy thật. */
  function ensurePlaying(tries = 6) {
    clearTimeout(playTimer);
    playTimer = setTimeout(() => {
      const v = current();
      if (!dubbing || !wantPlay || !v || (progress && progress.hold)) return;
      if (v.paused && !v.ended) {
        const p = v.play();
        if (p && typeof p.catch === 'function') p.catch(() => {});
      } else if (v.readyState >= 2) return;
      if (tries > 1) ensurePlaying(tries - 1);
      else if (v.paused) flash('Bấm nút Phát (▶) trên video để bắt đầu nghe lồng tiếng.', 5000);
    }, 800);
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
    const p = hdsPlayer(v);      // RedNote gắn luồng vào <video> sau khi trang dựng xong → lúc đó p mới đổi, gắn lại
    if (!p || hooked.has(p)) return;
    hooked.add(p);
    const holdCheck = () => {
      if (dubbing && progress && progress.hold && Date.now() - appPlayAt >= 1500) {
        if (!p.paused) p.pause();
        flash('Đang tách lời & dịch, video sẽ tự phát…', 2500);
        return true;
      }
      return false;
    };
    p.addEventListener('play', () => {
      if (holdCheck()) return;
      sendState();
    });
    p.addEventListener('playing', () => {
      if (holdCheck()) return;
      sendState();
    });
    for (const ev of ['seeked', 'seeking', 'pause', 'ratechange', 'waiting']) {
      p.addEventListener(ev, sendState);
    }
    p.addEventListener('pause', () => { if (document.contains(v) && Date.now() - appPlayAt > 6000) wantPlay = false; });   // người dùng tự dừng trên trang
  }

  function state() {
    const v = current();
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
    const v = current();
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

  /** 4 lần/giây: người dùng kéo âm lượng ngay trên trang (hoặc trang tự đặt lại) → nhớ làm mức bình thường mới.
   *  Trước đây chỉ nhớ mức lúc hạ tiếng lần đầu, nên đọc xong câu là bật lại mức cũ, chỉnh trên trang vô tác dụng. */
  function watchVolume() {
    const v = activeVideo && current();
    if (!dubbing || !v || rampTimer || expected === null) return;
    const cur = v.volume;
    if (Math.abs(cur - expected) <= 0.02) return;
    base = cur;
    if (duck) ramp(clamp(base * duck.factor), 200);
    else expected = null;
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
    if (!hdsPlayer(v).paused) hdsPlayer(v).pause();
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
    wantPlay = false;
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
    const v = current();
    switch (m.type) {
      case 'duck':
        if (!v || !dubbing) return;
        if (base === null || (!duck && !rampTimer && expected === null)) base = v.volume;
        duck = { factor: clamp(Number(m.volume)) };
        ramp(clamp(base * duck.factor), 200);
        break;
      case 'unduck': unduck(); break;
      case 'pause': wantPlay = false; if (v && dubbing) v.pause(); break;
      case 'play':
        appPlayAt = Date.now();
        wantPlay = true;
        ensurePlaying();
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
            if (v.paused && dubbing && wantPlay && !(progress && progress.hold)) {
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
        #tld-fb-wrap { position: fixed; right: 0; top: 50%; transform: translateY(-50%); z-index: 2147483647; display: flex; align-items: center; gap: 10px;
          font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; color: #e4e4e7; -webkit-font-smoothing: antialiased; }
        #tld-fb-wrap.off { display: none; }
        #tld-fb-wrap svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; flex: none; }
        #tld-fb-wrap button { font: inherit; color: inherit; margin: 0; }
        #tld-fb-wrap #tld-fb-tab { position: relative; width: 40px; height: 60px; padding: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; cursor: pointer; color: #f0a24a;
          background: #18181bf0; border: 1px solid #ffffff1f; border-right: 0; border-radius: 14px 0 0 14px; box-shadow: -4px 6px 18px #00000066;
          opacity: .6; transition: opacity .15s, width .15s; backdrop-filter: blur(10px); }
        #tld-fb-tab svg { width: 19px; height: 19px; }
        #tld-fb-state { font-size: 10px; line-height: 1; font-weight: 700; letter-spacing: .4px; padding: 3px 5px; border-radius: 6px; background: #3f3f46; color: #d4d4d8; }
        #tld-fb-state.on { background: #0f766e; color: #fff; }
        /* Reel: Facebook đặt 2 mũi tên chuyển video ở giữa mép phải → cả tab và bảng nằm phía trên chúng */
        #tld-fb-wrap.reel { top: auto; bottom: min(calc(50% + 70px), calc(100% - 270px)); transform: none; align-items: flex-end; }
        #tld-fb-wrap #tld-fb-tab:hover, #tld-fb-wrap.open #tld-fb-tab { opacity: 1; width: 44px; }
        #tld-fb-tab.live::after { content: ''; position: absolute; top: 7px; right: 7px; width: 8px; height: 8px; border-radius: 50%; background: #2dd4bf; box-shadow: 0 0 0 2px #18181b, 0 0 8px #2dd4bf; animation: tldPulse 1.6s ease-in-out infinite; }
        @keyframes tldPulse { 50% { opacity: .35; } }
        #tld-fb-body { display: none; width: 256px; padding: 12px; border-radius: 16px; background: #18181bf5; border: 1px solid #ffffff1a;
          box-shadow: 0 16px 40px #0000008c; backdrop-filter: blur(12px); flex-direction: column; gap: 10px; }
        #tld-fb-wrap.open #tld-fb-body { display: flex; animation: tldIn .16s ease-out; }
        @keyframes tldIn { from { opacity: 0; transform: translateX(8px); } }
        #tld-fb-head { display: flex; align-items: center; gap: 8px; }
        #tld-fb-head .dot { width: 8px; height: 8px; border-radius: 50%; background: #52525b; flex: none; }
        #tld-fb-head .dot.live { background: #2dd4bf; box-shadow: 0 0 8px #2dd4bf; }
        #tld-fb-head b { font-size: 13px; font-weight: 700; color: #fafafa; }
        #tld-fb-head span { font-size: 11px; color: #a1a1aa; padding: 2px 7px; border-radius: 999px; background: #27272a; }
        #tld-fb-x { margin-left: auto !important; width: 26px; height: 26px; display: grid; place-items: center; border: 0; border-radius: 8px; background: transparent; color: #a1a1aa; cursor: pointer; padding: 0; }
        #tld-fb-x:hover { background: #27272a; color: #fafafa; }
        #tld-fb-btn { width: 100%; height: 40px; display: flex; align-items: center; justify-content: center; gap: 8px; border: 0; border-radius: 11px; cursor: pointer;
          background: #f0a24a; color: #18181b !important; font-size: 13.5px !important; font-weight: 700 !important; transition: filter .15s, background .15s; }
        #tld-fb-btn:hover { filter: brightness(1.08); }
        #tld-fb-btn .i-stop { display: none; }
        #tld-fb-btn.on { background: #27272a; color: #fafafa !important; box-shadow: inset 0 0 0 1px #ffffff1f; }
        #tld-fb-btn.on .i-play { display: none; }
        #tld-fb-btn.on .i-stop { display: block; color: #f87171; }
        #tld-fb-bar { height: 4px; border-radius: 4px; background: #27272a; overflow: hidden; display: none; margin-top: -4px; }
        #tld-fb-bar.show { display: block; }
        #tld-fb-bar i { display: block; height: 100%; width: 0; background: linear-gradient(90deg, #f0a24a, #2dd4bf); transition: width .3s; }
        #tld-fb-bar.busy i { width: 35% !important; animation: tldSlide 1.2s ease-in-out infinite; }
        @keyframes tldSlide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
        #tld-fb-opts { display: flex; flex-direction: column; border-top: 1px solid #ffffff14; padding-top: 4px; }
        .tld-opt { display: flex; align-items: center; gap: 10px; width: 100%; padding: 8px 4px; border: 0; border-radius: 9px; background: transparent; cursor: pointer; text-align: left; }
        .tld-opt:hover { background: #ffffff0d; }
        .tld-opt > svg { color: #a1a1aa; }
        .tld-opt.on > svg { color: #f0a24a; }
        .tld-opt .t { flex: 1; display: flex; flex-direction: column; gap: 1px; min-width: 0; }
        .tld-opt .t b { font-size: 13px; font-weight: 600; color: #f4f4f5; }
        .tld-opt .t small { font-size: 11px; color: #a1a1aa; line-height: 1.3; }
        .tld-sw { position: relative; width: 34px; height: 20px; border-radius: 999px; background: #3f3f46; flex: none; transition: background .15s; }
        .tld-sw::after { content: ''; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px #0006; transition: transform .15s; }
        .tld-opt.on .tld-sw { background: #0d9488; }
        .tld-opt.on .tld-sw::after { transform: translateX(14px); }
        #tld-fb-panel { display: none; font-size: 12px; line-height: 1.4; color: #d4d4d8; background: #27272a; border-radius: 9px; padding: 8px 10px; }
        #tld-fb-panel.show { display: block; }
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
      // Icon: Lucide (ISC License, lucide.dev), dựng bằng createElementNS, không dùng innerHTML.
      const ICON = {
        languages: [['path','m5 8 6 6'],['path','m4 14 6-6 2-3'],['path','M2 5h12'],['path','M7 2h1'],['path','m22 22-5-10-5 10'],['path','M14 18h6']],
        play: [['path','M6 4v16a1 1 0 0 0 1.5.86l13-8a1 1 0 0 0 0-1.72l-13-8A1 1 0 0 0 6 4z']],
        stop: [['rect',{x:5,y:5,width:14,height:14,rx:2}]],
        captions: [['rect',{x:3,y:5,width:18,height:14,rx:2}],['path','M7 15h4M15 15h2M7 11h2M13 11h4']],
        zap: [['path','M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z']],
        x: [['path','M18 6 6 18'],['path','m6 6 12 12']],
      };
      const NS = 'http://www.w3.org/2000/svg';
      const icon = (name, cls) => {
        const svg = document.createElementNS(NS, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        if (cls) svg.setAttribute('class', cls);
        for (const [tag, a] of ICON[name]) {
          const el = document.createElementNS(NS, tag);
          if (typeof a === 'string') el.setAttribute('d', a);
          else for (const k in a) el.setAttribute(k, a[k]);
          svg.appendChild(el);
        }
        return svg;
      };
      const opt = (id, ic, title, hint, onClick) => {
        const b = document.createElement('button');
        b.id = id; b.className = 'tld-opt';
        const t = document.createElement('span'); t.className = 't';
        const tb = document.createElement('b'); tb.textContent = title;
        const ts = document.createElement('small'); ts.textContent = hint;
        t.append(tb, ts);
        const sw = document.createElement('span'); sw.className = 'tld-sw';
        b.append(icon(ic), t, sw);
        b.addEventListener('click', onClick);
        b._hint = ts;
        return b;
      };
      const setOpen = (v) => { panelOpen = v; try { chrome.storage.local.set({ fbPanelOpen: v }); } catch (_) {} placeUI(); };

      const head = document.createElement('div');
      head.id = 'tld-fb-head';
      uiDot = document.createElement('i'); uiDot.className = 'dot';
      const brand = document.createElement('b'); brand.textContent = 'HDS-Play';
      const site = document.createElement('span'); site.textContent = SITE === 'FB' ? 'Facebook' : SITE;
      const x = document.createElement('button'); x.id = 'tld-fb-x'; x.title = 'Thu gọn';
      x.append(icon('x')); x.addEventListener('click', () => setOpen(false));
      head.append(uiDot, brand, site, x);

      uiBtn = document.createElement('button');
      uiBtn.id = 'tld-fb-btn';
      uiBtnText = document.createElement('span');
      uiBtn.append(icon('play', 'i-play'), icon('stop', 'i-stop'), uiBtnText);
      uiBtn.addEventListener('click', () => {
        if (dubbing) stopDub();
        else startDub();
      });
      uiBar = document.createElement('div');
      uiBar.id = 'tld-fb-bar';
      uiBar.append(document.createElement('i'));
      uiPanel = document.createElement('div');
      uiPanel.id = 'tld-fb-panel';

      const opts = document.createElement('div');
      opts.id = 'tld-fb-opts';
      uiCc = opt('tld-fb-cc', 'captions', 'Phụ đề tiếng Việt', 'Hiện chữ dịch trên video',
        () => { try { chrome.storage.local.set({ showSubs: !showSubs }); } catch (_) {} });
      uiCc.classList.toggle('on', showSubs);
      opts.append(uiCc);
      if (!isBili && !isRedNote) {
        // Facebook: Tự động. Bật: tự lồng tiếng khi mở Reel / trang video (bảng tin KHÔNG bao giờ tự chạy).
        uiAuto = opt('tld-fb-auto', 'zap', 'Tự động lồng tiếng', 'Reel / trang video. Bảng tin luôn bấm tay.',
          () => { try { chrome.storage.local.set({ autoDubFb: !autoFb }); } catch (_) {} });
        opts.append(uiAuto);
      }
      paintAuto();

      const body = document.createElement('div');
      body.id = 'tld-fb-body';
      body.append(head, uiBtn, uiBar, uiPanel, opts);
      uiTab = document.createElement('button');
      uiTab.id = 'tld-fb-tab';
      uiTab.title = 'HDS-Play: lồng tiếng tiếng Việt';
      uiState = document.createElement('span');
      uiState.id = 'tld-fb-state';
      uiTab.append(icon('languages'), uiState);
      uiTab.addEventListener('click', () => setOpen(!panelOpen));
      wrap.append(body, uiTab);
      // Bấm ra ngoài bảng → thu gọn
      document.addEventListener('pointerdown', (e) => { if (panelOpen && uiWrap && !uiWrap.contains(e.target)) setOpen(false); }, true);
      document.documentElement.appendChild(wrap);
      uiLine = document.createElement('div');
      uiLine.id = 'tld-fb-line';
      uiLine.append(document.createElement('span'), Object.assign(document.createElement('span'), { className: 's' }));
      document.documentElement.appendChild(uiLine);
      uiWrap = wrap;
    }
    uiBtn.style.display = '';
    placeUI();
    uiUpdate();
  }

  // Nút bám vào video đang xem (góc trên-phải, bên trong khung video) thay vì góc màn hình:
  // không đè lên Messenger, ô chat, nút của trang. Không có video trên màn hình → ẩn hẳn.

  let uiTab = null, panelOpen = false, uiBtnText = null, uiBar = null, uiDot = null, uiState = null;
  try { chrome.storage.local.get({ fbPanelOpen: false }, (o) => { panelOpen = !!o.fbPanelOpen; placeUI(); }); } catch (_) {}

  function placeUI() {
    if (!uiWrap) return;
    const visible = dubbing || !!pickVideo();   // trang không có video (chỉ Messenger…) → ẩn cả tab
    uiWrap.classList.toggle('off', !visible);
    uiWrap.classList.toggle('open', panelOpen);
    if (uiTab) uiTab.classList.toggle('live', !!dubbing);
    if (uiDot) uiDot.classList.toggle('live', !!dubbing);
    const isFb = !isBili && !isRedNote;
    uiWrap.classList.toggle('reel', isFb && /\/reels?(?:\/|$)/.test(location.pathname));
    if (uiState) {   // ON / OFF = tự động lồng tiếng có thật sự chạy hay không
      const on = autoDub && (!isFb || autoFb);
      const txt = on ? 'ON' : 'OFF';
      if (uiState.textContent !== txt) {
        uiState.textContent = txt;
        uiTab.title = `HDS-Play: tự động lồng tiếng đang ${on ? 'BẬT' : 'TẮT'}. Bấm để mở bảng.`;
      }
      uiState.classList.toggle('on', on);
    }
  }

  function uiUpdate() {
    if (!uiBtn || !uiPanel) return;
    uiBtn.classList.toggle('on', dubbing);
    let label = dubbing ? 'Dừng lồng tiếng' : 'Lồng tiếng Việt';
    let msg = flashText;
    if (dubbing && progress) {
      const t = progress.total || 0, d = progress.translated || 0;
      if (progress.phase === 'model') { label = 'Đang xử lý…'; msg = msg || 'Đang tải audio & tách phụ đề…'; }
      else if (progress.phase === 'voice') { label = `Giọng ${progress.voiceReady || 0}/${progress.voiceNeed || 1}`; msg = `Đang chuẩn bị giọng đọc…`; }
      else if (progress.phase === 'translate' && t) { label = `Dịch ${Math.round(d * 100 / t)}%`; }
    }
    (uiBtnText || uiBtn).textContent = label;
    uiPanel.textContent = msg;
    uiPanel.classList.toggle('show', !!msg);
    if (uiBar) {
      const ph = dubbing && progress ? progress.phase : '';
      const t = (progress && progress.total) || 0, d = (progress && progress.translated) || 0;
      const pct = ph === 'translate' && t ? Math.round(d * 100 / t) : 0;
      uiBar.classList.toggle('show', !!ph && (ph !== 'translate' || pct < 100));
      uiBar.classList.toggle('busy', ph === 'model' || ph === 'voice');
      uiBar.firstChild.style.width = `${pct}%`;
    }
  }

  function isVideoUrl(href) {
    if (isBili) return /\/video\/(?:BV[0-9A-Za-z]+|av\d+)|\/bangumi\/play\/|\/play\/\d+/i.test(href);
    return /\/(?:reel|watch|videos|share\/[rv])\b|[?&](?:v|fbid)=/.test(href);
  }

  function paintAuto() {
    if (!uiAuto) return;
    uiAuto.classList.toggle('on', autoFb);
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
    const p = hdsPlayer(v);
    const userPlaying = !p.paused && !p.ended && p.readyState >= 2 && !p.muted;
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
    watchVolume();
    sendState();
    if (line) renderLine();   // video cuộn / đổi cỡ: phụ đề bám theo
    placeUI();
  }, 250);

  connect();
})();

