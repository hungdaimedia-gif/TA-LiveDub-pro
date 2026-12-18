use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use numpy::{PyArray1, PyReadonlyArray1, ToPyArray};
use pyo3::prelude::*;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

const SR: usize = 48_000;

/// Catmull-Rom cubic resampling in Rust (much cleaner than linear np.interp).
#[pyfunction]
fn resample<'py>(py: Python<'py>, x: PyReadonlyArray1<'py, f32>, sr_from: usize, sr_to: usize) -> Bound<'py, PyArray1<f32>> {
    let s = x.as_slice().unwrap_or(&[]);
    if sr_from == sr_to || s.is_empty() || sr_from == 0 {
        return s.to_pyarray(py);
    }
    let n_out = ((s.len() as f64) * (sr_to as f64) / (sr_from as f64)).round() as usize;
    if n_out == 0 {
        return Vec::<f32>::new().to_pyarray(py);
    }
    let mut out = Vec::with_capacity(n_out);
    let len_m1 = (s.len() - 1) as f64;
    let denom = if n_out > 1 { (n_out - 1) as f64 } else { 1.0 };
    for i in 0..n_out {
        let pos = (i as f64) * len_m1 / denom;
        let idx = pos.floor() as isize;
        let t = (pos - (idx as f64)) as f32;
        let get = |k: isize| -> f32 {
            let clamped = k.clamp(0, (s.len() - 1) as isize) as usize;
            s[clamped]
        };
        let p0 = get(idx - 1);
        let p1 = get(idx);
        let p2 = get(idx + 1);
        let p3 = get(idx + 2);
        let t2 = t * t;
        let t3 = t2 * t;
        let val = 0.5
            * ((2.0 * p1)
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3);
        out.push(val.clamp(-1.0, 1.0));
    }
    out.to_pyarray(py)
}

/// Fast native Rust WSOLA time-stretch preserving pitch.
#[pyfunction]
fn time_stretch<'py>(py: Python<'py>, x: PyReadonlyArray1<'py, f32>, rate: f32, sr: usize) -> Bound<'py, PyArray1<f32>> {
    let s = x.as_slice().unwrap_or(&[]);
    if (rate - 1.0).abs() < 0.02 || s.len() < sr / 10 {
        return s.to_pyarray(py);
    }
    let win = (sr as f32 * 0.030) as usize;
    let hop_out = win / 2;
    let hop_in = (hop_out as f32) * rate;
    let tol = (sr as f32 * 0.010) as usize;
    let dec = 4usize;
    let n = s.len();
    if n <= win + tol + hop_out || hop_in <= 0.0 {
        return s.to_pyarray(py);
    }
    let frames = ((n - win - tol - hop_out) as f32 / hop_in) as usize;
    if frames < 2 {
        return s.to_pyarray(py);
    }

    let window: Vec<f32> = (0..win)
        .map(|i| 0.5 * (1.0 - (2.0 * std::f32::consts::PI * (i as f32) / ((win - 1) as f32)).cos()))
        .collect();
    let out_len = frames * hop_out + win;
    let mut out = vec![0.0f32; out_len];
    let mut norm = vec![0.0f32; out_len];
    let mut start = 0usize;

    for k in 0..frames {
        if start + win > n {
            break;
        }
        let o = k * hop_out;
        for i in 0..win {
            out[o + i] += s[start + i] * window[i];
            norm[o + i] += window[i];
        }
        let nat = start + hop_out;
        let target = ((k + 1) as f32 * hop_in) as usize;
        let lo = target.saturating_sub(tol);
        let hi = (target + tol).min(n - win);
        if hi <= lo || nat + win > n {
            start = target.min(n - win);
            continue;
        }
        let mut best = lo;
        let mut best_score = f32::NEG_INFINITY;
        let mut p = lo;
        while p <= hi {
            let mut dot = 0.0f32;
            let mut i = 0;
            while i < win {
                dot += s[p + i] * s[nat + i];
                i += dec;
            }
            if dot > best_score {
                best_score = dot;
                best = p;
            }
            p += dec;
        }
        let a = best.saturating_sub(dec).max(lo);
        let b = (best + dec).min(hi);
        let mut fine_best = best;
        let mut fine_score = f32::NEG_INFINITY;
        for p in a..=b {
            let mut dot = 0.0f32;
            for i in 0..win {
                dot += s[p + i] * s[nat + i];
            }
            if dot > fine_score {
                fine_score = dot;
                fine_best = p;
            }
        }
        start = fine_best;
    }

    for i in 0..out_len {
        out[i] /= norm[i].max(1e-3);
    }
    out.to_pyarray(py)
}

