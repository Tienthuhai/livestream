from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

PUNCT_SPLIT_RE = re.compile(r"([,!?;:()\"'+])")
DOT_BOUNDARY_RE = re.compile(r"^(\.+)(.+)$|^(.+?)(\.+)$")
DISTRICT_ABBR_RE = re.compile(r"^q(1[0-2]|[1-9])$", re.IGNORECASE)
WARD_ABBR_RE = re.compile(r"^p(\d{1,2})$", re.IGNORECASE)

SIZE_WORDS = {"s", "m", "l", "xl", "xxl", "xxxl", "freesize", "free"}
SIZE_CUES = {"size", "sz", "cỡ", "co", "phom", "form"}
COLOR_CUES = {"màu", "mau"}
ORDER_VERBS = {"lấy", "lay", "chốt", "chot", "đặt", "dat", "mua", "giao", "ship", "đổi", "doi", "bỏ", "bo", "hủy", "huy"}
PRODUCT_HEADS = {"áo", "ao", "quần", "quan", "váy", "vay", "đầm", "dam", "chân", "chan", "túi", "tui", "giày", "giay", "mũ", "mu", "set", "bộ", "bo"}
COLOR_WORDS_NO_ACCENT = {"den", "trang", "do", "vang", "hong", "nau", "xam", "reu", "kem", "be", "xanh", "xanh nhat", "xanh dam"}


