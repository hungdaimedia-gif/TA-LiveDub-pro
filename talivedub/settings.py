"""Cài đặt người dùng: JSON trong %APPDATA%\\HDS-Play, API key / token trong Windows Credential Manager.

Bản 3.1 đổi tên app TA-LiveDub → HDS-Play: lần đầu chạy, cài đặt, cache và API key của TA-LiveDub được
chép sang tên mới (bản cũ giữ nguyên để quay lại được). Thư mục dữ liệu đã chọn (model, giọng) không đổi chỗ.

Thư mục dữ liệu (model, giọng đọc): của riêng LiveDub (chọn ở trang Cài đặt model); nếu máy đã cài TA-LiveSub
thì dùng chung model / giọng của nó (chỉ đọc, không ghi vào).
"""
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .models import API_PROVIDERS, LOCAL_MODELS, PROMPT_VERSION

IS_WINDOWS = sys.platform == "win32"
KEYRING = "HDS-Play"
OLD_KEYRING = "TA-LiveDub"   # trước bản 3.1
APP_DIR = "HDS-Play"
OLD_APP_DIR = "TA-LiveDub"


def portable_home() -> Path | None:
    """Bản gói gọn (HDSPLAY_HOME do "Chay HDS-Play.cmd" đặt): config\\, cache\\, data\\ đều nằm trong thư mục này."""
    h = os.environ.get("HDSPLAY_HOME", "").strip()
    return Path(h) if h else None


def config_dir() -> Path:
    if (h := portable_home()) is not None:
        d = h / "config"
        d.mkdir(parents=True, exist_ok=True)
        return d
    base = os.environ.get("APPDATA") if IS_WINDOWS else None
    d = Path(base) / APP_DIR if base else Path.home() / ".hdsplay"
    old = Path(base) / OLD_APP_DIR if base else Path.home() / ".talivedub"
    if not d.exists() and old.is_dir():
        try:
            shutil.copytree(old, d, ignore=shutil.ignore_patterns("cache"))
        except OSError:
            pass
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_dir() -> Path:
    if (h := portable_home()) is not None:
        d = h / "cache"
        d.mkdir(parents=True, exist_ok=True)
        return d
    base = os.environ.get("LOCALAPPDATA") if IS_WINDOWS else None
    d = Path(base) / APP_DIR / "cache" if base else Path.home() / ".hdsplay" / "cache"
    old = Path(base) / OLD_APP_DIR / "cache" if base else Path.home() / ".talivedub" / "cache"
    if not d.exists() and old.is_dir():
        try:
            d.parent.mkdir(parents=True, exist_ok=True)
            # Cache bản dịch: chép để bản cũ vẫn dùng được. Bỏ file pid của llama-server: pid cũ có thể đã thuộc
            # chương trình khác, app sẽ tắt nhầm nó.
            shutil.copytree(old, d, ignore=shutil.ignore_patterns("llama-server.pid"))
        except OSError:
            pass
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_data_dir() -> Path:
    if env := os.environ.get("HDSPLAY_DATA") or os.environ.get("LIVEDUB_DATA"):
        return Path(env)
    if (h := portable_home()) is not None:
        return h / "data"
    new, old = Path.home() / "HDS-Play Data", Path.home() / "TA-LiveDub Data"
    return old if (old.exists() and not new.exists()) else new


def livesub_data_dir() -> Path | None:
    """Thư mục dữ liệu của TA-LiveSub bản Windows (nếu máy đã cài) — dùng chung model / giọng, chỉ đọc."""
    base = os.environ.get("APPDATA") if IS_WINDOWS else None
    cfg = Path(base) / "TA-LiveSub" / "settings.json" if base else Path.home() / ".talivesub" / "settings.json"
    try:
        d = Path(json.loads(cfg.read_text("utf-8")).get("data_dir") or "")
        if str(d) and d.exists():
            return d
    except (OSError, ValueError):
        pass
    d = Path.home() / "TA-LiveSub Data"
    return d if d.exists() else None


