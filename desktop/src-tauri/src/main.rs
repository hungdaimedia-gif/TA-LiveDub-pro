// Ẩn cửa sổ console đen khi chạy bản release trên Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use dub_audio::{dsp, wav, Player, SR};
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
        .manage(AppState { player: Player::new(), clip: Mutex::new(None) })
        .invoke_handler(tauri::generate_handler![audio_info, status, load_wav, use_test_tone, play, stop, set_volume])
        .run(tauri::generate_context!())
        .expect("không khởi động được TA-LiveDub");
}
