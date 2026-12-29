"""Kiểm thử nhanh, không cần mạng / model / loa. Chạy:  .venv\\Scripts\\python.exe tests\\test_hdsplay.py

Dùng thư mục tạm cho cài đặt và dữ liệu, không đụng dữ liệu thật. Cần ffmpeg trong PATH.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TMP = Path(tempfile.mkdtemp(prefix="hdsplay-test-"))
os.environ.update(QT_QPA_PLATFORM="offscreen", HDSPLAY_HOME=str(TMP), APPDATA=str(TMP), LOCALAPPDATA=str(TMP))
for k in ("HDSPLAY_DATA", "LIVEDUB_DATA"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np   # noqa: E402
from PySide6.QtCore import QPointF, Qt, QEvent   # noqa: E402
from PySide6.QtGui import QMouseEvent   # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea   # noqa: E402

app = QApplication.instance() or QApplication([])
from talivedub import theme, yt_preview   # noqa: E402
from talivedub.audio_recorder import SR, AudioRecorder   # noqa: E402
from talivedub.controller import Controller   # noqa: E402
from talivedub.cue_actions import is_junk   # noqa: E402
from talivedub.cues import SKIPPED, TRANSLATED   # noqa: E402
from talivedub.screen_recorder import assemble, media_seconds   # noqa: E402
from talivedub.settings import Settings   # noqa: E402
from talivedub.video_editor_tab import Jobs, VideoEditorTab, detect_silence_ranges, export_clean_video   # noqa: E402

theme.apply(app)
Controller.warm_up_translator = lambda self: None
REAL_TRANSLATE_LOOP = Controller._translate_loop
Controller._translate_loop = lambda self, gen, cancel: None
Settings.secret = staticmethod(lambda name: "")
os.startfile = lambda *a: None


def pump(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.004)
    return until is None


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def clip(name, seconds, size="640x360", extra=()):
    p = TMP / name
    if not p.exists():
        ffmpeg("-f", "lavfi", "-i", f"testsrc=size={size}:rate=30:duration={seconds}",
               "-f", "lavfi", "-i", f"sine=440:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
               "-g", "60", "-pix_fmt", "yuv420p", "-c:a", "aac", *extra, p)
    return p


def srt(n, word="Hello"):
    t = lambda s: f"00:{s // 60:02d}:{s % 60:02d},000"   # noqa: E731
    return "\n".join(f"{i + 1}\n{t(i * 10)} --> {t(i * 10 + 8)}\n{word} line {i}\n" for i in range(n))


class PreviewTest(unittest.TestCase):
    def setUp(self):
        self.folder = TMP / "preview"
        self.folder.mkdir(exist_ok=True)
        self.w = yt_preview.YtPreview(self.folder)
        self.w.SWITCH_DELAY = 0.05
        self.w.resize(380, 260)
        self.w.show()

    def tearDown(self):
        self.w.shutdown()
        self.w.deleteLater()

    def cached(self, vid, seconds=40):
        (self.folder / f"{vid}.mp4").write_bytes(clip(f"src{seconds}.mp4", seconds).read_bytes())

    def drive(self, seconds, clock, playing=True, rate=1.0, ad=False, vid="AAAAAAAAAAA"):
        """Gọi sync() mỗi 200 ms như cửa sổ chính. Trả về độ lệch (giây) đo được ở từng nhịp."""
        drifts, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            now = clock()
            self.w.sync(vid, "", now, 40, playing, rate, ad)
            if self.w._player is not None:
                drifts.append(self.w._player.position() / 1000 - now)
            pump(0.2)
        return drifts

    def count_seeks(self):
        seeks, orig = [], self.w._seek
        self.w._seek = lambda t, m: (seeks.append(t), orig(t, m))
        return seeks

    def test_follow_play_seek_pause_rate(self):
        self.cached("AAAAAAAAAAA")
        seeks = self.count_seeks()
        t0 = time.monotonic()
        d = self.drive(4, lambda: 5 + time.monotonic() - t0)
        self.assertGreater(self.w.canvas.frames, 40, "phải có hình")
        self.assertLess(abs(d[-1]), 0.3)
        n = len(seeks)
        self.assertLessEqual(n, 3)
        t0 = time.monotonic()                        # tua tới 25 s
        d = self.drive(3, lambda: 25 + time.monotonic() - t0)
        self.assertLess(abs(d[-1]), 0.3)
        self.assertLessEqual(len(seeks) - n, 3, "không được tua đi tua lại")
        n = len(seeks)
        d = self.drive(1.5, lambda: 12.0, playing=False)   # dừng ở chỗ khác
        self.assertLess(abs(d[-1]), 0.1)
        self.assertEqual(len(seeks) - n, 1)
        t0 = time.monotonic()
        d = self.drive(4, lambda: 12 + 1.5 * (time.monotonic() - t0), rate=1.5)
        self.assertLess(abs(d[-1]), 0.4)

    def test_soft_correction_without_seek(self):
        self.cached("AAAAAAAAAAA")
        t0 = time.monotonic()
        self.drive(2.5, lambda: 5 + time.monotonic() - t0)
        seeks = self.count_seeks()
        d = self.drive(6, lambda: 5.4 + time.monotonic() - t0)   # lệch 0,4 s
        self.assertEqual(seeks, [])
        self.assertLess(abs(d[-1]), 0.2)

    def test_ad_holds_still(self):
        self.cached("AAAAAAAAAAA")
        t0 = time.monotonic()
        self.drive(2, lambda: 20 + time.monotonic() - t0)
        seeks = self.count_seeks()
        self.drive(1, lambda: 1.0, playing=False, ad=True)       # Chrome báo giờ của quảng cáo
        self.assertEqual(seeks, [])

    def test_stops_at_end(self):
        self.cached("BBBBBBBBBBB", 6)
        t0 = time.monotonic()
        self.drive(3.5, lambda: 4 + time.monotonic() - t0, vid="BBBBBBBBBBB")
        self.assertGreater(self.w._player.position(), 5000, "không được quay về đầu")

    def test_corrupt_file_refetched_once(self):
        (self.folder / "CCCCCCCCCCC.mp4").write_bytes(b"x" * 100_000)
        with mock.patch.object(yt_preview, "_ytdlp_commands", lambda: []):
            self.drive(2, lambda: 0.0, playing=False, vid="CCCCCCCCCCC")
        self.assertEqual(self.w._phase, "error")
        self.assertFalse(self.w.retry_btn.isHidden())
        self.assertFalse((self.folder / "CCCCCCCCCCC.mp4").exists())

    def fake_ytdlp(self, delay):
        src = clip("src40.mp4", 40)
        script = TMP / "fake_ytdlp.py"
        script.write_text(
            "import sys,time,shutil\n"
            "out=sys.argv[sys.argv.index('-o')+1].replace('%%','%')\n"
            "for i in range(0,101,10):\n"
            "    print(f'HDS|{i}00000|10000000|NA|2000000',flush=True); time.sleep(" + str(delay) + ")\n"
            f"shutil.copy({str(src)!r},out)\n", "utf-8")
        return mock.patch.object(yt_preview, "_ytdlp_commands", lambda: [([sys.executable, str(script)], {})])

    def test_download_progress_then_play(self):
        with self.fake_ytdlp(0.1):
            seen = []
            self.w.fetcher.progress.connect(lambda _t, pct, _s: seen.append(pct))
            t0 = time.monotonic()
            self.drive(5, lambda: 3 + time.monotonic() - t0, vid="DDDDDDDDDDD")
        self.assertGreater(len(seen), 5)
        self.assertEqual(self.w._phase, "ready")
        self.assertGreater(self.w.canvas.frames, 10)

    def test_rednote_uses_stream_from_page(self):
        calls = []

        def spy(_self, ticket, base, env, url, out, fmt):
            calls.append((url, base[1:]))
            out.write_bytes(clip("src6.mp4", 6).read_bytes())
            return ""
        media = ("https://cdn.example/v.mp4", {"Referer": "https://www.rednote.com/", "Cookie": "bimat"})
        with mock.patch.object(yt_preview, "_ytdlp_commands", lambda: [(["yt-dlp"], {})]), \
                mock.patch.object(yt_preview.PreviewFetcher, "_try", spy):
            for vid in ("xhs_1", "fb_1"):
                for _ in range(8):
                    self.w.sync(vid, f"https://site/{vid}", 0, 6, False, 1.0, False, media=media)
                    pump(0.1)
        self.assertEqual([u for u, _ in calls], ["https://cdn.example/v.mp4", "https://site/fb_1"])
        self.assertNotIn("bimat", str(calls))

    def test_fast_switching_leaves_no_process(self):
        with self.fake_ytdlp(1.0):
            procs, orig = [], subprocess.Popen

            def spy(*a, **k):
                p = orig(*a, **k)
                procs.append(p)
                return p
            with mock.patch.object(yt_preview.subprocess, "Popen", spy):
                for i in range(6):
                    self.drive(0.4, lambda: 0.0, vid=f"switch{i:05d}")
                self.w.shutdown()
                pump(2.0)
        self.assertGreater(len(procs), 2)
        self.assertTrue(all(p.poll() is not None for p in procs), "còn tiến trình yt-dlp sót lại")

    def test_muted_opens_no_audio_device(self):
        self.cached("AAAAAAAAAAA")
        self.drive(1, lambda: 0.0)
        self.assertIsNone(self.w._player.audioOutput())

    def test_url_and_cache_limit(self):
        self.assertIn("watch?v=dQw4w9WgXcQ", yt_preview.video_url("dQw4w9WgXcQ"))
        self.assertEqual(yt_preview.video_url("fb_1", "https://www.facebook.com/reel/1"), "https://www.facebook.com/reel/1")
        self.assertEqual(yt_preview.video_url("fb_1"), "")
        d = TMP / "prune"
        d.mkdir(exist_ok=True)
        for i in range(4):
            (d / f"{i}.mp4").write_bytes(b"0" * 100)
            os.utime(d / f"{i}.mp4", (i, i))
        yt_preview.prune_cache(d, keep=d / "0.mp4", limit=250)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["0.mp4", "3.mp4"])


class MainWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from talivedub.ui_main import MainWindow
        s = Settings.load()
        s.setup_prompted = True
        s.save()
        cls.w = MainWindow()
        cls.w.resize(1240, 820)
        cls.w.show()

    @classmethod
    def tearDownClass(cls):
        cls.w.close()

    def setUp(self):
        self.w.main_tabs.setCurrentIndex(0)
        self.w.cue_search.clear()
        from talivedub.settings import cache_dir
        for f in (cache_dir() / "translations").glob("*.json"):      # giờ / lời đã sửa ở test trước được nhớ trong cache
            f.unlink()
        self.w.c.store = None
        self.assertTrue(self.w.c.load_text(srt(60), "demo"))
        self.w.seg_bar.set_segments([])
        pump(0.3)

    def test_project_roundtrip(self):
        w = self.w
        w.c.edit_cue(1, "Edited", "Đã sửa")
        w.seg_bar.strip.split_at(0.5)
        w.seg_bar.strip.toggle_selected()
        w.track_panel.load_state([], [{"text": "Xin chào", "start": 0.1, "end": 0.2}])
        w.c.seek(33)
        path = str(TMP / "duan.hdsplay")
        with mock.patch("talivedub.project_actions.QFileDialog.getSaveFileName", return_value=(path, "")):
            w._save_project()
        self.assertTrue(Path(path).exists(), w.c.status)
        w.c.load_text(srt(20, "Other"), "khác")
        self.assertEqual(len(w.seg_bar.segments), 1, "vết cắt của video trước phải được xoá")
        w._open_project(path)
        pump(0.3)
        self.assertIn("Đã mở dự án", w.c.status)
        self.assertEqual((len(w.c.cues), w.c.cues[1].translation, w.c.cues[1].state), (60, "Đã sửa", TRANSLATED))
        self.assertEqual([k for *_, k in w.seg_bar.segments], [True, False])
        self.assertEqual(w.track_panel.texts[0]["text"], "Xin chào")
        self.assertAlmostEqual(w.c.clock.time(), 33, delta=0.5)
        self.assertEqual(w.cue_list.count(), 60)

    def test_cuts_keep_seconds_when_video_grows(self):
        """Facebook / RedNote / Bilibili: lời tách dần nên độ dài tăng dần, vết cắt không được trôi."""
        from talivedub.cues import Cue
        w, c = self.w, self.w.c
        d0 = c.duration
        w.seg_bar.set_segments([[0, 100 / d0, True], [100 / d0, 130 / d0, False], [130 / d0, 1, True]])
        w.track_panel.load_state([], [{"text": "x", "start": 50 / d0, "end": 60 / d0}])
        c.store.append_cues([Cue(0, 700 + i * 10, 708 + i * 10, "more", None) for i in range(50)])
        c.cues_changed.emit()
        d1 = c.duration
        self.assertGreater(d1, d0 * 1.5)
        s, e, _ = next(x for x in w.seg_bar.segments if not x[2])
        self.assertAlmostEqual(s * d1, 100, places=3)
        self.assertAlmostEqual(e * d1, 130, places=3)
        self.assertEqual(w.seg_bar.segments[-1][1:], [1.0, True])
        self.assertAlmostEqual(w.track_panel.texts[0]["start"] * d1, 50, places=3)
        w.seg_bar.set_segments([[0, .5, True], [.5, 1, False]])     # đoạn cuối Đỏ: phần mới vẫn phải Xanh
        w.seg_bar.strip.rescale(.5)
        self.assertEqual(w.seg_bar.segments, [[0, .25, True], [.25, .5, False], [.5, 1.0, True]])
        w.seg_bar.strip.rescale(3)                                  # ngắn lại
        self.assertEqual(w.seg_bar.segments, [[0, .75, True], [.75, 1.0, False]])

    def test_autosave_writes_file(self):
        self.w._autosave_project()
        self.assertTrue(list((TMP / "data" / "projects" / "_autosave").glob("*.hdsplay")))

    def test_edit_skip_junk_filter(self):
        w = self.w
        w._skip_cue(2)
        self.assertEqual(w.c.cues[2].state, SKIPPED)
        w.c.cues[3].source = "[music]"
        w._clean_junk_cues()
        self.assertEqual(w.c.cues[3].state, SKIPPED)
        pump(0.4)
        self.assertIn("(không đọc)", w.cue_list.item(2).text())
        w.cue_search.setText("line 5")
        self.assertEqual(sum(not w.cue_list.isRowHidden(i) for i in range(60)), 11)
        t = time.monotonic()
        self.assertFalse(is_junk("." * 60 + "x"))
        self.assertLess(time.monotonic() - t, 0.2)
        self.assertTrue(is_junk("[Music] um..."))
        self.assertFalse(is_junk("[Music] hello"))

    def test_late_translation_keeps_manual_edit(self):
        c = self.w.c
        c.edit_cue(5, "x", "của tôi")
        c._apply_translation_batch(c.store, c.translate_gen, [5, 6], ["của máy", "câu 6"], "k")
        self.assertEqual((c.cues[5].translation, c.cues[6].translation), ("của tôi", "câu 6"))

    def test_shortcuts_go_to_visible_tab(self):
        w = self.w
        ed = w.video_editor_tab
        w.main_tabs.setCurrentWidget(ed)
        w._sc_cut.activated.emit()
        self.assertEqual((ed.seg_bar.strip.mode, w.seg_bar.strip.mode), ("C", "V"))
        w._sc_move.activated.emit()

    def test_editor_tab_hides_sidebar(self):
        w = self.w
        w.main_tabs.setCurrentIndex(1)
        self.addCleanup(w.main_tabs.setCurrentIndex, 0)
        pump(0.1)
        self.assertFalse(w.sidebar_widget.isVisible())
        self.assertIs(w._active_command_bar(), w.edit_command_bar)
        w._focus_command()
        self.assertEqual(w.main_tabs.currentIndex(), 1)
        w.edit_command_bar._send("xuất video này")
        self.assertIn("Mở một video", w.edit_command_bar.label.text())
        w.main_tabs.setCurrentIndex(0)
        pump(0.1)
        self.assertTrue(w.sidebar_widget.isVisible())

    def test_rewind_resent_until_page_obeys(self):
        c, sent = self.w.c, []
        c.source, c.chrome_video_id = "chrome", "xhs_x"
        old = lambda: c._handle_state({"videoId": "xhs_x", "time": 9.0, "playing": False, "rate": 1.0})   # noqa: E731
        with mock.patch.object(c.bridge, "send", lambda t, f=None: sent.append((t, f))):
            old()
            c.opening_rewound, c.reopened = False, True
            self.assertTrue(c._rewind_opening(9.0))
            for _ in range(8):
                old()
                time.sleep(0.1)
            self.assertLess(c.clock.time(), 1, "tin cũ không được kéo đồng hồ về 9 s")
            self.assertGreaterEqual(sum(t == "seek" for t, _ in sent), 2)
            c._handle_state({"videoId": "xhs_x", "time": 0.0, "playing": False, "rate": 1.0})
            self.assertIsNone(c._want_time)
        c._leave_chrome()

    def test_original_volume_slider(self):
        c, sent = self.w.c, []
        c.source, c.chrome_video_id = "chrome", "vid"
        c.clock.set(5, True, 1.0)
        with mock.patch.object(c.bridge, "send", lambda t, f=None: sent.append((t, f))):
            self.w._set("duck_volume", 0.4)          # giữa hai câu: phải nghe được mức mới ngay
            self.assertIn(("duck", {"volume": 0.4}), sent)
            c._unduck(0)
            self.assertEqual(sent[-1][0], "unduck")
            self.w._set("duck_always", True)
            self.assertEqual(sent[-1][0], "duck")
            n = len(sent)
            c._speaking_changed(3)
            c._speaking_changed(None)
            pump(0.6)
            self.assertNotIn("unduck", [t for t, _ in sent[n:]], "giữ nhỏ cả giữa các câu")
            self.w._set("duck_always", False)
            self.assertEqual(sent[-1][0], "unduck")
        c._leave_chrome()

    def test_ad_time_does_not_move_clock(self):
        c = self.w.c
        c.source, c.chrome_video_id = "chrome", "vid"
        c._handle_state({"videoId": "vid", "time": 100.0, "playing": True, "rate": 1.0, "adShowing": False})
        c._handle_state({"videoId": "vid", "time": 2.0, "playing": False, "rate": 1.0, "adShowing": True})
        self.assertAlmostEqual(c.clock.time(), 100, delta=0.5)
        c._leave_chrome()

    def test_tracks_aligned_zoom_and_follow(self):
        w = self.w
        bar, tp = w.seg_bar, w.track_panel
        rows = (bar.strip, tp.cue_strip, tp.read_strip, tp.ov_strip, tp.tx_strip)
        w.main_splitter.setSizes([420, 820])
        for width in (980, 1240, 1700, 1100):
            w.resize(width, 820)
            for z in (1, 3.5, 10):
                bar.set_zoom(z)
                pump(0.05)
                self.assertEqual(len({(r.x(), r.width()) for r in rows}), 1, f"rộng {width} zoom {z}")
                self.assertAlmostEqual(bar.strip.width(), bar.scroll.viewport().width() * z, delta=1)
        for up, down in zip(rows, rows[1:]):
            self.assertEqual(up.geometry().bottom() + 1, down.y(), "các dải phải liền nhau để kim phát thành một đường")
        bar.set_playhead(0)
        bar.set_zoom(5)
        bar.set_playhead(0.19)
        self.assertEqual(bar.scroll.horizontalScrollBar().value(), 0)
        bar.set_playhead(0.21)                      # chạy khỏi khung nhìn: lật trang theo
        left = bar.scroll.horizontalScrollBar().value() / bar.strip.width()
        self.assertTrue(0.15 < left < 0.21, left)
        bar.scroll.horizontalScrollBar().setValue(bar.scroll.horizontalScrollBar().maximum())
        at = bar.scroll.horizontalScrollBar().value()
        bar.set_playhead(0.25)                      # người dùng cuộn đi chỗ khác: để yên
        self.assertEqual(bar.scroll.horizontalScrollBar().value(), at)
        bar.set_zoom(1)
        bar.fold_btn.setChecked(False)
        self.assertFalse(tp.ov_strip.isVisible())
        bar.fold_btn.setChecked(True)
        self.assertTrue(tp.ov_strip.isVisible())

    def _drag(self, strip, x1, x2, y=30, mod=Qt.NoModifier):
        def ev(kind, x):
            pos = QPointF(x, y)
            return QMouseEvent(kind, pos, strip.mapToGlobal(pos), Qt.LeftButton, Qt.LeftButton, mod)
        strip.mousePressEvent(ev(QEvent.MouseButtonPress, x1))
        if x2 != x1:
            strip.mouseMoveEvent(ev(QEvent.MouseMove, (x1 + x2) / 2))
            strip.mouseMoveEvent(ev(QEvent.MouseMove, x2))
        strip.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, x2))

    def test_snap_undo_redo_across_tracks(self):
        w = self.w
        bar, tp, st = w.seg_bar, w.track_panel, w.seg_bar.strip
        w.resize(1240, 820)
        pump(0.1)
        tp.load_state([], [])
        cues, st.get_cue_starts = st.get_cue_starts, lambda: ()
        self.addCleanup(setattr, st, "get_cue_starts", cues)
        self.addCleanup(tp.load_state, [], [])
        W = st.width()
        st.set_playhead(0.6)
        bar.set_segments([[0, .3, True], [.3, 1, True]])
        self._drag(st, .3 * W, .6 * W + 5)                         # hít vào kim phát
        self.assertAlmostEqual(st.segments[1][0], 0.6, places=6)
        self._drag(st, .6 * W, .5 * W + 5, mod=Qt.AltModifier)
        self._drag(st, .5 * W + 5, .6 * W + 5, mod=Qt.AltModifier)  # Alt: không hít
        self.assertAlmostEqual(st.segments[1][0], (.6 * W + 5) / W, places=6)
        self.assertEqual(len(st._history), 3)
        self._drag(st, .6 * W + 5, .6 * W + 5)                     # bấm mà không kéo: không thêm bước hoàn tác
        self.assertEqual(len(st._history), 3)
        dur = w.c.duration
        st.get_cue_starts = lambda: [0.2 * dur]
        bar.set_mode("C")
        self._drag(st, .2 * W + 6, .2 * W + 6)                     # cắt đúng đầu câu
        bar.set_mode("V")
        self.assertAlmostEqual(st.segments[1][0], 0.2, places=6)

        bar.set_segments([[0, .3, True], [.3, 1, True]])
        with mock.patch("talivedub.editor_tracks.QInputDialog.getMultiLineText", return_value=("Chào", True)):
            tp.add_text()
        self.assertAlmostEqual(tp.texts[0]["start"], 0.6, places=3)
        self.assertIsNone(st.selected_idx)
        self.assertIn("khối chữ", bar.info.text())
        clip = tp.texts[0]
        self._drag(tp.tx_strip, .65 * W, .35 * W + 4, y=15)        # dời cả khối, mép trái hít vào mốc cắt 0,3
        self.assertAlmostEqual(clip["start"], 0.3, places=6)
        self.assertAlmostEqual(clip["end"], 0.42, places=6)
        clip["rx"] = 0.7                                           # chỉnh vị trí trên khung quay: hoàn tác không được mất
        w._sc_del.activated.emit()
        self.assertEqual((len(tp.texts), [k for *_, k in st.segments]), (0, [True, True]))
        w._sc_undo.activated.emit()
        self.assertIs(tp.texts[0], clip)
        w._sc_undo.activated.emit()
        self.assertAlmostEqual(clip["start"], 0.6, places=3)
        self.assertEqual(clip["rx"], 0.7)
        w._sc_undo.activated.emit()
        self.assertEqual(tp.texts, [])
        for _ in range(3):
            w._sc_redo[0].activated.emit()
        self.assertEqual(tp.texts, [])
        self.assertFalse(bar.redo_btn.isEnabled())
        w._sc_undo.activated.emit()
        self.assertEqual(tp.texts, [clip])
        self.assertTrue(bar.redo_btn.isEnabled())
        st.split_at(0.8)                                           # thao tác mới thì hết đường làm lại
        self.assertFalse(bar.redo_btn.isEnabled())

        self._drag(st, .5 * W, .5 * W)
        w._sc_del.activated.emit()
        self.assertEqual([k for *_, k in st.segments], [True, False, True])
        self.assertIn("BỎ", bar.info.text())

    def test_subtitle_same_on_preview_and_recording(self):
        from PySide6.QtCore import QSize
        from talivedub.screen_recorder import RecordingBorder
        w, c = self.w, self.w.c
        c.cues[0].translation, c.cues[0].state = "Xin chào các bạn, hôm nay mình nói về nhà máy chip chạy bằng ánh sáng, và vì sao nó thay đổi cả ngành công nghệ", TRANSLATED
        c.clock.set(c.cues[0].start + 0.5, False, 1.0)
        text, at = w._current_subtitle(c.clock.time())
        self.assertTrue(text.startswith("Xin chào") and 0 < at < 0.2)
        rb = RecordingBorder()
        rb._sub_geom = (100, 100, 640, 360)
        rb.set_subtitle(text, at)
        first = rb._sub_win.shown[0]
        rb.set_subtitle(text, 1.0)
        self.assertNotEqual(rb._sub_win.shown[0], first)
        g = rb._sub_win.geometry()
        self.assertTrue(100 < g.left() and g.right() < 740 and 400 < g.top() and g.bottom() < 462, g)
        pump(0.1)
        rb.matte = "vua"
        rb.place_matte()
        rb.set_subtitle(text, at)
        a, b = (x.geometry() for x in rb._matte_wins)
        self.assertEqual((a.top(), b.bottom(), a.width()), (100, 459, 640))
        self.assertTrue(b.contains(rb._sub_win.geometry().center()), "phụ đề nằm trong viền dưới")
        rb.matte = ""
        rb.place_matte()
        self.assertFalse(any(x.isVisible() for x in rb._matte_wins))
        rb.set_subtitle("")
        self.assertFalse(rb._sub_win.isVisible())
        rb.hide()
        cv = w.preview.canvas
        with mock.patch.object(cv, "_picture_size", lambda: QSize(320, 180)):
            cv.set_subtitle(text, 0.0, "vang", 1.0)
            self.assertEqual(cv._sub_lines, first)
            cv.set_subtitle("", 0.0, "vang", 1.0)
            self.assertEqual(cv._sub_lines, ())

    def test_reading_dialog_saves_and_plays(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLineEdit
        from talivedub.audio import VoiceClip
        from talivedub.pronounce import PRON
        w, c, heard, played = self.w, self.w.c, [], []
        c.cues[0].translation, c.cues[0].state = "Tôi là James Bond", TRANSLATED

        class Synth:
            voice_key, parallel, kind = "gia", 1, "vieneu"

            def synthesize(self, text, done):
                heard.append(text)
                done(VoiceClip(np.zeros(SR // 4, dtype=np.float32)))

        def use():
            dlg = w.findChild(QDialog) if w._reading_dialog is None else w._reading_dialog
            self.assertEqual(dlg.findChild(QComboBox).currentText(), "James Bond")
            dlg.findChildren(QLineEdit)[-1].setText("dêm bon")
            next(b for b in dlg.findChildren(QPushButton) if "Nghe" in b.text()).click()
            pump(0.2)
            box = dlg.findChild(QDialogButtonBox)
            next(b for b in box.buttons() if b.text() == "Lưu").click()
        with mock.patch.object(Controller, "current_synth", property(lambda _s: Synth())), \
                mock.patch.object(c.player, "play", lambda *a, **k: played.append(a)):
            QTimer.singleShot(200, use)
            w._edit_reading(0)
        self.assertIn("dêm bon.", heard)
        self.assertEqual(len(played), 1)
        self.assertEqual(PRON.normalize_native("James Bond"), "dêm bon")
        PRON.set_reading("James Bond", "")

    def test_vietnamese_title(self):
        from talivedub.cues import CueStore, Cue
        from talivedub.settings import cache_dir
        from talivedub.translator import needs_vi_title, translate_title
        from types import SimpleNamespace
        for t, want in (("如何用AI+blender做视频？", True), ("How to edit", True), ("Cách làm video", False), ("123", False)):
            self.assertEqual(needs_vi_title(t), want, t)
        say = lambda out: SimpleNamespace(complete=lambda *a, **k: out)   # noqa: E731
        self.assertEqual(translate_title(say('Tiêu đề: "Làm video bằng AI + Blender"\n\nGhi chú…'), "x"), "Làm video bằng AI + Blender")
        for bad in ("", "如何用AI做视频", "How to edit"):
            self.assertEqual(translate_title(say(bad), "How to edit"), "", "dịch hỏng thì giữ tên gốc")

        w, c = self.w, self.w.c
        c._cancel_translation()
        st, st.title, c.title = c.store, "如何用AI做视频", "如何用AI做视频"
        for q in c.cues:
            q.translation, q.state = "a", TRANSLATED
        with mock.patch.object(c, "_make_translator", lambda _c: say("Cách làm video bằng AI")), \
                mock.patch.object(Controller, "_translate_loop", REAL_TRANSLATE_LOOP):
            c.start_translation()
            self.assertTrue(pump(5, lambda: c.title_vi))
        pump(0.1)
        self.assertEqual((w.video_title.text(), w.video_title_vi.text()), ("如何用AI做视频", "Cách làm video bằng AI"))
        self.assertTrue(w.video_title_vi.isVisible())
        self.assertEqual(c.title, "如何用AI做视频", "tên gốc giữ nguyên")
        with mock.patch("talivedub.ui_main.QInputDialog.getText", return_value=("Tên tôi đặt", True)):
            w._edit_title()
        self.assertEqual((w.video_title.text(), w.video_title_vi.text()), ("如何用AI做视频", "Tên tôi đặt"))
        again = CueStore(st.video_id, st.title, [Cue(q.id, q.start, q.end, q.source) for q in c.cues])
        again.load_cache(cache_dir(), c.s.cache_model_key)
        self.assertEqual(again.title_vi, "Tên tôi đặt")
        c.retranslate()
        c._cancel_translation()
        self.assertEqual(c.title_vi, "Tên tôi đặt", "Dịch lại không đổi tên tự đặt")

    def _command(self, reply, text="lệnh"):
        """Gửi một lệnh, model giả trả về `reply`."""
        from types import SimpleNamespace
        w = self.w
        said = reply if callable(reply) else lambda *_a: json.dumps(reply)
        with mock.patch.object(w.c, "_make_translator", lambda _c: SimpleNamespace(complete=lambda *a, **k: said(*a))):
            w.command_bar.edit.setText(text)
            w.command_bar._enter()
            self.assertTrue(pump(8, lambda: "⏳" not in w.command_bar.label.text()))
        return w.command_bar.label.text()

    def test_command_bar(self):
        w, c, cs, _X = self._speech_track()
        bar = w.command_bar
        self.addCleanup(bar._clear)
        for q in c.cues[:3]:
            q.translation = "Gặp Thiên Phong ở đây"
        c.cues[1].say = "gặp thiên phong ở đây"
        told = self._command({"do": "replace", "find": "thiên phong", "to": "Nhất Tuyến Thiên"})
        self.assertIn("trong 3 câu", told)
        self.assertEqual(c.cues[0].translation, "Gặp Thiên Phong ở đây", "chưa duyệt thì chưa đổi gì")
        bar._enter()                                              # Enter lần hai = Làm
        self.assertEqual([q.translation for q in c.cues[:3]], ["Gặp Nhất Tuyến Thiên ở đây"] * 3)
        self.assertEqual(c.cues[1].say, "")
        w._sc_undo.activated.emit()
        self.assertEqual((c.cues[2].translation, c.cues[1].say), ("Gặp Thiên Phong ở đây", "gặp thiên phong ở đây"))

        before = [q.start for q in c.cues]
        self.assertIn("50 câu từ 1:40,0 trễ 0,5 giây", self._command({"do": "shift", "from": "phút 1 giây 40", "by": 0.5}))
        bar._apply()
        self.assertEqual([q.start - s for q, s in zip(c.cues, before)], [0] * 10 + [0.5] * 50)
        w._sc_undo.activated.emit()
        self.assertEqual([q.start for q in c.cues], before)
        self.assertIn("không dời sớm hơn", self._command({"do": "shift", "from": "all", "by": -1}))
        self.assertIn("Chưa chọn câu", self._command({"do": "shift", "from": "selected", "by": 1}))

        self._command({"do": "cut", "start": "1:30", "end": "2:05"})
        bar.dismiss()
        self.assertEqual(len(w.seg_bar.segments), 1, "bấm Bỏ thì không làm")
        self._command({"do": "cut", "start": "1:30", "end": "2:05"})
        bar.ok_btn.click()
        red = [(s * c.duration, e * c.duration) for s, e, k in w.seg_bar.segments if not k]
        self.assertAlmostEqual(red[0][0], 90, places=2)
        self.assertAlmostEqual(red[0][1], 125, places=2)
        w._sc_undo.activated.emit()

        c.cues[20].translation = "Đây là nhà máy chip"
        self.assertIn("câu #21", self._command({"do": "find", "text": "nha may"}))
        self.assertIs(cs.current(), c.cues[20])
        self.assertAlmostEqual(c.clock.time(), 200, delta=0.5)
        self._command({"do": "matte", "size": "medium"})
        bar._apply()
        self.assertEqual(c.s.matte, "vua")
        w.matte.box.setCurrentIndex(0)
        self._command({"do": "volume", "what": "original", "percent": 10})
        bar._apply()
        self.assertAlmostEqual(c.s.duck_volume, 0.1)
        for bad in ({"do": "unknown"}, {"do": "shift", "from": None, "by": 0.5}, {"do": "plan"}, {"do": "_live"}, {"do": "cut", "start": "abc", "end": 5}, {}, {"do": "sub", "style": "xyz"}):
            self.assertTrue(self._command(bad).startswith("⚠"), bad)
        self.assertIsNone(bar.plan)

    def test_command_presses_app_buttons(self):
        w, c, _cs, _X = self._speech_track()
        self.addCleanup(w.command_bar._clear)
        from talivedub.commands import Commands
        for name, (text, attr) in Commands._BUTTONS.items():
            b = getattr(w, attr)
            was = b.isEnabled()
            b.setEnabled(True)
            with mock.patch.object(b, "click") as click:
                self.assertIn(text, self._command({"do": "button", "name": name}))
                click.assert_not_called()                          # phải duyệt trước
                w.command_bar._apply()
                click.assert_called_once()
            b.setEnabled(was)
        with mock.patch.object(w, "_toggle_dub_export") as export:
            self._command({"do": "export"})
            w.command_bar._apply()
        export.assert_called_once()
        self.assertTrue(self._command({"do": "button", "name": "xyz"}).startswith("⚠"))

    def test_matte_top_bottom_separately(self):
        from PySide6.QtCore import QSize
        w, c, _cs, _X = self._speech_track()
        cv = w.preview.canvas
        self.addCleanup(w.command_bar._clear)
        self.addCleanup(w.matte.set, "")
        w.matte.set("")
        size = QSize(cv.width(), cv.height())
        with mock.patch.object(cv, "_picture_size", lambda: size):
            def drag(y1, y2):
                def ev(kind, y):
                    pos = QPointF(cv.width() / 2, y)
                    return QMouseEvent(kind, pos, cv.mapToGlobal(pos), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
                cv.mousePressEvent(ev(QEvent.MouseButtonPress, y1))
                cv.mouseMoveEvent(ev(QEvent.MouseMove, y2))
                pump(0.3)                              # đồng hồ giao diện chạy giữa chừng không được giật viền về chỗ cũ
                cv.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, y2))
                pump(0.3)
            h = cv.height()
            drag(h - 2, h * 0.8)                        # chỉ viền dưới
            top, bottom = w.matte.parts()
            self.assertEqual(top, 0)
            self.assertAlmostEqual(bottom, 0.2, delta=0.02)
            self.assertEqual([s.value() for s in w.matte.sliders], [0, round(bottom * 100)])
            self.assertEqual(w.matte.box.currentData(), "t:")
            self.assertTrue(w.matte.group.isVisible())
            drag(2, h * 0.1)                            # thêm viền trên, viền dưới giữ nguyên
            self.assertAlmostEqual(w.matte.parts()[0], 0.1, delta=0.02)
            self.assertAlmostEqual(w.matte.parts()[1], bottom, delta=0.02)
            drag(h * 0.5, h * 0.3)                      # bấm giữa hình: không đổi gì
            self.assertAlmostEqual(w.matte.parts()[0], 0.1, delta=0.02)
            drag(h * w.matte.parts()[0], 0)            # kéo sát mép = bỏ viền trên
            self.assertEqual(w.matte.parts()[0], 0)
            w.matte.sliders[0].setValue(8)
            self.assertAlmostEqual(w.matte.parts()[0], 0.08, delta=0.005)
            w.matte.box.setCurrentIndex(w.matte.box.findData("vua"))
            self.assertEqual(c.s.matte, "vua")
            self.assertEqual(w.matte.sliders[0].value(), w.matte.sliders[1].value())
            w.matte.box.setCurrentIndex(0)
            pump(0.05)
            self.assertFalse(w.matte.group.isVisible())
            self.assertIn("trên 0%, dưới 15%", self._command({"do": "matte", "where": "bottom", "percent": 15}))
            w.command_bar._apply()
            self.assertEqual(c.s.matte, "t:0:15")
            self._command({"do": "matte", "size": "none"})
            w.command_bar._apply()
            self.assertEqual(c.s.matte, "")

    def test_mic_button(self):
        from talivedub import voice_input
        w, c, _cs, _X = self._speech_track()
        bar = w.command_bar
        self.addCleanup(bar._clear)
        c.cues[0].translation = "Gặp Thiên Phong"
        audio, spoken = np.zeros(1600, np.float32), []

        def say(text, reply=None):
            from types import SimpleNamespace
            model = SimpleNamespace(complete=lambda *a, **k: spoken.append(a[1]) or json.dumps(reply))
            with mock.patch.object(voice_input, "model_dir", lambda _r: TMP), \
                    mock.patch.object(voice_input.Listener, "_record", staticmethod(lambda _s: (audio, 16000, True))), \
                    mock.patch.object(voice_input.Listener, "_transcribe", lambda *_a: text), \
                    mock.patch.object(c, "_make_translator", lambda _c: model):
                bar.mic_btn.click()
                self.assertTrue(pump(5, lambda: not bar.listener.recording))
                pump(0.4)
        c.clock.play()
        say("đổi thiên phong thành nhất tuyến thiên", {"do": "replace", "find": "thiên phong", "to": "nhất tuyến thiên"})
        self.assertTrue(c.clock.playing, "nghe xong phát tiếp như cũ")
        c.clock.pause()
        self.assertEqual((bar.edit.text(), spoken), ("đổi thiên phong thành nhất tuyến thiên",) * 1 + (["đổi thiên phong thành nhất tuyến thiên"],))
        self.assertEqual(c.cues[0].translation, "Gặp Thiên Phong")
        say("làm đi")                                              # duyệt bằng giọng, không hỏi model
        self.assertEqual((c.cues[0].translation, len(spoken)), ("Gặp Nhất Tuyến Thiên", 1))
        say("hoàn tác", {"do": "undo"})
        self.assertEqual(c.cues[0].translation, "Gặp Thiên Phong")

        with mock.patch.object(voice_input, "model_dir", lambda _r: None), mock.patch("talivedub.ui_main.ask", return_value=False) as asked:
            bar.mic_btn.click()
        asked.assert_called_once()
        self.assertFalse(bar.listener.recording)

    def test_speech_end_detection(self):
        from talivedub.voice_input import SpeechEnd
        rng = np.random.default_rng(1)
        for noise in (0.0005, 0.004):
            end, t = SpeechEnd(), 0.0
            stop = None
            for k in range(200):
                t = k * 0.05
                loud = 0.08 if 0.6 <= t < 2.4 and not 1.4 <= t < 1.9 else 0.0        # nghỉ nửa giây giữa câu
                if end.feed(rng.normal(0, noise + loud, 800).astype(np.float32), 0.05):
                    stop = t
                    break
            self.assertTrue(end.heard)
            self.assertAlmostEqual(stop, 2.4 + 1.1, delta=0.2)
        end = SpeechEnd()
        n = next(k for k in range(400) if end.feed(rng.normal(0, 0.001, 800).astype(np.float32), 0.05))
        self.assertFalse(end.heard)
        self.assertAlmostEqual(n * 0.05, 6, delta=0.2)

    def test_editor_shown_before_any_video(self):
        from talivedub.ui_main import MainWindow
        w = MainWindow()
        try:
            w.show()
            pump(0.4)
            self.assertTrue(w.loaded_box.isVisible() and w.left_transport.isVisible() and w.empty_hint.isVisible())
            self.assertFalse(w.srt_box.isVisible())
            self.assertFalse(w.seg_bar.isEnabled() or w.dub_export_btn.isEnabled())
            w.paste_btn.click()
            pump(0.3)
            self.assertTrue(w.srt_box.isVisible() and w.paste_back_btn.isVisible())
            w.paste_back_btn.click()
            pump(0.3)
            self.assertTrue(w.loaded_box.isVisible())
            w.c.load_text(srt(5), "x")
            pump(0.4)
            self.assertTrue(w.seg_bar.isEnabled() and w.command_bar.isEnabled())
            self.assertFalse(w.empty_hint.isVisible())
        finally:
            w.close()

    def test_command_times(self):
        from talivedub.commands import Refuse, seconds
        for v, want in ((90, 90), ("1:30", 90), ("1:02:03", 3723), ("phút 2", 120), ("phút thứ 5", 300), ("phút 1 giây 40", 100),
                        ("1 phút 40 giây", 100), ("45 giây", 45), ("0,5", 0.5), ("2 giờ", 7200)):
            self.assertEqual(seconds(v), want, v)
        for v in ("abc", "", None):
            self.assertRaises(Refuse, seconds, v)

    def test_command_shorten_and_silence(self):
        w, c, _cs, _X = self._speech_track()
        self.addCleanup(w.command_bar._clear)
        c.clips.clear()
        long = " ".join(["từ"] * 80)
        c.cues[4].translation = c.cues[6].translation = long
        reply = lambda system, *_a: '{"do":"shorten"}' if "JSON" in system else "ngắn thôi nhé"   # noqa: E731
        self.assertIn("Rút gọn 2 câu", self._command(reply))

        def keep_first(rows):
            rows.pop()
            return True
        with mock.patch.object(w.command_bar, "_review", keep_first):
            w.command_bar._apply()
        self.assertEqual((c.cues[4].translation, c.cues[6].translation), ("ngắn thôi nhé", long))

        self.assertIn("Chưa có bản xem trước", self._command({"do": "cut_silence"}))
        with mock.patch.object(w.preview, "cached_file", lambda _v: Path("x.mp4")), \
                mock.patch("talivedub.video_editor_tab.detect_silence_ranges", return_value=[(6.0, 12.0), (18.2, 19.9)]):
            self._command({"do": "cut_silence", "min": 1})
        w.command_bar._apply()
        red = [(round(s * c.duration, 2), round(e * c.duration, 2)) for s, e, k in w.seg_bar.segments if not k]
        self.assertEqual(red, [(8.15, 9.85), (18.35, 19.75)], "không được cắt vào chỗ giọng Việt đang đọc")

    def test_paste_panel_can_be_closed(self):
        from PySide6.QtTest import QTest
        w = self.w
        w.activateWindow()
        w.seg_bar.strip.split_at(0.5)
        for leave in (lambda: w.paste_back_btn.click(), lambda: QTest.keyClick(w.srt_text, Qt.Key_Escape)):
            w.paste_btn.click()
            pump(0.4)
            self.assertTrue(w.paste_back_btn.isVisible() and not w.loaded_box.isVisible())
            leave()
            pump(0.4)
            self.assertTrue(w.loaded_box.isVisible() and not w.srt_box.isVisible())
            self.assertEqual((w.cue_list.count(), len(w.seg_bar.segments)), (60, 2), "quay lại không được mất gì")

    def _speech_track(self):
        """Mười câu đã dịch, mỗi câu 8 s cách nhau 10 s; phóng to để kéo được."""
        w, c = self.w, self.w.c
        for q in c.cues:
            q.translation, q.state = f"Đây là lời của câu số {q.source.split()[-1]}", TRANSLATED
        c.is_translating = False
        c._cancel_translation()
        w.resize(1240, 820)
        w.seg_bar.snap_btn.setChecked(False)
        self.addCleanup(w.seg_bar.snap_btn.setChecked, True)
        w.seg_bar.set_zoom(4)
        self.addCleanup(w.seg_bar.set_zoom, 1)
        pump(0.1)
        cs = w.track_panel.cue_strip
        return w, c, cs, lambda t: t / c.duration * cs.width()

    def test_waiting_for_translation_does_not_autoplay_next_video(self):
        w, c = self.w, self.w.c
        w._hold_not_ready, w._hold_store = True, c.store
        c.load_text(srt(5, "Another"), "video khác")
        pump(0.5)
        self.assertFalse(c.clock.playing)

    def test_read_track_changes_voice_not_subtitle(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QCheckBox, QDialogButtonBox, QPlainTextEdit
        from talivedub.cues import CueStore, Cue
        from talivedub.pronounce import PRON
        from talivedub.settings import cache_dir
        w, c, cs, X = self._speech_track()
        rs, q, other = w.track_panel.read_strip, c.cues[1], c.cues[5]
        q.translation, other.translation = "Tôi là James Bond đây", "James Bond lại tới"
        self.addCleanup(PRON.set_reading, "James Bond", "")

        class Synth:
            voice_key, parallel, kind = "gia", 1, "vieneu"

            def synthesize(self, text, done):
                pass

        def use():
            dlg = next(d for d in w.findChildren(QDialog) if d.isVisible())
            box, keep = dlg.findChild(QPlainTextEdit), dlg.findChild(QCheckBox)
            self.assertEqual(box.toPlainText(), "Tôi là James Bond đây")
            self.assertFalse(keep.isVisible())
            box.setPlainText("Tui là dêm bon đây")
            self.assertTrue(keep.isVisible())
            self.assertIn("James Bond → dêm bon", keep.text())
            self.assertNotIn("Tui", keep.text(), "đổi chữ Việt thì chỉ riêng câu này")
            next(b for b in dlg.findChild(QDialogButtonBox).buttons() if b.text() == "Lưu").click()
        from PySide6.QtWidgets import QDialog
        with mock.patch.object(Controller, "current_synth", property(lambda _s: Synth())):
            QTimer.singleShot(200, use)
            pos = QPointF(X(q.start + 4), 14)
            rs.mouseDoubleClickEvent(QMouseEvent(QEvent.MouseButtonDblClick, pos, rs.mapToGlobal(pos), Qt.LeftButton,
                                                 Qt.LeftButton, Qt.NoModifier))
            self.assertEqual((q.translation, q.say), ("Tôi là James Bond đây", "Tui là dêm bon đây"))
            self.assertEqual(c.speech_text(q), "Tui là dêm bon đây")
            self.assertEqual(w._current_subtitle(q.start + 1)[0] if not c.clock.playing else q.translation, q.translation)
            self.assertNotIn("dêm", c.store.export_srt(), "phụ đề xuất ra không được dính cách đọc")
            self.assertEqual((other.say, c.spoken_text(other)), ("", "dêm bon lại tới"), "nhớ cho mọi câu")
            fresh = CueStore(c.store.video_id, "t", [Cue(i, i * 10, i * 10 + 8, x.source) for i, x in enumerate(c.cues)])
            fresh.load_cache(cache_dir(), c.s.cache_model_key)
            self.assertEqual(fresh.cues[1].say, q.say)
            w._sc_undo.activated.emit()
            self.assertEqual(q.say, "")
            w._sc_redo[0].activated.emit()
            self.assertEqual(q.say, "Tui là dêm bon đây")
            c.edit_cue(q.id, q.source, "Lời khác")
            self.assertEqual(q.say, "", "sửa phụ đề thì cách đọc cũ không còn khớp")
            rs.grab()

    def test_edit_reading_inside_list(self):
        from PySide6.QtTest import QTest
        from talivedub.pronounce import PRON
        w, c, _cs, _X = self._speech_track()
        q = c.cues[2]
        q.translation = "Gặp James Bond rồi"
        self.addCleanup(PRON.set_reading, "James Bond", "")
        w.activateWindow()
        w._cues_dirty = True
        pump(0.4)
        w._show_cue_row(2)
        self.assertEqual(w.cue_list.item(2).text().count("\n"), 2)
        self.assertIn("🗣", w.cue_list.item(2).text())
        for keep in (False, True):
            at = w.cue_list.viewport().mapToGlobal(w._say_rect(2).center())
            with mock.patch("talivedub.cue_actions.QCursor.pos", return_value=at), mock.patch.object(w, "_edit_cue") as dialog:
                w._cue_double_clicked(2)
            dialog.assert_not_called()
            box = w._say_edit[0]
            self.assertTrue(w._say_rect(2).contains(box.geometry()))
            box.selectAll()
            QTest.keyClicks(box, "Gap dem bon roi")             # có cả phím S, C, V: không được cắt timeline
            QTest.keyClick(box, Qt.Key_Return if keep else Qt.Key_Escape)
            self.assertIsNone(w._say_edit)
            self.assertEqual(q.say, "Gap dem bon roi" if keep else "")
        self.assertEqual((q.translation, len(w.seg_bar.segments)), ("Gặp James Bond rồi", 1))
        pump(0.4)
        self.assertIn("🗣 Gap dem bon roi", w.cue_list.item(2).text())
        top = w.cue_list.viewport().mapToGlobal(w.cue_list.visualItemRect(w.cue_list.item(2)).topLeft())
        with mock.patch("talivedub.cue_actions.QCursor.pos", return_value=top), mock.patch.object(w, "_edit_cue") as dialog:
            w._cue_double_clicked(2)                            # bấm đúp dòng trên: sửa phụ đề như cũ
        dialog.assert_called_once_with(2)

    def test_move_cue_reorders_everything(self):
        from talivedub.cues import CueStore, Cue
        w, c, cs, X = self._speech_track()
        a, b, d = c.cues[1], c.cues[2], c.cues[3]
        dur = c.duration
        c.clips.clear()
        c.clips.update({1: ("k1", "giọng 1"), 2: ("k2", "giọng 2"), 3: ("k3", "giọng 3")})
        c.scheduler.next_index = 0
        with mock.patch.object(c, "prefetch"):
            self._drag(cs, X(a.start + 3), X(a.start + 3 + 25), y=15)          # câu 1 (10 s) → 35 s, sau câu 3
            self.assertAlmostEqual(a.start, 35, delta=0.3)
            self.assertAlmostEqual(a.duration, 8, places=3)
            self.assertEqual([q.id for q in c.cues], list(range(60)))
            self.assertEqual((b.id, d.id, a.id), (1, 2, 3))
            self.assertEqual([c.clips[k][1] for k in (1, 2, 3)], ["giọng 2", "giọng 3", "giọng 1"], "giọng phải đi theo câu")
            self.assertIn("câu #4", w.seg_bar.info.text())
            pump(0.4)
            self.assertIn("⏱", w.cue_list.item(3).text())
            self.assertEqual(c.duration, dur)
            fresh = CueStore(c.store.video_id, "t", [Cue(i, i * 10, i * 10 + 8, f"Hello line {i}") for i in range(60)])
            if fresh.cues[1].source == a.source:                             # mở lại video: giờ đã dời vẫn còn
                from talivedub.settings import cache_dir
                self.assertGreater(fresh.load_cache(cache_dir(), c.s.cache_model_key), 0)
                self.assertEqual(fresh.cues[3].source, a.source)
                self.assertAlmostEqual(fresh.cues[3].start, a.start, places=3)
            w._sc_undo.activated.emit()
            self.assertEqual((a.id, a.start, a.orig), (1, 10, None))
            self.assertEqual(c.clips[1][1], "giọng 1")
            w._sc_redo[0].activated.emit()
            self.assertEqual(a.id, 3)
            w._sc_undo.activated.emit()
            starts = [q.start for q in c.cues]
            self._drag(cs, X(b.start + 3), X(b.start + 5), y=15, mod=Qt.ShiftModifier)   # Shift: dời cả phía sau
            moved = [q.start - s for q, s in zip(c.cues, starts)]
            self.assertEqual(moved[:2], [0, 0])
            self.assertAlmostEqual(min(moved[2:]), max(moved[2:]), places=6)
            self.assertAlmostEqual(moved[2], 2, delta=0.3)

    def test_trim_split_add_drop_cue(self):
        from talivedub.scheduler import voice_slot
        w, c, cs, X = self._speech_track()
        n, q = len(c.cues), c.cues[4]
        with mock.patch.object(c, "prefetch"):
            self._drag(cs, X(48) - 1, X(44), y=15)
            self.assertAlmostEqual(q.end, 44, delta=0.3)
            self.assertTrue(q.fit)
            self.assertLess(voice_slot(q, 50)[0], 4.1, "kéo ngắn thì giọng phải vừa khối")
            words = q.translation
            c.clock.seek(42)
            pump(0.3)
            w._sc_split.activated.emit()
            self.assertEqual((len(c.cues), len(w.seg_bar.segments)), (n + 1, 1), "đang chọn câu: S tách câu, không cắt video")
            self.assertEqual(f"{c.cues[4].translation} {c.cues[5].translation}", words)
            self.assertAlmostEqual(c.cues[5].start, 42, delta=0.2)
            self.assertEqual(c.cues[5].source, q.source, "nửa sau vẫn thấy chữ gốc")
            w._sc_undo.activated.emit()
            self.assertEqual((len(c.cues), q.translation), (n, words))

            with mock.patch("talivedub.editor_tracks.QInputDialog.getMultiLineText", return_value=("Câu tôi viết", True)):
                w.track_panel.add_cue()
            mine = cs.current()
            self.assertEqual((mine.translation, len(c.cues)), ("Câu tôi viết", n + 1))
            self.assertAlmostEqual(mine.start, 42, delta=0.2)
            pump(0.4)
            self.assertIn("câu thêm tay", w.cue_list.item(mine.id).text())
            self.assertEqual(w.cue_list.count(), n + 1)
            path = str(TMP / "loi.hdsplay")
            with mock.patch("talivedub.project_actions.QFileDialog.getSaveFileName", return_value=(path, "")):
                w._save_project()
            c.retranslate()
            c._cancel_translation()
            self.assertEqual((mine.translation, c.cues[0].translation), ("Câu tôi viết", None), "Dịch lại không xoá câu tự viết")
            w._open_project(path)
            c._cancel_translation()
            self.assertEqual([x.translation for x in c.cues if x.added], ["Câu tôi viết"])
            self.assertTrue(next(x for x in c.cues if x.start == 40).fit)

            q = c.cues[7]
            w.track_panel.select_cue(q)
            w._sc_del.activated.emit()
            self.assertEqual((q.state, q.dropped), (SKIPPED, True))
            w._sc_undo.activated.emit()
            self.assertEqual((q.state, q.dropped), (TRANSLATED, False))

    def test_cue_moves_while_speaking_and_synthesizing(self):
        from talivedub.audio import VoiceClip
        w, c, cs, X = self._speech_track()
        waiting = []

        class Synth:
            voice_key, parallel = "gia", 1

            def synthesize(self, text, done):
                waiting.append((text, done))
        with mock.patch.object(Controller, "current_synth", property(lambda _s: Synth())):
            c.clips.clear()
            c.synth_busy.clear()
            c.synth_failures.clear()      # máy chạy test không có bộ giọng thật
            c.clock.set(9, False, 1.0)
            c.scheduler.resync()
            c.prefetch()
            q = c.cues[1]
            self.assertIn(q.translation, waiting[0][0])
            c.retime_cues([(q, 65, 70)])                 # dời câu trong lúc giọng của nó đang được tạo
            self.assertEqual(q.id, 6)
            waiting[0][1](VoiceClip(np.zeros(SR, dtype=np.float32)))
            pump(0.2)
            self.assertIsNotNone(c.valid_clip(6), "giọng về phải gắn đúng câu đã dời")
            self.assertIsNone(c.valid_clip(1))
            s = c.scheduler
            s._set_speaking(6)
            c.retime_cues([(c.cues[0], 200, 205)])       # câu khác chen: câu đang đọc vẫn là câu đó
            self.assertIs(c.cues[s.speaking], q)
            self.assertIs(c.cues[c.speaking_index], q)
            s._set_speaking(None)
        c.clips.clear()
        c.synth_busy.clear()

    def test_keyboard_shortcuts_real_keys(self):
        from PySide6.QtTest import QTest
        w = self.w
        w.activateWindow()
        w.seg_bar.set_segments([])
        w.c.seek(w.c.duration / 2)
        pump(0.3)
        w.cue_search.setFocus()
        QTest.keyClicks(w.cue_search, "sach")
        self.assertEqual((w.cue_search.text(), len(w.seg_bar.segments)), ("sach", 1), "đang gõ chữ thì S không được cắt")
        w.cue_search.clear()
        w.cue_list.setFocus()
        QTest.keyClick(w.cue_list, Qt.Key_S)
        self.assertEqual(len(w.seg_bar.segments), 2)
        QTest.keyClick(w.cue_list, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(len(w.seg_bar.segments), 1)
        QTest.keyClick(w.cue_list, Qt.Key_Y, Qt.ControlModifier)
        self.assertEqual(len(w.seg_bar.segments), 2)
        with mock.patch.object(w, "_save_project") as save, mock.patch.object(w, "_open_project") as opened:
            QTest.keyClick(w.cue_list, Qt.Key_S, Qt.ControlModifier)
            QTest.keyClick(w.cue_list, Qt.Key_O, Qt.ControlModifier)
        self.assertEqual((save.call_count, opened.call_count), (1, 1))

    def test_no_button_clipped_when_narrow(self):
        w = self.w
        for tab in (0, 1):
            w.main_tabs.setCurrentIndex(tab)
            for width, height in ((980, 640), (980, 820), (1240, 820), (1920, 1000)):
                w.resize(width, height)
                pump(0.15)
                page = w.main_tabs.currentWidget()
                inner = page.widget() if tab == 0 else page
                self.assertLessEqual(inner.minimumSizeHint().width(), page.width(), f"tab {tab} rộng {width}")
                if tab == 0:      # các hàng không được đè lên nhau
                    lay = w.loaded_box.layout()
                    rects = [lay.itemAt(i).geometry() for i in range(lay.count())]
                    for up, down in zip(rects, rects[1:]):
                        self.assertLess(up.bottom(), down.top(), f"{width}×{height}")
                for b in page.findChildren(QPushButton):
                    if b.isVisible():
                        right = b.mapTo(page, b.rect().topRight()).x()
                        self.assertLess(right, page.width(), f"{b.text()} bị che (rộng {width})")
                        self.assertGreaterEqual(b.width(), b.minimumSizeHint().width() if b.maximumWidth() > 1000 else 0, b.text())

    def test_two_transport_bars_stay_in_step(self):
        from PySide6.QtTest import QTest
        w = self.w
        w.resize(1240, 820)
        pump(0.3)
        right, left = w.transports
        self.assertIs(left, w.left_transport)
        video = w.preview
        self.assertTrue(w.sidebar_widget.isAncestorOf(left) and w.loaded_box.isAncestorOf(right))
        self.assertTrue(left.isVisible() and right.isVisible())
        self.assertGreaterEqual(left.mapTo(w, left.rect().topLeft()).y(), video.mapTo(w, video.rect().bottomLeft()).y())
        for width in (980, 1240, 1920):             # nút Phát nằm chính giữa, không đè chữ / nút hai bên
            w.resize(width, 820)
            w.main_splitter.setSizes([width // 3, width - width // 3])
            pump(0.2)
            left.show_state(3600, 7322, False, 1.0)
            left.layout().activate()
            self.assertAlmostEqual(left.play_btn.geometry().center().x(), left.width() / 2, delta=2)
            self.assertLess(left.time_label.geometry().right(), left.prev_btn.x())
            self.assertGreaterEqual(left.time_label.width(), left.time_label.sizeHint().width())
            self.assertLess(left.next_btn.geometry().right(), left.undo_btn.x())
        w.resize(1240, 820)
        w.main_splitter.setSizes([420, 820])
        pump(0.3)
        for bar in w.transports:
            for b in (bar.undo_btn, bar.prev_btn, bar.play_btn, bar.next_btn, bar.time_label, bar.slider, bar.rate):
                self.assertLessEqual(b.geometry().right(), bar.width())
        for bar, x in ((left, 0.5), (right, 0.25)):         # bấm giữa thanh là nhảy tới đó
            s = bar.slider
            QTest.mouseClick(s, Qt.LeftButton, pos=s.rect().topLeft() + (s.rect().bottomRight() - s.rect().topLeft()) * x)
            self.assertAlmostEqual(w.c.clock.time() / w.c.duration, x, delta=0.05)
            pump(0.3)
            self.assertEqual(left.slider.value(), right.slider.value())
        inner = w.sidebar_widget.findChild(QScrollArea)
        self.assertLessEqual(inner.widget().width(), inner.viewport().width(), "cột trái bị cắt mép phải")
        self.assertGreaterEqual(left.time_label.width(), left.time_label.sizeHint().width())
        played = []
        left.play.connect(lambda: played.append("trái"))
        right.play.connect(lambda: played.append("phải"))
        QTest.mouseClick(left.play_btn, Qt.LeftButton)
        QTest.mouseClick(right.play_btn, Qt.LeftButton)
        self.assertEqual(played, ["trái", "phải"])
        for bar in w.transports:
            bar.show_state(10, 100, True, 1.0)
            self.assertEqual(bar.play_btn.text(), "❚❚")
        left.rate.setCurrentIndex(3)
        left.rate.activated.emit(3)
        pump(0.3)
        self.assertEqual(right.rate.currentData(), 1.5)
        w.c.set_rate(1.0)

    def test_scrub_throttled_and_cut_precision(self):
        from talivedub.segment_bar import SegmentBar
        seeks = []
        bar = SegmentBar(get_duration=lambda: 7200.0, on_seek=seeks.append)
        bar.resize(1000, 60)
        bar.show()
        pump(0.05)
        st = bar.strip

        def ev(kind, x):
            pos = QPointF(x, 5)
            btn = Qt.LeftButton
            return QMouseEvent(kind, pos, st.mapToGlobal(pos), btn, btn, Qt.NoModifier)
        st.mousePressEvent(ev(QEvent.MouseButtonPress, 10))
        for x in range(11, 211):
            st.mouseMoveEvent(ev(QEvent.MouseMove, x))
        st.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, 210))
        self.assertLess(len(seeks), 10)
        self.assertAlmostEqual(seeks[-1], 210 / st.width(), delta=0.002)
        st.split_at(0.0)
        self.assertEqual((len(st.segments), st._history), (1, []), "kim ở đầu video: không tách")
        st.split_at(100 / 7200)
        st.split_at(103 / 7200)
        self.assertEqual(len(st.segments), 3, "video 2 tiếng phải cắt được khúc 3 giây")


class PausedSentenceTest(unittest.TestCase):
    def run_pause(self, seek=False):
        """Câu dài 5 s, tạm dừng sau 1 s rồi chạy tiếp. Trả về (danh sách lần phát, đồng hồ giả, scheduler)."""
        from types import SimpleNamespace
        from talivedub.audio import VoiceClip
        from talivedub.cues import Cue, CueStore
        from talivedub.scheduler import DubClock, DubScheduler
        now = [100.0]
        plays = []

        class Player:
            output_latency, fading, end = 0.0, False, 0.0
            is_playing = property(lambda p: now[0] < p.end)
            remaining = property(lambda p: max(0.0, p.end - now[0]))

            def play(self, clip, rate, volume, done, last_seconds=None):
                plays.append((now[0], last_seconds))
                self.end = now[0] + (last_seconds or clip.duration)

            def stop(self, fade=0.0):
                self.end = 0.0
        with mock.patch("talivedub.scheduler.time", SimpleNamespace(monotonic=lambda: now[0])):
            clock = DubClock()
            sch = DubScheduler(clock, Player(), log=lambda m: None)
            sch.store = CueStore("v", "t", [Cue(0, 1, 8, "a", "a", TRANSLATED), Cue(1, 20, 22, "b", "b", TRANSLATED)])
            voice = VoiceClip(np.zeros(5 * SR, dtype=np.float32))
            sch.clip_for = lambda i: voice
            clock.set(0.0, True, 1.0)

            def go(sec):
                for _ in range(int(sec * 50)):
                    now[0] += 0.02
                    sch.tick()
            go(2)
            clock.pause()
            go(3)
            if seek:
                clock.seek(12)
            clock.play()
            go(1)
        return plays

    def test_resumes_rest_of_sentence(self):
        plays = self.run_pause()
        self.assertEqual(len(plays), 2, "câu bị dừng phải được đọc nốt, đúng một lần")
        self.assertAlmostEqual(plays[1][1], 4.12, delta=0.1)

    def test_seek_drops_old_sentence(self):
        self.assertEqual(len(self.run_pause(seek=True)), 1)

    def test_player_plays_only_the_tail(self):
        from talivedub.audio import ClipPlayer, VoiceClip
        with mock.patch("talivedub.audio._rs", None):
            p = ClipPlayer()
        p._ensure_stream = lambda: None
        x = np.arange(SR * 2, dtype=np.float32) / (SR * 2)
        p.play(VoiceClip(x), 1.0, 1.0, None, last_seconds=0.5)
        self.assertEqual(len(p._buf), SR // 2)
        self.assertEqual(p._buf[-1], x[-1])
        self.assertAlmostEqual(float(x[0]), 0.0)


class ChineseTranslationTest(unittest.TestCase):
    BAD = [("你生的周正,眼又明,我才多嘱咐你几句。", "Nễ sinh đích chu chính nhản lại minh ngã tài đa chúc phó nễ kỉ câu."),
           ("既吃这碗饭,便要知止。", "既 khật giá 碗 饭 tiện yếu tri chỉ."),
           ("他去年纳了个妾,名换小翠,", "Tha khứ nên nạp liễu cá thiếp danh 换 tiểu thuý."),
           ("见好便收,莫贪才,更莫贪色。", "Kiến hảo tiện thu mạc tham tài canh mạc tham sắc."),
           ("我再伤你的性命。", "Ta lại thương ngươi đích tính mệnh.")]
    GOOD = [("王东家,我求你,让我回西班吧。", "Vương Đông Gia, ta cầu ngươi, cho ta về Tây Ban."),
            ("那车里的就是王大头新收的那个小翠吧?", "Xe kia là của Vương Đại Đầu mới nhận Tiểu Thúy phải không?"),
            ("小翠,", "Tiểu Thúy,"), ("桃花?", "Đào hoa?"), ("谁也不许早走", "Không ai được đi sớm."),
            ("诸葛亮", "Gia Cát Lượng"), ("Hello there friend", "Chào bạn nhé"),
            ("上官婉儿,司马昭", "Thượng Quan Uyển Nhi, Tư Mã Chiêu")]

    def test_detects_reading_instead_of_meaning(self):
        from talivedub.guide import reads_like_hv
        for s, t in self.BAD:
            self.assertTrue(reads_like_hv(s, t), t)
        for s, t in self.GOOD:
            self.assertFalse(reads_like_hv(s, t), t)

    def test_correct_sino_vietnamese_is_kept(self):
        from talivedub.guide import reads_like_hv
        from talivedub.translator import BatchTranslator
        fake = mock.Mock()
        fake.translate.return_value = "Xác định phương hướng."
        self.assertEqual(BatchTranslator(fake, "auto").translate([("确定方向。", 2.0)], []), ["Xác định phương hướng."])
        fake.translate.return_value = self.BAD[0][1]
        self.assertEqual(BatchTranslator(fake, "auto").translate([(self.BAD[0][0], 4.0)], []), [None])
        self.assertFalse(reads_like_hv("确定方向。", "Xác định phương hướng.", sure=True))

    def test_stray_pipe_and_example_names(self):
        from talivedub.guide import copies_example
        from talivedub.translator import parse_numbered
        self.assertEqual(parse_numbered("1| | Vậy phải làm sao?\n2| 2| Ừ.", 2), ["Vậy phải làm sao?", "Ừ."])
        self.assertTrue(copies_example("那刘半仙也怪", "Tần Quỳnh cũng trách móc"))
        self.assertFalse(copies_example("秦琼来了", "Tần Quỳnh đến rồi"))

    def test_sensevoice_drops_foreign_noise(self):
        from talivedub.url_extract import _SenseVoiceWorker
        w = _SenseVoiceWorker("", "")
        segs = [{"text": "今夜酒肉管够，谁也不许早走。", "lang": "zh"}, {"text": "The.", "lang": "en"}, {"text": "好说。", "lang": "zh"}]
        self.assertEqual([s["text"] for s in w.drop_noise(segs)], [segs[0]["text"], "好说。"])

    def test_bad_line_is_retried_without_bad_context(self):
        from talivedub.translator import BatchTranslator
        prompts = []

        class Fake:
            def complete(_s, system, user, *a, **k):
                prompts.append(system + user)
                return f"1| {ChineseTranslationTest.BAD[0][1]}\n2| Không ai được đi sớm."

            def translate(_s, text, source, context=(), names=(), safe=False, cancel=None):
                prompts.append((source, list(context)))
                return "Ngươi dung mạo đoan chính, mắt lại sáng, ta mới dặn thêm mấy câu."
        bt = BatchTranslator(Fake(), "auto")
        out = bt.translate([(self.BAD[0][0], 4.0), ("谁也不许早走", 2.0)], [self.BAD[1]])
        self.assertTrue(out[0].startswith("Ngươi dung mạo"))
        self.assertEqual(out[1], "Không ai được đi sớm.")
        self.assertNotIn("HV:", prompts[0])
        self.assertNotIn("khật", prompts[0])
        self.assertIn("Simplified Chinese", prompts[0])
        self.assertEqual(prompts[1], ("zh-Hans", []))

    def test_bad_cache_is_translated_again(self):
        from talivedub.cues import Cue, CueStore
        pairs = [self.BAD[0], self.GOOD[0]]
        mk = lambda: [Cue(i, i * 5, i * 5 + 4, s) for i, (s, _) in enumerate(pairs)]   # noqa: E731
        st = CueStore("xhs-test", "t", mk())
        for c, (_, t) in zip(st.cues, pairs):
            c.translation, c.state = t, TRANSLATED
        st.save_cache(TMP / "cc", "m")
        again = CueStore("xhs-test", "t", mk())
        self.assertEqual(again.load_cache(TMP / "cc", "m"), 1)
        self.assertEqual([c.is_translated for c in again.cues], [False, True])


class ThemeTest(unittest.TestCase):
    def test_popups_are_readable(self):
        """Mọi menu, hộp thoại, chú thích: nền tối, chữ sáng (lỗi cũ: chữ trắng trên nền trắng của Windows)."""
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QDialog, QMenu, QMessageBox
        from talivedub import theme
        light = QPalette(QColor("#f0f0f0"))                # giả Windows đang để nền sáng
        light.setColor(QPalette.Base, QColor("white"))
        font = app.font()
        app.setPalette(light)
        theme.apply(app)
        self.addCleanup(app.setStyleSheet, "")
        self.addCleanup(app.setPalette, QPalette())
        self.addCleanup(app.setFont, font)
        from talivedub.ui_main import MainWindow
        w = MainWindow()
        self.addCleanup(w.close)
        w.show()
        w.c.load_text(srt(5), "x")
        pump(0.4)
        parents = {"ô lệnh": w.command_bar, "danh sách": w, "dải lời": w.track_panel.cue_strip, "dải đọc": w.track_panel.read_strip,
                   "ô nhập": w.cue_search}
        for name, parent in parents.items():
            for box in (QMenu(parent), QDialog(parent), QMessageBox(parent)):
                if isinstance(box, QMenu):
                    box.addAction("Dòng chữ thử")
                    box.addAction("Dòng tắt").setEnabled(False)
                elif isinstance(box, QMessageBox):
                    box.setText("Dòng chữ thử")
                box.resize(260, 120)
                box.show()
                pump(0.05)
                img = box.grab().toImage()
                gray = sorted(img.pixelColor(x, y).lightness() for x in range(0, img.width(), 3) for y in range(0, img.height(), 2))
                self.assertLess(gray[len(gray) // 2], 70, f"{type(box).__name__} mở từ {name}: nền phải tối")
                if not type(box) is QDialog:
                    self.assertGreater(gray[-1], 150, f"{type(box).__name__} mở từ {name}: chữ phải sáng")
                box.close()
                box.deleteLater()

class PronounceTest(unittest.TestCase):
    def setUp(self):
        from talivedub.pronounce import Pronouncer
        self.dir = TMP / f"doc_{self._testMethodName}"
        self.dir.mkdir()
        (self.dir / "phat_am.txt").write_text("# của tôi\nNvidia = en vi đi a\nMCP = em xi pi\n", "utf-8")
        self.p = Pronouncer()
        self.p.setup(self.dir, self.dir)

    def test_vieneu_keeps_english(self):
        n = self.p.normalize_native
        for same in ("Điệp viên James Bond tới New York.", "Theo James thì Iron Man, Spider-Man và McDonald's đều ổn",
                     "Nvidia ra workflow mới", "Chào bạn, hôm nay ta đi ăn", "UBND tỉnh"):
            self.assertEqual(n(same), same)
        for w in ("MCP", "Mcp", "mcp"):
            self.assertEqual(n(f"dùng {w} nhé"), "dùng em xi pi nhé")
        self.assertEqual(n("dài 5 km, nặng 3 kg"), "dài 5 km, nặng 3 kg")
        self.assertEqual(n("đài XQZ"), "đài <en>X Q Z</en>")
        self.assertEqual(n("JAMES đây"), "James đây")
        self.assertIn("chín trên mười sáu", n("khung 9:16"))
        self.assertIn("giêm bon", self.p.normalize("Điệp viên James Bond"))      # Piper / giọng Windows

    def test_own_reading_wins_everywhere(self):
        p, f = self.p, self.dir / "phat_am.txt"
        p.set_reading("James Bond", "dêm  bon")
        p.set_reading("Lee", "ly")
        for read in (p.normalize_native, p.normalize):
            self.assertEqual(read("Tôi là James Bond."), "Tôi là dêm bon.")
            self.assertEqual(read("anh Lee"), "anh ly")
        self.assertEqual(p.reading_of("james bond"), "dêm bon")
        p.set_reading("james bond", "giêm bon")                      # sửa lại: thay, không thêm dòng thứ hai
        self.assertEqual(f.read_text("utf-8").lower().count("james bond"), 1)
        p.set_reading("James Bond", "")
        self.assertEqual(p.normalize_native("James Bond"), "James Bond")
        self.assertIn("Nvidia = en vi đi a", f.read_text("utf-8"))
        self.assertEqual(p.foreign_words("Anh James Bond gặp Lee ở New York, dùng ComfyUI"), ["James Bond", "New York", "ComfyUI"])


class SplitLongCuesTest(unittest.TestCase):
    def test_short_pieces(self):
        from talivedub.textutil import split_long_cues
        text = "四冲轴胡围剿，一线天移，一招双肘开门炮，杀入战局，连出四轴。打的对手节节败退。"
        out = split_long_cues([(10, 20, text)])
        self.assertEqual("".join(t for *_, t in out), text)
        self.assertLessEqual(max(len(t) for *_, t in out), 17)
        self.assertEqual((out[0][0], out[-1][1]), (10, 20))
        for a, b in zip(out, out[1:]):
            self.assertAlmostEqual(a[1], b[0])


class SubtitleStyleTest(unittest.TestCase):
    TEXT = ("Trung Quốc vừa xây xong nhà máy sản xuất chip chạy bằng ánh sáng, và điều này có thể thay đổi cả "
            "ngành công nghệ. Bạn nghĩ sao?")

    @classmethod
    def setUpClass(cls):
        from talivedub import sub_style
        cls.s = sub_style
        sub_style.ensure_font()

    def test_split(self):
        s = self.s
        for w, h in ((1920, 1080), (1080, 1920), (640, 360), (1080, 1080), (2560, 1080)):
            for _n, scale in s.SIZES.values():
                chunks = s.split_text(self.TEXT, w, h, scale)
                self.assertEqual("".join(" ".join(" ".join(c) for c in chunks).split()).replace(",", "").replace(".", ""),
                                 "".join(self.TEXT.split()).replace(",", "").replace(".", ""), "không được mất chữ")
                for c in chunks:
                    self.assertEqual(len(c), 1, "một dòng")
                    self.assertGreater(b.top() if (b := s.bounds(c, w, h, scale)) else 0, h * 0.85, "nằm sát đáy, không che hình")
                    b = s.bounds(c, w, h, scale)
                    self.assertTrue(0 < b.left() and b.right() < w and b.bottom() < h, (w, h, c))
                self.assertEqual(chunks[-1], ("Bạn nghĩ sao?",), "hai câu không dính vào một cụm")
        self.assertEqual(s.split_text(self.TEXT, 640, 360), s.split_text(self.TEXT, 1920, 1080))
        self.assertEqual(s.split_text("  ", 640, 360), ())
        self.assertEqual(len(s.split_text("a" * 300, 640, 360)), 1)       # một từ quá dài: vẫn chạy
        t = time.monotonic()
        for i in range(300):
            s.split_text(f"{i} {self.TEXT} {self.TEXT}", 1920, 1080)
        self.assertLess(time.monotonic() - t, 10)

    def test_matte(self):
        s = self.s
        self.assertEqual([s.matte_bars(1920, 1080, k)[1] for k in ("", "mong", "vua", "day")], [0, 60, 138, 192])
        self.assertEqual(s.matte_bars(1920, 1080, s.custom_matte(0, .15)), (0, 162))
        self.assertEqual(s.matte_filter(1920, 1080, s.custom_matte(0, .15)).count("drawbox"), 1)
        self.assertEqual((s.custom_matte(0, 0), s.custom_matte(.9, .101)), ("", "t:40:10.1"))
        for bad in ("t:", "t:a:b", "xyz", "t:5"):
            self.assertEqual(s.matte_bars(1920, 1080, bad)[1], 0, bad)
        self.assertEqual(s.matte_bars(2560, 1080, "mong"), (0, 0), "video đã rộng hơn 2:1 thì không thêm viền")
        self.assertEqual(s.matte_filter(2560, 1080, "mong"), "")
        for w, h in ((1920, 1080), (1080, 1920), (640, 360)):
            for k in s.MATTES:
                bar = s.matte_bars(w, h, k)[1]
                self.assertEqual(bar % 2, 0)
                for _n, scale in s.SIZES.values():
                    _px, rows, box = s._layout(("Bạn nghĩ sao?",), w, h, scale, k)
                    top, bottom = rows[0][2] - _px * 0.5, rows[0][2] + _px * 0.5
                    self.assertTrue(top >= h - bar or bottom <= h - bar, f"{w}×{h} {k}: chữ không được vắt ngang mép viền")
                    self.assertLess(bottom, h)

    def test_timing_and_ass(self):
        s = self.s
        ev = s.timed_chunks([(1, 7, self.TEXT), (7.2, 9, "Câu hai."), (8.5, 10, "Đè {x}")], 1920, 1080)
        self.assertEqual((ev[0][0], ev[-1][1]), (1, 10.25))
        for a, b in zip(ev, ev[1:]):
            self.assertLessEqual(a[1], b[0] + 1e-9, "hai cụm không được đè nhau")
        self.assertEqual(ev[-3][1], 7.2)          # hở dưới 0,45 s thì nối liền cho khỏi nháy
        n = len(s.split_text(self.TEXT, 1920, 1080))
        seen = [s.chunk_at(self.TEXT, p / 50, 1920, 1080) for p in range(51)]
        self.assertEqual(len(dict.fromkeys(seen)), n)
        ass = s.build_ass(ev, 1920, 1080, "khung")
        self.assertIn("Đè (x)", ass)
        self.assertIn("\\p1", ass)


class CleanupTest(unittest.TestCase):
    def test_only_junk_is_removed(self):
        from talivedub import cleanup
        data = TMP / "don"
        old = time.time() - 3600

        def make(name, size=10, age=old):
            p = data / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * size)
            os.utime(p, (age, age))
            return p
        keep = [make("recordings/xong.mp4"), make("recordings/xong.vi.srt", 0), make("downloads/Phim [abc].mp4"),
                make("projects/a.hdsplay"), make("cache/preview/dang_mo.mp4"), make("recordings/dang_quay.mp4", 0, time.time())]
        make("cache/export/job-1/mixed.mp4", 100)
        os.utime(data / "cache/export/job-1", (old, old))
        gone = [data / "cache/export/job-1", make("recordings/hong.mp4", 0), make("downloads/Phim.f137.mp4.part"),
                make("cache/preview/cu.mp4", 1000)]
        junk = cleanup.broken_leftovers(data) + cleanup.previews(data, keep=keep[4])
        self.assertEqual({str(p) for p in junk}, {str(p) for p in gone})
        self.assertEqual(cleanup.remove(junk), 1110)
        self.assertTrue(all(p.exists() for p in keep))
        self.assertFalse(any(p.exists() for p in gone))

    def test_export_downloads_into_temp_unless_user_has_it(self):
        from talivedub.dub_export import DubExporter
        from types import SimpleNamespace
        data = TMP / "don2"
        (data / "downloads").mkdir(parents=True)
        ex = DubExporter(SimpleNamespace(s=SimpleNamespace(data=data)), data)
        ex.preview, ex.media, ex.url, ex._say = None, ("", {}), "u", lambda *a: None
        used = []
        with mock.patch("talivedub.downloader.download", lambda url, folder, *a, **k: used.append(folder) or folder / "x.mp4"):
            for ex.video_id, ex.tidy in (("abc", True), ("abc", False), ("fb_123", True)):
                ex._get_video(data / "work")
            (data / "downloads" / "Phim [123].mp4").write_bytes(b"x")
            ex._get_video(data / "work")
        self.assertEqual([p.name for p in used], ["work", "downloads", "work", "downloads"])


class DubExportTest(unittest.TestCase):
    def test_math(self):
        from talivedub import dub_export as d
        self.assertEqual(d.green_ranges([[0, .2, True], [.2, .3, False], [.3, .5, True], [.5, 1, True]], 100), [(0, 20), (30, 100)])
        long = np.ones(5 * SR, dtype=np.float32)
        at, pcm = d.place_voice(long, 10, 12, 0)
        self.assertEqual(at, 10)
        self.assertAlmostEqual(len(pcm) / SR, 2.6, places=3)
        self.assertLess(pcm[-1], 0.01)
        self.assertEqual(d.place_voice(long, 12, None, 12.6)[0], 12.6)
        r = d.duck_ranges([(5, 7), (8, 9), (20, 21)], False, 60)
        self.assertEqual(r, [(4.85, 9), (19.85, 21)])
        g = d.gain_curve(r, 0.1, 0, 30 * SR)
        for sec, want in ((1, 1), (6, .1), (7.5, .1), (15, 1), (20.5, .1), (25, 1)):
            self.assertAlmostEqual(float(g[int(sec * SR)]), want, places=3)
        self.assertTrue(np.allclose(d.gain_curve(r, 0.1, 6 * SR, SR), g[6 * SR:7 * SR]))   # tính từng khối = tính một lần

    def test_full_export_with_red_segment_and_cancel(self):
        from talivedub.audio import VoiceClip
        from talivedub.ui_main import MainWindow
        s = Settings.load()
        s.setup_prompted, s.duck_volume, s.volume = True, 0.1, 1.0
        s.save()
        w = MainWindow()
        c = w.c
        tone = VoiceClip((np.sin(np.arange(2 * SR) * 2 * np.pi * 1500 / SR) * 0.4).astype(np.float32))
        delay = [0.0]

        class Synth:
            voice_key, parallel = "gia", 1

            def synthesize(self, text, done):
                threading.Timer(delay[0], done, [tone]).start()

            def warm_up(self):
                pass
        with mock.patch.object(Controller, "current_synth", property(lambda _s: Synth())):
            self.assertTrue(c.load_text(srt(3), "Phim: thử #1 / 'a'"))         # câu ở 0–8, 10–18, 20–28 s
            for q in c.cues:
                q.translation, q.state = f"Câu {q.id}", TRANSLATED
            c.page_url, c.chrome_video_id = "https://www.rednote.com/x", "xhs_t"
            src = clip("exp40.mp4", 40)
            w.seg_bar.set_segments([[0, 10 / 28, True], [10 / 28, 20 / 28, False], [20 / 28, 1, True]])
            with mock.patch.object(w.preview, "cached_file", lambda vid: src), mock.patch("talivedub.downloader.reveal"):
                w._toggle_dub_export()
                self.assertTrue(pump(60, lambda: not w._dub_exporter.is_running and "Xuất" in w.dub_export_btn.text()))
                self.assertIn("✅", c.status)
                out = next((TMP / "data" / "recordings").glob("Phim*longtieng.mp4"))
                self.assertAlmostEqual(media_seconds(out), 30, delta=0.3)      # 40 s bỏ 10 s Đỏ, giữ cả phần sau câu cuối
                self.assertFalse(out.with_suffix(".vi.srt").exists(), "chữ đã vẽ vào hình: để thêm .srt thì hiện hai lần")
                info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(out)],
                                      capture_output=True, text=True).stdout.split()
                self.assertEqual(sorted(info), ["audio", "video"])

                def white(sec):
                    """Số điểm trắng tinh ở vùng phụ đề."""
                    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(sec), "-i", str(out), "-frames:v", "1", "-vf",
                                          "crop=iw/2:ih/8:iw/4:ih*0.83", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
                    return int((np.frombuffer(raw, np.uint8) > 235).sum())
                blank = white(5)
                self.assertGreater(white(1), blank + 60, "câu 0 phải hiện lúc giọng đọc")
                self.assertGreater(white(11), blank + 60, "câu 2 nay ở giây 10")
                self.assertLess(white(8), blank + 20, "đọc xong thì chữ biến mất")
                raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                                     capture_output=True).stdout
                x = np.frombuffer(raw, dtype="<f4")

                def level(sec, hz):
                    p = x[int(sec * SR):int((sec + .5) * SR)]
                    return float(np.abs(np.dot(p, np.exp(-2j * np.pi * hz * np.arange(len(p)) / SR))) * 2 / len(p))
                self.assertGreater(level(0.7, 1500), 0.3)                       # giọng câu 0
                self.assertGreater(level(10.7, 1500), 0.3)                      # câu 2 (20 s) nay ở 10 s
                self.assertLess(level(5, 1500), 0.01)
                self.assertAlmostEqual(level(0.7, 440) / level(5, 440), 0.1, delta=0.03)   # tiếng gốc nhỏ còn 10 %
                self.assertFalse(list((TMP / "data" / "cache" / "export").iterdir()))
                out.unlink()
                w.sub_style_box.setCurrentIndex(w.sub_style_box.findData("tat"))   # kiểu bật / tắt được
                w._toggle_dub_export()
                self.assertTrue(pump(60, lambda: not w._dub_exporter.is_running and "Xuất" in w.dub_export_btn.text()))
                out = next((TMP / "data" / "recordings").glob("Phim*longtieng.mp4"))
                self.assertIn("00:00:10", out.with_suffix(".vi.srt").read_text("utf-8"))
                self.assertNotIn("Câu 1", out.with_suffix(".vi.srt").read_text("utf-8"))
                self.assertEqual(Settings.load().sub_style, "tat")
                w.matte.box.setCurrentIndex(w.matte.box.findData("vua"))       # viền đen, không vẽ chữ
                out.unlink()
                w._toggle_dub_export()
                self.assertTrue(pump(60, lambda: not w._dub_exporter.is_running and "Xuất" in w.dub_export_btn.text()))
                out = next((TMP / "data" / "recordings").glob("Phim*longtieng.mp4"))
                gray = subprocess.run(["ffmpeg", "-v", "error", "-ss", "5", "-i", str(out), "-frames:v", "1", "-f", "image2pipe",
                                       "-c:v", "pgm", "-"], capture_output=True).stdout
                fw, fh = map(int, gray.split(None, 3)[1:3])
                img = np.frombuffer(gray[-fw * fh:], np.uint8).reshape(fh, fw)
                from talivedub.sub_style import matte_bars
                bar = matte_bars(fw, fh, "vua")[1]
                self.assertGreater(bar, 0)
                self.assertLess(int(img[:bar - 1].max()), 30)
                self.assertLess(int(img[-bar + 1:].max()), 30)
                self.assertGreater(int(img[bar + 2:-bar - 2].max()), 60)
                w.matte.box.setCurrentIndex(0)
                w.sub_style_box.setCurrentIndex(0)
                delay[0] = 5.0
                c.clips.clear()
                w._toggle_dub_export()
                pump(0.6)
                w._toggle_dub_export()
                self.assertTrue(pump(5, lambda: not w._dub_exporter.is_running))
                pump(0.2)
                self.assertIn("huỷ", c.status)
        w.close()


class RecordingTest(unittest.TestCase):
    def test_voice_track_keeps_timing(self):
        rec = AudioRecorder(TMP / "rec")
        tone = (np.sin(np.arange(SR) * 0.06) * 0.5).astype(np.float32)
        t = 1000.0
        with mock.patch("talivedub.audio_recorder.time.monotonic", lambda: t):
            path = rec.start("m4a", timeline=True)
            t += 2
            rec.write_f32(tone)          # câu ở giây 2–3
            t += 5
            rec.write_f32(tone)          # câu ở giây 7, bị cắt sau 0,4 s
            t += 0.4
            rec.cut()
            t += 0.6
            rec.pause()                  # dừng ở giây 8; file hình thực dài 7,5 s
            t += 60
            rec.resume(7.5)
            t += 2.5
            rec.write_f32(tone)          # phải nằm ở giây 10
            t += 1
            rec.stop()
        self.assertAlmostEqual(media_seconds(path), 11, delta=0.15)
        sil = detect_silence_ranges("ffmpeg", path, 11, min_sec=1.0)
        want = [(0, 2), (3, 7), (7.4, 10)]
        self.assertEqual(len(sil), 3, sil)
        for got, exp in zip(sil, want):
            self.assertAlmostEqual(got[0], exp[0], delta=0.15)
            self.assertAlmostEqual(got[1], exp[1], delta=0.15)

    def test_assemble_keeps_full_picture(self):
        frag = ("-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-an")
        d = TMP / "it's phim"            # tên có dấu nháy
        d.mkdir(exist_ok=True)
        parts = []
        for i in (1, 2):
            p = d / f"p{i}.mp4"
            p.write_bytes(clip(f"frag{i}.mp4", 4, extra=frag).read_bytes())
            parts.append(p)
        self.assertAlmostEqual(media_seconds(parts[0]), 4, delta=0.1)
        voice = d / "v.m4a"
        ffmpeg("-f", "lavfi", "-i", "sine=440:duration=3", "-c:a", "aac", voice)
        out = assemble(parts, d / "final_dub.mp4", voice)
        self.assertEqual(out.name, "final_dub.mp4")
        self.assertAlmostEqual(media_seconds(out), 8, delta=0.15)
        self.assertEqual([p.name for p in d.iterdir()], ["final_dub.mp4"])

    def test_truncated_fragmented_file_still_opens(self):
        src = clip("frag_long.mp4", 10, extra=("-movflags", "+frag_keyframe+empty_moov+default_base_moof")).read_bytes()
        cut = TMP / "cut.mp4"
        cut.write_bytes(src[:len(src) * 7 // 10])
        self.assertGreater(media_seconds(cut), 3)

    def test_failed_assemble_keeps_parts(self):
        p = TMP / "bad_part.mp4"
        p.write_bytes(b"0" * 5000)
        self.assertEqual(assemble([p], TMP / "never.mp4"), p)
        self.assertTrue(p.exists())


class EditorTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TMP / "projects" / "_cat", ignore_errors=True)      # phần chỉnh của bài thử trước
        self.w = VideoEditorTab(TMP / "recordings")
        self.w.resize(900, 700)
        self.w.show()
        self.frames = frames = []
        self.w.load_video(clip("src12.mp4", 12, "1280x720"))
        self.w.canvas.sink.videoFrameChanged.connect(lambda _f: frames.append(1))
        self.assertTrue(pump(5, lambda: self.w._duration > 0))

    def tearDown(self):
        self.w.shutdown()
        self.w.deleteLater()

    def test_play_30fps_and_skip_red(self):
        w = self.w
        self.assertAlmostEqual(w._duration, 12, delta=0.1)
        w.seg_bar.set_segments([[0, 0.25, True], [0.25, 0.75, False], [0.75, 1, True]])   # đỏ 3–9 s
        self.frames.clear()
        w.toggle_play()
        seen, t0 = [], time.monotonic()
        while time.monotonic() - t0 < 5:
            pump(0.05)
            seen.append(w._pos)
        self.assertGreater(len(self.frames), 100, "phải gần 30 hình/giây")
        self.assertFalse([p for p in seen if 3.2 < p < 8.9], "đoạn Đỏ phải được nhảy qua")
        self.assertGreater(seen[-1], 9.5)
        self.assertEqual(seen, sorted(seen), "kim không được giật lùi")
        self.assertTrue(pump(4, lambda: not w._playing), "hết video phải tự dừng")

    def test_scan_and_export_in_background(self):
        w = self.w
        quiet = TMP / "quiet.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=20", "-f", "lavfi", "-i",
               "sine=440:duration=20", "-af", "volume=0:enable='between(t,6,14)'", "-c:v", "libx264", "-preset",
               "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", quiet)
        w.load_video(quiet)
        self.assertTrue(pump(5, lambda: w._duration > 19))
        t0 = time.monotonic()
        w._scan_ads()
        self.assertLess(time.monotonic() - t0, 0.1, "không được chặn giao diện")
        self.assertTrue(pump(20, lambda: not w._scanning))
        red = [(s * 20, e * 20) for s, e, k in w.seg_bar.segments if not k]
        self.assertEqual(len(red), 1, w.status_lbl.text())
        self.assertAlmostEqual(red[0][0], 6, delta=0.3)
        w._start_export()
        self.assertTrue(pump(40, lambda: not w._exporting))
        self.assertAlmostEqual(media_seconds(TMP / "quiet_clean.mp4"), 12, delta=0.4)
        self.assertFalse(list(TMP.glob("*.dang-xuat*")))

    def _frame_at(self, path, sec):
        from PySide6.QtGui import QImage
        png = TMP / "khung.png"
        ffmpeg("-ss", f"{sec}", "-i", path, "-frames:v", "1", png)
        return QImage(str(png)).convertToFormat(QImage.Format_RGB32)

    def _export(self):
        w = self.w
        w._start_export()
        self.assertTrue(pump(60, lambda: not w._exporting))
        self.assertIn("✅", w.status_lbl.text())
        return TMP / w.status_lbl.text().split(": ", 1)[1].split(" (")[0]

    def test_preview_equals_export(self):
        """Khung, viền, chữ, ảnh, GIF: file xuất ra phải giống khung xem trước."""
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QColor, QImage
        w = self.w
        self.assertTrue(pump(5, lambda: self.frames))
        png, gif = TMP / "o.png", TMP / "g.gif"
        im = QImage(200, 100, QImage.Format_RGB32)
        im.fill(QColor("#ff00ff"))
        im.save(str(png))
        ffmpeg("-f", "lavfi", "-i", "color=yellow:size=80x80:rate=5:duration=1", gif)
        w.seg_bar.set_segments([[0, 0.25, False], [0.25, 1, True]])                        # bỏ 3 giây đầu
        w.tracks.load_state([{"path": str(png), "name": "o", "start": 0.4, "end": 0.6, "rx": 0.1, "ry": 0.4},
                             {"path": str(gif), "name": "g", "start": 0.3, "end": 0.7, "rx": 0.9, "ry": 0.6}],
                            [{"text": "Phần 1: chữ khá dài để phải xuống dòng", "start": 0.4, "end": 0.6, "color": "#ffe14d"}])
        for frame, size in (("doc_mo", (1080, 1920)), ("doc", (1080, 1920)), ("", (1280, 720))):
            w.frame_box.setCurrentIndex(w.frame_box.findData(frame))
            w.canvas.pan = 0.2
            w.matte.set("t:0:15")
            out = self._export()
            self.assertAlmostEqual(media_seconds(out), 9, delta=0.3)
            for t in (6.0, 4.0, 10.0):                    # có đủ / chỉ GIF / không có gì
                self.frames.clear()
                w.seek(t)
                pump(1.5, lambda: len(self.frames) > 1)
                pump(0.3)
                got = self._frame_at(out, t - 3)
                self.assertEqual((got.width(), got.height()), size)
                ps, o = w.canvas._picture_size(), w.canvas._origin()
                seen = w.canvas.grab().toImage().copy(int(o.x()), int(o.y()), ps.width(), ps.height())
                small = QSize(60, 60)
                a, b = (x.scaled(small, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) for x in (got, seen))
                diff = [abs(p - q) for y in range(60) for x in range(60)
                        for p, q in zip(a.pixelColor(x, y).getRgb()[:3], b.pixelColor(x, y).getRgb()[:3])]
                self.assertLess(sum(diff) / len(diff), 9, (frame, t))
                self.assertLess(sum(d > 60 for d in diff) / len(diff), 0.03, (frame, t))
                self.assertLess(max(a.pixelColor(30, 58).getRgb()[:3]), 30, "viền dưới phải đen")

    def test_edits_saved_per_video(self):
        w, first = self.w, self.w._video_path
        w.seg_bar.set_segments([[0, 0.5, True], [0.5, 1, False]])
        w.tracks.put_text("Phần 1", 0.1, 0.3)
        w.frame_box.setCurrentIndex(w.frame_box.findData("doc"))
        w.matte.set("t:0:20")
        w.vol_slider.setValue(130)
        w.load_video(clip("other.mp4", 5, "640x360"))
        self.assertTrue(pump(5, lambda: abs(w._duration - 5) < 0.2))
        self.assertEqual((len(w.seg_bar.segments), w.tracks.texts, w.canvas.matte(), w.canvas.frame, w.vol_slider.value()),
                         (1, [], "", "", 100), "video mới phải về mặc định")
        w.load_video(first)
        self.assertTrue(pump(5, lambda: w._duration > 11))
        self.assertEqual([k for *_x, k in w.seg_bar.segments], [True, False])
        self.assertEqual((w.tracks.texts[0]["text"], w.canvas.matte(), w.canvas.frame, w.vol_slider.value()), ("Phần 1", "t:0:20", "doc", 130))
        self.assertIn("lần trước", w.status_lbl.text())
        w._state_path().write_text("{hỏng", "utf-8")
        w._loading = True
        w.load_video(first)
        self.assertTrue(pump(5, lambda: w._duration > 11))
        self.assertEqual(w.canvas.frame, "")

    def test_export_cancel_and_new_name(self):
        w = self.w
        w.load_video(clip("dai.mp4", 60, "1920x1080"))
        self.assertTrue(pump(5, lambda: w._duration > 59))
        w._export_or_cancel()
        self.assertTrue(pump(20, lambda: "Huỷ" in w.btn_export.text() and "0%" not in w.btn_export.text()))
        w._export_or_cancel()
        self.assertTrue(pump(5, lambda: not w._exporting))
        self.assertEqual((w.status_lbl.text(), w.btn_export.text()), ("Đã huỷ xuất video.", w.EXPORT_TEXT))
        self.assertFalse(list(TMP.glob("dai_*")))
        w.load_video(clip("src12.mp4", 12, "1280x720"))
        self.assertTrue(pump(5, lambda: abs(w._duration - 12) < 0.2))
        w.quality_box.setCurrentIndex(w.quality_box.findData("nhe"))
        w.vol_slider.setValue(0)
        a, b = self._export(), self._export()
        self.assertNotEqual(a, b, "không được ghi đè lần xuất trước")
        self.assertTrue(a.exists() and b.exists())
        log = subprocess.run(["ffmpeg", "-i", str(b), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
        self.assertIn("max_volume: -91", log)

    def test_drag_layers_on_picture(self):
        w = self.w
        cv = w.canvas
        self.assertTrue(pump(5, lambda: self.frames))
        w.tracks.put_text("Chữ", 0.0, 0.5)
        clip_ = w.tracks.texts[0]

        def ev(kind, p):
            return QMouseEvent(kind, p, cv.mapToGlobal(p), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        o, size = cv._origin(), cv._picture_size()
        at = cv._shown()[0][2].center() + o
        cv.mousePressEvent(ev(QEvent.MouseButtonPress, at))
        cv.mouseMoveEvent(ev(QEvent.MouseMove, at + QPointF(0, size.height() * 0.5)))
        cv.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, at))
        self.assertGreater(clip_["ry"], 0.55)
        self.assertEqual(clip_["rx"], 0.5)
        self.assertEqual(cv.matte(), "", "kéo chữ không được đụng tới viền")
        w.seek(9)
        self.assertEqual(cv._shown(), [])
        w.frame_box.setCurrentIndex(w.frame_box.findData("doc"))
        mid = QPointF(cv.width() / 2, cv.height() / 2)
        cv.mousePressEvent(ev(QEvent.MouseButtonPress, mid))
        cv.mouseMoveEvent(ev(QEvent.MouseMove, mid + QPointF(80, 0)))
        cv.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, mid))
        self.assertLess(cv.pan, 0.45, "kéo hình sang phải thì thấy phần bên trái")
        w._jump_edge(-1)
        self.assertAlmostEqual(w._pos, 6, delta=0.1)

    def test_edit_commands(self):
        from talivedub.commands import Refuse
        from talivedub.edit_commands import EXAMPLES as EX, EditCommands
        w = self.w
        cmd = EditCommands(SimpleNamespace(c=None), w)
        self.assertTrue(cmd.ready() and EX)
        cmd.plan({"do": "cut", "start": "0:00", "end": "0:03"}).run()
        cmd.plan({"do": "cut", "last": 2}).run()
        red = [(round(s * w._duration), round(e * w._duration)) for s, e, k in w.seg_bar.segments if not k]
        self.assertEqual(red, [(0, 3), (10, 12)])
        cmd.plan({"do": "undo"}).run()
        for d in ({"do": "frame", "kind": "mo"}, {"do": "matte", "where": "bottom", "percent": 15}, {"do": "volume", "percent": 130},
                  {"do": "quality", "kind": "net"}, {"do": "text", "text": "Phần 1", "start": "0:01", "end": "0:04"}, {"do": "goto", "to": "0:05"}):
            cmd.plan(d).run()
        self.assertEqual((w.canvas.frame, w.canvas.matte(), w.vol_slider.value(), w.quality_box.currentData(), w.tracks.texts[0]["text"], w._pos),
                         ("doc_mo", "t:0:15", 130, "net", "Phần 1", 5))
        for bad in ({"do": "unknown"}, {"do": "replace", "find": "a", "to": "b"}, {"do": "frame"}, {"do": "text"}, {"do": "cut", "start": "9:00", "end": "9:10"}):
            self.assertRaises(Refuse, cmd.plan, bad)

    def test_broken_file_reports_error(self):
        bad = TMP / "bad.mp4"
        bad.write_bytes(b"0" * 60_000)
        self.w.load_video(bad)
        self.assertTrue(pump(5, lambda: "Không mở được" in self.w.status_lbl.text()))

    def test_export_killed_on_shutdown(self):
        jobs, result = Jobs(), []
        src = clip("long.mp4", 60, "1920x1080")

        def run():
            try:
                export_clean_video(src, [(0, 60)], TMP / "k_clean.mp4", jobs=jobs)
            except RuntimeError as e:
                result.append(str(e))
        t = threading.Thread(target=run)
        t.start()
        time.sleep(1.5)
        jobs.kill_all()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(result, ["Đã huỷ xuất video."])
        self.assertFalse(list(TMP.glob("k_clean*")))


if __name__ == "__main__":
    code = 0 if unittest.main(exit=False, verbosity=2).result.wasSuccessful() else 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)     # khỏi chờ các luồng nền (âm thanh, cầu nối Chrome)
