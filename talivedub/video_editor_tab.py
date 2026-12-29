"""Tab 2: cắt & xuất một video đã làm xong (.mp4 quay màn hình, video đã lồng tiếng, hoặc file bất kỳ).

  - Khung xem trước vẽ đúng như file sẽ xuất: khung dọc, viền đen, chữ, ảnh (EditorCanvas).
  - Timeline dùng chung SegmentBar + LayerTracks với tab Lồng tiếng; phím tắt do cửa sổ chính chuyển tới tab đang mở.
  - Mọi chỉnh sửa tự lưu theo từng video trong data/projects/_cat, mở lại video là có lại.
  - Xuất bằng FFmpeg (QuickSync, không được thì libx264) ở luồng nền, huỷ được, không ghi đè file cũ.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import sub_style
from .edit_render import FRAMES, QUALITY, frame_filter, out_size, render_layers, video_size
from .editor_canvas import EditorCanvas
from .editor_tracks import LayerTracks
from .matte_controls import MatteControls
from .segment_bar import SegmentBar, _fmt_time
from .transport import TransportBar
from .ui_widgets import FlowLayout, SeekSlider

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Jobs:
    """Các tiến trình ffmpeg đang chạy của tab, để tắt hết khi đóng app."""

    def __init__(self):
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()
        self.closed = False

    def run(self, cmd: list[str], on_line=None, cwd=None) -> tuple[int, str]:
        """Chạy tới khi xong. on_line nhận từng dòng stdout (tiến độ). Trả về (mã thoát, stderr)."""
        with self._lock:
            if self.closed:
                return -1, ""
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, cwd=cwd)
            self._procs.add(proc)
        err: list[str] = []
        reader = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
        reader.start()   # đọc stderr song song: ống đầy thì ffmpeg đứng
        try:
            for line in proc.stdout:
                if on_line is not None:
                    on_line(line.strip())
            proc.wait()
            reader.join(timeout=5)
            proc.stderr.close()
        finally:
            proc.stdout.close()
            with self._lock:
                self._procs.discard(proc)
        return proc.returncode, "".join(err)

    def kill_all(self):
        with self._lock:
            self.closed = True
            procs = list(self._procs)
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass


def _find_bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for cand in (
        Path(r"D:\ffmpeg\bin") / f"{name}.exe",
        Path(r"G:\hdsplay\Hds-Player\tools\ffmpeg") / f"{name}.exe",
    ):
        if cand.exists():
            return str(cand)
    return name


def _probe_duration(ffprobe: str, path: Path) -> float:
    try:
        r = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return max(0.0, float((r.stdout or "0").strip()))
    except Exception:  # noqa: BLE001
        return 0.0


def _has_qsv(ffmpeg: str) -> bool:
    try:
        r = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=black:size=128x128:rate=30:duration=0.1",
                "-c:v", "h264_qsv", "-global_quality", "23", "-pix_fmt", "nv12",
                "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def has_filter(ffmpeg: str, name: str) -> bool:
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10, creationflags=NO_WINDOW)
        return any(line.split()[1:2] == [name] for line in r.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        return False


def _has_audio_stream(ffprobe: str, path: Path) -> bool:
    try:
        r = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "audio" in (r.stdout or "")
    except Exception:  # noqa: BLE001
        return False


def detect_silence_ranges(
    ffmpeg: str,
    src: Path,
    duration: float,
    noise_db: int = -38,
    min_sec: float = 5.0,
    jobs: Jobs | None = None,
) -> list[tuple[float, float]]:
    """Quét khoảng lặng kéo dài trong file .mp4 đã quay (dấu hiệu quảng cáo YouTube tự nhảy / TTS tắt tiếng)."""
    import re

    cmd = [
        ffmpeg, "-hide_banner", "-nostats",
        "-i", str(src), "-vn", "-sn",      # chỉ giải mã tiếng, nhanh hơn nhiều lần
        "-af", f"silencedetect=noise={noise_db}dB:d={min_sec:.1f}",
        "-f", "null", "-",
    ]
    _code, log = (jobs or Jobs()).run(cmd)
    ranges: list[tuple[float, float]] = []
    cur_start: float | None = None
    for line in log.splitlines():
        m_s = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m_s:
            cur_start = float(m_s.group(1))
            continue
        m_e = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m_e and cur_start is not None:
            s = max(0.0, cur_start)
            e = min(duration, float(m_e.group(1)))
            if e - s >= min_sec:
                ranges.append((s, e))
            cur_start = None
    if cur_start is not None and duration - cur_start >= min_sec:
        ranges.append((max(0.0, cur_start), duration))
    return ranges


def export_clean_video(
    src: Path,
    segments_sec: list[tuple[float, float]] | None,
    out: Path,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
    on_progress=None,
    jobs: Jobs | None = None,
    video_filter: str = "",
    cwd: Path | None = None,
    layers=(),
    volume: float = 1.0,
    quality: str = "vua",
) -> Path:
    """Cắt giữ các đoạn (start_sec, end_sec) rồi ghép liền mạch bằng FFmpeg (h264_qsv / fallback libx264).

    Ghi ra file tạm rồi mới đổi tên: xuất hỏng hay bị tắt giữa chừng không để lại / đè lên file _clean cũ.
    on_progress(phần trăm) được gọi từ luồng đang chạy hàm này.
    segments_sec = None: giữ cả video, tiếng chép nguyên. video_filter: áp lên hình sau khi ghép (vẽ phụ đề); đường dẫn
    trong bộ lọc nên để tương đối theo `cwd` vì ổ đĩa kiểu "G:" phải thoát ký tự rất rắc rối.
    layers: các edit_render.Layer (chữ, ảnh, GIF) đặt lên trên cùng. volume: hệ số âm lượng. quality: khoá của QUALITY.
    """
    jobs = jobs or Jobs()
    ffmpeg = ffmpeg or _find_bin("ffmpeg")
    ffprobe = ffprobe or _find_bin("ffprobe")
    whole = segments_sec is None
    if not whole and not segments_sec:
        raise ValueError("Không còn đoạn Xanh nào để xuất!")
    out.parent.mkdir(parents=True, exist_ok=True)
    has_a = _has_audio_stream(ffprobe, src)
    qsv = _has_qsv(ffmpeg)

    parts: list[str] = []
    concat_in: list[str] = []
    for i, (s, e) in enumerate(segments_sec or ()):
        parts.append(f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
        if has_a:
            parts.append(f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
            concat_in.append(f"[v{i}][a{i}]")
        else:
            concat_in.append(f"[v{i}]")
    if whole:
        parts, video, audio = [], "[0:v]", "[0:a:0]"
        total = _probe_duration(ffprobe, src)
    else:
        video, audio = "[vcat]", "[acat]"
        parts.append(f"{''.join(concat_in)}concat=n={len(segments_sec)}:v=1:a={int(has_a)}{video}{audio if has_a else ''}")
        total = sum(e - s for s, e in segments_sec)
    # Hình: lọc chung (khung, viền, phụ đề) rồi tới từng lớp chữ / ảnh
    inputs: list[str] = []
    chain = [video_filter] if video_filter else []
    for i, x in enumerate(layers):
        inputs += [*(("-ignore_loop", "0") if x.animated else ()), "-i", x.path]
        parts.append(f"[{i + 1}:v]scale={x.w}:{x.h},format=rgba[lop{i}]")
        chain.append(f"[lop{i}]overlay={x.x}:{x.y}:enable='between(t,{x.start:.3f},{x.end:.3f})'" + (":shortest=1" if x.animated else ""))
    for i, f in enumerate(chain or ["null"]):
        nxt = "[vout]" if i == len(chain or [1]) - 1 else f"[buoc{i}]"
        parts.append(f"{video}{f}{nxt}")
        video = nxt
    # Tiếng: để nguyên thì chép thẳng, có cắt hoặc chỉnh âm lượng mới nén lại
    copy_audio = whole and abs(volume - 1.0) < 0.005
    if has_a and not copy_audio:
        parts.append(f"{audio}volume={volume:.3f}" + (",alimiter=limit=0.95:level=disabled" if volume > 1.0 else "") + "[aout]")
    filter_complex = ";".join(parts)
    tmp = out.with_name(out.stem + ".dang-xuat.mp4")

    def on_line(line: str):
        if on_progress is not None and line.startswith("out_time_us="):
            try:
                on_progress(min(99, int(int(line.split("=", 1)[1]) / 1e4 / max(0.1, total))))
            except ValueError:
                pass

    _name, q_qsv, q_x264, _side = QUALITY[quality]
    qsv_args = ["-c:v", "h264_qsv", "-global_quality", str(q_qsv), "-preset", "veryfast", "-pix_fmt", "nv12"]
    x264_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q_x264), "-pix_fmt", "yuv420p"]
    error = ""
    try:
        # QSV thử được khung 128×128 vẫn có thể lỗi với video thật (cỡ lẻ, driver bận) → tự làm lại bằng libx264.
        for vcodec in ([qsv_args] if qsv else []) + [x264_args]:
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
                   "-i", str(src), *inputs, "-filter_complex", filter_complex, "-map", "[vout]"]
            if has_a:
                cmd += ["-map", "0:a:0", "-c:a", "copy"] if copy_audio else ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
            code, error = jobs.run([*cmd, *vcodec, "-movflags", "+faststart", str(tmp)], on_line, cwd)
            if jobs.closed:
                raise RuntimeError("Đã huỷ xuất video.")
            if code == 0 and tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, out)
                return out
        raise RuntimeError((error or "FFmpeg không tạo được file.").strip()[:300])
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class VideoEditorTab(QWidget):
    """Tab cắt & xuất: khung xem trước, thanh phát, timeline và các tuỳ chọn xuất."""

    _export_done = Signal(object, str)            # (file đã xuất | None, ghi chú / lỗi)
    _export_progress = Signal(int)
    _scan_done = Signal(object, object, str)      # (video đã quét, các đoạn, ghi chú)
    playing_started = Signal()

    SEEK_SETTLE = 0.8       # sau khi tua, trình phát còn báo vị trí cũ một lúc: tin mốc vừa tua chừng này giây
    SCRUB_MS = 100
    EXPORT_TEXT = "📤 Xuất video"

    def __init__(self, recordings_dir: Path, get_cues=None, parent=None):
        super().__init__(parent)
        self.recordings_dir = Path(recordings_dir)
        self._get_cues = get_cues
        self._ffmpeg = _find_bin("ffmpeg")
        self._ffprobe = _find_bin("ffprobe")
        self._ffplay = _find_bin("ffplay")
        self._video_path: Path | None = None
        self._duration = 0.0
        self._pos = 0.0
        self._playing = False
        self._player: QMediaPlayer | None = None
        self._audio: QAudioOutput | None = None
        self._devices: QMediaDevices | None = None
        self._ffplay_proc: subprocess.Popen | None = None
        self._seek_target: float | None = None
        self._seek_until = 0.0
        self._exporting = False
        self._scanning = False
        self._closing = False
        self._loading = True          # chưa có video / đang mở: đừng tự lưu
        self._jobs = Jobs()           # quét quảng cáo
        self._export_jobs = Jobs()    # xuất video: huỷ riêng được

        self._export_done.connect(self._on_export_done)
        self._export_progress.connect(self._on_export_progress)
        self._scan_done.connect(self._on_scan_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 12)
        root.setSpacing(8)

        self.canvas = EditorCanvas()
        self.canvas.show_message("Chưa có video. Lồng tiếng hoặc quay xong thì video tự vào đây, hoặc bấm “Mở video”.")
        self.canvas.edited.connect(self._edited)

        # ---- hàng nút
        self.btn_open = self._button("📂 Mở video", "Chọn một video để cắt", self._pick_video)
        self.btn_folder = self._button("📁", "Mở thư mục chứa video", self._open_folder)
        self.btn_ffplay = self._button("↗", "Mở bằng trình phát riêng (khi khung xem trước không phát được)", self._open_ffplay)
        self.btn_scan_ad = self._button("🕵 Quét QC", "Tự tìm đoạn nghi quảng cáo và tô Đỏ lên timeline (Ctrl+Z hoàn tác).", self._scan_ads)
        self.frame_box = QComboBox()
        for key, name in FRAMES.items():
            self.frame_box.addItem(name, key)
        self.frame_box.setToolTip("Khung hình của video xuất ra. Dọc 9:16 dùng cho TikTok, Reels, Shorts.\n"
                                  "Kiểu “cắt hai bên”: kéo ngang trên hình để chọn phần muốn giữ.")
        self.frame_box.currentIndexChanged.connect(self._on_frame_picked)
        self.matte = MatteControls(self.canvas, self.canvas.matte, self._set_matte, self)
        self.matte.box.setToolTip("Viền đen trên dưới. Rê chuột lên hình rồi kéo mép viền để chỉnh từng bên.")
        self.mute_btn = QPushButton("🔊")
        self.mute_btn.setCheckable(True)
        self.mute_btn.setFixedSize(34, 30)
        self.mute_btn.setStyleSheet("QPushButton { padding: 0; font-size: 14px; }")
        self.mute_btn.setToolTip("Tắt / bật tiếng lúc xem trước (không ảnh hưởng file xuất)")
        self.mute_btn.toggled.connect(self._on_mute)
        self.vol_slider = SeekSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 200)
        self.vol_slider.setValue(100)
        self.vol_slider.setFixedWidth(90)
        self.vol_slider.setToolTip("Âm lượng của file xuất ra. Trên 100% thì lúc xem trước không to thêm, chỉ to trong file xuất.")
        self.vol_label = QLabel("100%")
        self.vol_label.setFixedWidth(40)
        self.vol_slider.valueChanged.connect(self._on_volume)
        self.quality_box = QComboBox()
        for key, (name, *_r) in QUALITY.items():
            self.quality_box.addItem(f"Chất lượng: {name}", key)
        self.quality_box.setCurrentIndex(self.quality_box.findData("vua"))
        self.quality_box.setToolTip("Nhẹ: file nhỏ, hạ về 720p. Vừa: hợp để đăng mạng. Nét: giữ chi tiết nhất, file to hơn nhiều.")
        self.btn_export = self._button(self.EXPORT_TEXT, "Xuất ra file mới cạnh video đang mở, không ghi đè. Đang xuất thì bấm để huỷ.",
                                       self._export_or_cancel)
        self._style_export(False)

        top = FlowLayout(spacing=8)
        top.addWidget(self._group(self.btn_open, self.btn_folder, self.btn_ffplay))
        top.addWidget(self._group(self.btn_scan_ad))
        top.addWidget(self._group(self.frame_box, self.matte.box))
        self.matte.group = self._group(self.matte.tune)
        self.matte.group.hide()
        top.addWidget(self.matte.group)
        top.addWidget(self._group(self.mute_btn, self.vol_slider, self.vol_label))
        top.addWidget(self._group(self.quality_box, self.btn_export))
        root.addLayout(top)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)
        root.addWidget(self.canvas, 1)

        # ---- thanh phát: cùng loại với tab Lồng tiếng
        self.transport = t = TransportBar()
        t.prev_btn.setToolTip("Về mốc cắt / khối trước")
        t.next_btn.setToolTip("Tới mốc cắt / khối kế tiếp")
        self.play_btn, self.seek_slider, self.time_lbl = t.play_btn, t.slider, t.time_label
        t.play.connect(self.toggle_play)
        t.jump.connect(self._jump_edge)
        t.seek.connect(self._on_seek_release)
        t.slider.sliderMoved.connect(self._on_seek_moved)
        t.rate_changed.connect(self._on_rate)
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setInterval(self.SCRUB_MS)
        self._scrub_timer.timeout.connect(lambda: self.seek(self.seek_slider.value() / 1000.0 * self._duration))
        root.addWidget(t)

        self.command_slot = QVBoxLayout()         # cửa sổ chính đặt ô ra lệnh vào đây
        root.addLayout(self.command_slot)

        # ---- timeline: dải Video xanh/đỏ, dải Ảnh, dải Chữ
        self.tracks = LayerTracks(self)
        self.seg_bar = SegmentBar(
            get_ratio=lambda: (self._pos / max(1.0, self._duration)),
            get_duration=lambda: self._duration,
            on_seek=lambda r: self.seek(r * self._duration),
            layers=self.tracks,
        )
        self.canvas.layers = self.tracks
        t.undo.connect(self.seg_bar.strip.undo)
        self.seg_bar.strip.changed.connect(self._edited)
        root.addWidget(self.seg_bar)

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(40)
        self._play_timer.timeout.connect(self._on_play_tick)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self.save_edits)

    @staticmethod
    def _button(text: str, tip: str, slot) -> QPushButton:
        b = QPushButton(text)
        b.setToolTip(tip)
        b.clicked.connect(lambda *_: slot())
        return b

    @staticmethod
    def _group(*widgets) -> QFrame:
        box = QFrame()
        box.setObjectName("toolGroup")
        box.setStyleSheet("QFrame#toolGroup { background: #171c26; border: 1px solid #334155; border-radius: 10px; }")
        row = QHBoxLayout(box)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(6)
        for w in widgets:
            row.addWidget(w)
        return box

    # ------------------------------------------------------------------ hình thức
    def _on_frame_picked(self, _i):
        parts = self.matte.parts()
        self.canvas.frame = self.frame_box.currentData()
        if self.canvas.matte().startswith("t:"):
            self.canvas.set_matte(sub_style.custom_matte(*parts))
        self.matte.show()
        self.canvas.update()
        self._edited()

    def _set_matte(self, matte: str):
        self.canvas.set_matte(matte)
        self._edited()

    def _on_volume(self, v: int):
        self.vol_label.setText(f"{v}%")
        if self._audio is not None:
            self._audio.setVolume(min(1.0, v / 100))
        self._edited()

    # ------------------------------------------------------------------ tự lưu theo từng video
    def _state_path(self) -> Path:
        p = self._video_path.resolve()
        key = hashlib.sha1(str(p).lower().encode("utf-8")).hexdigest()[:10]
        return self.recordings_dir.parent / "projects" / "_cat" / f"{p.stem[:60].strip(' .')}_{key}.json"

    def _edited(self):
        self.canvas.update()
        if not self._loading:
            self._save_timer.start()

    def _state(self) -> dict:
        overlays, texts = self.tracks.get_state()
        return {"duration": self._duration, "segments": [list(x) for x in self.seg_bar.segments], "overlays": overlays, "texts": texts,
                "matte": self.canvas.matte(), "frame": self.canvas.frame, "pan": self.canvas.pan, "volume": self.vol_slider.value()}

    def save_edits(self):
        self._save_timer.stop()
        if self._loading or self._video_path is None:
            return
        state, path = self._state(), self._state_path()
        blank = (len(state["segments"]) < 2 and all(k for *_x, k in state["segments"]) and not state["overlays"] and not state["texts"]
                 and not state["matte"] and not state["frame"] and state["volume"] == 100)
        if blank and not path.exists():
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
            os.replace(tmp, path)
        except OSError as e:
            self.status_lbl.setText(f"Chưa lưu được phần đang chỉnh: {e}")

    def _restore_edits(self) -> bool:
        """Đặt lại mọi tuỳ chọn theo lần chỉnh trước của video này; chưa chỉnh thì về mặc định."""
        try:
            d = json.loads(self._state_path().read_text("utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}

        def num(key, default, low, high):
            try:
                return max(low, min(high, float(d.get(key, default))))
            except (TypeError, ValueError):
                return default
        same = abs(num("duration", 0.0, 0.0, 1e9) - self._duration) < 0.5       # file đã bị thay bằng video khác thì mốc cắt vô nghĩa
        self.canvas.pan = num("pan", 0.5, 0.0, 1.0)
        self.frame_box.setCurrentIndex(max(0, self.frame_box.findData(d.get("frame") or "")))
        self.canvas.set_matte(str(d.get("matte") or ""))
        self.vol_slider.setValue(round(num("volume", 100, 0, 200)))
        segs = d.get("segments") if same else None
        try:
            segs = [[float(a), float(b), bool(k)] for a, b, k in segs or []]
        except (TypeError, ValueError):
            segs = []
        self.seg_bar.set_segments(segs)
        self.tracks.load_state(d.get("overlays") if same else [], d.get("texts") if same else [])
        self.matte.show()
        return bool(d)

    # ------------------------------------------------------------------ trình phát
    def _ensure_player(self) -> QMediaPlayer:
        if self._player is None:
            p = QMediaPlayer(self)
            self._devices = QMediaDevices(self)
            self._audio = QAudioOutput(QMediaDevices.defaultAudioOutput(), self)
            self._audio.setMuted(self.mute_btn.isChecked())
            self._audio.setVolume(min(1.0, self.vol_slider.value() / 100))
            self._devices.audioOutputsChanged.connect(
                lambda: self._audio.setDevice(QMediaDevices.defaultAudioOutput()))
            p.setAudioOutput(self._audio)
            p.setVideoSink(self.canvas.sink)
            p.durationChanged.connect(self._on_duration)
            p.mediaStatusChanged.connect(self._on_media_status)
            p.errorOccurred.connect(self._on_player_error)
            self._player = p
        return self._player

    def _on_mute(self, muted: bool):
        self.mute_btn.setText("🔇" if muted else "🔊")
        if self._audio is not None:
            self._audio.setMuted(muted)

    def _on_rate(self, rate: float):
        self._ensure_player().setPlaybackRate(rate)

    def _set_playing(self, on: bool):
        self._playing = on
        if on:
            self._player.play()
            self._play_timer.start()
        else:
            self._play_timer.stop()
            if self._player is not None:
                self._player.pause()
        self._update_time_ui()

    def load_video(self, path: str | Path):
        p = Path(path)
        if not p.exists():
            self.status_lbl.setText(f"Không tìm thấy file: {p}")
            return
        self.save_edits()                # video đang mở: ghi nốt trước khi đổi
        self._loading = True
        player = self._ensure_player()
        self._set_playing(False)
        player.stop()
        player.setSource(QUrl())        # mở lại đúng file cũ (vừa ghi đè chẳng hạn) thì vẫn phải đọc lại
        self._video_path = p
        self._duration = 0.0
        self._pos = 0.0
        self._seek_target = None
        self.seg_bar.set_segments([])
        self.tracks.load_state([], [])
        self._update_time_ui()
        self.status_lbl.setText(f"Đang mở: {p.name}…")
        self.canvas.forget_images()
        self.canvas.show_message("Đang mở video…")
        player.setSource(QUrl.fromLocalFile(str(p)))
        player.setPlaybackRate(self.transport.rate.currentData() or 1.0)
        player.pause()      # hiện khung hình đầu

    def _on_duration(self, ms: int):
        if self._video_path is None or ms <= 0:
            return
        self._duration = ms / 1000.0
        mb = self._video_path.stat().st_size / (1024 * 1024) if self._video_path.exists() else 0.0
        note = ""
        if self._loading:
            if self._restore_edits():
                note = " · đã mở lại phần bạn chỉnh lần trước"
            self._loading = False
        self.status_lbl.setText(f"{self._video_path.name} ({mb:.1f} MB · {_fmt_time(self._duration)}){note}")
        self._update_time_ui()

    def _on_media_status(self, status):
        if status == QMediaPlayer.EndOfMedia and self._playing:
            self._pos = self._duration
            self._set_playing(False)

    def _on_player_error(self, _err, text: str):
        self._play_timer.stop()
        self._playing = False
        self._update_time_ui()
        name = self._video_path.name if self._video_path else ""
        self.canvas.show_message("Không mở được video này")
        self.status_lbl.setText(f"Không mở được {name}: {text or 'file hỏng hoặc quay dở dang'}. "
                                "Thử nút ↗ để mở bằng trình phát riêng, hoặc chọn file khác.")

    def _pick_video(self):
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video để cắt", str(self.recordings_dir),
            "Video (*.mp4 *.mkv *.mov *.webm)",
        )
        if path:
            self.load_video(path)

    def _find_saved_cues_for_video(self, video_path: Path):
        """Tìm phụ đề đã lưu trong data/projects (*.hdsplay, kể cả _autosave) khớp tên file video."""
        import re
        from types import SimpleNamespace

        proj_root = self.recordings_dir.parent / "projects"
        if not proj_root.exists():
            return None, ""
        stem = re.sub(r"_\d{8}_\d{6}(?:_dub|_clean|_longtieng|_\d{1,2})*$", "", video_path.stem, flags=re.I).lower()
        stem_toks = set(re.findall(r"[a-z0-9]{3,}", stem))
        best_score = 0.0
        best_cues = None
        best_name = ""
        for p in sorted(proj_root.rglob("*.hdsplay"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                raw_cues = data.get("cues") or []
                if not raw_cues:
                    continue
                title = str(data.get("title") or p.stem).lower()
                title_toks = set(re.findall(r"[a-z0-9]{3,}", title))
                if not stem_toks or not title_toks:
                    continue
                overlap = len(stem_toks & title_toks) / max(1, min(len(stem_toks), len(title_toks)))
                if overlap >= 0.5 and overlap > best_score:
                    best_score = overlap
                    best_cues = [
                        SimpleNamespace(
                            start=float(q.get("start", 0.0)),
                            end=float(q.get("end", 0.0)),
                            source=str(q.get("source") or ""),
                            translation=str(q.get("translation") or ""),
                        )
                        for q in raw_cues
                    ]
                    best_name = p.name
            except Exception:  # noqa: BLE001
                continue
        return best_cues, best_name

    def _scan_ads(self):
        if not self._video_path or self._duration <= 0:
            self.status_lbl.setText("Hãy chọn 1 video .mp4 trước khi quét quảng cáo.")
            return
        if self._scanning:
            return
        self._scanning = True
        self.btn_scan_ad.setEnabled(False)
        self.status_lbl.setText("🕵 Đang quét khoảng lặng và phụ đề…")
        path, duration = self._video_path, self._duration
        cues = self._get_cues() if self._get_cues is not None else None
        cues = list(cues) if cues else None

        def _worker():
            try:
                ranges, detail = self._find_ad_ranges(path, duration, cues)
            except Exception as exc:  # noqa: BLE001
                ranges, detail = None, str(exc)
            if not self._jobs.closed:
                self._scan_done.emit(path, ranges, detail)

        threading.Thread(target=_worker, daemon=True).start()

    def _find_ad_ranges(self, path: Path, duration: float, cues) -> tuple[list[tuple[float, float]], str]:
        """Chạy ở luồng nền. Trả về (các đoạn đã gộp, ghi chú nguồn)."""
        from .ad_detect import detect_ad_ranges

        all_ranges: list[tuple[float, float]] = []
        notes: list[str] = []
        # 1) Khoảng lặng trong file .mp4 (quảng cáo YouTube tự nhảy / TTS tắt tiếng)
        if _has_audio_stream(self._ffprobe, path):
            sil = detect_silence_ranges(self._ffmpeg, path, duration, noise_db=-38, min_sec=5.0, jobs=self._jobs)
            if sil:
                all_ranges.extend(sil)
                notes.append(f"{len(sil)} khoảng lặng ≥5s")
        # 2) Phụ đề (Tab 1 hoặc .hdsplay đã lưu): quảng cáo tài trợ trong lời nói
        src_note = "Tab 1"
        if not cues:
            cues, src_note = self._find_saved_cues_for_video(path)
        if cues:
            ad_r = detect_ad_ranges(cues, duration)
            if ad_r:
                all_ranges.extend(ad_r)
                notes.append(f"{len(ad_r)} đoạn tài trợ ({src_note})")
        # Gộp các đoạn chồng lấn / sát nhau (< 3s)
        merged: list[tuple[float, float]] = []
        for s, e in sorted(all_ranges):
            if merged and s <= merged[-1][1] + 3.0:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        return merged, " + ".join(notes) or "quét tự động"

    def _on_scan_done(self, path, final_ranges, detail: str):
        from .ad_detect import apply_red_ranges_to_strip

        self._scanning = False
        self.btn_scan_ad.setEnabled(True)
        if path != self._video_path:
            return   # đã mở video khác trong lúc quét
        if final_ranges is None:
            self.status_lbl.setText(f"Không quét được: {detail}")
            return
        if not final_ranges:
            self.status_lbl.setText("🕵 Đã quét xong file .mp4: không thấy khoảng lặng ≥5s hay đoạn quảng cáo nào.")
            return
        n = apply_red_ranges_to_strip(self.seg_bar.strip, final_ranges, self._duration)
        desc = ", ".join(f"{_fmt_time(s)}–{_fmt_time(e)}" for s, e in final_ranges[:6])
        if len(final_ranges) > 6:
            desc += f" (+{len(final_ranges) - 6} đoạn)"
        self.status_lbl.setText(
            f"🕵 Đã tô Đỏ {n} đoạn nghi QC [{detail}]: {desc} — kiểm tra lại & kéo vạch chỉnh nếu cần (Ctrl+Z hoàn tác)."
        )

    def _open_folder(self):
        from .downloader import reveal

        if self._video_path is not None and self._video_path.exists():
            reveal(self._video_path)
            return
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(self.recordings_dir))
        except (AttributeError, OSError):
            pass

    def _open_ffplay(self):
        if not self._video_path:
            return
        try:
            if self._playing:
                self._set_playing(False)
            self._ffplay_proc = subprocess.Popen(
                [self._ffplay, "-autoexit", "-ss", f"{self._pos:.2f}", str(self._video_path)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            self.status_lbl.setText(f"Không mở được FFplay: {exc}")

    def toggle_play(self):
        if not self._video_path or self._duration <= 0:
            return
        if self._playing:
            self._set_playing(False)
            return
        if self._pos >= self._duration - 0.1:
            self.seek(0.0)
        self.playing_started.emit()
        self._set_playing(True)

    def _on_play_tick(self):
        if not self._playing or self._duration <= 0:
            return
        pos = self._player.position() / 1000.0
        if self._seek_target is not None:
            if abs(pos - self._seek_target) > 0.35 and time.monotonic() < self._seek_until:
                pos = self._seek_target
            else:
                self._seek_target = None
        self._pos = pos
        ratio = pos / max(1.0, self._duration)
        if self._seek_target is None and not self.seg_bar.is_keep_at(ratio):
            nxt = self.seg_bar.next_keep_ratio(ratio)
            if nxt is None or nxt >= 0.999:
                self._set_playing(False)
            else:
                self.seek(nxt * max(1.0, self._duration) + 0.05)
                return
        self._update_time_ui()

    def _jump_edge(self, step: int):
        """⏮ ⏭: nhảy giữa các mốc cắt và đầu / cuối các khối chữ, ảnh."""
        d = self._duration
        edges = sorted({0.0, d, *(x * d for s, e, _k in self.seg_bar.segments for x in (s, e)), *(x * d for x in self.tracks.edges())})
        if step < 0:
            self.seek(max((x for x in edges if x < self._pos - 0.5), default=0.0))
        else:
            self.seek(min((x for x in edges if x > self._pos + 0.05), default=d))

    def _on_seek_moved(self, _value: int):
        """Đang rê thanh tua: hình chạy theo, tối đa 10 lần/giây."""
        if self._duration > 0 and not self._scrub_timer.isActive():
            self._scrub_timer.start()

    def _on_seek_release(self, ratio: float):
        self._scrub_timer.stop()
        if self._duration > 0:
            self.seek(ratio * self._duration)

    def seek(self, sec: float):
        if not self._video_path or self._duration <= 0:
            return
        self._pos = max(0.0, min(self._duration, float(sec)))
        self._seek_target, self._seek_until = self._pos, time.monotonic() + self.SEEK_SETTLE
        if self._player.playbackState() == QMediaPlayer.StoppedState:
            self._player.pause()      # đã phát hết: phải rời trạng thái dừng thì tua mới hiện hình
        self._player.setPosition(int(self._pos * 1000))
        self._update_time_ui()

    def hideEvent(self, e):
        # Chuyển sang tab khác (không phải thu nhỏ cửa sổ): ngừng phát để khỏi lẫn tiếng với phần lồng tiếng.
        if self._playing and not e.spontaneous():
            self._set_playing(False)
        super().hideEvent(e)

    def shutdown(self):
        """Đóng app: lưu phần đang chỉnh, tắt ffmpeg đang quét / xuất, FFplay, và nhả file video."""
        self._closing = True
        self.save_edits()
        self._jobs.kill_all()
        self._export_jobs.kill_all()
        self._play_timer.stop()
        if self._ffplay_proc is not None and self._ffplay_proc.poll() is None:
            self._ffplay_proc.kill()
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())

    def _update_time_ui(self):
        ratio = self._pos / max(1.0, self._duration) if self._duration > 0 else 0.0
        self.seg_bar.set_playhead(ratio)
        self.canvas.set_ratio(ratio)
        if not self._playing:
            self.canvas.update()
        self.transport.show_state(self._pos, self._duration, self._playing, self.transport.rate.currentData() or 1.0)

    # ------------------------------------------------------------------ xuất
    def _style_export(self, busy: bool):
        color, border, hover = ("#9f1239", "#fb7185", "#881337") if busy else ("#16a34a", "#22c55e", "#15803d")
        self.btn_export.setStyleSheet(
            f"QPushButton {{ background: {color}; color: #ffffff; font-weight: 700; border: 1px solid {border};"
            f" border-radius: 8px; padding: 6px 14px; }} QPushButton:hover {{ background: {hover}; }}")

    def _export_or_cancel(self):
        if self._exporting:
            self.btn_export.setText("Đang huỷ…")
            self._export_jobs.kill_all()
        else:
            self._start_export()

    def _new_name(self) -> Path:
        """<tên>_clean.mp4, đã có thì _clean_2, _clean_3…"""
        p = self._video_path
        out, n = p.with_name(f"{p.stem}_clean.mp4"), 2
        while out.exists():
            out, n = p.with_name(f"{p.stem}_clean_{n}.mp4"), n + 1
        return out

    def _start_export(self):
        if not self._video_path or self._duration <= 0:
            self.status_lbl.setText("Hãy mở một video trước khi xuất.")
            return
        if self._exporting:
            return
        dur = self._duration
        segs = [(s * dur, e * dur) for s, e, keep in self.seg_bar.strip.segments if keep and (e - s) * dur >= 0.1]
        if not segs:
            self.status_lbl.setText("Không còn đoạn Xanh nào để xuất!")
            return
        cut = any(not k for *_x, k in self.seg_bar.strip.segments)
        self.save_edits()
        state, quality = self._state(), self.quality_box.currentData()
        src, out = self._video_path, self._new_name()
        jobs = self._export_jobs = Jobs()
        self._exporting = True
        self._style_export(True)
        self._on_export_progress(0)
        kept = sum(e - s for s, e in segs)
        self.status_lbl.setText(f"Đang xuất {_fmt_time(kept)} → {out.name}. Bấm nút đỏ nếu muốn huỷ.")

        def _worker():
            try:
                with tempfile.TemporaryDirectory(prefix="hdsplay_") as tmp:
                    size = video_size(self._ffmpeg, src)
                    target = out_size(*size, state["frame"], quality)
                    filters = [frame_filter(*size, state["frame"], state["pan"], target), sub_style.matte_filter(*target, state["matte"])]
                    layers, missing = render_layers(state["overlays"], state["texts"], target, dur, segs, Path(tmp))
                    export_clean_video(src, segs if cut else None, out, self._ffmpeg, self._ffprobe,
                                       on_progress=self._export_progress.emit, jobs=jobs,
                                       video_filter=",".join(f for f in filters if f), layers=layers,
                                       volume=state["volume"] / 100, quality=quality)
                result, note = out, f" · bỏ qua {missing} ảnh không mở được" if missing else ""
            except Exception as exc:  # noqa: BLE001
                result, note = None, "Đã huỷ xuất video." if jobs.closed else f"Lỗi xuất video: {exc}"
            if not self._closing:
                self._export_done.emit(result, note)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_progress(self, pct: int):
        if self._exporting and self.btn_export.text() != "Đang huỷ…":
            self.btn_export.setText(f"■ Huỷ · {pct}%")

    def _on_export_done(self, out: Path | None, note: str):
        self._exporting = False
        self.btn_export.setText(self.EXPORT_TEXT)
        self._style_export(False)
        if out is None:
            self.status_lbl.setText(note)
            return
        mb = out.stat().st_size / (1024 * 1024)
        self.status_lbl.setText(f"✅ Đã xuất: {out.name} ({mb:.1f} MB){note}")
        from .downloader import reveal
        reveal(out)
