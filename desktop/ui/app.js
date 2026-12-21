// Giao diện bản thử: gọi các lệnh Rust qua window.__TAURI__ (withGlobalTauri), không cần bundler.
const { invoke } = window.__TAURI__.core;
const { open } = window.__TAURI__.dialog;

const $ = (id) => document.getElementById(id);
const num = (v, d = 2) => Number(v).toLocaleString("vi-VN", { minimumFractionDigits: d, maximumFractionDigits: d });
const ms = (v) => `${num(v, 1)} ms`;
const secs = (v) => `${num(v, 1)} giây`;

let clipLoaded = false;
let total = 0;

function showError(el, msg) {
  el.textContent = msg || "";
  el.hidden = !msg;
}

function renderDevice(st) {
  const d = st.device;
  $("dev-name").textContent = d ? d.name : "Chưa mở được";
  $("dev-rate").textContent = d ? `${d.sample_rate.toLocaleString("vi-VN")} Hz` : "–";
  $("dev-ch").textContent = d ? String(d.channels) : "–";
  $("dev-host").textContent = d ? d.host : "–";
  showError($("dev-error"), st.error);
}

async function checkDevice() {
  try {
    renderDevice(await invoke("audio_info"));
  } catch (e) {
    showError($("dev-error"), String(e));
  }
}

function setClip(c) {
  clipLoaded = true;
  $("clip").textContent = `${c.name} · ${secs(c.duration)} · ${c.sample_rate.toLocaleString("vi-VN")} Hz`;
  $("btn-play").disabled = false;
}

$("btn-open").addEventListener("click", async () => {
  showError($("play-error"), "");
  const path = await open({ multiple: false, filters: [{ name: "Âm thanh WAV", extensions: ["wav"] }] });
  if (!path) return;
  try {
    setClip(await invoke("load_wav", { path }));
  } catch (e) {
    showError($("play-error"), String(e));
  }
});

$("btn-tone").addEventListener("click", async () => {
  showError($("play-error"), "");
  setClip(await invoke("use_test_tone"));
});

$("rate").addEventListener("input", (e) => ($("rate-val").textContent = `${num(e.target.value)}×`));
$("vol").addEventListener("input", (e) => {
  $("vol-val").textContent = `${Math.round(e.target.value * 100)}%`;
  invoke("set_volume", { volume: Number(e.target.value) });
});

$("btn-play").addEventListener("click", async () => {
  if (!clipLoaded) return;
  showError($("play-error"), "");
  try {
    const r = await invoke("play", {
      rate: Number($("rate").value),
      volume: Number($("vol").value),
      normalize: $("norm").checked,
    });
    total = r.output_seconds;
    $("t-res").textContent = ms(r.resample_ms);
    $("t-str").textContent = ms(r.stretch_ms);
    $("t-norm").textContent = ms(r.normalize_ms);
    $("t-len").textContent = `${secs(r.source_seconds)} → ${secs(r.output_seconds)}`;
    $("btn-stop").disabled = false;
  } catch (e) {
    showError($("play-error"), String(e));
  }
});

$("btn-stop").addEventListener("click", () => invoke("stop", { fade: 0.25 }));
$("btn-recheck").addEventListener("click", checkDevice);

async function poll() {
  try {
    const st = await invoke("status");
    if (st.playing && total > 0) {
      $("bar").style.width = `${Math.min(100, ((total - st.remaining) / total) * 100)}%`;
      $("remain").textContent = `Còn ${secs(st.remaining)}`;
    } else {
      $("bar").style.width = "0";
      $("remain").innerHTML = "&nbsp;";
      $("btn-stop").disabled = true;
    }
    if (st.error) showError($("dev-error"), st.error);
  } catch (_) {
    /* cửa sổ đang đóng */
  }
}

checkDevice();
setInterval(poll, 100);
