"""Đọc đúng từ tiếng Anh nằm trong câu tiếng Việt.

Giọng Piper / VieNeu chỉ biết đánh vần tiếng Việt, nên "workflow", "ComfyUI", "Nvidia"… bị đọc sai.
Chữ hiện trên màn hình / file .srt vẫn giữ nguyên tiếng Anh; chỉ câu đưa vào giọng đọc được đổi thành phiên âm.

VieNeu thì khác: bộ phiên âm của nó (sea-g2p) hiểu sẵn tiếng Anh xen trong câu Việt và đọc chuẩn hơn hẳn bảng âm Việt,
nên với VieNeu (`native=True`) từ tiếng Anh thông thường được để nguyên; chỉ viết tắt, từ lạ và từ bạn tự sửa mới đổi.

Tra bằng bảng băm (O(1)) theo cụm 1–5 chữ, không dùng regex lớn: từ điển hàng trăm nghìn từ vẫn nhanh.
Thứ tự tra (cái trước thắng):
  0. phần "Sửa trong app" ở cuối data\\phat_am.txt — thắng tất cả, với mọi bộ đọc
  1. data\\phat_am.txt          — từ điển của bạn, mỗi dòng:  ComfyUI = com phi iu ai
  2. bộ luật cũ (tts_rules_base) — đuôi file, số, viết tắt kỹ thuật (MCP, API, GPU…)
  3. từ điển dựng sẵn bên dưới
  4. chữ viết tắt IN HOA còn lại → đọc từng chữ cái (GPT → gi pi ti)
  5. en_vi_doc.json — 30.000 từ tiếng Anh thông dụng, phiên âm tự động từ từ điển phát âm CMU
  6. cache\\phat_am_tu_dong.json — tên riêng / từ lạ ngoài danh sách: model dịch (Gemma) phiên âm một lần rồi nhớ
"""
from __future__ import annotations

import difflib
import json
import re
import threading
import urllib.request
from pathlib import Path

from .vn_syllable import reading_ok

try:
    from .tts_rules_base import normalize_for_tts as _base_rules
except ImportError:   # pragma: no cover
    _base_rules = None

LETTERS = {
    "a": "ây", "b": "bi", "c": "xi", "d": "đi", "e": "i", "f": "ép", "g": "gi", "h": "ếch", "i": "ai",
    "j": "giây", "k": "cây", "l": "eo", "m": "em", "n": "en", "o": "ô", "p": "pi", "q": "kiu", "r": "a",
    "s": "ét", "t": "ti", "u": "iu", "v": "vi", "w": "đáp bờ liu", "x": "ích", "y": "oai", "z": "dét",
}

