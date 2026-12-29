"""Tab 2 — Cắt & Xuất video sau khi quay (.mp4).
  - Xem trước có tiếng bằng QMediaPlayer + QVideoWidget: hình và tiếng cùng một đồng hồ, không mở ffmpeg / ffplay.
  - Dùng lại nguyên SegmentBar xanh/đỏ (C: cắt, V: chọn/kéo, Delete: đánh dấu Đỏ bỏ / Xanh giữ, Ctrl+Z: undo).
  - Phím tắt do cửa sổ chính chuyển tới tab đang mở (xem MainWindow._active_bar).
  - Nút 📤 Xuất video sạch (.mp4): FFmpeg trim/atrim + concat dùng Intel QuickSync (h264_qsv), fallback libx264.
  - Quét quảng cáo và xuất video chạy ở luồng nền; đóng app thì tắt luôn ffmpeg đang chạy.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .segment_bar import SegmentBar, _fmt_time
from .ui_widgets import FlowLayout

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
) -> Path:
    """Cắt giữ các đoạn (start_sec, end_sec) rồi ghép liền mạch bằng FFmpeg (h264_qsv / fallback libx264).

    Ghi ra file tạm rồi mới đổi tên: xuất hỏng hay bị tắt giữa chừng không để lại / đè lên file _clean cũ.
    on_progress(phần trăm) được gọi từ luồng đang chạy hàm này.
    segments_sec = None: giữ cả video, tiếng chép nguyên. video_filter: áp lên hình sau khi ghép (vẽ phụ đề); đường dẫn
    trong bộ lọc nên để tương đối theo `cwd` vì ổ đĩa kiểu "G:" phải thoát ký tự rất rắc rối.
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
    a_flag = "1" if has_a else "0"
    out_pads = "[vout][aout]" if has_a else "[vout]"
    if whole:
        parts = [f"[0:v]{video_filter or 'null'}[vout]"]
        total = _probe_duration(ffprobe, src)
    else:
        if video_filter:
            out_pads = out_pads.replace("[vout]", "[vcat]")
        parts.append(f"{''.join(concat_in)}concat=n={len(segments_sec)}:v=1:a={a_flag}{out_pads}")
        if video_filter:
            parts.append(f"[vcat]{video_filter}[vout]")
        total = sum(e - s for s, e in segments_sec)
    filter_complex = ";".join(parts)
    tmp = out.with_name(out.stem + ".dang-xuat.mp4")

    def on_line(line: str):
        if on_progress is not None and line.startswith("out_time_us="):
            try:
                on_progress(min(99, int(int(line.split("=", 1)[1]) / 1e4 / max(0.1, total))))
            except ValueError:
                pass

    qsv_args = ["-c:v", "h264_qsv", "-global_quality", "23", "-preset", "veryfast", "-pix_fmt", "nv12"]
    x264_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    error = ""
    try:
        # QSV thử được khung 128×128 vẫn có thể lỗi với video thật (cỡ lẻ, driver bận) → tự làm lại bằng libx264.
        for vcodec in ([qsv_args] if qsv else []) + [x264_args]:
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
                   "-i", str(src), "-filter_complex", filter_complex, "-map", "[vout]"]
            if has_a:
                cmd += ["-map", "0:a:0", "-c:a", "copy"] if whole else ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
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
    """Tab cắt & xuất video đã quay (.mp4) với preview QMediaPlayer + SegmentBar xanh/đỏ."""

    _export_done = Signal(bool, str)
    _export_progress = Signal(int)
    _scan_done = Signal(object, object, str)      # (video đã quét, các đoạn, ghi chú)

    SEEK_SETTLE = 0.8       # sau khi tua, trình phát còn báo vị trí cũ một lúc: tin mốc vừa tua chừng này giây
    SCRUB_MS = 100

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
        self._dragging = False
        self._jobs = Jobs()

        self._export_done.connect(self._on_export_done)
        self._export_progress.connect(self._on_export_progress)
        self._scan_done.connect(self._on_scan_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        # Header + chọn file / xuất video
        top = FlowLayout(spacing=8)
        self.title_lbl = QLabel("🎬 Cắt & Xuất video đã quay")
        self.title_lbl.setStyleSheet("font-size: 20px; font-weight: 700; color: #f8fafc;")
        top.addWidget(self.title_lbl)

        grp = QFrame()
        grp.setObjectName("editorGrp")
        grp.setStyleSheet(
            "QFrame#editorGrp { background: #171c26; border: 1px solid #334155; border-radius: 10px; }"
        )
        gl = QHBoxLayout(grp)
        gl.setContentsMargins(6, 4, 6, 4)
        gl.setSpacing(6)
        grp2 = QFrame()
        grp2.setObjectName("editorGrp")
        grp2.setStyleSheet(grp.styleSheet())
        gl2 = QHBoxLayout(grp2)
        gl2.setContentsMargins(6, 4, 6, 4)
        gl2.setSpacing(6)
        self.btn_open = QPushButton("📂 Chọn video .mp4")
        self.btn_open.clicked.connect(self._pick_video)
        self.btn_ffplay = QPushButton("↗ FFplay")
        self.btn_ffplay.setToolTip("Mở cửa sổ FFplay riêng tại mốc hiện tại (dự phòng khi khung xem trước không phát được).")
        self.btn_ffplay.clicked.connect(self._open_ffplay)
        self.btn_folder = QPushButton("📁")
        self.btn_folder.setToolTip("Mở thư mục recordings")
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_scan_ad = QPushButton("🕵 Quét QC")
        self.btn_scan_ad.setToolTip("Tự phát hiện đoạn nghi quảng cáo trong video đã ghi và tô Đỏ lên timeline (Ctrl+Z hoàn tác).")
        self.btn_scan_ad.clicked.connect(self._scan_ads)
        self.btn_export = QPushButton("📤 Xuất video sạch (.mp4)")
        self.btn_export.setStyleSheet(
            "QPushButton { background: #16a34a; color: #ffffff; font-weight: 700;"
            " border: 1px solid #22c55e; border-radius: 8px; padding: 6px 14px; }"
            "QPushButton:hover { background: #15803d; }"
            "QPushButton:disabled { background: #334155; color: #94a3b8; border-color: #475569; }"
        )
        self.btn_export.clicked.connect(self._start_export)
        for w in (self.btn_open, self.btn_folder, self.btn_ffplay):
            gl.addWidget(w)
        for w in (self.btn_scan_ad, self.btn_export):
            gl2.addWidget(w)
        top.addWidget(grp)
        top.addWidget(grp2)
        root.addLayout(top)

        self.status_lbl = QLabel("Chưa chọn video. Quay xong ở Tab 1 video sẽ tự nạp vào đây, hoặc bấm 'Chọn video .mp4'.")
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        # Khung xem trước video
        self.preview_lbl = QLabel("Chưa có video")
        self.preview_lbl.setAlignment(Qt.AlignCenter)
        self.preview_lbl.setStyleSheet(
            "QLabel { background: #090c12; color: #64748b; border: 1px solid #283044;"
            " border-radius: 10px; font-size: 14px; }"
        )
        self.video_w = QVideoWidget()
        self.stage = QStackedWidget()
        self.stage.setMinimumHeight(200)
        self.stage.addWidget(self.preview_lbl)
        self.stage.addWidget(self.video_w)
        root.addWidget(self.stage, 1)

        # Thanh phát + tua
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.play_btn = QPushButton("▶")
        self.play_btn.setFixedSize(40, 40)
        self.play_btn.setStyleSheet("QPushButton { padding: 0; font-size: 16px; font-weight: bold; }")
        self.play_btn.clicked.connect(self.toggle_play)
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setStyleSheet("font-family: Consolas, monospace; color: #e2e8f0; min-width: 110px;")
        self.seek_slider = QSlider(Qt.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.seek_slider.sliderReleased.connect(self._on_seek_release)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setInterval(self.SCRUB_MS)
        self._scrub_timer.timeout.connect(lambda: self.seek(self.seek_slider.value() / 1000.0 * self._duration))
        self.mute_btn = QPushButton("🔊")
        self.mute_btn.setCheckable(True)
        self.mute_btn.setFixedSize(36, 36)
        self.mute_btn.setStyleSheet("QPushButton { padding: 0; font-size: 14px; }")
        self.mute_btn.setToolTip("Tắt / bật tiếng xem trước")
        self.mute_btn.toggled.connect(self._on_mute)
        bar.addWidget(self.play_btn)
        bar.addWidget(self.time_lbl)
        bar.addWidget(self.seek_slider, 1)
        bar.addWidget(self.mute_btn)
        root.addLayout(bar)

        # Timeline SegmentBar xanh/đỏ dùng chung chuẩn với Tab 1
        self.seg_bar = SegmentBar(
            get_ratio=lambda: (self._pos / max(1.0, self._duration)),
            get_duration=lambda: self._duration,
            on_seek=lambda r: self.seek(r * self._duration),
        )
        root.addWidget(self.seg_bar)

        hint = QLabel("Phím tắt: S = tách tại kim phát · C = cắt · V = chọn / kéo mốc · Delete = bỏ (Đỏ) / giữ (Xanh) · Ctrl+Z / Ctrl+Y = hoàn tác / làm lại · Space = phát")
        hint.setStyleSheet("color: #64748b; font-size: 11px;")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(40)
        self._play_timer.timeout.connect(self._on_play_tick)

    # ------------------------------------------------------------------ trình phát
    def _ensure_player(self) -> QMediaPlayer:
        if self._player is None:
            p = QMediaPlayer(self)
            self._devices = QMediaDevices(self)
            self._audio = QAudioOutput(QMediaDevices.defaultAudioOutput(), self)
            self._audio.setMuted(self.mute_btn.isChecked())
            self._devices.audioOutputsChanged.connect(
                lambda: self._audio.setDevice(QMediaDevices.defaultAudioOutput()))
            p.setAudioOutput(self._audio)
            p.setVideoOutput(self.video_w)
            p.durationChanged.connect(self._on_duration)
            p.mediaStatusChanged.connect(self._on_media_status)
            p.errorOccurred.connect(self._on_player_error)
            self._player = p
        return self._player

    def _on_mute(self, muted: bool):
        self.mute_btn.setText("🔇" if muted else "🔊")
        if self._audio is not None:
            self._audio.setMuted(muted)

    def _set_playing(self, on: bool):
        self._playing = on
        self.play_btn.setText("❚❚" if on else "▶")
        if on:
            self._player.play()
            self._play_timer.start()
        else:
            self._play_timer.stop()
            if self._player is not None:
                self._player.pause()

    def load_video(self, path: str | Path):
        p = Path(path)
        if not p.exists():
            self.status_lbl.setText(f"Không tìm thấy file: {p}")
            return
        player = self._ensure_player()
        self._set_playing(False)
        player.stop()
        self._video_path = p
        self._duration = 0.0
        self._pos = 0.0
        self._seek_target = None
        self.seg_bar.set_segments([])
        self.seg_bar.set_playhead(0.0)
        self._update_time_ui()
        self.status_lbl.setText(f"Đang mở: {p.name}…")
        self.stage.setCurrentWidget(self.video_w)
        player.setSource(QUrl.fromLocalFile(str(p)))
        player.pause()      # hiện khung hình đầu

    def _on_duration(self, ms: int):
        if self._video_path is None or ms <= 0:
            return
        self._duration = ms / 1000.0
        mb = self._video_path.stat().st_size / (1024 * 1024) if self._video_path.exists() else 0.0
        self.status_lbl.setText(f"Đang mở: {self._video_path.name} ({mb:.1f} MB · {_fmt_time(self._duration)})")
        self._update_time_ui()

    def _on_media_status(self, status):
        if status == QMediaPlayer.EndOfMedia and self._playing:
            self._pos = self._duration
            self._set_playing(False)
            self._update_time_ui()

    def _on_player_error(self, _err, text: str):
        self._play_timer.stop()
        self._playing = False
        self.play_btn.setText("▶")
        name = self._video_path.name if self._video_path else ""
        self.preview_lbl.setText("Không mở được video này")
        self.stage.setCurrentWidget(self.preview_lbl)
        self.status_lbl.setText(f"Không mở được {name}: {text or 'file hỏng hoặc quay dở dang'}. "
                                "Thử nút ↗ FFplay, hoặc chọn file khác.")

    def _pick_video(self):
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video .mp4 để cắt", str(self.recordings_dir),
            "Video (*.mp4 *.mkv *.mov *.webm)",
        )
        if path:
            self.load_video(path)

    def _find_saved_cues_for_video(self, video_path: Path):
        """Tìm phụ đề đã lưu trong data/projects (*.hdsplay, kể cả _autosave) khớp tên file video."""
        import json
        import re
        from types import SimpleNamespace

        proj_root = self.recordings_dir.parent / "projects"
        if not proj_root.exists():
            return None, ""
        stem = re.sub(r"_\d{8}_\d{6}(?:_dub|_clean)*$", "", video_path.stem, flags=re.I).lower()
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
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(self.recordings_dir))
        except Exception:  # noqa: BLE001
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

    def _on_seek_moved(self, value: int):
        """Đang rê thanh tua: hình chạy theo, tối đa 10 lần/giây."""
        if self._duration > 0 and not self._scrub_timer.isActive():
            self._scrub_timer.start()

    def _on_seek_release(self):
        self._dragging = False
        self._scrub_timer.stop()
        if self._duration > 0:
            self.seek((self.seek_slider.value() / 1000.0) * self._duration)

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
        """Đóng app: tắt ffmpeg đang quét / xuất, FFplay, và nhả file video."""
        self._jobs.kill_all()
        self._play_timer.stop()
        if self._ffplay_proc is not None and self._ffplay_proc.poll() is None:
            self._ffplay_proc.kill()
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())

    def _update_time_ui(self):
        self.time_lbl.setText(f"{_fmt_time(self._pos)} / {_fmt_time(self._duration)}")
        ratio = self._pos / max(1.0, self._duration) if self._duration > 0 else 0.0
        self.seg_bar.set_playhead(ratio)
        if not self._dragging:
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(int(ratio * 1000))
            self.seek_slider.blockSignals(False)

    def _start_export(self):
        if not self._video_path or self._exporting:
            return
        segs = [
            (s * self._duration, e * self._duration)
            for s, e, keep in self.seg_bar.strip.segments
            if keep and (e - s) * self._duration >= 0.1
        ]
        if not segs:
            self.status_lbl.setText("Không còn đoạn Xanh nào để xuất!")
            return
        out = self._video_path.with_name(f"{self._video_path.stem}_clean.mp4")
        self._exporting = True
        self.btn_export.setEnabled(False)
        self.btn_export.setText("⏳ Đang xuất…")
        kept_sec = sum(e - s for s, e in segs)
        self.status_lbl.setText(f"Đang cắt giữ {len(segs)} đoạn ({_fmt_time(kept_sec)}) bằng FFmpeg → {out.name}…")
        src = self._video_path

        def _worker():
            try:
                saved = export_clean_video(src, segs, out, self._ffmpeg, self._ffprobe,
                                           on_progress=self._export_progress.emit, jobs=self._jobs)
                mb = saved.stat().st_size / (1024 * 1024)
                self._export_done.emit(True, f"{saved}|{mb:.1f}")
            except Exception as exc:  # noqa: BLE001
                if not self._jobs.closed:
                    self._export_done.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_progress(self, pct: int):
        if self._exporting:
            self.btn_export.setText(f"⏳ Đang xuất {pct}%")

    def _on_export_done(self, ok: bool, payload: str):
        self._exporting = False
        self.btn_export.setEnabled(True)
        self.btn_export.setText("📤 Xuất video sạch (.mp4)")
        if ok:
            path_str, mb_str = payload.split("|", 1)
            p = Path(path_str)
            self.status_lbl.setText(f"✅ Đã xuất video sạch: {p.name} ({mb_str} MB)")
            try:
                os.startfile(str(p.parent))
            except Exception:  # noqa: BLE001
                pass
        else:
            self.status_lbl.setText(f"Lỗi xuất video: {payload}")