struct SharedPlay {
    buf: Vec<f32>,
    pos: usize,
    fade_left: usize,
    fade_total: usize,
    active: bool,
    done_seq: u64,
}

#[pyclass]
struct RustClipPlayer {
    state: Arc<Mutex<SharedPlay>>,
    gain_bits: Arc<AtomicU32>,
    playing_flag: Arc<AtomicBool>,
    fading_flag: Arc<AtomicBool>,
    remaining_samples: Arc<AtomicUsize>,
    done_seq_seen: u64,
    stream: Option<cpal::Stream>,
    device_name: Option<String>,
    output_latency: f32,
}

// Safety: cpal::Stream on Windows WASAPI is only touched on the Python main thread via &mut self.
unsafe impl Send for RustClipPlayer {}
unsafe impl Sync for RustClipPlayer {}

impl RustClipPlayer {
    fn ensure_stream(&mut self) -> Result<(), String> {
        if self.stream.is_some() {
            return Ok(());
        }
        let host = cpal::default_host();
        let dev = host
            .default_output_device()
            .ok_or_else(|| "No default audio output device".to_string())?;
        self.device_name = dev.name().ok();
        let def_cfg = dev
            .default_output_config()
            .map_err(|e| format!("default_output_config: {e}"))?;
        let out_channels = def_cfg.channels().max(1) as usize;
        let out_sr = def_cfg.sample_rate().0.max(8000);
        let config = cpal::StreamConfig {
            channels: out_channels as u16,
            sample_rate: cpal::SampleRate(out_sr),
            buffer_size: cpal::BufferSize::Default,
        };
        let state = self.state.clone();
        let gain_bits = self.gain_bits.clone();
        let playing_flag = self.playing_flag.clone();
        let fading_flag = self.fading_flag.clone();
        let remaining_samples = self.remaining_samples.clone();

        let stream = dev
            .build_output_stream(
                &config,
                move |data: &mut [f32], _| {
                    let gain = f32::from_bits(gain_bits.load(Ordering::Relaxed));
                    let mut st = match state.try_lock() {
                        Ok(g) => g,
                        Err(_) => {
                            data.fill(0.0);
                            return;
                        }
                    };
                    if !st.active || st.pos >= st.buf.len() {
                        data.fill(0.0);
                        playing_flag.store(false, Ordering::Relaxed);
                        fading_flag.store(false, Ordering::Relaxed);
                        remaining_samples.store(0, Ordering::Relaxed);
                        return;
                    }
                    let out_frames = data.len() / out_channels;
                    let step = (SR as f64) / (out_sr as f64);
                    let mut played_src = 0usize;
                    let mut f_idx = 0usize;
                    while f_idx < out_frames {
                        let src_pos = st.pos + ((f_idx as f64) * step) as usize;
                        if src_pos >= st.buf.len() {
                            break;
                        }
                        let mut sample = st.buf[src_pos] * gain;
                        if st.fade_total > 0 {
                            let rem = st.fade_left.saturating_sub(src_pos - st.pos);
                            let ramp = (rem as f32) / (st.fade_total as f32);
                            sample *= ramp.clamp(0.0, 1.0);
                        }
                        let clipped = if sample.abs() > 0.85 {
                            sample.tanh()
                        } else {
                            sample
                        };
                        let base = f_idx * out_channels;
                        for ch in 0..out_channels {
                            data[base + ch] = clipped;
                        }
                        played_src = (src_pos - st.pos) + 1;
                        f_idx += 1;
                    }
                    for i in (f_idx * out_channels)..data.len() {
                        data[i] = 0.0;
                    }
                    st.pos += played_src;
                    if st.fade_total > 0 {
                        if st.fade_left <= played_src {
                            st.fade_left = 0;
                            st.active = false;
                            st.done_seq += 1;
                        } else {
                            st.fade_left -= played_src;
                        }
                    } else if st.pos >= st.buf.len() {
                        st.active = false;
                        st.done_seq += 1;
                    }
                    let active = st.active;
                    let rem = if active { st.buf.len().saturating_sub(st.pos) } else { 0 };
                    playing_flag.store(active, Ordering::Relaxed);
                    fading_flag.store(active && st.fade_total > 0, Ordering::Relaxed);
                    remaining_samples.store(rem, Ordering::Relaxed);
                },
                |err| eprintln!("cpal stream error: {err}"),
                None,
            )
            .map_err(|e| format!("build_output_stream: {e}"))?;
        stream.play().map_err(|e| format!("stream.play: {e}"))?;
        self.stream = Some(stream);
        self.output_latency = 0.05;
        Ok(())
    }
}

