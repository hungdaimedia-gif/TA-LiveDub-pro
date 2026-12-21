// Giao diện bản thử, dựng theo talivedub/ui_main.py. Lệnh Rust gọi qua window.__TAURI__ (withGlobalTauri).
// Phần đã nối với lõi: âm lượng, tốc độ đọc, nghe thử giọng, nút ▶, thông tin loa.
// Phần còn lại (dịch, extension, máy ngoài…) mới là giao diện, chưa nối.
const { invoke } = window.__TAURI__.core;
const { open } = window.__TAURI__.dialog;

const $ = (id) => document.getElementById(id);
const fmt = (v, d = 2) => Number(v).toLocaleString("vi-VN", { minimumFractionDigits: d, maximumFractionDigits: d });
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

// ---------- dữ liệu mẫu để xem bố cục danh sách câu ----------
const SAMPLE = [
  [0.0, "Let's talk about how a transformer actually reads a sentence.", "Hãy cùng xem transformer thực sự đọc một câu như thế nào."],
  [4.2, "First, every word is turned into a list of numbers.", "Đầu tiên, mỗi từ được biến thành một dãy số."],
  [8.1, "Those numbers carry a rough sense of what the word means.", "Dãy số đó mang một ý nghĩa sơ bộ của từ."],
  [12.6, "Then comes the key step, called attention.", "Sau đó là bước quan trọng nhất, gọi là attention."],
  [16.0, "Each word looks at every other word in the sentence.", "Mỗi từ nhìn vào tất cả các từ còn lại trong câu."],
  [20.4, "And decides which ones matter for its own meaning.", "Và quyết định từ nào quan trọng với nghĩa của nó."],
  [24.9, "The word 'bank' next to 'river' means something different.", "Từ 'bank' cạnh 'river' mang nghĩa khác hẳn."],
  [29.3, "than 'bank' next to 'money'.", "so với 'bank' cạnh 'money'."],
  [32.0, "This happens in many layers, one after another.", "Việc này lặp lại qua nhiều lớp, lớp này nối lớp kia."],
  [36.5, "By the end, each word knows its full context.", "Đến cuối, mỗi từ đã hiểu đủ ngữ cảnh của mình."],
  [40.8, "That is what lets the model predict the next word.", "Nhờ vậy model đoán được từ tiếp theo."],
  [45.2, "And that's the whole trick, repeated billions of times.", "Và đó là toàn bộ bí quyết, lặp lại hàng tỷ lần."],
];
const list = $("cues");
SAMPLE.forEach(([t, src, vi], i) => {
  const li = document.createElement("li");
  li.innerHTML = `<span class="t">${clock(t)}</span><span class="src"></span><span class="vi"></span>`;
  li.querySelector(".src").textContent = src;
  li.querySelector(".vi").textContent = vi;
  li.addEventListener("click", () => playClip(i));
  list.appendChild(li);
});

// ---------- điều khiển dùng chung ----------
function paintRange(el) {
  const p = ((el.value - el.min) / (el.max - el.min)) * 100;
  el.style.setProperty("--p", `${p}%`);
}
document.querySelectorAll('input[type="range"]').forEach((el) => { paintRange(el); el.addEventListener("input", () => paintRange(el)); });
document.querySelectorAll(".seg").forEach((seg) =>
  seg.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    if (seg.dataset.name === "compute") $("compute-remote").hidden = b.textContent !== "Máy ngoài";
  })));
document.querySelectorAll(".toggle").forEach((t) =>
  t.addEventListener("click", () => t.setAttribute("aria-checked", t.getAttribute("aria-checked") !== "true")));

$("vol").addEventListener("input", (e) => {
  $("vol-val").textContent = `${Math.round(e.target.value * 100)}%`;
  invoke("set_volume", { volume: Number(e.target.value) });
});
$("duck").addEventListener("input", (e) => ($("duck-val").textContent = `${Math.round(e.target.value * 100)}%`));
$("rate").addEventListener("input", (e) => ($("rate-val").textContent = `×${fmt(e.target.value)}`));

// ---------- lõi âm thanh ----------
let clipLoaded = false;
let total = 0;
let speaking = -1;

function showError(el, msg) { el.textContent = msg || ""; el.hidden = !msg; }

function renderDevice(st) {
  const d = st.device;
  $("dev-name").textContent = d ? d.name : "Chưa mở được";
  $("dev-name").title = d ? d.name : "";
  $("dev-fmt").textContent = d ? `${d.sample_rate.toLocaleString("vi-VN")} Hz · ${d.channels} kênh · ${d.host}` : "–";
  showError($("dev-error"), st.error);
}

async function checkDevice() {
  try { renderDevice(await invoke("audio_info")); } catch (e) { showError($("dev-error"), String(e)); }
}

function setClip(c) {
  clipLoaded = true;
  $("clip").textContent = `${c.name} · ${fmt(c.duration, 1)} giây · ${c.sample_rate.toLocaleString("vi-VN")} Hz`;
}

async function playClip(i) {
  showError($("play-error"), "");
  if (!clipLoaded) setClip(await invoke("use_test_tone"));
  try {
    const r = await invoke("play", { rate: Number($("rate").value), volume: Number($("vol").value), normalize: true });
    total = r.output_seconds;
    speaking = i;
    $("t-total").textContent = `${fmt(r.resample_ms + r.stretch_ms + r.normalize_ms, 1)} ms`;
    [...list.children].forEach((li, k) => li.classList.toggle("speaking", k === i));
    $("btn-play").textContent = "❚❚";
  } catch (e) {
    showError($("play-error"), String(e));
  }
}

$("btn-open").addEventListener("click", async () => {
  const path = await open({ multiple: false, filters: [{ name: "Âm thanh WAV", extensions: ["wav"] }] });
  if (!path) return;
  try { setClip(await invoke("load_wav", { path })); } catch (e) { showError($("play-error"), String(e)); }
});
$("btn-tone").addEventListener("click", async () => setClip(await invoke("use_test_tone")));
$("btn-recheck").addEventListener("click", checkDevice);
$("btn-play").addEventListener("click", async () => {
  const st = await invoke("status");
  if (st.playing) invoke("stop", { fade: 0.25 });
  else playClip(Math.max(0, speaking));
});

async function poll() {
  try {
    const st = await invoke("status");
    if (st.playing && total > 0) {
      const done = total - st.remaining;
      $("bar").style.width = `${Math.min(100, (done / total) * 100)}%`;
      $("time").textContent = `${clock(done)} / ${clock(total)}`;
    } else {
      $("bar").style.width = "0";
      $("btn-play").textContent = "▶";
      [...list.children].forEach((li) => li.classList.remove("speaking"));
    }
    if (st.error) showError($("dev-error"), st.error);
  } catch (_) { /* cửa sổ đang đóng */ }
}

checkDevice();
setInterval(poll, 100);
