"""
Centralized TTS Pronunciation Rules for VieNeu-TTS (Vietnamese + English Tech Terms).
- On-screen text & .srt subtitles ALWAYS stay clean standard English (MCP, ICM, AGENTS.md, API...).
- Right before calling `tts.infer(...)`, pass text through `normalize_for_tts(text)` so VieNeu-TTS
  pronounces uppercase English acronyms and file extensions cleanly in English letter-by-letter phonetics.
"""
import re

# 1. File names / extensions (applied FIRST before standalone acronym rules)
FILE_PATTERNS = [
    (r"\bAGENTS\.md\b", "Agents chấm em đi"),
    (r"\bCLAUDE\.md\b", "Claude chấm em đi"),
    (r"\bCONTEXT\.md\b", "Context chấm em đi"),
    (r"\bREADME\.md\b", "Read me chấm em đi"),
    (r"\bSKILL\.md\b", "Skill chấm em đi"),
    (r"\.md\b", " chấm em đi"),
    (r"\.xlsx\b", " chấm ích eo ét ích"),
    (r"\.csv\b", " chấm xi ét vi"),
    (r"\.json\b", " chấm di sần"),
    (r"\.yaml\b", " chấm yam ồ"),
    (r"\.yml\b", " chấm yam ồ"),
    (r"\.tsx\b", " chấm ti ét ích"),
    (r"\.ts\b", " chấm ti ét"),
    (r"\.js\b", " chấm giây ét"),
    (r"\.py\b", " chấm pi oai"),
]

# 2. Uppercase / spaced English acronyms that VieNeu-TTS misreads if left raw
ACRONYM_PATTERNS = [
    # Độ phân giải: đọc từng chữ số + "pi" (720p -> "bảy hai không pi")
    (r"(?i)\b480p\b", "bốn tám không pi"),
    (r"(?i)\b720p\b", "bảy hai không pi"),
    (r"(?i)\b1080p\b", "một không tám không pi"),
    (r"(?i)\b1440p\b", "một bốn bốn không pi"),
    (r"(?i)\b2160p\b", "hai một sáu không pi"),
    (r"(?i)\b2K\b", "hai ca"),
    (r"(?i)\b4K\b", "bốn ca"),
    (r"(?i)\b8K\b", "tám ca"),
    (r"(?i)\bOpenAI\b", "Ô pân ây ai"),
    (r"(?i)\bAnthropic\b", "An thô pic"),
    (r"(?i)\bDeepSeek\b", "đíp sích"),
    (r"(?i)\bbeginners?\b", "bi gin nờ"),
    (r"(?i)\bprompts?\b", "pờ rom"),
    (r"(?i)\bpro\b", "pờ rô"),
    (r"(?i)\bfree\b", "phờ ri"),
    (r"(?i)\bollama\b", "ô la ma"),
    (r"(?i)\bgroq\b", "Gờ Rốc"),
    (r"\bN[\s\.-]?S[\s\.-]?A\b", "En ét ây"),
    # Keep English words like AI, Agent, Cloud, OpenRouter raw so VieNeu-TTS uses native English IPA
    (r"(?i)\btabs?\b", "táp"),
    (r"(?i)\btokens?\b", "tốc cần"),
    (r"(?i)\btok\b", "tốc cần"),
    (r"\bM[\s\.-]?I[\s\.-]?T\b", "Em ai ti"),
    (r"\bFP4\b", "ép pê bốn"),
    (r"\bM[\s\.-]?C[\s\.-]?P\b", "Em xi pi"),
    (r"\bI[\s\.-]?C[\s\.-]?M\b", "Ai xi em"),
    (r"\bA[\s\.-]?P[\s\.-]?I\b", "Ây pi ai"),
    (r"\bL[\s\.-]?L[\s\.-]?Ms?\b", "Eo eo em"),
    (r"\bC[\s\.-]?L[\s\.-]?I\b", "Xi el ai"),
    (r"\bS[\s\.-]?D[\s\.-]?K\b", "Ét đi cây"),
    (r"\bC[\s\.-]?R[\s\.-]?M\b", "Xi a em"),
    (r"\bL[\s\.-]?M[\s\.-]?S\b", "Eo em ét"),
    (r"\bC[\s\.-]?M[\s\.-]?S\b", "Xi em ét"),
    (r"\bS[\s\.-]?Q[\s\.-]?L\b", "Ét qui eo"),
    (r"\bC[\s\.-]?S[\s\.-]?V\b", "Xi ét vi"),
    (r"\bP[\s\.-]?D[\s\.-]?F\b", "Pi đi ép"),
    (r"\bU[\s\.-]?R[\s\.-]?L\b", "Iu a eo"),
    (r"\bH[\s\.-]?T[\s\.-]?M[\s\.-]?L\b", "Hát tê em eo"),
    (r"\bC[\s\.-]?S[\s\.-]?S\b", "Xi ét ét"),
    (r"\bJ[\s\.-]?S[\s\.-]?O[\s\.-]?N\b", "Di sần"),
    (r"\bV[\s\.-]?R[\s\.-]?A[\s\.-]?M\b", "Vi ram"),
    (r"\bG[\s\.-]?P[\s\.-]?U\b", "Gi pi iu"),
    (r"\bC[\s\.-]?P[\s\.-]?U\b", "Xi pi iu"),
    (r"\bT[\s\.-]?T[\s\.-]?S\b", "Ti ti ét"),
    (r"\bS[\s\.-]?R[\s\.-]?T\b", "Ét a ti"),
    (r"\bU[\s\.-]?I\b", "Iu ai"),
    (r"\bU[\s\.-]?X\b", "Iu ích"),
    (r"\bK[\s\.-]?P[\s\.-]?I\b", "Kây pi ai"),
    (r"\bR[\s\.-]?O[\s\.-]?I\b", "A ô ai"),
    (r"\bR[\s\.-]?A[\s\.-]?G\b", "Rác"),
    (r"\bS[\s\.-]?O[\s\.-]?P\b", "Ét ô pi"),
    (r"\bD[\s\.-]?B\b", "Đi bi"),
    (r"\bSaaS\b", "Sát"),
]

