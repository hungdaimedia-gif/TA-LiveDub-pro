"""Gọi model dịch và dịch phụ đề theo lô (port từ Translator.swift, BatchTranslator.swift, RemoteLM.swift).

- OpenAICompatibleTranslator: llama.cpp (tích hợp), LM Studio, OpenAI, Gemini… (/chat/completions, streaming).
- RawCompletionTranslator: dự phòng /v1/completions khi cổng chat của LM Studio lỗi với một số model.
- AnthropicTranslator: Claude (Messages API).
- BatchTranslator: lô 10 câu đánh số "N| …", dặn số từ tối đa theo thời lượng câu; lệch dòng thì chia đôi.
Mọi hàm đều chặn (chạy trên luồng nền); `cancel` (threading.Event) để huỷ giữa chừng.
"""
import json
import re
import socket
import time
import urllib.error
import urllib.request

from .models import LANGUAGES
from .guide import CHINESE_NAME_RULES, PINYIN_RULE, is_chinese, copies_example, reads_like_hv, han_viet
from .textutil import SKIP_TOKEN, is_skip, is_sound_tag, looks_hallucinated


class TranslatorError(Exception):
    def __init__(self, msg: str, http: int | None = None, net: str | None = None):
        super().__init__(msg)
        self.http = http      # mã HTTP nếu máy chủ trả lỗi
        self.net = net        # "timeout" | "refused" | "dns" | "other" nếu lỗi mạng


class Cancelled(Exception):
    pass


# ======================================================================= dọn câu trả lời

_STRAY = re.compile("[֐-ࣿऀ-෿฀-໿ༀ-႟ក-៿]+")


def clean(raw: str) -> str:
    """Bỏ <think>…</think>; xoá chữ Thái/Ả Rập/Hindi… model nhỏ hay chèn vào câu tiếng Việt."""
    s = raw
    i = s.find("<think>")
    if i >= 0:
        j = s.find("</think>", i)
        if j < 0:
            return ""
        s = s[:i] + s[j + len("</think>"):]
    return _STRAY.sub("", s).strip()


def trim_repetition(text: str) -> tuple[str, bool]:
    """Cuối chuỗi có cụm 1–4 từ lặp liền nhau ≥ 5 lần → cắt phần lặp."""
    words = text.split()
    if len(words) < 10:
        return text, False
    for n in range(1, 5):
        unit = words[-n:]
        repeats, start = 1, len(words) - n
        while start - n >= 0 and words[start - n:start] == unit:
            repeats += 1
            start -= n
        if repeats >= 5:
            return " ".join(words[:start + n]).rstrip(" ,;:") + "…", True
    return text, False


MAX_SECONDS = 25

SAFE_RULES = (
    " Content rule (public TikTok livestream): only replace words that break platform rules — swear words, "
    "slurs, sexual words, and insults about a person's looks, intelligence, race, religion, gender, sexuality "
    "or disability — with a neutral or mild word (\"khỉ thật\", \"chết tiệt\", \"tên kia\"). "
    "Everything else must sound exactly as it would without this rule: keep each character's tone, attitude "
    "and emotion — angry lines stay angry, orders stay short and blunt, casual talk stays casual. "
    "Do not make the speech more polite: never add ạ, dạ, vâng, thưa, nhé, nha, nào or other softeners "
    "that the original line does not have. Game violence in the story is fine."
)


def single_system(source: str, safe: bool) -> str:
    return (
        "You are a real-time subtitle translator for video games and videos. "
        f"Translate the {LANGUAGES.get(source, LANGUAGES['auto'])[1]} text the user gives you into natural, "
        "conversational Vietnamese. "
        "The text comes from OCR or speech recognition and may contain small recognition errors; silently fix obvious ones. "
        "Never translate character names or proper nouns: keep them exactly as written (Price stays Price, Soap stays Soap). "
        "If the text has several lines, translate each line on its own line, keeping the same number of lines. "
        "Codes like N1, N2 stand for character names: copy them unchanged. "
        "If the text is not real dialogue or narration (random characters, HUD numbers, menu labels, garbled OCR), "
        f"output exactly {SKIP_TOKEN} and nothing else. Never invent lines and never continue the previous lines. "
        "Output ONLY the translation: no quotes, no notes, no explanations, no original text."
    ) + (CHINESE_NAME_RULES if source.startswith("zh") else PINYIN_RULE) + (SAFE_RULES if safe else "")


