//! Giọng đọc neural của HDS-Play (trước đây TA-LiveDub): Piper (nhanh) và VieNeu (tự nhiên nhất).
//!
//! Bản Rust của `talivedub/voices.py`: tìm thư mục dữ liệu giống app Python (đọc
//! `%APPDATA%\HDS-Play\settings.json` (hoặc TA-LiveDub của bản cũ), rồi thư mục của TA-LiveSub), liệt kê đúng các giọng đã cài,
//! và nói chuyện với `tts/piper_server.py`, `tts/vieneu_server.py` theo cùng giao thức:
//! khởi động xong máy chủ ghi u32 = 1; mỗi dòng JSON gửi vào, máy chủ trả u32 sample rate,
//! rồi các khối [u32 độ dài][PCM int16 mono], kết thúc bằng u32 = 0.

use serde::Serialize;
use std::io::{BufWriter, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::Instant;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Engine {
    Piper,
    Vieneu,
}

impl Engine {
    pub fn parse(s: &str) -> Option<Engine> {
        match s {
            "piper" => Some(Engine::Piper),
            "vieneu" => Some(Engine::Vieneu),
            _ => None,
        }
    }
    fn venv(self) -> &'static str {
        match self {
            Engine::Piper => "venv",
            Engine::Vieneu => "vieneu-venv",
        }
    }
    fn server(self) -> &'static str {
        match self {
            Engine::Piper => "piper_server.py",
            Engine::Vieneu => "vieneu_server.py",
        }
    }
    pub fn title(self) -> &'static str {
        match self {
            Engine::Piper => "Neural nhanh (Piper)",
            Engine::Vieneu => "Neural cao cấp (VieNeu)",
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct Voice {
    pub id: String,
    pub name: String,
    pub detail: String,
    pub male: bool,
    /// Các trường thêm vào yêu cầu JSON gửi máy chủ (model, speaker_id hoặc voice).
    #[serde(skip)]
    pub request: serde_json::Map<String, serde_json::Value>,
}

// (id, tên, mô tả, nam?, file model, speaker) — giữ đúng như talivedub/voices.py để cài đặt dùng chung.
const PIPER: &[(&str, &str, &str, bool, &str, Option<u32>)] = &[
    ("csa2", "Quang Huy", "Nam · Bắc · nhẹ nhàng", true, "vi_VN-csa-v3-medium.onnx", Some(2)),
    ("vais1000", "Mai", "Nữ · Bắc · rõ ràng", false, "vi_VN-vais1000-medium.onnx", None),
    ("csa0", "Ngọc Lan", "Nữ · Bắc · tự nhiên", false, "vi_VN-csa-v3-medium.onnx", Some(0)),
    ("csa1", "Minh Anh", "Nữ · Bắc · trang trọng", false, "vi_VN-csa-v3-medium.onnx", Some(1)),
    ("csa3", "Thu Hà", "Nữ · Bắc · thân thiện", false, "vi_VN-csa-v3-medium.onnx", Some(3)),
    ("csa4", "Yến Nhi", "Nữ · Nam · tươi vui", false, "vi_VN-csa-v3-medium.onnx", Some(4)),
];

const VIENEU: &[(&str, bool, &str)] = &[
    ("Adam bựa", true, "Bắc · tự nhiên"), ("Thiện Minh", true, "Bắc · kể chuyện"),
    ("Hải Đăng", true, "Bắc · tự nhiên"), ("Thiền Tâm Đức", true, "Bắc · kể chuyện"),
    ("Quang Sơn", true, "Trung · tự nhiên"), ("Minh Đức", true, "Bắc · tin tức"),
    ("Phạm Tuyên", true, "Bắc · tự nhiên"), ("Thái Sơn", true, "Nam · kể chuyện"),
    ("Xuân Vĩnh", true, "Bắc · tự nhiên"), ("Thanh Bình", true, "Bắc · kể chuyện"),
    ("Minh Triết", true, "Nam · tin tức"), ("Đức Trí", true, "Nam · đọc truyện"),
    ("Adam", true, "Nam · tự nhiên"), ("Quốc Tuấn", true, "Bắc · tự nhiên"),
    ("Trúc Ly", false, "Bắc · tự nhiên"), ("Mai Anh", false, "Bắc · tin tức"),
    ("Thùy Dung", false, "Nam · tin tức"), ("Ngọc Huyền", false, "Bắc · tự nhiên"),
    ("Ngọc Trân", false, "Trung · tự nhiên"), ("Ngọc Linh", false, "Bắc · kể chuyện"),
    ("Đoan Trang", false, "Bắc · tự nhiên"), ("Thục Đoan", false, "Nam · kể chuyện"),
    ("Mỹ Duyên", false, "Nam · đọc truyện"), ("Quỳnh Anh", false, "Bắc · đọc truyện"),
    ("Kim Thanh", false, "Nam · đọc truyện"),
];

const CUSTOM_NAMES: &[(&str, &str)] = &[
    ("pham_nhan_tu_tien", "Phàm Nhân Tu Tiên"),
    ("hung_dai_startup", "Hùng Đại (Startup)"),
];

fn title_case(s: &str) -> String {
    s.split('_')
        .filter(|w| !w.is_empty())
        .map(|w| {
            let mut c = w.chars();
            c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default()
        })
        .collect::<Vec<_>>()
        .join(" ")
}

pub fn piper_voices(data: &Path) -> Vec<Voice> {
    PIPER
        .iter()
        .filter_map(|&(id, name, detail, male, file, spk)| {
            let model = data.join("models").join("piper").join(file);
            if !model.exists() {
                return None;
            }
            let mut req = serde_json::Map::new();
            req.insert("model".into(), model.to_string_lossy().into_owned().into());
            if let Some(s) = spk {
                req.insert("speaker_id".into(), s.into());
            }
            Some(Voice { id: id.into(), name: name.into(), detail: detail.into(), male, request: req })
        })
        .collect()
}

pub fn vieneu_voices(data: &Path) -> Vec<Voice> {
    let mut out = Vec::new();
    if let Ok(rd) = std::fs::read_dir(data.join("tts").join("custom_voices")) {
        let mut stems: Vec<String> = rd
            .filter_map(|e| e.ok())
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|x| x == "npz"))
            .filter_map(|p| p.file_stem().map(|s| s.to_string_lossy().into_owned()))
            .collect();
        stems.sort();
        for stem in stems {
            let id = format!("custom:{stem}");
            let name = CUSTOM_NAMES.iter().find(|(k, _)| *k == stem).map(|(_, v)| v.to_string()).unwrap_or_else(|| title_case(&stem));
            let mut req = serde_json::Map::new();
            req.insert("voice".into(), id.clone().into());
            out.push(Voice { id, name, detail: "Giọng mẫu tùy chỉnh".into(), male: true, request: req });
        }
    }
    for &(name, male, detail) in VIENEU {
        let mut req = serde_json::Map::new();
        req.insert("voice".into(), name.into());
        let gender = if male { "Nam" } else { "Nữ" };
        out.push(Voice { id: name.into(), name: name.into(), detail: format!("{gender} · {detail}"), male, request: req });
    }
    out
}

