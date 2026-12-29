// HDS-Play — điều khiển trình phát của RedNote (xgplayer + WebCodecs).
// RedNote tự giải mã video rồi đổ hình vào <video srcObject=MediaStream>, tiếng phát bằng đường khác. Thẻ <video> đó
// chỉ là màn hình: pause() chỉ đóng băng hình (tiếng vẫn chạy), currentTime là giờ của luồng chứ không phải của phim,
// volume không ăn thua. Vì vậy đọc trạng thái từ giao diện trình phát và bấm đúng các nút của nó.
// hdsPlayer(video) trả về: chính thẻ <video> nếu là video thường, hoặc vật có cùng các thuộc tính cho RedNote.
globalThis.hdsPlayer = (() => {
  const cache = new WeakMap();
  const SETTLE = 700;      // ms: sau khi bấm nút, trình phát đổi trạng thái trễ một chút

  const fire = (el, type, x, y) => {
    const C = type.startsWith('pointer') ? PointerEvent : MouseEvent;
    el.dispatchEvent(new C(type, {
      bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, button: 0,
      buttons: type.endsWith('up') || type === 'click' ? 0 : 1, pointerId: 1, pointerType: 'mouse', isPrimary: true,
    }));
  };
  const press = (el, x, y) => ['pointermove', 'mousemove', 'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']
    .forEach((t) => fire(el, t, x, y));
  const seconds = (text) => text.trim().split(':').reduce((s, n) => s * 60 + Number(n), 0);

  class XgPlayer {
    constructor(video) {
      this.video = video;
      this.handlers = {};
      this.want = null;        // { playing, until }: vừa bấm phát / dừng, chờ trình phát đổi theo
      this.length = 0;         // độ dài đo được (giao diện chỉ ghi tới giây)
      this.asked = null;       // { level, until }: vừa đặt âm lượng, giao diện cần ~0,4 s mới hiện đúng
      this.mark = { ratio: 0, at: performance.now() };
      this.anchor = null;
      this.attach();
    }

    get root() { return this.video.closest('.xgplayer'); }
    q(sel) { return this.root ? this.root.querySelector(sel) : null; }
    has(cls) { return !!this.root && this.root.classList.contains(`xgplayer-${cls}`); }

    /** Theo dõi thanh tiến độ: nó đổi đúng lúc trình phát báo giờ, nên ghi kèm thời điểm để nội suy giữa hai lần. */
    attach() {
      const played = this.q('.xgplayer-progress-played');
      if (!played || played === this.played) return;
      this.played = played;
      this.observer?.disconnect();
      this.observer = new MutationObserver(() => { this.readBar(); this.emitChange(); });
      this.observer.observe(played, { attributes: true, attributeFilter: ['style'] });
      this.observer.observe(this.root, { attributes: true, attributeFilter: ['class'] });
      this.wasPlaying = this.has('playing');
      this.readBar();
    }

    readBar() {
      const ratio = (parseFloat(this.played.style.width) || 0) / 100;
      if (ratio === this.mark.ratio) return;
      const at = performance.now();
      const step = (ratio - this.mark.ratio) * (this.shownLength + 0.5);
      const smooth = this.has('playing') && !this.has('isloading') && step > 0 && step < 1.5 && at - this.mark.at < 1500;
      this.mark = { ratio, at };
      if (!smooth) { this.anchor = null; return; }
      if (!this.anchor) { this.anchor = { ratio, at }; return; }
      // Chạy liền một mạch ≥ 10 s: so đồng hồ thật với đoạn thanh đã chạy → ra độ dài chính xác hơn mức giây.
      const run = (at - this.anchor.at) / 1000;
      if (run < 10) return;
      const est = (run * this.playbackRate) / (ratio - this.anchor.ratio);
      if (est > this.shownLength - 0.5 && est < this.shownLength + 1.5) {
        this.length = Math.min(this.shownLength + 1, Math.max(this.shownLength, est));
      }
    }

    emitChange() {
      const playing = this.has('playing');
      if (playing === this.wasPlaying) return;
      this.wasPlaying = playing;
      this.anchor = null;
      for (const type of playing ? ['play', 'playing'] : ['pause']) (this.handlers[type] || []).forEach((fn) => fn());
    }

    addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); }

    get shownLength() {
      const times = (this.q('.xgplayer-time')?.textContent || '').match(/\d+(?::\d\d)+/g);
      return times ? seconds(times[times.length - 1]) : 0;
    }

    get duration() {
      const shown = this.shownLength;
      if (this.length < shown || this.length > shown + 1) this.length = 0;     // đã sang video khác
      return shown ? this.length || shown + 0.5 : 0;
    }

    get playing() {
      if (this.want && performance.now() < this.want.until) return this.want.playing;
      return this.has('playing');
    }

    get paused() { return !this.playing; }
    get ended() { return this.has('ended'); }
    get readyState() { return this.has('isloading') ? 1 : 4; }

    get currentTime() {
      this.attach();
      const t = this.mark.ratio * this.duration;
      if (!this.has('playing') || this.has('isloading')) return t;
      return Math.min(this.duration, t + Math.min(0.6, (performance.now() - this.mark.at) / 1000) * this.playbackRate);
    }

    set currentTime(t) {
      const bar = this.q('.xgplayer-progress-outer') || this.q('.xgplayer-progress');
      const r = bar?.getBoundingClientRect();
      if (!r?.width || !this.duration) return;
      const ratio = Math.min(0.999, Math.max(0, t / this.duration));
      press(bar, r.left + Math.max(0.5, r.width * ratio), r.top + r.height / 2);
      this.anchor = null;
    }

    toggle(playing) {
      if (this.playing === playing) return;
      this.want = { playing, until: performance.now() + SETTLE };
      this.q('.xgplayer-play')?.click();
    }

    play() {
      if (this.video.paused) this.video.play().catch(() => {});     // hình bị đóng băng thì cho chạy lại
      this.toggle(true);
      return Promise.resolve();
    }

    pause() { this.toggle(false); }
    click() { this.play(); }

    get muted() { return this.has('volume-muted'); }

    get volume() {
      if (this.asked && performance.now() < this.asked.until) return this.asked.level;
      if (this.muted) return 0;
      const h = parseFloat(this.q('.xgplayer-volume .xgplayer-drag')?.style.height);
      return Number.isFinite(h) ? Math.min(1, h / 76) : 1;      // xgplayer vẽ mức 100 % cao 76 px
    }

    set volume(level) {
      const bar = this.q('.xgplayer-volume .xgplayer-bar');
      if (!bar) return;
      const shown = this.has('volume-active');
      this.root.classList.add('xgplayer-volume-active');      // thanh âm lượng ẩn thì không có kích thước để bấm
      const r = bar.getBoundingClientRect();
      if (r.height) {
        this.asked = { level, until: performance.now() + SETTLE };
        press(bar, r.left + r.width / 2, r.bottom - r.height * Math.min(1, Math.max(0, level)));
      }
      if (!shown) this.root.classList.remove('xgplayer-volume-active');
    }

    get playbackRate() { return Number(this.q('.xgplayer-playbackrate li.selected')?.getAttribute('cname')) || 1; }

    set playbackRate(rate) {
      const items = [...(this.root?.querySelectorAll('.xgplayer-playbackrate li') || [])];
      const off = (li) => Math.abs(Number(li.getAttribute('cname')) - rate);
      const best = items.sort((a, b) => off(a) - off(b))[0];
      if (best && !best.classList.contains('selected')) best.click();
    }
  }

  return (video) => {
    if (!video || !video.srcObject || !video.closest('.xgplayer')) return video;
    if (!cache.has(video)) cache.set(video, new XgPlayer(video));
    return cache.get(video);
  };
})();
