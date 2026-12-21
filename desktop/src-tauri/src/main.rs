// Ẩn cửa sổ console đen khi chạy bản release trên Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use dub_audio::{dsp, wav, Player, SR};
use dub_voice::{Engine, Server};
use tauri::Manager;
use serde::Serialize;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Instant;

struct Loaded {
    samples: Vec<f32>,
    sample_rate: u32,
}

struct AppState {
    player: Player,
    clip: Mutex<Option<Loaded>>,
    piper: Mutex<Option<Server>>,
    vieneu: Mutex<Option<Server>>,
}

impl AppState {
    fn server_slot(&self, e: Engine) -> &Mutex<Option<Server>> {
        match e {
            Engine::Piper => &self.piper,
            Engine::Vieneu => &self.vieneu,
        }
    }
}

#[derive(Serialize)]
struct VoiceDto {
    id: String,
    name: String,
    detail: String,
    male: bool,
}

#[derive(Serialize)]
struct EngineDto {
    id: Engine,
    title: String,
    available: bool,
    data_dir: Option<String>,
    voices: Vec<VoiceDto>,
}

#[derive(Serialize)]
struct CatalogDto {
    roots: Vec<String>,
    engines: Vec<EngineDto>,
    /// Bộ đọc và giọng đang chọn trong app TA-LiveDub hiện tại (settings.json), nếu có.
    selected_engine: Option<String>,
    selected_piper: Option<String>,
    selected_vieneu: Option<String>,
}

#[derive(Serialize)]
struct SpeakReport {
    /// Thời gian khởi động máy chủ giọng (0 nếu đã chạy sẵn).
    load_ms: f64,
    /// Từ lúc gửi câu tới khối âm thanh đầu tiên.
    first_chunk_ms: f64,
    /// Tổng thời gian tạo giọng.
    synth_ms: f64,
    /// Đổi tần số + co giãn + chuẩn hoá trong lõi Rust.
    dsp_ms: f64,
    /// Độ dài giọng gốc và sau co giãn (giây).
    source_seconds: f32,
    output_seconds: f32,
    sample_rate: u32,
}

#[derive(Serialize)]
struct DeviceDto {
    name: String,
    sample_rate: u32,
    channels: u16,
    host: String,
}

#[derive(Serialize)]
struct StatusDto {
    playing: bool,
    remaining: f32,
    finished: u64,
    device: Option<DeviceDto>,
    error: Option<String>,
}

#[derive(Serialize)]
struct ClipDto {
    name: String,
    duration: f32,
    sample_rate: u32,
}

#[derive(Serialize)]
struct PlayReport {
    /// Thời gian đổi tần số mẫu về 48 kHz (ms).
    resample_ms: f64,
    /// Thời gian co giãn tốc độ (ms).
    stretch_ms: f64,
    /// Thời gian chuẩn hoá âm lượng (ms).
    normalize_ms: f64,
    /// Độ dài gốc và độ dài sau khi co giãn (giây).
    source_seconds: f32,
    output_seconds: f32,
}

fn status_of(p: &Player) -> StatusDto {
    let s = p.status();
    StatusDto {
        playing: s.playing,
        remaining: s.remaining,
        finished: s.finished,
        device: s.device.map(|d| DeviceDto { name: d.name, sample_rate: d.sample_rate, channels: d.channels, host: d.host }),
        error: s.error,
    }
}

#[tauri::command]
async fn audio_info(state: tauri::State<'_, AppState>) -> Result<StatusDto, String> {
    state.player.check_device();
    state.player.warm_up()?;
    Ok(status_of(&state.player))
}

#[tauri::command]
fn status(state: tauri::State<'_, AppState>) -> StatusDto {
    status_of(&state.player)
}

#[tauri::command]
async fn load_wav(path: String, state: tauri::State<'_, AppState>) -> Result<ClipDto, String> {
    let p = PathBuf::from(&path);
    let clip = wav::read_wav(&p)?;
    if clip.samples.is_empty() {
        return Err("File WAV không có âm thanh".into());
    }
    let dto = ClipDto {
        name: p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or(path),
        duration: clip.duration(),
        sample_rate: clip.sample_rate,
    };
    *state.clip.lock().unwrap() = Some(Loaded { samples: clip.samples, sample_rate: clip.sample_rate });
    Ok(dto)
}

#[tauri::command]
async fn use_test_tone(state: tauri::State<'_, AppState>) -> Result<ClipDto, String> {
    let samples = dsp::test_tone(22_050, 2.5);
    let dto = ClipDto { name: "Âm thử (2,5 giây, 22 kHz)".into(), duration: 2.5, sample_rate: 22_050 };
    *state.clip.lock().unwrap() = Some(Loaded { samples, sample_rate: 22_050 });
    Ok(dto)
}

