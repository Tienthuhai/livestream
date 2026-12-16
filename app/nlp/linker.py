from __future__ import annotations

import re
from dataclasses import dataclass

from app.nlp.catalog import CatalogMatcher
from app.nlp.normalizer import NormToken, NormalizedComment, strip_accents, to_nfc
from app.schemas import EntitySpan, OrderItem

VN_NUMBERS: dict[str, int] = {
    "một": 1,
    "mot": 1,
    "hai": 2,
    "ba": 3,
    "bốn": 4,
    "bon": 4,
    "tư": 4,
    "tu": 4,
    "năm": 5,
    "nam": 5,
    "sáu": 6,
    "sau": 6,
    "bảy": 7,
    "bay": 7,
    "tám": 8,
    "tam": 8,
    "chín": 9,
    "chin": 9,
    "mười": 10,
    "muoi": 10,
}

COLOR_CANON: dict[str, str] = {
    "den": "đen",
    "trang": "trắng",
    "do": "đỏ",
    "vang": "vàng",
    "hong": "hồng",
    "nau": "nâu",
    "xam": "xám",
    "reu": "rêu",
    "kem": "kem",
    "be": "be",
    "xanh": "xanh",
    "xanh nhat": "xanh nhạt",
    "xanh dam": "xanh đậm",
}

UPPER_SIZES = {"S", "M", "L", "XL", "XXL", "XXXL"}
CONJUNCTION_WORDS = {"vs", "với", "và", "+"}
NEGATION_START_WORDS = {"không", "đừng", "bỏ", "nhầm", "thôi", "trừ", "khoan"}
REPLACEMENT_CUE_WORDS = {"sang", "qua", "thành", "bằng"}

STREET_KEYWORDS_RE = re.compile(
    r"\b(?:số|đường|ngõ|hẻm|khu|chung\s+cư|tòa|lô|ấp|thôn|xã)\b",
    re.IGNORECASE,
)
STREET_NUM_RE = re.compile(r"(?:\d+/\d+|^\s*\d+[A-Za-z]?\s+[^\d\s])")


@dataclass
class LinkerOutput:
    items: list[OrderItem]
    sdt: str | None
    dia_chi: str | None
    thieu: list[str]
    suggested_question: str | None


def _tokens_for_span(norm_comment: NormalizedComment, start: int, end: int) -> list[NormToken]:
    return [t for t in norm_comment.tokens if t.raw_start < end and t.raw_end > start]


def _detokenize_norm_span(tokens: list[NormToken]) -> str:
    parts: list[str] = []
    for tok in tokens:
        if tok.is_punct and tok.text in {",", ".", "!", "?", ";", ":"}:
            if parts:
                parts[-1] = parts[-1] + tok.text
            else:
                parts.append(tok.text)
        else:
            parts.append(tok.text)
    return " ".join(parts).strip()


def canonicalize_sl(norm_comment: NormalizedComment, ent: EntitySpan) -> int:
    raw = ent.text.strip()
    if raw.isdecimal():
        return max(1, int(raw))
    toks = _tokens_for_span(norm_comment, ent.start, ent.end)
    for t in toks:
        if t.text.isdecimal():
            return max(1, int(t.text))
        low = t.text.lower()
        asc = t.accent_stripped
        if low in VN_NUMBERS:
            return VN_NUMBERS[low]
        if asc in VN_NUMBERS:
            return VN_NUMBERS[asc]
    low_raw = strip_accents(raw).lower()
    if low_raw in VN_NUMBERS:
        return VN_NUMBERS[low_raw]
    return 1


def canonicalize_size(ent: EntitySpan) -> str:
    txt = to_nfc(ent.text).strip()
    low = txt.lower()
    if low in {"freesize", "free", "free size"}:
        return "freesize"
    if txt.upper() in UPPER_SIZES:
        return txt.upper()
    return txt


def canonicalize_mau(norm_comment: NormalizedComment, ent: EntitySpan) -> str:
    toks = _tokens_for_span(norm_comment, ent.start, ent.end)
    if toks:
        joined = _detokenize_norm_span(toks).lower()
        asc = strip_accents(joined).lower()
        if asc in COLOR_CANON:
            return COLOR_CANON[asc]
        return joined
    asc_raw = strip_accents(ent.text).lower().strip()
    return COLOR_CANON.get(asc_raw, to_nfc(ent.text).strip().lower())


def canonicalize_sp(norm_comment: NormalizedComment, ent: EntitySpan) -> str:
    toks = _tokens_for_span(norm_comment, ent.start, ent.end)
    if toks:
        text = _detokenize_norm_span(toks)
        # Preserve uppercase single 'A' in 'váy chữ A'
        text = re.sub(r"\bchữ a\b", "chữ A", text)
        return text
    return to_nfc(ent.text).strip()


