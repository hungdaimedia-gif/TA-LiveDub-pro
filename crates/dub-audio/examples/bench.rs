//! Đo nhanh tốc độ xử lý: `cargo run -p dub-audio --release --example bench`
use dub_audio::dsp;
use std::time::Instant;

fn main() {
    let sr = 22_050u32;
    let x: Vec<f32> = (0..sr as usize * 10)
        .map(|i| 0.3 * (2.0 * std::f32::consts::PI * 220.0 * i as f32 / sr as f32).sin())
        .collect();
    let best = |f: &dyn Fn()| (0..20).map(|_| { let t = Instant::now(); f(); t.elapsed().as_secs_f64() * 1e3 }).fold(f64::MAX, f64::min);
    let y = dsp::resample(&x, sr, 48_000);
    println!("10 giây giọng 22 kHz:");
    println!("  resample -> 48 kHz : {:.2} ms", best(&|| { dsp::resample(&x, sr, 48_000); }));
    println!("  co giãn 1,25x      : {:.2} ms", best(&|| { dsp::time_stretch(&y, 1.25, 48_000); }));
    println!("  chuẩn hoá          : {:.2} ms", best(&|| { dsp::normalize(&y); }));
}