fn venv_python(data: &Path, engine: Engine) -> PathBuf {
    let rel = if cfg!(windows) { "Scripts/python.exe" } else { "bin/python" };
    data.join("tts").join(engine.venv()).join(rel)
}

/// Có đủ môi trường Python, script máy chủ và model cho bộ đọc này trong thư mục `data` không.
pub fn engine_ready(data: &Path, engine: Engine) -> bool {
    if !venv_python(data, engine).exists() || !data.join("tts").join(engine.server()).exists() {
        return false;
    }
    match engine {
        Engine::Piper => !piper_voices(data).is_empty(),
        Engine::Vieneu => data.join("models").join("hf").join("hub").exists(),
    }
}

fn read_json(p: &Path) -> Option<serde_json::Value> {
    serde_json::from_str(&std::fs::read_to_string(p).ok()?).ok()
}

fn config_base() -> Option<PathBuf> {
    if cfg!(windows) {
        std::env::var_os("APPDATA").map(PathBuf::from)
    } else {
        None
    }
}

fn home() -> Option<PathBuf> {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from)
}

/// Cài đặt người dùng của app HDS-Play (trước bản 3.1 là TA-LiveDub), để lấy giọng đang chọn.
pub fn livedub_settings() -> Option<serde_json::Value> {
    let candidates: Vec<PathBuf> = match config_base() {
        Some(b) => vec![b.join("HDS-Play").join("settings.json"), b.join("TA-LiveDub").join("settings.json")],
        None => {
            let h = home()?;
            vec![h.join(".hdsplay").join("settings.json"), h.join(".talivedub").join("settings.json")]
        }
    };
    candidates.iter().find_map(|p| read_json(p))
}