def canonicalize_sdt(ent: EntitySpan) -> str | None:
    digits = re.sub(r"\D", "", ent.text)
    return digits if digits else None


def canonicalize_dia_chi(norm_comment: NormalizedComment, ent: EntitySpan) -> str:
    toks = _tokens_for_span(norm_comment, ent.start, ent.end)
    text = _detokenize_norm_span(toks) if toks else to_nfc(ent.text).strip()
    # Canonicalize "quận 7" / "q7" / "q.7" -> "Quận 7"
    text = re.sub(r"\b(?:quận|q\.?)\s*(1[0-2]|[1-9])\b", r"Quận \1", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:phường|p\.?)\s*(\d{1,2})\b", r"Phường \1", text, flags=re.IGNORECASE)
    text = re.sub(r"\bHồ Chí Minh\b", "TP.HCM", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" ,.()-")
    return text


def needs_detailed_address(dia_chi: str) -> bool:
    dc = to_nfc(dia_chi).strip()
    if STREET_KEYWORDS_RE.search(dc):
        return False
    if STREET_NUM_RE.search(dc):
        return False
    return True


def _filter_negated_entities(
    norm_comment: NormalizedComment,
    item_entities: list[EntitySpan],
    intent: str = "DAT_HANG",
) -> tuple[list[EntitySpan], str | None]:
    """Handle negation & replacement clauses like 'không lấy áo đen nữa, lấy trắng' or 'từ S sang L'."""
    if not item_entities:
        return [], None

    tokens = norm_comment.tokens
    norm_text_low = norm_comment.normalized_text.lower()

    def _is_real_neg_token(idx: int) -> bool:
        low = tokens[idx].text.lower()
        if low == "bỏ":
            # "bỏ giỏ" / "bỏ vào giỏ" means add to cart, NOT negation!
            nxt = tokens[idx + 1].text.lower() if idx + 1 < len(tokens) else ""
            if nxt in {"giỏ", "vào"}:
                return False
            return True
        return low in (NEGATION_START_WORDS | REPLACEMENT_CUE_WORDS | {"đổi", "sửa", "chuyển"})

    has_neg_or_edit = any(_is_real_neg_token(i) for i in range(len(tokens)))
    if not has_neg_or_edit:
        return item_entities, None

    # Find token indices for replacement boundary
    transition_raw_pos: int | None = None
    neg_start_raw_pos: int | None = None

    for i, tok in enumerate(tokens):
        low = tok.text.lower()
        if neg_start_raw_pos is None and (
            (low in NEGATION_START_WORDS and _is_real_neg_token(i)) or low in {"từ", "đổi"}
        ):
            neg_start_raw_pos = tok.raw_start

        if low in REPLACEMENT_CUE_WORDS:
            transition_raw_pos = tok.raw_end
        elif low == "nữa":
            transition_raw_pos = tok.raw_end
        elif low == "," and neg_start_raw_pos is not None and transition_raw_pos is None:
            # Comma separating negated clause from replacement clause
            if any(
                tokens[k].text.lower() in {"lấy", "chốt", "đặt", "đổi", "chuyển", "sang", "qua", "thay", "giữ"}
                for k in range(i + 1, min(len(tokens), i + 6))
            ):
                transition_raw_pos = tok.raw_end
        elif low == "đi" and neg_start_raw_pos is not None and transition_raw_pos is None:
            transition_raw_pos = tok.raw_end

    tu_pos: int | None = None
    for tok in tokens:
        if tok.text.lower() == "từ":
            tu_pos = tok.raw_start
            break

    if transition_raw_pos is None:
        # Check standalone pure negation without replacement (e.g. "không lấy áo đen nữa")
        has_pure_neg = any(
            (t.text.lower() in {"không", "đừng"} or (t.text.lower() == "bỏ" and _is_real_neg_token(idx)))
            for idx, t in enumerate(tokens)
        )
        if has_pure_neg and (intent == "SUA_DON" or "nữa" in norm_text_low):
            return [], None
        return item_entities, None

    # Determine fallback SP from pre-transition segment
    fallback_sp: str | None = None
    kept: list[EntitySpan] = []

    effective_neg_start = tu_pos if tu_pos is not None else (neg_start_raw_pos if neg_start_raw_pos is not None else 0)

    for ent in item_entities:
        if ent.start >= transition_raw_pos:
            kept.append(ent)
        else:
            if ent.nhan == "SP":
                fallback_sp = canonicalize_sp(norm_comment, ent)
                # If SP appeared before "từ" (e.g., "sửa giúp e váy chữ A từ size S sang size L"), keep SP!
                if tu_pos is not None and ent.end <= tu_pos:
                    kept.append(ent)
            elif ent.start < effective_neg_start and ent.nhan in {"SP", "MA"}:
                kept.append(ent)

    return kept, fallback_sp