#[pymethods]
impl RustClipPlayer {
    #[new]
    fn new() -> Self {
        Self {
            state: Arc::new(Mutex::new(SharedPlay {
                buf: Vec::new(),
                pos: 0,
                fade_left: 0,
                fade_total: 0,
                active: false,
                done_seq: 0,
            })),
            gain_bits: Arc::new(AtomicU32::new(1.0f32.to_bits())),
            playing_flag: Arc::new(AtomicBool::new(false)),
            fading_flag: Arc::new(AtomicBool::new(false)),
            remaining_samples: Arc::new(AtomicUsize::new(0)),
            done_seq_seen: 0,
            stream: None,
            device_name: None,
            output_latency: 0.05,
        }
    }

    #[getter]
    fn output_latency(&self) -> f32 {
        self.output_latency
    }

    #[getter]
    fn is_playing(&self) -> bool {
        self.playing_flag.load(Ordering::Relaxed)
    }

    #[getter]
    fn fading(&self) -> bool {
        self.fading_flag.load(Ordering::Relaxed)
    }

    #[getter]
    fn remaining(&self) -> f32 {
        (self.remaining_samples.load(Ordering::Relaxed) as f32) / (SR as f32)
    }

    fn warm_up(&mut self) {
        let _ = self.ensure_stream();
    }

    fn check_device(&mut self) {
        if self.is_playing() {
            return;
        }
        let host = cpal::default_host();
        let cur = host.default_output_device().and_then(|d| d.name().ok());
        if self.stream.is_none() || cur != self.device_name {
            self.stream = None;
            let _ = self.ensure_stream();
        }
    }

    fn set_volume(&self, v: f32) {
        self.gain_bits.store(v.to_bits(), Ordering::Relaxed);
    }

    fn play(&mut self, samples: PyReadonlyArray1<f32>, volume: f32) -> PyResult<bool> {
        if let Err(e) = self.ensure_stream() {
            eprintln!("RustClipPlayer ensure_stream failed: {e}");
            return Ok(false);
        }
        let slice = samples.as_slice()?;
        let len = slice.len();
        self.gain_bits.store(volume.to_bits(), Ordering::Relaxed);
        let mut st = self.state.lock().unwrap();
        st.buf.clear();
        if len > 0 {
            let mut sum_sq = 0.0f64;
            let mut peak = 0.0f32;
            for &v in slice {
                let a = v.abs();
                if a > peak {
                    peak = a;
                }
                sum_sq += (v as f64) * (v as f64);
            }
            let rms = (sum_sq / (len as f64)).sqrt() as f32;
            let scale = if rms > 1e-4 && peak > 1e-4 {
                let target_rms = 0.14f32;
                let s = target_rms / rms;
                s.min(0.90 / peak).clamp(0.4, 3.0)
            } else {
                1.0f32
            };
            st.buf.reserve(len);
            for &v in slice {
                st.buf.push((v * scale).clamp(-0.98, 0.98));
            }
        }
        st.pos = 0;
        st.fade_left = 0;
        st.fade_total = 0;
        st.active = len > 0;
        self.done_seq_seen = st.done_seq;
        self.playing_flag.store(len > 0, Ordering::Relaxed);
        self.fading_flag.store(false, Ordering::Relaxed);
        self.remaining_samples.store(len, Ordering::Relaxed);
        Ok(true)
    }

    fn stop(&self, fade: f32) {
        let mut st = self.state.lock().unwrap();
        if !st.active {
            return;
        }
        if fade > 0.0 {
            let f = (fade * (SR as f32)).max(1.0) as usize;
            st.fade_total = f;
            st.fade_left = f;
            self.fading_flag.store(true, Ordering::Relaxed);
            return;
        }
        st.active = false;
        st.buf.clear();
        st.pos = 0;
        st.done_seq += 1;
        self.playing_flag.store(false, Ordering::Relaxed);
        self.fading_flag.store(false, Ordering::Relaxed);
        self.remaining_samples.store(0, Ordering::Relaxed);
    }

    fn poll_done(&mut self) -> bool {
        if self.playing_flag.load(Ordering::Relaxed) {
            return false;
        }
        let seq = self.state.lock().map(|s| s.done_seq).unwrap_or(self.done_seq_seen);
        if seq != self.done_seq_seen {
            self.done_seq_seen = seq;
            return true;
        }
        false
    }
}

#[pymodule]
fn talivedub_audio_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(resample, m)?)?;
    m.add_function(wrap_pyfunction!(time_stretch, m)?)?;
    m.add_class::<RustClipPlayer>()?;
    Ok(())
}