/// Các thư mục dữ liệu theo thứ tự app Python dùng: của HDS-Play, rồi của TA-LiveSub.
pub fn data_roots() -> Vec<PathBuf> {
    let mut roots = Vec::new();
    let mine = std::env::var_os("HDSPLAY_DATA").or_else(|| std::env::var_os("LIVEDUB_DATA")).map(PathBuf::from).or_else(|| {
        livedub_settings()
            .and_then(|s| s.get("data_dir")?.as_str().map(PathBuf::from))
            .filter(|p| !p.as_os_str().is_empty())
    });
    let default = home().map(|h| {
        let (new, old) = (h.join("HDS-Play Data"), h.join("TA-LiveDub Data"));
        if old.exists() && !new.exists() { old } else { new }
    });
    if let Some(d) = mine.or(default) {
        roots.push(d);
    }
    let sub_cfg = match config_base() {
        Some(b) => Some(b.join("TA-LiveSub").join("settings.json")),
        None => home().map(|h| h.join(".talivesub").join("settings.json")),
    };
    let sub = sub_cfg
        .and_then(|p| read_json(&p))
        .and_then(|s| s.get("data_dir")?.as_str().map(PathBuf::from))
        .filter(|p| p.exists())
        .or_else(|| home().map(|h| h.join("TA-LiveSub Data")).filter(|p| p.exists()));
    if let Some(s) = sub {
        if !roots.iter().any(|r| r == &s) {
            roots.push(s);
        }
    }
    roots
}

/// Thư mục dữ liệu đầu tiên có bộ đọc này.
pub fn voice_root(engine: Engine, roots: &[PathBuf]) -> Option<PathBuf> {
    roots.iter().find(|r| engine_ready(r, engine)).cloned()
}

pub fn voices_for(engine: Engine, data: &Path) -> Vec<Voice> {
    match engine {
        Engine::Piper => piper_voices(data),
        Engine::Vieneu => vieneu_voices(data),
    }
}

/// Kết quả một lần tổng hợp.
pub struct Speech {
    pub sample_rate: u32,
    pub samples: Vec<f32>,
    /// Từ lúc gửi câu đến khi có khối âm thanh đầu tiên (ms).
    pub first_chunk_ms: f64,
    /// Tổng thời gian tổng hợp (ms).
    pub total_ms: f64,
}

/// Một máy chủ giọng đang chạy (Python), giữ model nạp sẵn giữa các câu.
pub struct Server {
    engine: Engine,
    child: Child,
    stdin: BufWriter<ChildStdin>,
    stdout: ChildStdout,
}

impl Server {
    /// Khởi động máy chủ và chờ nó báo sẵn sàng. VieNeu lần đầu có thể mất cả phút.
    pub fn start(engine: Engine, data: &Path) -> Result<Server, String> {
        let py = venv_python(data, engine);
        let script = data.join("tts").join(engine.server());
        let hf = data.join("models").join("hf");
        let mut cmd = Command::new(&py);
        cmd.arg(&script)
            .current_dir(data)
            .env("HF_HOME", &hf)
            .env("HF_HUB_OFFLINE", "1")
            .env("HF_HUB_DISABLE_TELEMETRY", "1")
            .env("PYTHONNOUSERSITE", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: không bật cửa sổ đen
        }
        let mut child = cmd.spawn().map_err(|e| format!("Không chạy được {}: {e}", py.display()))?;
        let stdin = BufWriter::new(child.stdin.take().ok_or("Không mở được stdin máy chủ giọng")?);
        let stdout = child.stdout.take().ok_or("Không mở được stdout máy chủ giọng")?;
        let mut s = Server { engine, child, stdin, stdout };
        match s.read_u32() {
            Ok(1) => Ok(s),
            Ok(n) => Err(format!("Máy chủ {} trả lời lạ khi khởi động ({n})", engine.title())),
            Err(_) => Err(format!("Máy chủ {} tắt ngay khi khởi động", engine.title())),
        }
    }

