"""Chạy HDS-Play (mã nguồn talivedub): python -m talivedub"""
import sys


def _install_args(argv: list[str]) -> list[str]:
    """--install-models model-gemma4B,piper[,vieneu]: trình cài đặt truyền các mục người dùng đã tích."""
    for i, a in enumerate(argv):
        if a == "--install-models" and i + 1 < len(argv):
            return [k.strip() for k in argv[i + 1].split(",") if k.strip()]
        if a.startswith("--install-models="):
            return [k.strip() for k in a.split("=", 1)[1].split(",") if k.strip()]
    return []


def _disable_console_select():
    """Tắt QuickEdit của cửa sổ lệnh (bản "xem log"): lỡ bấm chuột vào đó là Windows chặn mọi thứ app in ra,
    kể cả log của Qt / ffmpeg, làm app đứng hình. Vẫn chép chữ được bằng menu Edit > Mark."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.GetStdHandle.restype = wintypes.HANDLE
    k.GetStdHandle.argtypes = [wintypes.DWORD]
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    h, mode = k.GetStdHandle(0xFFFFFFF6), wintypes.DWORD()      # STD_INPUT_HANDLE
    if h and k.GetConsoleMode(h, ctypes.byref(mode)):           # không có cửa sổ lệnh thì trả 0
        k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)    # bỏ QUICK_EDIT, bật EXTENDED_FLAGS


def _watch_freeze(app, seconds: int = 8):
    """Giao diện đứng quá `seconds` giây → ghi lại từng luồng đang kẹt ở dòng nào vào cache\\treo.log."""
    import faulthandler

    from PySide6.QtCore import QTimer

    from .settings import cache_dir
    log = open(cache_dir() / "treo.log", "w", encoding="utf-8")   # noqa: SIM115 - phải mở suốt đời app

    def alive():
        faulthandler.dump_traceback_later(seconds, file=log)      # gọi lại = đặt lại đồng hồ
    timer = QTimer(app)
    timer.timeout.connect(alive)
    timer.start(1000)
    app.aboutToQuit.connect(faulthandler.cancel_dump_traceback_later)


def main():
    if sys.platform == "win32":
        import ctypes
        # Để Windows hiện đúng icon của app trên thanh taskbar (không phải icon Python).
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HDS.Play")
        try:
            _disable_console_select()
        except (OSError, AttributeError):
            pass
    from PySide6.QtWidgets import QApplication

    from . import theme
    from .ui_main import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("HDS-Play")
    app.setStyle("Fusion")
    theme.apply(app)
    w = MainWindow(auto_install=_install_args(sys.argv[1:]))
    w.show()
    try:
        _watch_freeze(app)
    except OSError:
        pass
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