#[tauri::command]
async fn play(rate: f32, volume: f32, normalize: bool, state: tauri::State<'_, AppState>) -> Result<PlayReport, String> {
    let (samples, sr) = {
        let guard = state.clip.lock().unwrap();
        let c = guard.as_ref().ok_or("Chưa chọn file giọng đọc")?;
        (c.samples.clone(), c.sample_rate)
    };
    let source_seconds = samples.len() as f32 / sr as f32;

    let t = Instant::now();
    let at48 = dsp::resample(&samples, sr, SR);
    let resample_ms = t.elapsed().as_secs_f64() * 1000.0;

    let t = Instant::now();
    let stretched = dsp::time_stretch(&at48, rate.clamp(0.5, 2.0), SR);
    let stretch_ms = t.elapsed().as_secs_f64() * 1000.0;

    let t = Instant::now();
    let ready = if normalize { dsp::normalize(&stretched) } else { stretched };
    let normalize_ms = t.elapsed().as_secs_f64() * 1000.0;

    let output_seconds = ready.len() as f32 / SR as f32;
    state.player.play(ready, volume)?;
    Ok(PlayReport { resample_ms, stretch_ms, normalize_ms, source_seconds, output_seconds })
}

#[tauri::command]
async fn voice_catalog() -> CatalogDto {
    let roots = dub_voice::data_roots();
    let engines = [Engine::Piper, Engine::Vieneu]
        .into_iter()
        .map(|e| {
            let root = dub_voice::voice_root(e, &roots);
            let voices = root
                .as_deref()
                .map(|r| dub_voice::voices_for(e, r))
                .unwrap_or_default()
                .into_iter()
                .map(|v| VoiceDto { id: v.id, name: v.name, detail: v.detail, male: v.male })
                .collect();
            EngineDto {
                id: e,
                title: e.title().into(),
                available: root.is_some(),
                data_dir: root.map(|r| r.to_string_lossy().into_owned()),
                voices,
            }
        })
        .collect();
    let st = dub_voice::livedub_settings();
    let pick = |k: &str| st.as_ref().and_then(|s| s.get(k)?.as_str().map(String::from));
    CatalogDto {
        roots: roots.iter().map(|r| r.to_string_lossy().into_owned()).collect(),
        engines,
        selected_engine: pick("voice_engine"),
        selected_piper: pick("piper_voice"),
        selected_vieneu: pick("vieneu_voice"),
    }
}

/// Tạo giọng cho `text` bằng Piper/VieNeu đã cài, co giãn theo `rate`, phát qua lõi Rust.
#[tauri::command]
async fn speak(app: tauri::AppHandle, engine: String, voice: String, text: String, rate: f32, volume: f32) -> Result<SpeakReport, String> {
    let text = text.trim().to_string();
    if text.is_empty() {
        return Err("Chưa có câu để đọc".into());
    }
    let engine = Engine::parse(&engine).ok_or("Bộ đọc không hợp lệ")?;
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<AppState>();
        let roots = dub_voice::data_roots();
        let data = dub_voice::voice_root(engine, &roots).ok_or_else(|| format!("Chưa cài {}", engine.title()))?;
        let voices = dub_voice::voices_for(engine, &data);
        let v = voices.iter().find(|v| v.id == voice).or(voices.first()).ok_or("Không có giọng nào")?.clone();

        let mut slot = state.server_slot(engine).lock().unwrap();
        let mut load_ms = 0.0;
        if !slot.as_mut().is_some_and(|s| s.alive()) {
            let t = Instant::now();
            *slot = Some(Server::start(engine, &data)?);
            load_ms = t.elapsed().as_secs_f64() * 1000.0;
        }
        let sp = match slot.as_mut().unwrap().speak(&text, &v) {
            Ok(sp) => sp,
            Err(e) => {
                *slot = None; // máy chủ hỏng: lần sau khởi động lại
                return Err(e);
            }
        };
        drop(slot);
        if sp.samples.is_empty() {
            return Err("Máy chủ giọng không trả về âm thanh (xem câu có ký tự lạ không)".into());
        }

        let t = Instant::now();
        let at48 = dsp::resample(&sp.samples, sp.sample_rate, SR);
        let stretched = dsp::time_stretch(&at48, rate.clamp(0.5, 2.0), SR);
        let ready = dsp::normalize(&stretched);
        let dsp_ms = t.elapsed().as_secs_f64() * 1000.0;

        let report = SpeakReport {
            load_ms,
            first_chunk_ms: sp.first_chunk_ms,
            synth_ms: sp.total_ms,
            dsp_ms,
            source_seconds: sp.samples.len() as f32 / sp.sample_rate as f32,
            output_seconds: ready.len() as f32 / SR as f32,
            sample_rate: sp.sample_rate,
        };
        state.player.play(ready, volume)?;
        Ok(report)
    })
    .await
    .map_err(|e| format!("Lỗi luồng tạo giọng: {e}"))?
}

#[tauri::command]
fn stop(fade: f32, state: tauri::State<'_, AppState>) {
    state.player.stop(fade);
}

#[tauri::command]
fn set_volume(volume: f32, state: tauri::State<'_, AppState>) {
    state.player.set_volume(volume);
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(AppState { player: Player::new(), clip: Mutex::new(None), piper: Mutex::new(None), vieneu: Mutex::new(None) })
        .invoke_handler(tauri::generate_handler![audio_info, status, load_wav, use_test_tone, play, stop, set_volume, voice_catalog, speak])
        .run(tauri::generate_context!())
        .expect("không khởi động được TA-LiveDub");
}