# Từ hay gặp trong video công nghệ / mạng xã hội (khoá viết thường).
BUILTIN = {
    "ai": "ây ai", "chatgpt": "chát gi pi ti", "openai": "ô pân ây ai", "claude": "cờ lót", "claude code": "cờ lót cốt",
    "gemini": "giem mi nai", "gemma": "giem ma", "grok": "gờ róc", "llama": "la ma", "qwen": "quen", "copilot": "cô pai lốt",
    "midjourney": "mít giơ ni", "sora": "so ra", "veo": "vi ô", "kling": "cờ linh", "minimax": "mi ni mắc",
    "runway": "răn uây", "higgsfield": "hích phiu", "comfyui": "com phi iu ai", "comfy": "com phi", "flux": "phờ lắc",
    "stable diffusion": "xờ tây bồ đi phiu giần", "lora": "lo ra", "workflow": "uốc phờ lâu", "workflows": "uốc phờ lâu",
    "pipeline": "pai lai", "nvidia": "en vi đi a", "geforce": "gi pho", "rtx": "a ti ích", "cuda": "cu đa",
    "google": "gu gồ", "youtube": "diu túp", "youtuber": "diu túp bờ", "facebook": "phây búc", "meta": "mê ta",
    "instagram": "in xờ ta gờ ram", "tiktok": "tích tóc", "twitter": "tuýt tơ", "netflix": "nét phờ lích",
    "microsoft": "mai cờ rô xốp", "windows": "uyn đâu", "apple": "áp pồ", "iphone": "ai phôn", "ipad": "ai pát",
    "android": "an đơ roi", "samsung": "sam sung", "tesla": "tét la", "spacex": "xờ pây ích", "elon": "i lon",
    "musk": "mắt", "amazon": "a ma dôn", "photoshop": "phốt tô sốp", "premiere": "pờ ri mia", "capcut": "cáp cắt",
    "davinci": "đa vin chi", "resolve": "ri dôn", "blender": "bờ len đơ", "unreal": "ăn ri ồ", "unity": "diu ni ti",
    "discord": "đít cót", "reddit": "rét đít", "github": "ghít hấp", "python": "pai thon", "javascript": "gia va xờ cờ ríp",
    "online": "on lai", "offline": "óp lai", "livestream": "lai xờ trim", "stream": "xờ trim", "streamer": "xờ tri mờ",
    "upload": "ắp lốt", "download": "đao lốt", "update": "ắp đết", "email": "i meo", "website": "oép sai", "web": "oép",
    "app": "áp", "game": "ghêm", "gamer": "ghê mờ", "team": "tim", "content": "con ten", "creator": "cờ ri ây tơ",
    "trailer": "trây lơ", "teaser": "ti dơ", "shot": "sót", "shots": "sót", "frame": "phờ rêm", "render": "ren đơ",
    "upscale": "ắp xờ kêu", "upscaling": "ắp xờ kêu linh", "prompt": "pờ rom", "prompts": "pờ rom", "token": "tốc cần",
    "agent": "ây giần", "agents": "ây giần", "model": "mo đồ", "models": "mo đồ", "free": "phờ ri", "local": "lô cồ",
    "cloud": "cờ lao", "server": "xơ vờ", "plugin": "pờ lăng gin", "node": "nốt", "nodes": "nốt", "click": "cờ lích",
    "like": "lai", "share": "se", "subscribe": "xắp xờ cờ rai", "channel": "chen nồ", "video": "vi đê ô", "okay": "ô kê",

    # ---- AI tạo ảnh / video, công cụ dựng phim
    "seedance": "si đen", "seedream": "si đờ rim", "hailuo": "hai lua", "kling ai": "cờ linh ây ai", "pika": "pi ca",
    "luma": "lu ma", "dream machine": "đờ rim mơ sin", "ideogram": "ai đi ô gờ ram", "leonardo": "li ô na đô",
    "krea": "cờ ri a", "magnific": "mác níp phích", "topaz": "tô pát", "elevenlabs": "i le vần láp", "suno": "su nô",
    "udio": "iu đi ô", "heygen": "hây ghen", "synthesia": "xin thi di a", "descript": "đi xờ cờ ríp", "veed": "vít",
    "canva": "can va", "figma": "phích ma", "after effects": "áp tơ i phéc", "lightroom": "lai rum", "illustrator": "i lớt tờ rây tờ",
    "final cut": "phai nồ cắt", "obs": "ô bi ét", "nano banana": "na nô ba na na", "imagen": "i ma giần", "dall-e": "đa li",
    "stable video": "xờ tây bồ vi đi ô", "wan": "oan", "hunyuan": "hun duên", "animatediff": "a ni mây đíp",
    "controlnet": "con trôn nét", "ipadapter": "ai pi a đáp tơ", "checkpoint": "chéc poi", "sampler": "xam pờ lơ",
    "denoise": "đi noi", "upscaler": "ắp xờ kêu lờ", "inpainting": "in pên tinh", "outpainting": "ao pên tinh",
    "img2img": "i mít tu i mít", "txt2img": "téc tu i mít", "text to video": "téc tu vi đi ô", "image to video": "i mít tu vi đi ô",
    "lipsync": "líp xinh", "lip sync": "líp xinh", "voiceover": "voi xơ ô vờ", "storyboard": "xờ to ri bót",
    "keyframe": "ki phờ rêm", "keyframes": "ki phờ rêm", "b-roll": "bi rôn", "color grading": "co lờ gờ rây đinh",
    "lut": "lắt", "4k": "bốn ca", "8k": "tám ca", "hdr": "ếch đi a", "fps": "ép pi ét", "timeline": "tai lai",
    "close-up": "cờ lốt ắp", "cinematic": "xi nê ma tích", "cinematography": "xi nê ma to gờ ra phi",
    # ---- AI / lập trình
    "anthropic": "an thô pic", "deepseek": "đíp sích", "mistral": "mít tờ ran", "perplexity": "pơ phờ léc xi ti",
    "hugging face": "hắc ghinh phây", "huggingface": "hắc ghinh phây", "kaggle": "ca gồ", "colab": "cô láp",
    "langchain": "lang chên", "n8n": "en ây en", "zapier": "da pi ơ", "make.com": "mêch chấm com", "notion": "nâu sần",
    "cursor": "cơ xơ", "vscode": "vi ét cốt", "visual studio": "vi su ồ xờ tiu đi ô", "docker": "đốc cơ",
    "linux": "li nắc", "ubuntu": "u bun tu", "macos": "mắc ô ét", "terminal": "tơ mi nồ", "repo": "ri pô",
    "commit": "cơ mít", "deploy": "đi pờ loi", "frontend": "phờ ron en", "backend": "bách en", "database": "đây ta bêt",
    "chatbot": "chát bót", "machine learning": "mơ sin lơ ninh", "deep learning": "đíp lơ ninh", "dataset": "đây ta xét",
    "fine-tune": "phai tiu", "fine-tuning": "phai tiu ninh", "benchmark": "ben mác", "inference": "in phơ rần",
    "transformer": "tran pho mơ", "diffusion": "đi phiu giần", "embedding": "em be đinh", "vector": "véc tơ",
    "multimodal": "mun ti mô đồ", "open source": "ô pần xót", "open-source": "ô pần xót", "api key": "ây pi ai ki",
    "vram": "vi ram", "ram": "ram", "ssd": "ét ét đi", "cpu": "xi pi iu", "gpu": "gi pi iu", "tpu": "ti pi iu",
    # ---- thương hiệu / mạng xã hội
    "x.com": "ếch chấm com", "threads": "thờ rét", "telegram": "te le gờ ram", "whatsapp": "oát áp", "zalo": "da lô",
    "shopee": "sốp pi", "lazada": "la da đa", "spotify": "xờ pô ti phai", "twitch": "tuých", "kick": "kích",
    "pinterest": "pin tơ rét", "linkedin": "linh đin", "snapchat": "xờ náp chát", "playstation": "pờ lây xờ tây sần",
    "xbox": "ích bốc", "nintendo": "nin ten đô", "steam": "xờ tim", "epic games": "e pích ghêm", "roblox": "rô bờ lốc",
    "minecraft": "mai cờ ráp", "marvel": "ma vồ", "disney": "đít ni", "pixar": "pích xa", "hollywood": "ho li út",
    "oscar": "ót ca", "netflix": "nét phờ lích", "hbo": "ếch bi ô", "amd": "ây em đi", "intel": "in teo", "asus": "a xút",
    "dell": "đeo", "lenovo": "lê nô vô", "macbook": "mắc búc", "airpods": "e pót", "vision pro": "vi giần pờ rô",
    "openai sora": "ô pân ây ai so ra", "sam altman": "xam on mần", "jensen huang": "gien xần hoang", "mark zuckerberg": "mác dắc cơ bơc",
    "bill gates": "biu ghết", "steve jobs": "xờ típ giốp", "jeff bezos": "giép bê dốt", "donald trump": "đô nan trăm",
    "ok": "ô kê", "hello": "hê lô", "wow": "quao", "mr": "mít tơ", "mrs": "mít xít", "ms": "mít",
}