# 3. Currency & symbol cleanup for natural Vietnamese speech
SYMBOL_PATTERNS = [
    (r"\$0\b", "0 đồng"),
    (r"(\d+)\s*%", r"\1 phần trăm"),
    (r"\s{2,}", " "),
]


def _ratio_words(n: int) -> str:
    small = {0: "không", 1: "một", 2: "hai", 3: "ba", 4: "bốn", 5: "năm", 6: "sáu", 7: "bảy", 8: "tám", 9: "chín", 10: "mười"}
    if n in small:
        return small[n]
    if 11 <= n <= 19:
        return "mười " + ({5: "lăm"}.get(n - 10) or small[n - 10])
    tens, unit = divmod(n, 10)
    base = small[tens] + " mươi"
    if unit == 0:
        return base
    return base + " " + ({1: "mốt", 5: "lăm"}.get(unit) or small[unit])


# Tỉ lệ khung hình: 9:16 -> "chín trên mười sáu" (KHÔNG để TTS đọc thành giờ:phút)
_RATIOS = {(9, 16), (16, 9), (21, 9), (9, 21), (4, 5), (5, 4), (4, 3), (3, 4), (3, 2), (2, 3), (1, 1), (3, 1), (1, 3), (2, 1), (1, 2)}


def _ratio_sub(m):
    a, b = int(m.group(1)), int(m.group(2))
    if (a, b) in _RATIOS:
        return f"{_ratio_words(a)} trên {_ratio_words(b)}"
    return m.group(0)


def normalize_for_tts(text: str) -> str:
    """Convert acronyms/extensions/symbols into clean Vietnamese-English phonetic speech for VieNeu-TTS."""
    out = re.sub(r"(?<![\d:])(\d{1,2}):(\d{1,2})(?![\d:])", _ratio_sub, text)
    # Số thập phân tiếng Việt (2,1 / 0,72 / 1,3 -> "2 phẩy 1"), giữ nguyên dấu phẩy hàng nghìn như 10,000
    out = re.sub(r"(?<!\d)(\d+),(\d{1,2})(?!\d)", r"\1 phẩy \2", out)
    for pat, rep in FILE_PATTERNS:
        out = re.sub(pat, rep, out)
    for pat, rep in ACRONYM_PATTERNS:
        out = re.sub(pat, rep, out)
    for pat, rep in SYMBOL_PATTERNS:
        out = re.sub(pat, rep, out)
    return out.strip()


if __name__ == "__main__":
    samples = [
        "Kết nối MCP với Gmail và dùng ICM Architect cùng file AGENTS.md.",
        "Tiết kiệm 85% tiền API và $0 phí LMS, CRM, Vector DB.",
        "Chạy trên GPU 8GB VRAM, xuất file .csv và .json cực nhanh.",
        "Hỗ trợ M C P, I.C.M, CLI, SDK, LLM, UI/UX và PDF.",
    ]
    for s in samples:
        print("IN :", s)
        print("TTS:", normalize_for_tts(s))
        print("-" * 60)