def _split_clauses_pos(
    norm_comment: NormalizedComment,
    pos_tags: list[str],
    item_entities: list[EntitySpan],
) -> list[list[EntitySpan]]:
    if not item_entities:
        return []

    tokens = norm_comment.tokens
    clauses: list[list[EntitySpan]] = [[]]

    def has_product_or_ma(clause: list[EntitySpan]) -> bool:
        return any(e.nhan in {"SP", "MA"} for e in clause)

    for idx, ent in enumerate(item_entities):
        cur = clauses[-1]
        if cur:
            prev = cur[-1]
            # Check tokens strictly between prev.end and ent.start for explicit conjunctions / commas
            between_toks = [t for t in tokens if t.raw_start >= prev.end and t.raw_end <= ent.start]
            has_conj = any(
                t.text.lower() in CONJUNCTION_WORDS or t.text == ","
                for t in between_toks
            )

            # Check if a new item starts
            start_new = False
            if has_conj:
                start_new = True
            elif ent.nhan in {"SP", "MA"} and has_product_or_ma(cur):
                # Do not split if prev was MA and ent is SP immediately clarifying? Usually separate if both SP
                if not (prev.nhan == "MA" and ent.nhan == "SP" and not any(e.nhan == "SP" for e in cur)):
                    start_new = True
            elif ent.nhan == "SL" and has_product_or_ma(cur):
                # POS-assisted disambiguation:
                # If SL precedes another SP/MA before any conjunction (e.g., "1 áo M 2 quần L"), start new clause!
                # If no SP/MA follows (e.g., "ao den m 2 cai"), keep in current clause!
                following_has_sp = any(e.nhan in {"SP", "MA"} for e in item_entities[idx + 1 :])
                if following_has_sp:
                    # Also verify POS / token context: SL token is numeral 'M'
                    sl_toks = _tokens_for_span(norm_comment, ent.start, ent.end)
                    sl_indices = [ti for ti, t in enumerate(tokens) if t in sl_toks]
                    is_num_pos = any(pos_tags[ti] == "M" for ti in sl_indices) if sl_indices else True
                    if is_num_pos:
                        start_new = True
            elif ent.nhan == "SIZE" and any(e.nhan == "SIZE" for e in cur) and has_product_or_ma(cur):
                # e.g., "1 áo M 2 quần L" if SL missed, or second item size
                following_has_sp = any(e.nhan in {"SP", "MA"} for e in item_entities[idx + 1 :])
                if following_has_sp:
                    start_new = True

            if start_new:
                clauses.append([])

        clauses[-1].append(ent)

    return [c for c in clauses if c]


def _split_clauses_nopos(
    norm_comment: NormalizedComment,
    item_entities: list[EntitySpan],
) -> list[list[EntitySpan]]:
    """Baseline non-POS clause splitting: naive left-to-right split only on explicit conjunctions or repeated SP."""
    if not item_entities:
        return []

    tokens = norm_comment.tokens
    clauses: list[list[EntitySpan]] = [[]]
    for ent in item_entities:
        cur = clauses[-1]
        if cur:
            prev = cur[-1]
            between_toks = [t for t in tokens if t.raw_start >= prev.end and t.raw_end <= ent.start]
            has_conj = any(t.text.lower() in CONJUNCTION_WORDS for t in between_toks)
            if has_conj or (ent.nhan == "SP" and any(e.nhan == "SP" for e in cur)):
                clauses.append([])
        clauses[-1].append(ent)
    return [c for c in clauses if c]


def _build_suggested_question(thieu: list[str], items: list[OrderItem]) -> str | None:
    if not thieu:
        return None
    parts: list[str] = []
    for field in thieu:
        if field == "items":
            parts.append("tên sản phẩm muốn đặt")
        elif field.startswith("items[") and field.endswith("].mau"):
            idx = int(field[6 : field.index("]")])
            sp = items[idx].san_pham or f"sản phẩm thứ {idx + 1}"
            parts.append(f"màu cho {sp}")
        elif field.startswith("items[") and field.endswith("].size"):
            idx = int(field[6 : field.index("]")])
            sp = items[idx].san_pham or f"sản phẩm thứ {idx + 1}"
            parts.append(f"size cho {sp}")
        elif field == "sdt":
            parts.append("số điện thoại liên hệ")
        elif field == "dia_chi":
            parts.append("địa chỉ giao hàng")
        elif field == "dia_chi_chi_tiet":
            parts.append("địa chỉ chi tiết (số nhà/tên đường)")
    if not parts:
        return None
    return "Dạ chị cho shop xin thêm " + ", ".join(parts) + " để shop chốt đơn nhé ạ!"


