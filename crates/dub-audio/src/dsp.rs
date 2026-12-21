//! Xử lý tín hiệu: resample Catmull-Rom, co giãn tốc độ WSOLA giữ cao độ, chuẩn hoá âm lượng.
//! Thuật toán giữ nguyên như `rust_audio` để kết quả trùng với bản Python đang dùng.

use std::f32::consts::PI;

/// Đổi tần số mẫu bằng nội suy bậc 3 Catmull-Rom.
pub fn resample(s: &[f32], sr_from: u32, sr_to: u32) -> Vec<f32> {
    if sr_from == sr_to || s.is_empty() || sr_from == 0 {
        return s.to_vec();
    }
    let n_out = ((s.len() as f64) * (sr_to as f64) / (sr_from as f64)).round() as usize;
    if n_out == 0 {
        return Vec::new();
    }
    let last = (s.len() - 1) as isize;
    let get = |k: isize| s[k.clamp(0, last) as usize];
    let len_m1 = last as f64;
    let denom = if n_out > 1 { (n_out - 1) as f64 } else { 1.0 };
    let mut out = Vec::with_capacity(n_out);
    for i in 0..n_out {
        let pos = (i as f64) * len_m1 / denom;
        let idx = pos.floor() as isize;
        let t = (pos - idx as f64) as f32;
        let (p0, p1, p2, p3) = (get(idx - 1), get(idx), get(idx + 1), get(idx + 2));
        let t2 = t * t;
        let t3 = t2 * t;
        let v = 0.5
            * ((2.0 * p1)
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3);
        out.push(v.clamp(-1.0, 1.0));
    }
    out
}

/// Co giãn tốc độ đọc mà không đổi cao độ (WSOLA). `rate` > 1 là đọc nhanh hơn.
pub fn time_stretch(s: &[f32], rate: f32, sr: u32) -> Vec<f32> {
    let sr = sr as usize;
    if (rate - 1.0).abs() < 0.02 || s.len() < sr / 10 || rate <= 0.0 {
        return s.to_vec();
    }
    let win = (sr as f32 * 0.030) as usize;
    let hop_out = win / 2;
    let hop_in = hop_out as f32 * rate;
    let tol = (sr as f32 * 0.010) as usize;
    let dec = 4usize;
    let n = s.len();
    if n <= win + tol + hop_out {
        return s.to_vec();
    }
    let frames = ((n - win - tol - hop_out) as f32 / hop_in) as usize;
    if frames < 2 {
        return s.to_vec();
    }

    let window: Vec<f32> = (0..win)
        .map(|i| 0.5 * (1.0 - (2.0 * PI * i as f32 / (win - 1) as f32).cos()))
        .collect();
    let out_len = frames * hop_out + win;
    let mut out = vec![0.0f32; out_len];
    let mut norm = vec![0.0f32; out_len];
    let mut start = 0usize;
    let corr = |p: usize, nat: usize, step: usize| -> f32 {
        let mut dot = 0.0f32;
        let mut i = 0;
        while i < win {
            dot += s[p + i] * s[nat + i];
            i += step;
        }
        dot
    };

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
        // Tìm thô với bước `dec`, rồi tìm kỹ quanh điểm tốt nhất.
        let mut best = lo;
        let mut best_score = f32::NEG_INFINITY;
        let mut p = lo;
        while p <= hi {
            let sc = corr(p, nat, dec);
            if sc > best_score {
                best_score = sc;
                best = p;
            }
            p += dec;
        }
        let a = best.saturating_sub(dec).max(lo);
        let b = (best + dec).min(hi);
        let mut fine = best;
        let mut fine_score = f32::NEG_INFINITY;
        for p in a..=b {
            let sc = corr(p, nat, 1);
            if sc > fine_score {
                fine_score = sc;
                fine = p;
            }
        }
        start = fine;
    }

    for (o, w) in out.iter_mut().zip(&norm) {
        *o /= w.max(1e-3);
    }
    out
}

/// Đưa giọng về cùng độ to (RMS 0.14) để các câu đọc đều nhau, không vượt đỉnh 0.9.
pub fn normalize(s: &[f32]) -> Vec<f32> {
    if s.is_empty() {
        return Vec::new();
    }
    let mut sum_sq = 0.0f64;
    let mut peak = 0.0f32;
    for &v in s {
        peak = peak.max(v.abs());
        sum_sq += (v as f64) * (v as f64);
    }
    let rms = (sum_sq / s.len() as f64).sqrt() as f32;
    let scale = if rms > 1e-4 && peak > 1e-4 {
        (0.14 / rms).min(0.90 / peak).clamp(0.4, 3.0)
    } else {
        1.0
    };
    s.iter().map(|&v| (v * scale).clamp(-0.98, 0.98)).collect()
}

/// Một âm thử ngắn (tiếng "bíp" lên xuống) để kiểm tra loa khi chưa có file giọng.
pub fn test_tone(sr: u32, seconds: f32) -> Vec<f32> {
    let n = (sr as f32 * seconds) as usize;
    let mut phase = 0.0f32;
    (0..n)
        .map(|i| {
            let t = i as f32 / n as f32;
            let freq = 440.0 + 220.0 * (PI * 2.0 * t).sin();
            phase += 2.0 * PI * freq / sr as f32;
            let env = (PI * t).sin().powf(0.5);
            0.25 * env * phase.sin()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(sr: u32, secs: f32, freq: f32) -> Vec<f32> {
        let n = (sr as f32 * secs) as usize;
        (0..n).map(|i| 0.5 * (2.0 * PI * freq * i as f32 / sr as f32).sin()).collect()
    }

    #[test]
    fn resample_changes_length_by_ratio() {
        let x = sine(22_050, 1.0, 440.0);
        let y = resample(&x, 22_050, 48_000);
        assert_eq!(y.len(), 48_000);
        assert!(y.iter().all(|v| v.abs() <= 1.0));
    }

    #[test]
    fn resample_same_rate_is_identity() {
        let x = sine(48_000, 0.2, 300.0);
        assert_eq!(resample(&x, 48_000, 48_000), x);
    }

    #[test]
    fn stretch_faster_is_shorter() {
        let x = sine(48_000, 2.0, 220.0);
        let y = time_stretch(&x, 1.25, 48_000);
        let ratio = x.len() as f32 / y.len() as f32;
        assert!((ratio - 1.25).abs() < 0.05, "ratio {ratio}");
    }

    #[test]
    fn stretch_near_one_is_untouched() {
        let x = sine(48_000, 1.0, 220.0);
        assert_eq!(time_stretch(&x, 1.01, 48_000), x);
    }

    #[test]
    fn normalize_hits_target_rms() {
        let x: Vec<f32> = sine(48_000, 1.0, 200.0).iter().map(|v| v * 0.3).collect();
        let y = normalize(&x);
        let rms = (y.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / y.len() as f64).sqrt();
        assert!((rms - 0.14).abs() < 0.01, "rms {rms}");
    }

    #[test]
    fn normalize_silence_stays_silent() {
        assert!(normalize(&vec![0.0; 1000]).iter().all(|v| *v == 0.0));
    }
}