def to_nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def strip_accents(text: str) -> str:
    text = to_nfc(text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


@dataclass(frozen=True)
class RawToken:
    text: str
    start: int
    end: int
    is_punct: bool


@dataclass(frozen=True)
class NormToken:
    text: str
    raw_text: str
    raw_start: int
    raw_end: int
    accent_stripped: str
    is_punct: bool
    was_expanded: bool = False


@dataclass
class NormalizedComment:
    raw_nfc: str
    raw_tokens: list[RawToken]
    tokens: list[NormToken]
    normalized_text: str
    is_diacritic_less: bool


def tokenize_raw(text: str) -> tuple[str, list[RawToken]]:
    """Normalize to NFC and split punctuation while preserving exact character offsets."""
    raw_nfc = to_nfc(text)
    tokens: list[RawToken] = []

    for match in re.finditer(r"\S+", raw_nfc):
        chunk = match.group(0)
        chunk_start = match.start()
        # Split on core punctuation marks, keeping internal '-', '/', '.' intact initially
        pos = 0
        parts: list[tuple[str, int, int, bool]] = []
        for pm in PUNCT_SPLIT_RE.finditer(chunk):
            if pm.start() > pos:
                sub = chunk[pos : pm.start()]
                parts.append((sub, chunk_start + pos, chunk_start + pm.start(), False))
            parts.append((pm.group(0), chunk_start + pm.start(), chunk_start + pm.end(), True))
            pos = pm.end()
        if pos < len(chunk):
            sub = chunk[pos:]
            parts.append((sub, chunk_start + pos, chunk_start + len(chunk), False))

        # Further peel leading/trailing periods '.' (e.g. "nha." -> "nha", ".")
        # while keeping internal dots like "TP.HCM" or "Q.7"
        for sub, s, e, is_p in parts:
            if is_p:
                tokens.append(RawToken(sub, s, e, True))
                continue
            lead = 0
            while lead < len(sub) and sub[lead] == ".":
                tokens.append(RawToken(".", s + lead, s + lead + 1, True))
                lead += 1
            trail = len(sub)
            while trail > lead and sub[trail - 1] == ".":
                trail -= 1
            if lead < trail:
                tokens.append(RawToken(sub[lead:trail], s + lead, s + trail, False))
            for idx in range(trail, len(sub)):
                tokens.append(RawToken(".", s + idx, s + idx + 1, True))

    return raw_nfc, tokens


# Multi-word diacritic-less phrase expansions (lowercased ASCII -> list of canonical words)
MULTI_WORD_PHRASES: dict[tuple[str, ...], list[str]] = {
    ("ao", "thun"): ["áo", "thun"],
    ("ao", "so", "mi"): ["áo", "sơ", "mi"],
    ("so", "mi"): ["sơ", "mi"],
    ("ao", "khoac"): ["áo", "khoác"],
    ("ao", "len"): ["áo", "len"],
    ("ao", "croptop"): ["áo", "croptop"],
    ("quan", "jean"): ["quần", "jean"],
    ("quan", "tay"): ["quần", "tây"],
    ("quan", "short"): ["quần", "short"],
    ("chan", "vay"): ["chân", "váy"],
    ("vay", "hoa", "nhi"): ["váy", "hoa", "nhí"],
    ("vay", "chu", "a"): ["váy", "chữ", "A"],
    ("dam", "suong"): ["đầm", "suông"],
    ("dam", "xoe"): ["đầm", "xòe"],
    ("du", "tiec"): ["dự", "tiệc"],
    ("tui", "xach"): ["túi", "xách"],
    ("deo", "cheo"): ["đeo", "chéo"],
    ("tui", "tote"): ["túi", "tote"],
    ("giay", "the", "thao"): ["giày", "thể", "thao"],
    ("mu", "luoi", "trai"): ["mũ", "lưỡi", "trai"],
    ("mac", "nha"): ["mặc", "nhà"],
    ("ong", "suong"): ["ống", "suông"],
    ("ong", "rong"): ["ống", "rộng"],
    ("ong", "dung"): ["ống", "đứng"],
    ("co", "tron"): ["cổ", "tròn"],
    ("co", "tru"): ["cổ", "trụ"],
    ("co", "lo"): ["cổ", "lọ"],
    ("form", "rong"): ["form", "rộng"],
    ("tay", "dai"): ["tay", "dài"],
    ("xep", "ly"): ["xếp", "ly"],
    ("ke", "soc"): ["kẻ", "sọc"],
    ("xanh", "nhat"): ["xanh", "nhạt"],
    ("xanh", "dam"): ["xanh", "đậm"],
    ("bao", "nhieu"): ["bao", "nhiêu"],
    ("con", "hang"): ["còn", "hàng"],
    ("het", "hang"): ["hết", "hàng"],
    ("huy", "don"): ["hủy", "đơn"],
    ("sua", "don"): ["sửa", "đơn"],
    ("doi", "don"): ["đổi", "đơn"],
    ("chot", "don"): ["chốt", "đơn"],
    ("dat", "hang"): ["đặt", "hàng"],
    ("go", "vap"): ["Gò", "Vấp"],
    ("tan", "binh"): ["Tân", "Bình"],
    ("binh", "thanh"): ["Bình", "Thạnh"],
    ("phu", "nhuan"): ["Phú", "Nhuận"],
    ("thu", "duc"): ["Thủ", "Đức"],
    ("binh", "tan"): ["Bình", "Tân"],
    ("quan", "nhat"): ["Quận", "1"],
    ("nguyen", "trai"): ["Nguyễn", "Trãi"],
    ("quang", "trung"): ["Quang", "Trung"],
    ("huynh", "van", "banh"): ["Huỳnh", "Văn", "Bánh"],
    ("le", "loi"): ["Lê", "Lợi"],
    ("nguyen", "hue"): ["Nguyễn", "Huệ"],
    ("tran", "hung", "dao"): ["Trần", "Hưng", "Đạo"],
    ("dien", "bien", "phu"): ["Điện", "Biên", "Phủ"],
    ("ly", "tu", "trong"): ["Lý", "Tự", "Trọng"],
    ("vo", "van", "tan"): ["Võ", "Văn", "Tần"],
    ("le", "van", "sy"): ["Lê", "Văn", "Sỹ"],
    ("cach", "mang", "thang", "8"): ["Cách", "Mạng", "Tháng", "8"],
    ("su", "van", "hanh"): ["Sư", "Vạn", "Hạnh"],
    ("phan", "dinh", "phung"): ["Phan", "Đình", "Phùng"],
    ("phan", "xich", "long"): ["Phan", "Xích", "Long"],
    ("nguyen", "van", "cu"): ["Nguyễn", "Văn", "Cừ"],
    ("hai", "ba", "trung"): ["Hai", "Bà", "Trưng"],
    ("dinh", "tien", "hoang"): ["Đinh", "Tiên", "Hoàng"],
    ("hoang", "van", "thu"): ["Hoàng", "Văn", "Thụ"],
    ("cong", "hoa"): ["Cộng", "Hòa"],
    ("bui", "vien"): ["Bùi", "Viện"],
    ("truong", "chinh"): ["Trường", "Chinh"],
    ("le", "thanh", "ton"): ["Lê", "Thánh", "Tôn"],
    ("nguyen", "thi", "thap"): ["Nguyễn", "Thị", "Thập"],
}

# Unambiguous single-token abbreviations (applied to all comments)
ABBREV_MAP: dict[str, list[str]] = {
    "sz": ["size"],
    "sl": ["số", "lượng"],
    "vs": ["với"],
    "ko": ["không"],
    "k": ["không"],
    "kh": ["không"],
    "dc": ["được"],
    "đc": ["được"],
    "ib": ["inbox"],
    "bn": ["bao", "nhiêu"],
    "nt": ["nhắn", "tin"],
    "sdt": ["số", "điện", "thoại"],
    "sđt": ["số", "điện", "thoại"],
    "đ/c": ["địa", "chỉ"],
    "d/c": ["địa", "chỉ"],
    "tphcm": ["Hồ", "Chí", "Minh"],
    "hcm": ["Hồ", "Chí", "Minh"],
    "sg": ["Sài", "Gòn"],
    "hn": ["Hà", "Nội"],
    "ad": ["shop"],
    "tl": ["trả", "lời"],
}

# Unambiguous diacritic-less single tokens (applied when token has no accents)
DIACRITIC_LESS_UNAMBIGUOUS: dict[str, str] = {
    "ao": "áo",
    "vay": "váy",
    "dam": "đầm",
    "tui": "túi",
    "giay": "giày",
    "mu": "mũ",
    "den": "đen",
    "trang": "trắng",
    "vang": "vàng",
    "hong": "hồng",
    "nau": "nâu",
    "xam": "xám",
    "reu": "rêu",
    "lay": "lấy",
    "chot": "chốt",
    "dat": "đặt",
    "huy": "hủy",
    "don": "đơn",
    "khong": "không",
    "con": "còn",
    "cai": "cái",
    "chiec": "chiếc",
    "duong": "đường",
    "phuong": "phường",
    "mau": "màu",
    "mot": "một",
    "bon": "bốn",
    "tam": "tám",
    "chin": "chín",
    "muoi": "mười",
    "gia": "giá",
    "nhieu": "nhiêu",
    "chat": "chất",
    "vai": "vải",
    "nhe": "nhé",
    "nua": "nữa",
    "xoa": "xóa",
    "sua": "sửa",
    "them": "thêm",
    "giup": "giúp",
    "gium": "giùm",
    "nham": "nhầm",
    "chuyen": "chuyển",
    "giu": "giữ",
    "nguyen": "nguyên",
    "hang": "hàng",
    "tinh": "tỉnh",
    "ngay": "ngày",
    "ve": "về",
    "toi": "tới",
    "dep": "đẹp",
    "gui": "gửi",
    "duoc": "được",
    "thun": "thun",
    "lua": "lụa",
    "xinh": "xinh",
    "mac": "mặc",
    "thoi": "thôi",
    "dung": "đừng",
    "het": "hết",
    "nho": "nhỏ",
    "lon": "lớn",
    "de": "dễ",
    "thuong": "thương",
    "on": "ơn",
    "chuc": "chúc",
    "nghin": "nghìn",
    "dong": "đồng",
    "truoc": "trước",
    "sau": "sau",
    "nay": "này",
    "day": "đây",
    "kia": "kia",
    "nhat": "nhất",
    "phai": "phải",
    "minh": "mình",
    "ban": "bạn",
    "chi": "chị",
    "em": "em",
    "oi": "ơi",
    "a": "ạ",
    "voi": "với",
    "va": "và",
    "hoac": "hoặc",
    "nhung": "nhưng",
    "thi": "thì",
    "ma": "mà",
    "la": "là",
    "cu": "cứ",
    "da": "đã",
    "dang": "đang",
    "se": "sẽ",
    "roi": "rồi",
    "chua": "chưa",
    "lam": "lắm",
    "xiu": "xíu",
    "luon": "luôn",
    "hoat": "hoạt",
    "gio": "giỏ",
}


def _detect_diacritic_less(raw_tokens: list[RawToken]) -> bool:
    alpha_tokens = [t.text for t in raw_tokens if not t.is_punct and any(ch.isalpha() for ch in t.text)]
    if len(alpha_tokens) < 2:
        return False
    accented = sum(1 for t in alpha_tokens if strip_accents(t) != t)
    return accented == 0


def _make_norm(text: str, raw: RawToken, was_expanded: bool) -> NormToken:
    return NormToken(
        text=text,
        raw_text=raw.text,
        raw_start=raw.start,
        raw_end=raw.end,
        accent_stripped=strip_accents(text).lower(),
        is_punct=raw.is_punct,
        was_expanded=was_expanded,
    )


def normalize_comment(text: str) -> NormalizedComment:
    raw_nfc, raw_tokens = tokenize_raw(text)
    is_diacritic_less = _detect_diacritic_less(raw_tokens)
    tokens: list[NormToken] = []
    n = len(raw_tokens)
    i = 0

    max_phrase_len = max(len(k) for k in MULTI_WORD_PHRASES)

    while i < n:
        rt = raw_tokens[i]
        if rt.is_punct:
            tokens.append(_make_norm(rt.text, rt, False))
            i += 1
            continue

        # Try multi-word phrase restoration first (only when raw tokens are unaccented)
        matched_phrase = False
        for plen in range(min(max_phrase_len, n - i), 1, -1):
            window = raw_tokens[i : i + plen]
            if any(w.is_punct for w in window):
                continue
            # Only apply diacritic-less phrase match if at least one token lacks diacritics
            key = tuple(w.text.lower() for w in window)
            if key in MULTI_WORD_PHRASES:
                target_words = MULTI_WORD_PHRASES[key]
                for w, tw in zip(window, target_words):
                    tokens.append(_make_norm(tw, w, tw.lower() != w.text.lower()))
                i += plen
                matched_phrase = True
                break
        if matched_phrase:
            continue

        low = rt.text.lower()
        prev_low = raw_tokens[i - 1].text.lower() if i > 0 else ""
        next_low = raw_tokens[i + 1].text.lower() if i + 1 < n else ""

        # District abbreviation: q1..q12 -> quận <num>
        dm = DISTRICT_ABBR_RE.match(rt.text)
        if dm:
            tokens.append(_make_norm("quận", rt, True))
            tokens.append(_make_norm(dm.group(1), rt, True))
            i += 1
            continue

        # Ward abbreviation: p1..p20 -> phường <num> (only when not a product code; wards are lowercase p1..p15 or P1..P15 after address cues)
        wm = WARD_ABBR_RE.match(rt.text)
        if wm and prev_low in {"ship", "giao", "về", "ve", "ở", "o", "tại", "tai", ","}:
            tokens.append(_make_norm("phường", rt, True))
            tokens.append(_make_norm(wm.group(1), rt, True))
            i += 1
            continue

        # Single-letter social pronouns: c -> chị, e -> em (when not after size/code cues)
        if low in {"c", "e"} and prev_low not in SIZE_CUES and prev_low not in {"mã", "ma", "chữ", "chu"}:
            # Keep uppercase 'C' only if not pronoun? Actually in Vietnamese livestream 'C ơi' or 'c ơi' is chị
            if not (rt.text == "C" and next_low not in {"ơi", "oi", "lấy", "lay", "chốt", "chot", "đặt", "dat", "hủy", "huy", "nha", "nhé", "nhe"}):
                tokens.append(_make_norm("chị" if low == "c" else "em", rt, True))
                i += 1
                continue

        # Single-token abbreviations
        if low in ABBREV_MAP:
            # Guard 'k': only expand lowercase 'k' or 'ko'/'kh'
            if low == "k" and rt.text != "k":
                pass
            else:
                for exp in ABBREV_MAP[low]:
                    tokens.append(_make_norm(exp, rt, True))
                i += 1
                continue

        # Context-guarded ambiguous diacritic-less tokens
        if low == "quan":
            if next_low.isdecimal() or prev_low in {"ship", "giao", "tới", "toi", "về", "ve", "ở", "o", "địa", "dia", ","}:
                tokens.append(_make_norm("quận", rt, True))
            else:
                tokens.append(_make_norm("quần", rt, True))
            i += 1
            continue

        if low == "do":
            if prev_low in COLOR_CUES or prev_low in PRODUCT_HEADS or (is_diacritic_less and next_low in SIZE_CUES | SIZE_WORDS):
                tokens.append(_make_norm("đỏ", rt, True))
            elif next_low in {"đẹp", "dep", "xinh", "chất", "chat", "mới", "moi", "này", "nay"}:
                tokens.append(_make_norm("đồ", rt, True))
            else:
                tokens.append(_make_norm(rt.text, rt, False))
            i += 1
            continue

        if low == "co":
            if next_low.isdecimal() or next_low in SIZE_WORDS:
                tokens.append(_make_norm("cỡ", rt, True))
            elif is_diacritic_less and (next_low in {"hàng", "hang", "size", "sz", "màu", "mau", "không", "khong", "k", "ko", "giá", "gia", "giãn", "gian"} or prev_low in {"shop", "ad", "chị", "c", "mẫu", "mau"}):
                tokens.append(_make_norm("có", rt, True))
            else:
                tokens.append(_make_norm(rt.text, rt, False))
            i += 1
            continue

        if low == "doi":
            if next_low in {"giày", "giay", "dép", "dep", "vớ", "vo", "tất", "tat"} or prev_low.isdecimal() or prev_low in {"một", "mot", "hai", "ba"}:
                tokens.append(_make_norm("đôi", rt, True))
            else:
                tokens.append(_make_norm("đổi", rt, True))
            i += 1
            continue

        if low == "tong" and next_low in COLOR_WORDS_NO_ACCENT | {"be", "kem", "xanh", "den", "trang", "do", "vang", "hong", "nau", "xam", "reu"}:
            tokens.append(_make_norm("tông", rt, True))
            i += 1
            continue

        if low == "sac" and next_low in COLOR_WORDS_NO_ACCENT | {"be", "kem", "xanh", "den", "trang", "do", "vang", "hong", "nau", "xam", "reu"}:
            tokens.append(_make_norm("sắc", rt, True))
            i += 1
            continue

        if low == "bo":
            if prev_low in {"1", "2", "3", "4", "5", "một", "mot", "hai", "ba", "bộ", "set"} or next_low in {"mặc", "mac", "đồ", "do", "này", "nay"}:
                tokens.append(_make_norm("bộ", rt, True))
            elif next_low in {"đơn", "don", "màu", "mau", "cái", "cai", "áo", "ao", "quần", "quan", "đi", "di"} or i == 0:
                tokens.append(_make_norm("bỏ", rt, True))
            else:
                tokens.append(_make_norm("bộ", rt, True))
            i += 1
            continue

        if low == "nam":
            if next_low in {"cái", "cai", "chiếc", "chiec", "áo", "ao", "quần", "quan", "váy", "vay", "đầm", "dam", "bộ", "bo", "đôi", "doi"}:
                tokens.append(_make_norm("năm", rt, True))
            else:
                tokens.append(_make_norm(rt.text, rt, False))
            i += 1
            continue

        if low == "sau" and next_low in {"cái", "cai", "chiếc", "chiec", "áo", "ao", "quần", "quan", "váy", "vay", "đầm", "dam"}:
            tokens.append(_make_norm("sáu", rt, True))
            i += 1
            continue

        if low == "bay" and next_low in {"cái", "cai", "chiếc", "chiec", "áo", "ao", "quần", "quan", "váy", "vay", "đầm", "dam"}:
            tokens.append(_make_norm("bảy", rt, True))
            i += 1
            continue

        if low == "nha":
            if prev_low in {"mặc", "mac", "về", "ve", "số", "so"}:
                tokens.append(_make_norm("nhà", rt, True))
            else:
                tokens.append(_make_norm(rt.text, rt, False))
            i += 1
            continue

        # Unambiguous diacritic-less single words (only when raw token has no diacritics and isn't uppercase SKU/size)
        if rt.text.islower() and low in DIACRITIC_LESS_UNAMBIGUOUS:
            restored = DIACRITIC_LESS_UNAMBIGUOUS[low]
            # Avoid turning 'a' in 'chữ A' or 'váy chữ a' into 'ạ'
            if low == "a" and prev_low in {"chữ", "chu"}:
                tokens.append(_make_norm("A", rt, True))
            # Avoid turning 'ma' into 'mà' if followed by SKU or in order context ('mã')
            elif low == "ma" and re.match(r"^[a-z]{1,3}\d{2,4}$", next_low):
                tokens.append(_make_norm("mã", rt, True))
            else:
                tokens.append(_make_norm(restored, rt, restored != rt.text))
            i += 1
            continue

        tokens.append(_make_norm(rt.text, rt, False))
        i += 1

    normalized_text = " ".join(t.text for t in tokens)
    return NormalizedComment(
        raw_nfc=raw_nfc,
        raw_tokens=raw_tokens,
        tokens=tokens,
        normalized_text=normalized_text,
        is_diacritic_less=is_diacritic_less,
    )