def link_entities_to_order(
    norm_comment: NormalizedComment,
    pos_tags: list[str],
    intent: str,
    entities: list[EntitySpan],
    catalog: CatalogMatcher,
    use_pos_linking: bool = True,
) -> LinkerOutput:
    # Extract SDT and DIA_CHI across all intents
    sdt_spans = [e for e in entities if e.nhan == "SDT"]
    dc_spans = [e for e in entities if e.nhan == "DIA_CHI"]

    sdt = canonicalize_sdt(sdt_spans[-1]) if sdt_spans else None
    if dc_spans:
        dc_parts = [canonicalize_dia_chi(norm_comment, s) for s in dc_spans]
        # Avoid duplicating identical parts
        dedup_dc: list[str] = []
        for p in dc_parts:
            if p and p not in dedup_dc:
                dedup_dc.append(p)
        dia_chi = ", ".join(dedup_dc) if dedup_dc else None
    else:
        dia_chi = None

    # Deterministic intent contract for non-order/cancel intents
    if intent in {"HOI_THONG_TIN", "KHAC", "HUY_DON"}:
        return LinkerOutput(
            items=[],
            sdt=sdt,
            dia_chi=dia_chi,
            thieu=[],
            suggested_question=None,
        )

    item_entities = [e for e in entities if e.nhan in {"SP", "MA", "MAU", "SIZE", "SL"}]

    # Handle negation/replacement scope (essential for SUA_DON / negation_edit)
    active_entities, fallback_sp = _filter_negated_entities(norm_comment, item_entities, intent=intent)

    if intent == "SUA_DON":
        if not active_entities:
            return LinkerOutput(items=[], sdt=sdt, dia_chi=dia_chi, thieu=[], suggested_question=None)

    if use_pos_linking:
        clauses = _split_clauses_pos(norm_comment, pos_tags, active_entities)
    else:
        clauses = _split_clauses_nopos(norm_comment, active_entities)

    items: list[OrderItem] = []
    for clause in clauses:
        sp: str | None = None
        ma: str | None = None
        mau: str | None = None
        size: str | None = None
        sl: int = 1

        for ent in clause:
            if ent.nhan == "SP":
                sp = canonicalize_sp(norm_comment, ent)
            elif ent.nhan == "MA":
                ma = re.sub(r"[^A-Za-z0-9]", "", ent.text).upper()
            elif ent.nhan == "MAU":
                mau = canonicalize_mau(norm_comment, ent)
            elif ent.nhan == "SIZE":
                size = canonicalize_size(ent)
            elif ent.nhan == "SL":
                sl = canonicalize_sl(norm_comment, ent)

        # In SUA_DON, inherit fallback_sp if user wrote e.g. "không lấy đầm suông hồng nữa, lấy be"
        if intent == "SUA_DON" and sp is None and ma is None and fallback_sp is not None and use_pos_linking:
            sp = fallback_sp

        # In non-POS baseline, if SIZE precedes SP without POS linking, naive left-to-right fails only when
        # attribute was misplaced across clause; here keep clause-based build clean and resolve catalog.
        resolved_ma, resolved_sp = catalog.resolve_ma(sp, ma, mau, size)
        items.append(
            OrderItem(
                san_pham=resolved_sp,
                ma=resolved_ma,
                mau=mau,
                size=size,
                so_luong=sl,
            )
        )

    if intent == "SUA_DON":
        return LinkerOutput(
            items=items,
            sdt=sdt,
            dia_chi=dia_chi,
            thieu=[],
            suggested_question=None,
        )

    # DAT_HANG missing fields rules (SPEC.md §3.4)
    thieu: list[str] = []
    if not items:
        thieu.append("items")
    else:
        for idx, it in enumerate(items):
            if it.mau is None:
                thieu.append(f"items[{idx}].mau")
            if it.size is None:
                thieu.append(f"items[{idx}].size")

    if sdt is None:
        thieu.append("sdt")
    if dia_chi is None:
        thieu.append("dia_chi")
    elif needs_detailed_address(dia_chi):
        thieu.append("dia_chi_chi_tiet")

    suggested_question = _build_suggested_question(thieu, items)
    return LinkerOutput(
        items=items,
        sdt=sdt,
        dia_chi=dia_chi,
        thieu=thieu,
        suggested_question=suggested_question,
    )