    pub fn engine(&self) -> Engine {
        self.engine
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn read_u32(&mut self) -> std::io::Result<u32> {
        let mut b = [0u8; 4];
        self.stdout.read_exact(&mut b)?;
        Ok(u32::from_le_bytes(b))
    }

    /// Đọc một câu. Tốc độ để ×1: phần co giãn do lõi âm thanh làm, như app hiện tại.
    pub fn speak(&mut self, text: &str, voice: &Voice) -> Result<Speech, String> {
        let mut req = voice.request.clone();
        req.insert("text".into(), text.into());
        let line = serde_json::to_string(&req).map_err(|e| e.to_string())?;
        let t0 = Instant::now();
        let io = |e: std::io::Error| format!("Máy chủ giọng ngắt giữa chừng: {e}");
        writeln!(self.stdin, "{line}").map_err(io)?;
        self.stdin.flush().map_err(io)?;
        let sample_rate = self.read_u32().map_err(io)?;
        let mut pcm: Vec<u8> = Vec::new();
        let mut first_chunk_ms = 0.0;
        loop {
            let n = self.read_u32().map_err(io)? as usize;
            if n == 0 {
                break;
            }
            if n > 64 * 1024 * 1024 {
                return Err(format!("Khối âm thanh quá lớn ({n} byte): giao thức lệch"));
            }
            let start = pcm.len();
            pcm.resize(start + n, 0);
            self.stdout.read_exact(&mut pcm[start..]).map_err(io)?;
            if first_chunk_ms == 0.0 {
                first_chunk_ms = t0.elapsed().as_secs_f64() * 1000.0;
            }
        }
        let samples = pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]) as f32 / 32768.0).collect();
        Ok(Speech { sample_rate, samples, first_chunk_ms, total_ms: t0.elapsed().as_secs_f64() * 1000.0 })
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("dub-voice-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn piper_lists_only_installed_models() {
        let d = tmp("piper");
        std::fs::create_dir_all(d.join("models/piper")).unwrap();
        std::fs::write(d.join("models/piper/vi_VN-vais1000-medium.onnx"), b"x").unwrap();
        let v = piper_voices(&d);
        assert_eq!(v.len(), 1);
        assert_eq!(v[0].id, "vais1000");
        assert!(v[0].request.get("speaker_id").is_none());
        std::fs::remove_dir_all(&d).ok();
    }

    #[test]
    fn vieneu_puts_custom_voices_first() {
        let d = tmp("vieneu");
        std::fs::create_dir_all(d.join("tts/custom_voices")).unwrap();
        std::fs::write(d.join("tts/custom_voices/hung_dai_startup.npz"), b"x").unwrap();
        std::fs::write(d.join("tts/custom_voices/giong_moi.npz"), b"x").unwrap();
        let v = vieneu_voices(&d);
        assert_eq!(v[0].id, "custom:giong_moi");
        assert_eq!(v[0].name, "Giong Moi");
        assert_eq!(v[1].name, "Hùng Đại (Startup)");
        assert_eq!(v.len(), 2 + VIENEU.len());
        std::fs::remove_dir_all(&d).ok();
    }

    /// Chạy một máy chủ giả bằng Python (nếu máy có python3) để kiểm tra giao thức đọc khối.
    /// Chỉ chạy trên Linux/macOS: trên Windows python.exe không chép sang chỗ khác được.
    #[cfg(unix)]
    #[test]
    fn speaks_over_the_u32_protocol() {
        let Ok(py) = which_python() else { return };
        let d = tmp("proto");
        let venv = d.join("tts").join("venv").join("bin");
        std::fs::create_dir_all(&venv).unwrap();
        let exe = venv.join("python");
        std::os::unix::fs::symlink(&py, &exe).unwrap();
        std::fs::write(
            d.join("tts/piper_server.py"),
            "import sys,struct,json\no=sys.stdout.buffer\nu=lambda n:o.write(struct.pack('<I',n))\nu(1);o.flush()\n\
             for line in sys.stdin:\n    r=json.loads(line); u(22050)\n    for k in range(3):\n        b=struct.pack('<4h',0,16384,-16384,0); u(len(b)); o.write(b)\n    u(0); o.flush()\n",
        )
        .unwrap();
        let mut s = Server::start(Engine::Piper, &d).expect("start");
        let voice = Voice { id: "t".into(), name: "t".into(), detail: String::new(), male: true, request: Default::default() };
        let sp = s.speak("xin chào", &voice).expect("speak");
        assert_eq!(sp.sample_rate, 22050);
        assert_eq!(sp.samples.len(), 12);
        assert!((sp.samples[1] - 0.5).abs() < 1e-6);
        let sp2 = s.speak("lần hai", &voice).expect("speak again");
        assert_eq!(sp2.samples.len(), 12);
        drop(s);
        std::fs::remove_dir_all(&d).ok();
    }

    #[cfg(unix)]
    fn which_python() -> Result<PathBuf, ()> {
        let out = Command::new("which").arg("python3").output().map_err(|_| ())?;
        let p = String::from_utf8_lossy(&out.stdout).lines().next().unwrap_or("").trim().to_string();
        if p.is_empty() { Err(()) } else { Ok(PathBuf::from(p)) }
    }
}
