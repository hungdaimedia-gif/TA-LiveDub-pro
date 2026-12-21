//! Phát clip giọng đọc qua `cpal` (WASAPI trên Windows, CoreAudio trên macOS, ALSA/PipeWire trên Linux).
//!
//! Khác bản `rust_audio`:
//! - Luồng âm thanh (`cpal::Stream`) được tạo và huỷ trên một thread riêng, nên không cần
//!   `unsafe impl Send/Sync` (Stream trên Windows không được phép chuyển giữa các thread).
//! - Khi loa chạy tần số khác 48 kHz (ví dụ 44,1 kHz), callback nội suy tuyến tính thay vì lấy
//!   mẫu gần nhất, bớt tiếng rè.
//! - Bộ giới hạn mềm liền mạch: bản cũ đổi đột ngột từ x sang tanh(x) khi |x| > 0,85
//!   (0,86 bị kéo xuống 0,70), gây méo; bản này cong dần từ 0,85 lên tối đa 1,0.

use crate::SR;
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex};
use std::thread;

#[derive(Clone, Debug, Default)]
pub struct DeviceInfo {
    pub name: String,
    pub sample_rate: u32,
    pub channels: u16,
    pub host: String,
}

#[derive(Clone, Debug, Default)]
pub struct PlayerStatus {
    pub playing: bool,
    /// Đang nhỏ dần sau lệnh `stop(fade > 0)`.
    pub fading: bool,
    /// Giây còn lại của clip đang phát.
    pub remaining: f32,
    /// Số clip đã phát xong (tăng mỗi khi một clip kết thúc hoặc bị dừng).
    pub finished: u64,
    pub device: Option<DeviceInfo>,
    pub error: Option<String>,
}

struct PlayState {
    buf: Vec<f32>,
    pos: f64,
    fade_left: f64,
    fade_total: f64,
    active: bool,
}

struct Shared {
    play: Mutex<PlayState>,
    gain_bits: AtomicU32,
    playing: AtomicBool,
    fading: AtomicBool,
    remaining_bits: AtomicU32,
    finished: AtomicU64,
    device: Mutex<Option<DeviceInfo>>,
    error: Mutex<Option<String>>,
}

enum Cmd {
    Ensure(mpsc::Sender<Result<(), String>>),
    CheckDevice,
    Quit,
}

pub struct Player {
    tx: Sender<Cmd>,
    shared: Arc<Shared>,
}

/// Giới hạn mềm: giữ nguyên dưới 0,85, cong dần phía trên, không bao giờ vượt 1,0.
#[inline]
pub fn soft_limit(x: f32) -> f32 {
    const KNEE: f32 = 0.85;
    let a = x.abs();
    if a <= KNEE {
        x
    } else {
        let room = 1.0 - KNEE;
        x.signum() * (KNEE + room * ((a - KNEE) / room).tanh())
    }
}

impl Player {
    pub fn new() -> Self {
        let shared = Arc::new(Shared {
            play: Mutex::new(PlayState { buf: Vec::new(), pos: 0.0, fade_left: 0.0, fade_total: 0.0, active: false }),
            gain_bits: AtomicU32::new(1.0f32.to_bits()),
            playing: AtomicBool::new(false),
            fading: AtomicBool::new(false),
            remaining_bits: AtomicU32::new(0f32.to_bits()),
            finished: AtomicU64::new(0),
            device: Mutex::new(None),
            error: Mutex::new(None),
        });
        let (tx, rx) = mpsc::channel::<Cmd>();
        let sh = shared.clone();
        thread::Builder::new()
            .name("dub-audio".into())
            .spawn(move || {
                let mut stream: Option<cpal::Stream> = None;
                for cmd in rx {
                    match cmd {
                        Cmd::Ensure(reply) => {
                            let r = if stream.is_some() {
                                Ok(())
                            } else {
                                build_stream(&sh).map(|s| stream = Some(s))
                            };
                            *sh.error.lock().unwrap() = r.as_ref().err().cloned();
                            let _ = reply.send(r);
                        }
                        Cmd::CheckDevice => {
                            if sh.playing.load(Ordering::Relaxed) {
                                continue;
                            }
                            let cur = cpal::default_host().default_output_device().and_then(|d| d.name().ok());
                            let known = sh.device.lock().unwrap().as_ref().map(|d| d.name.clone());
                            if stream.is_none() || cur != known {
                                stream = None;
                                match build_stream(&sh) {
                                    Ok(s) => {
                                        stream = Some(s);
                                        *sh.error.lock().unwrap() = None;
                                    }
                                    Err(e) => *sh.error.lock().unwrap() = Some(e),
                                }
                            }
                        }
                        Cmd::Quit => break,
                    }
                }
            })
            .expect("không tạo được thread âm thanh");
        Self { tx, shared }
    }