def single_user(text: str, context, names) -> str:
    s = ""
    if context:
        s += "Previous lines (context only, do not translate again):\n"
        s += "".join(f"- {o} => {t}\n" for o, t in context)
        s += "\n"
    if names:
        s += f"Character names (keep exactly as written, never translate): {', '.join(names)}\n\n"
    return s + f"Translate this:\n{text}"


# ======================================================================= HTTP

def _open(url: str, headers: dict, body: dict | None, timeout: float):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = e.read(1500).decode("utf-8", "replace")
        raise TranslatorError(f"HTTP {e.code}: {detail[:300]}", http=e.code) from None
    except urllib.error.URLError as e:
        raise _net_error(url, e.reason) from None
    except (socket.timeout, TimeoutError) as e:
        raise _net_error(url, e) from None


def _net_error(url, reason) -> TranslatorError:
    r = str(reason).lower()
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in r:
        kind = "timeout"
    elif "refused" in r or "10061" in r:
        kind = "refused"
    elif isinstance(reason, socket.gaierror) or "getaddrinfo" in r or "name or service" in r or "11001" in r:
        kind = "dns"
    else:
        kind = "other"
    return TranslatorError(f"Không kết nối được {url}: {reason}", net=kind)


def get_json(url: str, key: str = "", timeout: float = 4):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    with _open(url, headers, None, timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _sse(resp, cancel):
    for raw in resp:
        if cancel is not None and cancel.is_set():
            raise Cancelled
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            yield json.loads(payload)
        except ValueError:
            continue


# ======================================================================= bộ dịch

class _Streaming:
    """Phần chung: gom chữ streaming, dừng khi quá giờ / model bắt đầu lặp."""

    def _collect(self, resp, cancel, max_seconds, piece_of, on_partial=None) -> str:
        acc, started = "", time.monotonic()
        with resp:
            for obj in _sse(resp, cancel):
                if time.monotonic() - started > max_seconds:
                    break
                if "error" in obj:
                    err = obj["error"]
                    raise TranslatorError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
                piece = piece_of(obj)
                if piece:
                    acc += piece
                    cleaned, looping = trim_repetition(clean(acc))
                    if cleaned and on_partial:
                        on_partial(cleaned)
                    if looping:
                        acc = cleaned
                        break
        result = trim_repetition(clean(acc))[0]
        if not result:
            raise TranslatorError("Model không trả về nội dung")
        return result

    def translate(self, text, source, context=(), names=(), safe=False, cancel=None) -> str:
        return self.complete(single_system(source, safe), single_user(text, list(context), names),
                             min(512, max(96, len(text) * 3)), MAX_SECONDS, cancel=cancel, timeout=20)


class OpenAICompatibleTranslator(_Streaming):
    def __init__(self, base_url: str, api_key: str | None, model: str, disable_reasoning: bool = False):
        self.base_url = base_url.strip().rstrip("/")
        self.api_key = api_key
        self.model = model.strip()
        self.disable_reasoning = disable_reasoning

    def complete(self, system, user, max_tokens, max_seconds, cancel=None, timeout=60) -> str:
        if not self.base_url.startswith("http"):
            raise TranslatorError("Base URL không hợp lệ")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {"model": self.model, "stream": True,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.disable_reasoning:
            # Model local: tắt "suy nghĩ", phạt lặp từ, giới hạn độ dài.
            body.update({"reasoning_effort": "none", "max_tokens": max_tokens, "temperature": 0.3,
                         "repeat_penalty": 1.15, "frequency_penalty": 0.3})
        resp = _open(self.base_url + "/chat/completions", headers, body, timeout)

        def piece(obj):
            ch = obj.get("choices") or []
            return (ch[0].get("delta") or {}).get("content") if ch else None
        return self._collect(resp, cancel, max_seconds, piece)


class RawCompletionTranslator(_Streaming):
    """Dự phòng khi cổng chat của máy chủ lỗi: gọi /v1/completions với khuôn hội thoại tự soạn."""

    def __init__(self, base_url: str, api_key: str | None, model: str, arch: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        a = (arch or "").lower()
        self.template = ("gemma" if "gemma" in a else "llama3" if "llama" in a else "qwen3" if "qwen3" in a else "chatml")

    def _prompt(self, system, user):
        if self.template == "gemma":
            return f"<start_of_turn>user\n{system}\n\n{user}<end_of_turn>\n<start_of_turn>model\n", ["<end_of_turn>"]
        if self.template == "llama3":
            return ("<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n" + system + "<|eot_id|>"
                    "<|start_header_id|>user<|end_header_id|>\n\n" + user
                    + "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n", ["<|eot_id|>"])
        think = "<think>\n\n</think>\n\n" if self.template == "qwen3" else ""   # khối think rỗng = tắt suy nghĩ
        return (f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n<|im_start|>assistant\n{think}",
                ["<|im_end|>", "<|im_start|>"])

    def complete(self, system, user, max_tokens, max_seconds, cancel=None, timeout=60) -> str:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        text, stop = self._prompt(system, user)
        body = {"model": self.model, "prompt": text, "stream": True, "max_tokens": max_tokens, "temperature": 0.3,
                "repeat_penalty": 1.15, "frequency_penalty": 0.3, "stop": stop}
        resp = _open(self.base_url + "/completions", headers, body, timeout)

        def piece(obj):
            ch = obj.get("choices") or []
            return ch[0].get("text") if ch else None
        return self._collect(resp, cancel, max_seconds, piece)


class AnthropicTranslator(_Streaming):
    def __init__(self, api_key: str, model: str, base_url: str = ""):
        self.api_key = api_key
        self.model = model.strip()
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")

    def complete(self, system, user, max_tokens, max_seconds, cancel=None, timeout=60) -> str:
        if not self.api_key:
            raise TranslatorError("Chưa nhập API key")
        headers = {"content-type": "application/json", "x-api-key": self.api_key,
                   "anthropic-version": "2026-10-21"}
        body = {"model": self.model, "max_tokens": max(1024, max_tokens), "stream": True, "system": system,
                "messages": [{"role": "user", "content": user}], "output_config": {"effort": "low"}}
        if self.model.startswith(("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5")):
            headers["anthropic-beta"] = "server-side-fallback-2026-07-01"
            body["fallbacks"] = "default"
        acc, refused, started = "", False, time.monotonic()
        with _open(self.base_url + "/v1/messages", headers, body, timeout) as resp:
            for obj in _sse(resp, cancel):
                if time.monotonic() - started > max_seconds:
                    break
                kind = obj.get("type")
                if kind == "content_block_delta":
                    d = obj.get("delta") or {}
                    if d.get("type") == "text_delta":
                        acc += d.get("text", "")
                elif kind == "message_delta":
                    refused = refused or (obj.get("delta") or {}).get("stop_reason") == "refusal"
                elif kind == "error":
                    raise TranslatorError((obj.get("error") or {}).get("message", "unknown"))
        result = clean(acc)
        if not result:
            raise TranslatorError("Model từ chối dịch đoạn này" if refused else "Model không trả về nội dung")
        return result


# ======================================================================= dịch theo lô

BATCH_SIZE = 10
CONTEXT_SIZE = 3
_NUM_LINE = re.compile(r"^\s*(?:-\s*)?(\d{1,3})\s*[|｜:.)\]]\s?(.*)$")


def word_budget(seconds: float) -> int:
    """Giọng Việt đọc ~3,6 âm tiết/giây; được nhanh lên tới ×1,3 → lấy 3,8 từ/giây làm trần."""
    return max(2, int(round(max(0.5, seconds) * 3.8)))


def parse_numbered(raw: str, count: int) -> list[str] | None:
    """ "1| …\\n2| …" → đúng `count` dòng theo thứ tự, hoặc None nếu thiếu / thừa / trùng số."""
    m: dict[int, str] = {}
    for line in raw.splitlines():
        g = _NUM_LINE.match(line)
        if not g:
            continue
        n, text = int(g.group(1)), g.group(2).strip()
        for _ in range(3):   # model nhỏ đôi khi chép lại "[2.5s]", "N|" hoặc lặp số
            text = re.sub(r"^\[\d+(\.\d+)?s[^\]]*\]\s*", "", text)
            text = re.sub(r"^(?:N|\d{1,3})?\s*[|｜]\s*", "", text)
        if n in m:
            return None
        m[n] = text
    if len(m) != count or any(i not in m for i in range(1, count + 1)):
        return None
    return [m[i] for i in range(1, count + 1)]


def _norm(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


def looks_shifted(lines, items, context) -> bool:
    """Model chép lại câu ngữ cảnh hoặc hai dòng trùng nhau → các dòng đã bị xô lệch."""
    ctx = {_norm(t) for _, t in context if len(_norm(t)) >= 8}
    seen = {}
    for line, (text, _) in zip(lines, items):
        n = _norm(line)
        if len(n) < 8:
            continue
        if n in ctx:
            return True
        if n in seen and _norm(seen[n]) != _norm(text):
            return True
        seen[n] = text
    return False


_VI_LETTERS = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.I)


def needs_vi_title(title: str) -> bool:
    """Tên video có chữ và chưa phải tiếng Việt."""
    return any(ch.isalpha() for ch in title or "") and not _VI_LETTERS.search(title)


def translate_title(translator, title: str, cancel=None, glossary=None) -> str:
    """Tên video → tiếng Việt. Không được thì trả về rỗng (cứ hiện tên gốc)."""
    text = " ".join(title.split())[:300]
    terms = glossary.match([text]) if glossary is not None else []
    hints = ""
    if is_chinese(text) and (hv := han_viet(text)):
        hints += (f"\n\nHán-Việt reading (use it only to spell people, place and martial-art names; translate everything "
                  f"else by meaning): {hv}")
    if terms:
        hints += "\n\nRequired terms:\n" + "\n".join(f"{a} = {b}" for a, b in terms)
    raw = translator.complete(
        "You translate video titles into natural, concise Vietnamese, the way a Vietnamese YouTube channel would write them. "
        "Keep product and tool names (AI, Blender, iPhone) in English. Chinese personal names use Hán-Việt. "
        "Drop hashtags. Reply with the Vietnamese title only: one line, no quotes, no notes.",
        text + hints, 120, 30, cancel)
    line = next((x for x in (raw or "").splitlines() if x.strip()), "")
    line = re.sub(r"^(tiêu đề|title)\s*:\s*", "", line.strip().strip("*").strip(), flags=re.I).strip(" \"“”'「」《》")
    if not line or len(line) > 200 or is_chinese(line) or line.lower() == title.strip().lower():
        return ""
    return line


class BatchTranslator:
    """items: [(câu gốc, số giây để đọc)] → [bản dịch | None (không phải lời thoại)]."""

    def __init__(self, translator, source="en", names=(), safe=False, title="", glossary=None):
        self.t = translator
        self.source = source
        self.names = list(names)
        self.safe = safe
        self.title = (title or "").strip()[:160]   # tên video: cho model biết đang dịch chủ đề gì
        self.glossary = glossary                  # bảng thuật ngữ / tên nhân vật (data\\thuat_ngu.txt)
        self._zh = False

    def _source_of(self, texts) -> str:
        """Chọn "Ngôn ngữ khác" mà câu toàn chữ Hán → nói thẳng với model là tiếng Trung, dịch chắc hơn."""
        if self.source == "auto" and any(is_chinese(t) for t in texts):
            return "zh-Hans"
        return self.source

    def translate(self, items, context, cancel=None) -> list[str | None]:
        # Câu trước mà dịch hỏng kiểu phiên âm thì đừng đưa làm mẫu: model sẽ bắt chước, hỏng dây chuyền cả đoạn.
        context = [(o, t) for o, t in context if not reads_like_hv(o, t)]
        result = [None] * len(items)
        todo = [i for i, (text, _) in enumerate(items) if not is_sound_tag(text)]
        if todo:
            out = self._run([items[i] for i in todo], list(context), cancel)
            for k, i in enumerate(todo):
                result[i] = out[k]
        return result

    def _run(self, items, context, cancel):
        if len(items) == 1:
            return [self._single(items[0], context, cancel)]
        self._zh = self._source_of([t for t, _ in items]).startswith("zh")
        raw = self.t.complete(self._system(items), self._user(items, context),
                              min(3072, 64 + sum(len(t) * 3 + 24 for t, _ in items)), 90, cancel=cancel)
        lines = parse_numbered(raw, len(items))
        if lines is not None and not looks_shifted(lines, items, context):
            return [self._accept(line, it, context, cancel) for line, it in zip(lines, items)]
        mid = len(items) // 2   # lệch số dòng → chia đôi
        a = self._run(items[:mid], context, cancel)
        ctx2 = context + [(it[0], t) for it, t in zip(items[:mid], a) if t]
        b = self._run(items[mid:], ctx2[-CONTEXT_SIZE:], cancel)
        return a + b

    def _accept(self, line, item, context, cancel):
        t = clean(re.sub(r"〔HV:[^〕]*〕", "", line))   # model lỡ chép lại gợi ý Hán-Việt
        if is_skip(t):
            return None
        if not t or looks_hallucinated(item[0], t) or reads_like_hv(item[0], t) or copies_example(item[0], t):
            return self._single(item, context, cancel)
        return t

    def _single(self, item, context, cancel):
        src = self._source_of([item[0]])
        # Lần 2 bỏ ngữ cảnh. Vẫn chỉ ra phiên âm thì thà im lặng còn hơn đọc một câu vô nghĩa.
        for ctx in (context, []):
            t = clean(self.t.translate(item[0], src, ctx, self._names_for(item[0]), self.safe, cancel=cancel))
            if not t or is_skip(t) or looks_hallucinated(item[0], t):
                return None
            if not reads_like_hv(item[0], t) and not copies_example(item[0], t):
                return t
        return None if reads_like_hv(item[0], t, sure=True) else t

    def _names_for(self, text: str) -> list[str]:
        """Dịch từng câu cũng phải theo bảng tên / thuật ngữ như dịch theo lô."""
        terms = self.glossary.match([text]) if self.glossary is not None else []
        return self.names + [f"{a} → {b}" for a, b in terms]

    def _system(self, items) -> str:
        name = LANGUAGES.get(self._source_of([t for t, _ in items]), LANGUAGES["auto"])[1]
        return (
            "You are translating video subtitles into Vietnamese for a voice-over (dubbing). "
            f"The user sends numbered {name} subtitle lines like `1| [2.5s, max 9 words] text`: the seconds are how long "
            "the narrator has to say the line, and \"max N words\" is the longest Vietnamese translation (counted in Vietnamese words, "
            "i.e. syllables) that fits in that time. Translate each line into natural, conversational spoken Vietnamese within that "
            "word limit: keep it concise, drop filler words and polite particles (ạ, nhé, đấy, rồi đấy), never add content. "
            "Each line may be only part of a sentence: translate it so the lines read smoothly in order, "
            "but translate ONLY the exact words in THAT line—never guess or borrow words from the next line, so adjacent lines never duplicate meaning. "
            "Keep character names and proper nouns exactly as written. Use consistent pronouns across lines. "
            "Reply with exactly one line per input line, using the same numbers in the same order: the number, a `|`, "
            "then only the Vietnamese translation of THAT line. Example reply for 2 input lines:\n"
            "1| Xin chào các bạn.\n"
            "2| Hôm nay chúng ta nói về vũ trụ.\n"
            "Never merge, split or skip numbers. Never repeat the context lines. "
            f"If a line is not speech (music, sound effects, noise tags), write its number then `| {SKIP_TOKEN}`. "
            "Output ONLY the numbered lines: no notes, no original text, no seconds."
            + (f" The video is titled \"{self.title}\": use it to understand the topic and pick the right terms." if self.title else "")
            + " If a Glossary is given, always use exactly those translations for those terms and names."
        ) + (CHINESE_NAME_RULES if self._zh else PINYIN_RULE) + (SAFE_RULES if self.safe else "")

    def _user(self, items, context) -> str:
        s = ""
        if context:
            s += "Previous lines (context only, do not translate again):\n"
            s += "".join(f"- {o} => {t}\n" for o, t in context[-CONTEXT_SIZE:])
            s += "\n"
        if self.names:
            s += f"Names to keep exactly as written: {', '.join(self.names)}\n\n"
        if self.glossary is not None:
            terms = self.glossary.match([t for t, _ in items] + [o for o, _ in context[-CONTEXT_SIZE:]])
            if terms:
                s += "Glossary (use exactly):\n" + "".join(f"- {a} → {b}\n" for a, b in terms) + "\n"
        s += f"Translate these {len(items)} lines:\n"
        for i, (text, sec) in enumerate(items, 1):
            line = text.replace(chr(10), ' ')
            # Không kèm phiên âm Hán-Việt cả câu nữa: Gemma 4B chép luôn phần đó làm bản dịch.
            s += f"{i}| [{max(0.5, sec):.1f}s, max {word_budget(sec)} words] {line}\n"
        return s
