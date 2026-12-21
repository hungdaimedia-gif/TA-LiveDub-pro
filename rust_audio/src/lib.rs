//! Module Python `talivedub_audio_rs`: lớp bọc mỏng quanh crate `dub-audio` (crates/dub-audio).
//!
//! Giữ nguyên API mà talivedub/audio.py đang gọi (resample, time_stretch, RustClipPlayer),
//! còn phần xử lý dùng chung với bản Tauri. So với bản 0.1:
//! - Luồng âm thanh chạy trên thread riêng của dub-audio, bỏ `unsafe impl Send/Sync`.
//! - Loa khác 48 kHz: nội suy tuyến tính thay vì lấy mẫu gần nhất (bớt rè).
//! - Giới hạn mềm liền mạch: bản cũ nhảy từ 0,86 xuống 0,70 khi giọng to, gây méo.
//! - Tính toán nặng (resample, co giãn) thả GIL để giao diện không khựng.

use dub_audio::{dsp, Player, SR};
use numpy::{PyArray1, PyReadonlyArray1, ToPyArray};
use pyo3::prelude::*;
use std::sync::atomic::{AtomicU64, Ordering};

/// Đổi tần số mẫu (Catmull-Rom).
#[pyfunction]
fn resample<'py>(py: Python<'py>, x: PyReadonlyArray1<'py, f32>, sr_from: usize, sr_to: usize) -> PyResult<Bound<'py, PyArray1<f32>>> {
    let s = x.as_slice()?.to_vec();
    let out = py.allow_threads(|| dsp::resample(&s, sr_from as u32, sr_to as u32));
    Ok(out.to_pyarray(py))
}

/// Co giãn tốc độ đọc, giữ cao độ (WSOLA).
#[pyfunction]
fn time_stretch<'py>(py: Python<'py>, x: PyReadonlyArray1<'py, f32>, rate: f32, sr: usize) -> PyResult<Bound<'py, PyArray1<f32>>> {
    let s = x.as_slice()?.to_vec();
    let out = py.allow_threads(|| dsp::time_stretch(&s, rate, sr as u32));
    Ok(out.to_pyarray(py))
}

/// `frozen`: mọi phương thức chỉ mượn `&self` (trạng thái nằm trong Player và các biến atomic), nên
/// luồng giao diện và luồng `_rs_poll_loop` gọi cùng lúc được. Bản 0.2.0 dùng `&mut self` cho play/poll_done:
/// một lời gọi đang thả GIL (play, warm_up) giữ khoá mượn, luồng kia gọi vào thì PyO3 báo "Already borrowed"
/// và luồng poll chết, app không còn nhận tín hiệu đọc xong câu.
#[pyclass(frozen)]
struct RustClipPlayer {
    player: Player,
    /// Số clip đã xong lúc người gọi bắt đầu clip hiện tại.
    seen: AtomicU64,
}

#[pymethods]
impl RustClipPlayer {
    #[new]
    fn new() -> Self {
        Self { player: Player::new(), seen: AtomicU64::new(0) }
    }

    #[getter]
    fn output_latency(&self) -> f32 {
        0.05
    }

    #[getter]
    fn is_playing(&self) -> bool {
        self.player.status().playing
    }

    #[getter]
    fn fading(&self) -> bool {
        self.player.status().fading
    }

    #[getter]
    fn remaining(&self) -> f32 {
        self.player.status().remaining
    }

    #[getter]
    fn device_name(&self) -> Option<String> {
        self.player.status().device.map(|d| d.name)
    }

    fn warm_up(&self, py: Python<'_>) {
        let _ = py.allow_threads(|| self.player.warm_up());
    }

    fn check_device(&self) {
        self.player.check_device();
    }

    fn set_volume(&self, v: f32) {
        self.player.set_volume(v);
    }

    /// Phát clip 48 kHz mono, tự chuẩn hoá âm lượng (RMS 0,14). Trả False nếu không mở được loa.
    fn play(&self, py: Python<'_>, samples: PyReadonlyArray1<f32>, volume: f32) -> PyResult<bool> {
        let s = samples.as_slice()?.to_vec();
        let ok = py.allow_threads(|| {
            let ready = dsp::normalize(&s);
            match self.player.play(ready, volume) {
                Ok(()) => true,
                Err(e) => {
                    eprintln!("RustClipPlayer: {e}");
                    false
                }
            }
        });
        // Clip bị thay thế cũng tính là "xong": lấy mốc sau lệnh play để poll_done không báo nhầm.
        self.seen.store(self.player.status().finished, Ordering::SeqCst);
        Ok(ok)
    }

    fn stop(&self, fade: f32) {
        self.player.stop(fade);
    }

    /// True một lần khi clip đang phát đã hết (hoặc đã nhỏ dần xong).
    fn poll_done(&self) -> bool {
        let st = self.player.status();
        if st.playing {
            return false;
        }
        let seen = self.seen.load(Ordering::SeqCst);
        // compare_exchange: chỉ một lời gọi nhận True cho mỗi lần xong.
        st.finished != seen && self.seen.compare_exchange(seen, st.finished, Ordering::SeqCst, Ordering::SeqCst).is_ok()
    }
}

#[pymodule]
fn talivedub_audio_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SR", SR)?;
    m.add("VERSION", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(resample, m)?)?;
    m.add_function(wrap_pyfunction!(time_stretch, m)?)?;
    m.add_class::<RustClipPlayer>()?;
    Ok(())
}