    /// Mở thiết bị loa mặc định (nếu chưa mở). Gọi sớm để lần phát đầu không bị trễ.
    pub fn warm_up(&self) -> Result<(), String> {
        let (rtx, rrx) = mpsc::channel();
        self.tx.send(Cmd::Ensure(rtx)).map_err(|_| "thread âm thanh đã dừng".to_string())?;
        rrx.recv().map_err(|_| "thread âm thanh đã dừng".to_string())?
    }

    /// Mở lại luồng nếu người dùng đổi loa/tai nghe mặc định.
    pub fn check_device(&self) {
        let _ = self.tx.send(Cmd::CheckDevice);
    }

    pub fn set_volume(&self, v: f32) {
        self.shared.gain_bits.store(v.clamp(0.0, 2.0).to_bits(), Ordering::Relaxed);
    }

    /// Phát một clip 48 kHz mono (đã co giãn và chuẩn hoá). Clip đang phát bị thay ngay.
    pub fn play(&self, samples_48k: Vec<f32>, volume: f32) -> Result<(), String> {
        self.warm_up()?;
        self.set_volume(volume);
        let len = samples_48k.len();
        let mut st = self.shared.play.lock().unwrap();
        if st.active {
            self.shared.finished.fetch_add(1, Ordering::Relaxed);
        }
        st.buf = samples_48k;
        st.pos = 0.0;
        st.fade_left = 0.0;
        st.fade_total = 0.0;
        st.active = len > 0;
        self.shared.playing.store(len > 0, Ordering::Relaxed);
        self.shared.fading.store(false, Ordering::Relaxed);
        self.shared.remaining_bits.store((len as f32 / SR as f32).to_bits(), Ordering::Relaxed);
        Ok(())
    }

    /// Dừng, có thể nhỏ dần trong `fade` giây.
    pub fn stop(&self, fade: f32) {
        let mut st = self.shared.play.lock().unwrap();
        if !st.active {
            return;
        }
        if fade > 0.0 {
            st.fade_total = (fade * SR as f32).max(1.0) as f64;
            st.fade_left = st.fade_total;
            self.shared.fading.store(true, Ordering::Relaxed);
            return;
        }
        st.active = false;
        st.buf.clear();
        st.pos = 0.0;
        self.shared.finished.fetch_add(1, Ordering::Relaxed);
        self.shared.playing.store(false, Ordering::Relaxed);
        self.shared.fading.store(false, Ordering::Relaxed);
        self.shared.remaining_bits.store(0f32.to_bits(), Ordering::Relaxed);
    }

    pub fn status(&self) -> PlayerStatus {
        PlayerStatus {
            playing: self.shared.playing.load(Ordering::Relaxed),
            fading: self.shared.fading.load(Ordering::Relaxed),
            remaining: f32::from_bits(self.shared.remaining_bits.load(Ordering::Relaxed)),
            finished: self.shared.finished.load(Ordering::Relaxed),
            device: self.shared.device.lock().unwrap().clone(),
            error: self.shared.error.lock().unwrap().clone(),
        }
    }
}