@dataclass
class Settings:
    data_dir: str = ""
    tier: str = "fast"                 # fast (trên máy) | lan (máy khác) | api
    local_model: str = "gemma4B"
    language: str = "en"
    names: str = ""
    live_filter: bool = False
    translate_full: bool = True        # dịch xong đoạn sắp xem rồi thì dịch nốt cả video (lưu đủ bản dịch + .srt)
    restart_on_reopen: bool = True     # mở lại video đã có bản dịch → tua về câu nói đầu, đọc lại từ đầu
    api_provider: str = "anthropic"
    api_base_url: str = API_PROVIDERS["anthropic"][1]
    api_model: str = API_PROVIDERS["anthropic"][2]
    lan_url: str = ""
    lan_model: str = ""
    voice_engine: str = "piper"        # piper | vieneu | windows
    piper_voice: str = "csa2"
    vieneu_voice: str = "Thiện Minh"
    windows_voice: str = ""
    speed: float = 1.0
    en_native: bool = True             # VieNeu tự đọc từ tiếng Anh; tắt = đổi hết sang âm Việt như Piper
    volume: float = 1.0
    duck_volume: float = 0.15          # âm lượng video gốc khi đang đọc
    duck_always: bool = False          # giữ video gốc ở mức đó suốt lúc lồng tiếng, không trả to giữa các câu
    sub_style: str = "capcut"          # kiểu phụ đề (sub_style.STYLES) | "tat" = xuất dạng phụ đề bật / tắt được
    sub_size: str = "vua"              # nho | vua | lon
    matte: str = ""                    # viền đen trên dưới kiểu điện ảnh (sub_style.MATTES); rỗng = không
    export_tidy: bool = True           # xuất lồng tiếng xong thì xoá video gốc đã tải về để ghép
    overflow: str = "trim"
    bridge_ext_id: str = ""            # extension Chrome đã ghép đôi
    setup_prompted: bool = False
    # Bản 3.0: dịch và đọc trên "local" (máy này, như 1.4.7) | "remote" (máy ngoài chạy TA-LiveSub Server)
    compute: str = "local"
    remote_host: str = ""              # IP máy chạy TA-LiveSub Server
    remote_engine: str = "vieneu"      # piper | vieneu (server tạo giọng) | windows (giọng Windows của máy này)
    remote_voice: str = ""
    remote_cache_key: str = ""         # model dịch server đang dùng (khoá cache bản dịch), nhớ từ lần kết nối trước

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            raw = json.loads((config_dir() / "settings.json").read_text("utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in raw.items():
                if k in names:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        if os.environ.get("HDSPLAY_DATA") or os.environ.get("LIVEDUB_DATA") or portable_home() or not s.data_dir:
            s.data_dir = str(default_data_dir())
        s.data_dir = str(Path(s.data_dir).expanduser().resolve())
        if s.local_model not in LOCAL_MODELS:
            s.local_model = "gemma4B"
        if s.piper_voice in ("tramvang", "diemdam", "altotram"):   # 3 giọng đã bỏ ở 3.0.1 (giấy phép không rõ)
            s.piper_voice = "csa2"
        if s.compute not in ("local", "remote"):
            s.compute = "local"
        return s

    def save(self):
        path = config_dir() / "settings.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(path)

    # ------------------------------------------------------------------ dữ liệu
    @property
    def data(self) -> Path:
        return Path(self.data_dir)

    def data_roots(self) -> list[Path]:
        """Nơi tìm model / giọng: thư mục của LiveDub trước, rồi của TA-LiveSub (nếu có)."""
        roots = [self.data]
        other = livesub_data_dir()
        if other and other.resolve() != self.data.resolve():
            roots.append(other)
        return roots

    @property
    def name_list(self) -> list[str]:
        import re
        return [n.strip() for n in re.split(r"[,;\n]", self.names) if n.strip()]

    @property
    def cache_model_key(self) -> str:
        if self.compute == "remote":
            m = self.remote_cache_key or "srv"   # Gemma 3 4B trên server → "gemma3-4b": dùng chung cache với Trên máy
        elif self.tier == "fast":
            m = LOCAL_MODELS[self.local_model]["cache_key"]
        elif self.tier == "lan":
            m = f"lan-{self.lan_model}"
        else:
            m = f"api-{self.api_model}"
        return f"{m}-{PROMPT_VERSION}"

    # ------------------------------------------------------------------ bí mật (Credential Manager)
    @staticmethod
    def secret(name: str) -> str:
        try:
            import keyring
            v = keyring.get_password(KEYRING, name)
            if v is None:   # chưa có dưới tên mới: lấy của TA-LiveDub rồi chép sang
                v = keyring.get_password(OLD_KEYRING, name)
                if v:
                    keyring.set_password(KEYRING, name, v)
            return v or ""
        except Exception:   # noqa: BLE001
            return ""

    @staticmethod
    def set_secret(name: str, value: str):
        try:
            import keyring
            if value:
                keyring.set_password(KEYRING, name, value)
            else:
                try:
                    keyring.delete_password(KEYRING, name)
                except Exception:   # noqa: BLE001
                    pass
        except Exception:   # noqa: BLE001
            pass

    @property
    def api_key(self) -> str:
        return self.secret(f"apiKey.{self.api_provider}")

    @property
    def lan_key(self) -> str:
        return self.secret("lan-lmstudio")

    @property
    def bridge_token(self) -> str:
        return self.secret("bridgeToken")

    def switch_provider(self, p: str):
        self.api_provider = p
        self.api_base_url = API_PROVIDERS[p][1]
        self.api_model = API_PROVIDERS[p][2]