_VI_SYLLABLE = re.compile(r"^(ngh|ng|gh|gi|kh|nh|ph|qu|th|tr|ch|[bcdđghklmnprstvx])?[aeiouy]{1,3}(ng|nh|ch|[cmnpt])?$")
_VN = "A-Za-z0-9À-ỹĐđ"
# chữ Latin đứng riêng (không dính vào chữ tiếng Việt có dấu: "Dùng" không bị tách ra "D" + "ng")
_WORD = re.compile(rf"(?<![{_VN}])(?:[A-Za-z0-9][A-Za-z0-9'’.\-]*[A-Za-z0-9]|[A-Za-z])(?![{_VN}])")
_JOIN = re.compile(r"^[ \-]+$")   # giữa các chữ của một cụm chỉ được có dấu cách / gạch nối
_ACRONYM = re.compile(r"(?<![A-Za-zÀ-ỹ])([A-Z]{2,5})(?![A-Za-zÀ-ỹ])")
def _load_json(name: str) -> dict[str, str]:
    try:
        return json.loads((Path(__file__).with_name(name)).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


_CMU = _load_json("en_vi_doc.json")        # ~126.000 từ: toàn bộ CMU Pronouncing Dictionary → âm tiết Việt
_NAMES = _load_json("ten_rieng.json")      # tên riêng / AI / công nghệ / game / anime / từ mượn quen tai (viết tay)
# Viết tắt tiếng Việt: để bộ đọc tự xử lý, không đánh vần kiểu Anh
_VN_ACRONYM = {"UBND", "CSGT", "THPT", "THCS", "TPHCM", "HCM", "HLV", "CLB", "BTC", "BGK", "VTV", "HTV", "NSND", "NSUT", "VND",
               "QĐND", "CAND", "BHXH", "BHYT", "GTVT", "PCCC", "KTX", "SGK", "THCB"}
_RAW_OK = {"tiktok", "livestream", "chatgpt", "openai", "midjourney", "deepseek", "comfyui", "iphone", "ipad", "ios", "macos",
           "macbook", "airpods", "imac", "ebay"}       # đã nghe thử với VieNeu: để nguyên thì đọc đúng
# Chữ không có nguyên âm nào thì không ai đọc thành tiếng được: Mcp, gpt, Html… là viết tắt dù viết thường. Trừ đơn vị / từ tắt Việt.
_NO_VOWEL = re.compile(r"^[b-df-hj-np-tv-xz]{2,5}$", re.I)
_UNITS = {"km", "kg", "cm", "mm", "ml", "mg", "dm", "hz", "khz", "mhz", "ghz", "kw", "kb", "mb", "gb", "tb", "tp", "ths", "ts", "gs", "ks",
          "bs", "mr", "mrs", "ms", "dr", "st", "vs", "jr", "sr", "tr", "ng", "nh", "đc", "kh", "sdt", "nxb", "pgs", "px", "hmm", "brr", "shh"}
MY_SECTION = "# === Sửa trong app (ưu tiên cao nhất) ==="
_SAFE = re.compile(r"^[a-zà-ỹđ ]{1,40}$", re.I)


def _mixed_case(w: str) -> bool:
    """Viết hoa lẫn thường kiểu tên kỹ thuật: ReLU, DiT, MoE, cuDNN, BatchNorm (không tính chữ đầu câu viết hoa)."""
    return any(c.isupper() for c in w[1:]) and any(c.islower() for c in w)


def _is_acronym(w: str) -> bool:
    return bool(_NO_VOWEL.match(w)) and w.lower() not in _UNITS and w.upper() not in _VN_ACRONYM


class Pronouncer:
    def __init__(self):
        self.lock = threading.Lock()
        self.user: dict[str, str] = {}
        self.mine: dict[str, str] = {}       # phần "Sửa trong app"
        self.native_on = True                # VieNeu tự đọc tiếng Anh
        self.learned: dict[str, str] = {}
        self.user_path: Path | None = None
        self.learn_path: Path | None = None
        self.pending: set[str] = set()
        self._user_mtime = 0.0
        self._phrase: dict[str, str] = {}
        self._maxn = 1
        self._rebuild()

    # ------------------------------------------------------------------ nạp / lưu
    def setup(self, data_dir: Path, cache_dir: Path):
        self.user_path = Path(data_dir) / "phat_am.txt"
        self.learn_path = Path(cache_dir) / "phat_am_tu_dong.json"
        if not self.user_path.exists():
            try:
                self.user_path.write_text(
                    "# Cách đọc từ tiếng Anh cho giọng đọc HDS-Play. Mỗi dòng:  Từ tiếng Anh = cách đọc tiếng Việt\n"
                    "# Ví dụ:\n# ComfyUI = com phi iu ai\n# Higgsfield = hích phiu\n", "utf-8")
            except OSError:
                pass
        try:
            self.learned = json.loads(self.learn_path.read_text("utf-8"))
        except (OSError, ValueError):
            self.learned = {}
        self._load_user()

    def _load_user(self):
        p = self.user_path
        if not p:
            return
        try:
            mt = p.stat().st_mtime
        except OSError:
            return
        if mt == self._user_mtime:
            return
        self._user_mtime = mt
        d, mine, in_mine = {}, {}, False
        for ln in p.read_text("utf-8", errors="replace").splitlines():
            if ln.lstrip().startswith("# ==="):
                in_mine = ln.strip() == MY_SECTION
            if "=" in ln and not ln.lstrip().startswith("#"):
                k, v = ln.split("=", 1)
                k = self._key(k)
                if k and v.strip():
                    d[k] = v.strip()
                    if in_mine:
                        mine[k] = v.strip()
        d.update(mine)
        self.user, self.mine = d, mine
        self._rebuild()

    @staticmethod
    def _key(word: str) -> str:
        return " ".join(word.strip().lower().replace("-", " - ").split()).replace(" - ", "-")

    def set_reading(self, word: str, reading: str):
        """Ghi cách đọc của một từ vào phần "Sửa trong app". Để trống = bỏ phần tự sửa, quay về cách đọc mặc định."""
        key, reading = self._key(word), " ".join(reading.split())
        if not key or not self.user_path or "=" in word:
            return
        try:
            lines = self.user_path.read_text("utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        if MY_SECTION not in (ln.strip() for ln in lines):
            lines += ["", MY_SECTION]
        at = next(i for i, ln in enumerate(lines) if ln.strip() == MY_SECTION)
        end = next((i for i in range(at + 1, len(lines)) if lines[i].lstrip().startswith("# ===")), len(lines))
        kept = [ln for ln in lines[at + 1:end] if "=" not in ln or self._key(ln.split("=", 1)[0]) != key]
        while kept and not kept[-1].strip():
            kept.pop()
        if reading:
            kept.append(f"{' '.join(word.split())} = {reading}")
        tmp = self.user_path.with_suffix(".tmp")
        tmp.write_text("\n".join([*lines[:at + 1], *kept, *([""] if end < len(lines) else []), *lines[end:]]) + "\n", "utf-8")
        tmp.replace(self.user_path)
        self._user_mtime = 0.0
        self._load_user()

    def reading_of(self, word: str) -> str:
        """Cách đọc người dùng đã tự đặt cho từ này (chưa đặt thì rỗng)."""
        self._load_user()
        return self.mine.get(self._key(word), "")

    def foreign_words(self, text: str) -> list[str]:
        """Các tên / từ nước ngoài trong câu, tên nhiều chữ gộp lại (James Bond), để gợi ý khi sửa cách đọc."""
        out, run = [], []

        def flush():
            while run and _VI_SYLLABLE.match(run[0].group(0).lower()):      # "Anh James Bond" → bỏ "Anh"
                run.pop(0)
            if run:
                out.append(text[run[0].start():run[-1].end()])
            run.clear()
        for m in _WORD.finditer(text or ""):
            w = m.group(0)
            if w.isdigit():
                flush()
                continue
            if run and not (w[0].isupper() and run[-1].group(0)[0].isupper() and text[run[-1].end():m.start()] == " "):
                flush()
            run.append(m)
        flush()
        return list(dict.fromkeys(out))

    def changed_words(self, text: str, spoken: str, native: bool) -> list[tuple[str, str]]:
        """So câu phụ đề với cách đọc người dùng vừa viết: [(từ nước ngoài, cách đọc mới)] để nhớ cho mọi video.
        Chỉ lấy từ nước ngoài; đổi chữ Việt là chuyện của riêng câu đó."""
        def cut(s):
            return [x for x in (w.strip(".,;:!?…\"“”'()[]") for w in s.split()) if x]
        a, b = cut(text), cut(spoken)
        out = []
        ops = difflib.SequenceMatcher(None, [x.lower() for x in a], [x.lower() for x in b], autojunk=False).get_opcodes()
        for op, i1, i2, j1, j2 in ops:
            old, new = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            if op != "replace" or i2 - i1 > 4 or not all(_WORD.fullmatch(w) for w in a[i1:i2]):
                continue
            if all(_VI_SYLLABLE.match(w.lower()) and w.islower() for w in a[i1:i2]):
                continue
            usual = re.sub(r"</?en>", "", self.normalize_native(old) if native else self.normalize(old))
            if new.lower() != usual.lower():
                out.append((old, new))
        return out

    def _rebuild(self):
        """Bảng cụm từ (khoá viết thường): danh sách dựng sẵn < tên riêng < từ điển của bạn."""
        t = {}
        t.update(BUILTIN)
        t.update(_NAMES)
        t.update(self.user)
        with self.lock:
            self._phrase = t
            self._maxn = max([len(k.split()) for k in t] + [1])

    # ------------------------------------------------------------------ đổi câu cho giọng đọc
    def normalize(self, text: str) -> str:
        self._load_user()
        s = self._pass(text)
        if _base_rules:
            s = self._pass(_base_rules(s))   # số, đuôi file, ký hiệu (%…); luật cũ có thể để lại chữ Anh → tra lại
        return re.sub(r"\s{2,}", " ", s).strip()

    def normalize_native(self, text: str) -> str:
        """Cho bộ đọc hiểu tiếng Anh (VieNeu): giữ nguyên từ tiếng Anh, chỉ đổi những gì nó đọc sai."""
        self._load_user()
        toks = list(_WORD.finditer(text))
        phrase, maxn = self._phrase, self._maxn
        out, held, pos, i = [], [], 0, 0

        def hold(s: str) -> str:
            """Thay bằng một ký tự giữ chỗ để bộ luật cũ (đổi "pro" → "pờ rô"…) không đụng vào."""
            if len(held) >= 6000:
                return s
            held.append(s)
            return chr(0xE000 + len(held) - 1)
        while i < len(toks):
            n, v = 1, None
            for k in range(min(maxn, len(toks) - i), 0, -1):
                if any(not _JOIN.match(text[toks[j].end():toks[j + 1].start()]) for j in range(i, i + k - 1)):
                    continue
                words = [t.group(0) for t in toks[i:i + k]]
                key = " ".join(words).lower()
                if key in self.mine:
                    n, v = k, self.mine[key]
                    break
                if k == 1 and _VI_SYLLABLE.match(key) and not words[0].isupper() and not _mixed_case(words[0]):
                    break
                if key in phrase and not self._reads_itself(words):
                    n, v = k, phrase[key]
                    break
            if v is None:
                w = toks[i].group(0)
                if (not any(c.isalpha() for c in w) or "." in w
                        or (_VI_SYLLABLE.match(w.lower()) and not w.isupper() and not _mixed_case(w))):
                    i += 1            # số, tên file, chữ Việt không dấu: để bộ luật cũ và bộ đọc lo
                    continue
                v = self._native_word(w)
            out += [text[pos:toks[i].start()], hold(v)]
            pos = toks[i + n - 1].end()
            i += n
        s = "".join(out) + text[pos:]
        if _base_rules:
            s = _base_rules(s)
        s = re.sub("[\ue000-\uf7ff]", lambda m: held[ord(m.group(0)) - 0xE000] if ord(m.group(0)) - 0xE000 < len(held) else "", s)
        return re.sub(r"\s{2,}", " ", s).strip()

    @staticmethod
    def _reads_itself(words: list[str]) -> bool:
        """Cụm chỉ gồm từ tiếng Anh thật: bộ đọc tự phát âm đúng hơn cách viết âm Việt trong bảng."""
        def ok(w: str) -> bool:
            if w.isupper() and (len(w) < 4 or len(w) <= 5 and w.lower() not in _CMU):
                return False                 # viết tắt
            return w.lower() in _RAW_OK or (w.isalpha() and w.lower() in _CMU and not _mixed_case(w))
        parts = [p for w in words for p in w.replace("’", "'").removesuffix("'s").split("-") if p]
        good = [ok(p) for p in parts]
        # "Tom Cruise", "Iron Man": Tom, Man trùng âm tiết Việt nên không có trong bảng, nhưng đứng cạnh từ tiếng Anh
        return any(good) and all(g or (_VI_SYLLABLE.match(p.lower()) and not p.isupper()) for g, p in zip(good, parts))

    def _native_word(self, w: str) -> str:
        """Một chữ lẻ không có trong bảng: để nguyên, trừ viết tắt và chữ ghép kỹ thuật."""
        if _is_acronym(w):
            w = w.upper()
        if w.isalpha() and w.isupper() and 2 <= len(w) <= 5:
            if w in _VN_ACRONYM:
                return w
            if len(w) >= 4 and w.lower() in _CMU and not _NO_VOWEL.match(w):
                return w.capitalize()        # tiêu đề viết hoa: JAMES → James
            return f"<en>{' '.join(w)}</en>"
        if self._reads_itself([w]):
            return w
        if not w.isalpha() or _mixed_case(w):
            stem = re.sub(r"['’]s$", "", w)
            if stem.replace("-", "").isalpha() and all(len(p) > 1 for p in stem.split("-")) and not any(map(_mixed_case, stem.split("-"))):
                return w                     # Spider-Man
            if re.fullmatch(r"(?:Mc|Mac|O['’]|De|La|Van)[A-Z][a-z]+", stem):
                return w                     # McDonald, O'Neal
            return self._compound(w) or w
        return w

    def _pass(self, text: str) -> str:
        toks = list(_WORD.finditer(text))
        out, pos, i = [], 0, 0
        phrase, maxn = self._phrase, self._maxn
        while i < len(toks):
            hit = None
            # cụm dài nhất trước (tối đa maxn chữ, chỉ nối bằng dấu cách / gạch nối)
            for n in range(min(maxn, len(toks) - i), 0, -1):
                if n > 1 and any(not _JOIN.match(text[toks[j].end():toks[j + 1].start()]) for j in range(i, i + n - 1)):
                    continue
                key = " ".join(t.group(0).lower() for t in toks[i:i + n])
                if key in self.mine:
                    hit = (n, self.mine[key])
                    break
                if n == 1 and _VI_SYLLABLE.match(key) and not toks[i].group(0).isupper() and not _mixed_case(toks[i].group(0)):
                    # chữ trùng âm tiết tiếng Việt không dấu ("ai", "pin", "fan"…) → giữ nguyên, kẻo đọc nhầm câu Việt
                    break
                v = phrase.get(key)
                if v is None and n == 1:
                    v = self._single(toks[i].group(0))
                if v is not None:
                    hit = (n, v)
                    break
            if hit:
                n, v = hit
                out.append(text[pos:toks[i].start()])
                out.append(v)
                pos = toks[i + n - 1].end()
                i += n
            else:
                i += 1
        out.append(text[pos:])
        return "".join(out)

    def _single(self, w: str) -> str | None:
        """Một chữ lẻ: viết tắt IN HOA → đọc từng chữ cái; từ tiếng Anh → CMU / từ tự học; tiếng Việt không dấu → giữ."""
        if _is_acronym(w):
            w = w.upper()
        if 2 <= len(w) <= 5 and w.isalpha() and w.isupper():
            return " ".join(LETTERS[c.lower()] for c in w)
        lw = w.lower()
        if not lw.isalpha():
            if lw.endswith(("'s", "’s")) and lw[:-2].isalpha():
                lw = lw[:-2]
                if lw in self._phrase:
                    return self._phrase[lw]
            elif "-" in w or any(c.isdigit() for c in w):
                return self._compound(w)
            else:
                return None
        if _VI_SYLLABLE.match(lw) and not _mixed_case(w):
            return None
        v = _CMU.get(lw) or self.learned.get(lw)
        if v is None and lw.endswith("s"):
            v = _CMU.get(lw[:-1]) or self.learned.get(lw[:-1])
        if v is None and _mixed_case(w):
            return self._compound(w)
        return v

    def _compound(self, w: str) -> str | None:
        """Chữ ghép: k-means, Q-learning, FlashAttention-2, BatchNorm, ReLU, DiT, cuDNN, GPT4o…
        Tách theo gạch nối / chữ hoa / chữ số rồi đọc từng phần; phần không biết đọc → đánh vần chữ cái."""
        parts = re.findall(r"[A-Z]{2,}(?=[A-Z][a-z]|\d|\b|$)|[A-Z]?[a-z]+|[A-Z]+|\d+", w)
        if not parts:
            return None
        out = []
        for p in parts:
            lp = p.lower()
            if p.isdigit():
                out.append(p)
            elif lp in self._phrase:
                out.append(self._phrase[lp])
            elif len(p) >= 3 and not (p.isupper() and len(p) <= 5) and (_CMU.get(lp) or self.learned.get(lp)):
                out.append(_CMU.get(lp) or self.learned.get(lp))
            elif p.isupper() or len(p) == 1:
                out.append(" ".join(LETTERS[c] for c in lp))   # LU → eo iu, Q → kiu
            else:
                out.append(p)   # chữ thường không có trong từ điển (to, of, chain…) → để nguyên
        if all(o == p for o, p in zip(out, parts)):
            return None
        return " ".join(out)

    # ------------------------------------------------------------------ học từ mới
    def unknown_words(self, texts) -> list[str]:
        """Từ tiếng Anh chưa có trong bảng nào (để model dịch phiên âm giúp)."""
        out = []
        for t in texts:
            for m in _WORD.finditer(t or ""):
                w = m.group(0)
                lw = w.lower()
                if (len(w) < 3 or not w.isalpha() or w.isupper() or lw in self.pending or lw in self._phrase
                        or lw in _CMU or lw in self.learned or _VI_SYLLABLE.match(lw)):
                    continue
                out.append(w)
        return list(dict.fromkeys(out))[:20]

    def learn_async(self, words: list[str], base_url: str):
        words = [w for w in words if w.lower() not in self.pending]
        if not words or not base_url:
            return
        self.pending.update(w.lower() for w in words)
        threading.Thread(target=self._learn, args=(words, base_url), daemon=True).start()

    def _learn(self, words: list[str], base_url: str):
        prompt = (
            "Viết cách người Việt đọc các từ tiếng Anh sau, bằng âm tiết tiếng Việt có dấu, tách từng âm tiết bằng dấu cách. "
            "Chỉ trả về JSON dạng {\"từ\": \"cách đọc\"}. Ví dụ: {\"workflow\": \"uốc phờ lâu\", \"Nvidia\": \"en vi đi a\", "
            "\"upload\": \"ắp lốt\", \"Higgsfield\": \"hích phiu\"}.\nCác từ: " + ", ".join(words))
        body = json.dumps({"messages": [{"role": "user", "content": prompt}], "temperature": 0.1,
                           "max_tokens": 600}).encode()
        try:
            req = urllib.request.Request(base_url.rstrip("/") + "/v1/chat/completions", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                content = json.loads(r.read())["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", content, re.S)
            got = json.loads(m.group(0)) if m else {}
        except Exception:   # noqa: BLE001
            got = {}
        new = {}
        for k, v in got.items():
            if (isinstance(k, str) and isinstance(v, str) and k.lower() in {w.lower() for w in words}
                    and _SAFE.match(v.strip()) and not reading_ok(v.strip())):   # chỉ nhận âm tiết tiếng Việt hợp lệ
                new[k.lower()] = v.strip()
        with self.lock:
            self.learned.update(new)
            for w in words:
                self.pending.discard(w.lower())
        if new and self.learn_path:
            try:
                self.learn_path.write_text(json.dumps(self.learned, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
            except OSError:
                pass


PRON = Pronouncer()