impl Default for Player {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        let _ = self.tx.send(Cmd::Quit);
    }
}

fn build_stream(sh: &Arc<Shared>) -> Result<cpal::Stream, String> {
    let host = cpal::default_host();
    let dev = host.default_output_device().ok_or("Không tìm thấy loa / tai nghe mặc định")?;
    let cfg = dev.default_output_config().map_err(|e| format!("Không đọc được cấu hình loa: {e}"))?;
    let channels = cfg.channels().max(1);
    let out_sr = cfg.sample_rate().0.max(8000);
    *sh.device.lock().unwrap() = Some(DeviceInfo {
        name: dev.name().unwrap_or_else(|_| "?".into()),
        sample_rate: out_sr,
        channels,
        host: host.id().name().to_string(),
    });
    let config = cpal::StreamConfig {
        channels,
        sample_rate: cpal::SampleRate(out_sr),
        buffer_size: cpal::BufferSize::Default,
    };
    let ch = channels as usize;
    let step = SR as f64 / out_sr as f64;
    let shared = sh.clone();
    let callback = move |data: &mut [f32], _: &cpal::OutputCallbackInfo| {
        let gain = f32::from_bits(shared.gain_bits.load(Ordering::Relaxed));
        // Không chờ khoá trong callback âm thanh: đang bận thì phát im lặng một khung.
        let Ok(mut st) = shared.play.try_lock() else {
            data.fill(0.0);
            return;
        };
        if !st.active {
            data.fill(0.0);
            return;
        }
        let len = st.buf.len();
        let mut ended = false;
        for frame in data.chunks_mut(ch) {
            let i = st.pos as usize;
            if ended || i >= len {
                ended = true;
                frame.fill(0.0);
                continue;
            }
            let frac = (st.pos - i as f64) as f32;
            let a = st.buf[i];
            let b = if i + 1 < len { st.buf[i + 1] } else { 0.0 };
            let mut v = (a + (b - a) * frac) * gain;
            if st.fade_total > 0.0 {
                v *= (st.fade_left / st.fade_total).clamp(0.0, 1.0) as f32;
                st.fade_left -= step;
                if st.fade_left <= 0.0 {
                    ended = true;
                }
            }
            frame.fill(soft_limit(v));
            st.pos += step;
        }
        if ended || st.pos as usize >= len {
            st.active = false;
            shared.finished.fetch_add(1, Ordering::Relaxed);
            shared.playing.store(false, Ordering::Relaxed);
            shared.fading.store(false, Ordering::Relaxed);
            shared.remaining_bits.store(0f32.to_bits(), Ordering::Relaxed);
        } else {
            let rem = (len as f64 - st.pos) as f32 / SR as f32;
            shared.remaining_bits.store(rem.to_bits(), Ordering::Relaxed);
        }
    };
    let err_sh = sh.clone();
    let stream = dev
        .build_output_stream(&config, callback, move |e| *err_sh.error.lock().unwrap() = Some(format!("Lỗi luồng âm thanh: {e}")), None)
        .map_err(|e| format!("Không mở được luồng âm thanh: {e}"))?;
    stream.play().map_err(|e| format!("Không phát được: {e}"))?;
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::soft_limit;

    #[test]
    fn soft_limit_is_continuous_and_bounded() {
        assert_eq!(soft_limit(0.5), 0.5);
        assert!((soft_limit(0.8501) - 0.8501).abs() < 1e-3, "không được nhảy ở điểm gãy");
        assert!(soft_limit(5.0) <= 1.0 && soft_limit(5.0) > 0.99);
        assert_eq!(soft_limit(-0.9), -soft_limit(0.9));
        let mut prev = 0.0;
        for k in 0..400 {
            let y = soft_limit(k as f32 / 100.0);
            assert!(y >= prev, "phải tăng đều");
            prev = y;
        }
    }
}
