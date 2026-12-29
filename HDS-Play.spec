# PyInstaller: đóng gói HDS-Play thành thư mục dist\HDS-Play (HDS-Play.exe + thư viện).
# Chạy qua build.bat, không cần gọi tay.
datas = [("resources", "."), ("HDS-Play", "HDS-Play"),
         ("talivedub/en_vi_doc.json", "talivedub"), ("talivedub/ten_rieng.json", "talivedub"), ("talivedub/han_viet.json", "talivedub"), ("talivedub/asr_worker.py", "talivedub"), ("talivedub/voice_worker.py", "talivedub")]   # từ điển đọc tiếng Anh, bộ tách lời SenseVoice   # extension Chrome đi kèm để người dùng "Load unpacked"
# PortAudio (DLL) của sounddevice: hook có sẵn trong pyinstaller-hooks-contrib tự gom.

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=["win32com.client", "pythoncom", "keyring.backends.Windows"],
    excludes=["tkinter", "matplotlib", "PySide6.QtWebEngineCore", "PySide6.Qt3DCore", "PySide6.QtQuick3D"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HDS-Play",
    icon="build\\icon.ico",
    console=False,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="HDS-Play")
