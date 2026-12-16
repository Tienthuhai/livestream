from __future__ import annotations

import re
from pathlib import Path
import joblib
import sklearn_crfsuite

from app.nlp.normalizer import NormToken, strip_accents
from app.nlp.segmenter import NUMBER_WORDS
from app.schemas import EntitySpan

ENTITY_LABELS = ("SP", "MA", "MAU", "SIZE", "SL", "SDT", "DIA_CHI")

SIZE_WORDS = {"s", "m", "l", "xl", "xxl", "xxxl", "freesize", "free"}
SIZE_CUES = {"size", "sz", "cỡ", "co", "phom", "form"}
COLOR_CUES = {"màu", "mau", "tông", "tong", "sắc", "sac"}
COLOR_WORDS = {
    "đen",
    "trắng",
    "đỏ",
    "vàng",
    "hồng",
    "nâu",
    "xám",
    "rêu",
    "kem",
    "be",
    "xanh",
    "nhạt",
    "đậm",
}
ADDR_CUES = {
    "ship",
    "giao",
    "địa",
    "chỉ",
    "tới",
    "về",
    "quận",
    "phường",
    "đường",
    "hẻm",
    "ngõ",
    "số",
    "khu",
    "tỉnh",
}
UNIT_WORDS = {"cái", "chiếc", "bộ", "đôi", "set"}
PRODUCT_HEADS = {"áo", "quần", "váy", "đầm", "chân", "túi", "giày", "mũ", "set", "bộ"}
NEGATION_CUES = {"không", "đừng", "bỏ", "nhầm", "đổi", "từ", "sang", "chuyển", "qua", "nữa", "hủy", "xóa"}

PHONE_RE = re.compile(r"(?<!\d)(?:0[35789]\d{8}|0900\d{6}|0\d{9,10})(?!\d)")
SKU_RE = re.compile(r"\b([A-Z]{1,3}-?\d{2,4})\b")
DISTRICT_OR_WARD_RE = re.compile(r"^[QP]\d{1,2}$", re.IGNORECASE)


def _word_shape(text: str) -> str:
    out = []
    for ch in text:
        if ch.isdecimal():
            c = "d"
        elif ch.isupper():
            c = "X"
        elif ch.islower():
            c = "x"
        else:
            c = ch
        if not out or out[-1] != c:
            out.append(c)
    return "".join(out)


def _base_token_flags(tok: NormToken) -> dict[str, object]:
    low = tok.text.lower()
    asc = tok.accent_stripped
    return {
        "lower": low,
        "ascii": asc,
        "is_digit": tok.text.isdecimal(),
        "is_punct": tok.is_punct,
        "is_upper": tok.raw_text.isupper() and any(c.isalpha() for c in tok.raw_text),
        "is_title": tok.raw_text.istitle(),
        "is_norm_title": tok.text.istitle(),
        "shape": _word_shape(tok.raw_text),
        "is_size_word": low in SIZE_WORDS,
        "is_size_cue": low in SIZE_CUES,
        "is_color_cue": low in COLOR_CUES,
        "is_color_word": low in COLOR_WORDS or asc in {"den", "trang", "vang", "hong", "nau", "xam", "reu", "kem", "be", "xanh"},
        "is_addr_cue": low in ADDR_CUES,
        "is_phone_shape": bool(PHONE_RE.fullmatch(tok.raw_text)),
        "is_sku_shape": bool(SKU_RE.fullmatch(tok.raw_text)) and not bool(DISTRICT_OR_WARD_RE.fullmatch(tok.raw_text)),
        "is_num_word": low in NUMBER_WORDS,
        "is_unit_word": low in UNIT_WORDS,
        "is_product_head": low in PRODUCT_HEADS,
        "is_negation_cue": low in NEGATION_CUES,
        "is_slash_num": bool(re.fullmatch(r"\d+/\d+", tok.raw_text)),
    }


def extract_sentence_features(
    tokens: list[NormToken],
    pos_tags: list[str],
    mwe_begin: list[bool],
    mwe_inside: list[bool],
    use_pos_features: bool = True,
) -> list[dict[str, object]]:
    n = len(tokens)
    flags = [_base_token_flags(t) for t in tokens]
    feats_list: list[dict[str, object]] = []

    for i in range(n):
        f = flags[i]
        low = str(f["lower"])
        asc = str(f["ascii"])
        feat: dict[str, object] = {
            "bias": 1.0,
            "word.lower": low,
            "word.ascii": asc,
            "word.isdigit": f["is_digit"],
            "word.ispunct": f["is_punct"],
            "word.isupper": f["is_upper"],
            "word.istitle": f["is_title"],
            "word.norm_istitle": f["is_norm_title"],
            "word.shape": f["shape"],
            "prefix2": asc[:2],
            "prefix3": asc[:3],
            "suffix2": asc[-2:],
            "suffix3": asc[-3:],
            "is_size_word": f["is_size_word"],
            "is_size_cue": f["is_size_cue"],
            "is_color_cue": f["is_color_cue"],
            "is_color_word": f["is_color_word"],
            "is_addr_cue": f["is_addr_cue"],
            "is_phone_shape": f["is_phone_shape"],
            "is_sku_shape": f["is_sku_shape"],
            "is_num_word": f["is_num_word"],
            "is_unit_word": f["is_unit_word"],
            "is_product_head": f["is_product_head"],
            "is_negation_cue": f["is_negation_cue"],
            "is_slash_num": f["is_slash_num"],
            "was_expanded": tokens[i].was_expanded,
        }

        if i == 0:
            feat["BOS"] = True
        if i == n - 1:
            feat["EOS"] = True

        # Context window [-2, -1, +1, +2]
        for offset in (-2, -1, 1, 2):
            j = i + offset
            prefix = f"ctx{offset:+d}"
            if 0 <= j < n:
                jf = flags[j]
                feat[f"{prefix}.lower"] = jf["lower"]
                feat[f"{prefix}.ascii"] = jf["ascii"]
                feat[f"{prefix}.isdigit"] = jf["is_digit"]
                feat[f"{prefix}.ispunct"] = jf["is_punct"]
                feat[f"{prefix}.is_size_cue"] = jf["is_size_cue"]
                feat[f"{prefix}.is_color_cue"] = jf["is_color_cue"]
                feat[f"{prefix}.is_addr_cue"] = jf["is_addr_cue"]
                feat[f"{prefix}.is_unit_word"] = jf["is_unit_word"]
                feat[f"{prefix}.is_product_head"] = jf["is_product_head"]
                feat[f"{prefix}.is_num_word"] = jf["is_num_word"]
                feat[f"{prefix}.is_color_word"] = jf["is_color_word"]
                feat[f"{prefix}.is_size_word"] = jf["is_size_word"]
            else:
                feat[f"{prefix}.OOB"] = True

        # Direct cue-value combinations
        if i > 0 and flags[i - 1]["is_size_cue"]:
            feat["prev_is_size_cue"] = True
        if i > 0 and flags[i - 1]["lower"] == "số" and f["is_digit"] and 26 <= int(tokens[i].text) <= 44:
            feat["prev_is_size_cue"] = True
        if i > 1 and flags[i - 1]["lower"] == ":" and flags[i - 2]["is_size_cue"]:
            feat["prev_is_size_cue"] = True
        if i > 0 and flags[i - 1]["is_color_cue"]:
            feat["prev_is_color_cue"] = True
        if i + 1 < n and flags[i + 1]["is_unit_word"]:
            feat["next_is_unit_word"] = True

        if use_pos_features:
            p0 = pos_tags[i]
            p_m1 = pos_tags[i - 1] if i > 0 else "BOS"
            p_m2 = pos_tags[i - 2] if i > 1 else "BOS"
            p_p1 = pos_tags[i + 1] if i + 1 < n else "EOS"
            p_p2 = pos_tags[i + 2] if i + 2 < n else "EOS"

            feat["pos"] = p0
            feat["pos-1"] = p_m1
            feat["pos-2"] = p_m2
            feat["pos+1"] = p_p1
            feat["pos+2"] = p_p2
            feat["pos_bi_prev"] = f"{p_m1}_{p0}"
            feat["pos_bi_next"] = f"{p0}_{p_p1}"
            feat["pos_tri"] = f"{p_m1}_{p0}_{p_p1}"
            feat["is_mwe_begin"] = mwe_begin[i]
            feat["is_mwe_inside"] = mwe_inside[i]

            is_num_before_noun = p0 == "M" and any(
                pos_tags[k].startswith("N") for k in range(i + 1, min(n, i + 3))
            )
            is_adj_after_noun = p0 == "A" and any(
                pos_tags[k].startswith("N") for k in range(max(0, i - 3), i)
            )
            feat["is_num_before_noun"] = is_num_before_noun
            feat["is_adj_after_noun"] = is_adj_after_noun

        feats_list.append(feat)
    return feats_list


def project_entities_to_bio(tokens: list[NormToken], entities: list[dict]) -> list[str]:
    """Project character-level gold entities onto normalized tokens using raw span overlap."""
    tags = ["O"] * len(tokens)
    for ent in sorted(entities, key=lambda e: (e["start"], e["end"])):
        e_start = ent["start"]
        e_end = ent["end"]
        label = ent["nhan"]
        overlapping = [
            idx
            for idx, tok in enumerate(tokens)
            if tok.raw_start < e_end and tok.raw_end > e_start
        ]
        if not overlapping:
            continue
        first_assigned = False
        for idx in overlapping:
            if tags[idx] == "O":
                tags[idx] = f"B-{label}" if not first_assigned else f"I-{label}"
                first_assigned = True
    return tags


def _resolve_non_overlapping(spans: list[EntitySpan]) -> list[EntitySpan]:
    """Keep sorted non-overlapping spans, preferring longer/later higher-priority spans cleanly."""
    ordered = sorted(spans, key=lambda s: (s.start, -(s.end - s.start)))
    result: list[EntitySpan] = []
    for sp in ordered:
        if not result:
            result.append(sp)
            continue
        prev = result[-1]
        if sp.start >= prev.end:
            result.append(sp)
        elif (sp.end - sp.start) > (prev.end - prev.start) and sp.start == prev.start:
            result[-1] = sp
    return result


def decode_bio_to_entities(raw_nfc: str, tokens: list[NormToken], tags: list[str]) -> list[EntitySpan]:
    spans: list[EntitySpan] = []
    cur_label: str | None = None
    cur_start: int = 0
    cur_end: int = 0

    def flush():
        nonlocal cur_label, cur_start, cur_end
        if cur_label is not None and cur_start < cur_end <= len(raw_nfc):
            spans.append(
                EntitySpan(
                    nhan=cur_label,  # type: ignore[arg-type]
                    text=raw_nfc[cur_start:cur_end],
                    start=cur_start,
                    end=cur_end,
                )
            )
        cur_label = None

    for tok, tag in zip(tokens, tags):
        if tag == "O" or "-" not in tag:
            flush()
            continue
        prefix, label = tag.split("-", 1)
        if prefix == "B":
            flush()
            cur_label = label
            cur_start = tok.raw_start
            cur_end = tok.raw_end
        elif prefix == "I":
            if cur_label == label:
                cur_end = max(cur_end, tok.raw_end)
            else:
                flush()
                cur_label = label
                cur_start = tok.raw_start
                cur_end = tok.raw_end
    flush()
    return _resolve_non_overlapping(spans)


def apply_post_fusion(raw_nfc: str, tokens: list[NormToken], crf_entities: list[EntitySpan]) -> list[EntitySpan]:
    """Optional regex + guardrail post-fusion (strictly disabled during pure-CRF ablation)."""
    entities = list(crf_entities)

    def _replace_overlapping(new_span: EntitySpan) -> None:
        nonlocal entities
        entities = [e for e in entities if e.end <= new_span.start or e.start >= new_span.end]
        entities.append(new_span)

    # 1. Regex SDT extraction
    for m in PHONE_RE.finditer(raw_nfc):
        s, e = m.start(), m.end()
        _replace_overlapping(EntitySpan(nhan="SDT", text=raw_nfc[s:e], start=s, end=e))

    # 2. Numeric size disambiguation guardrail: token right after size/sz/cỡ/phom (or 'số' + 26..44) -> SIZE
    for i, tok in enumerate(tokens):
        low = tok.text.lower()
        is_so_size = (
            low == "số"
            and i + 1 < len(tokens)
            and tokens[i + 1].text.isdecimal()
            and 26 <= int(tokens[i + 1].text) <= 44
            and not (i + 2 < len(tokens) and tokens[i + 2].text.lower() in {"điện", "nhà"})
        )
        if low in SIZE_CUES or is_so_size:
            j = i + 1
            if j < len(tokens) and tokens[j].text == ":":
                j += 1
            if j < len(tokens):
                nxt = tokens[j]
                if nxt.text.isdecimal() or nxt.text.lower() in SIZE_WORDS:
                    _replace_overlapping(
                        EntitySpan(
                            nhan="SIZE",
                            text=raw_nfc[nxt.raw_start : nxt.raw_end],
                            start=nxt.raw_start,
                            end=nxt.raw_end,
                        )
                    )

    # 3. Regex MA extraction (excluding district/ward codes Q1..Q12, P1..P20 and overlaps with SDT/DIA_CHI)
    for m in SKU_RE.finditer(raw_nfc):
        code = m.group(1)
        if DISTRICT_OR_WARD_RE.fullmatch(code):
            continue
        s, e = m.start(1), m.end(1)
        # Skip if inside an existing DIA_CHI or SDT span
        if any(ent.nhan in {"DIA_CHI", "SDT"} and not (e <= ent.start or s >= ent.end) for ent in entities):
            continue
        # Require either hyphenated code, catalog-like format (1-3 uppercase + 2-4 digits), or nearby cue
        _replace_overlapping(EntitySpan(nhan="MA", text=raw_nfc[s:e], start=s, end=e))

    # 4. Unseen color guardrail: uncovered word right after a color cue ('màu cam') -> MAU
    not_colors = {"gì", "gi", "nào", "nao", "khác", "khac", "này", "nay", "đó", "do", "sắc", "sac", "size", "sz"}
    for i, tok in enumerate(tokens[:-1]):
        nxt = tokens[i + 1]
        if tok.text.lower() not in COLOR_CUES or not nxt.text.isalpha() or nxt.text.lower() in not_colors:
            continue
        if any(not (nxt.raw_end <= ent.start or nxt.raw_start >= ent.end) for ent in entities):
            continue
        s, e = nxt.raw_start, nxt.raw_end
        entities.append(EntitySpan(nhan="MAU", text=raw_nfc[s:e], start=s, end=e))

    return _resolve_non_overlapping(entities)


class CRFNERModel:
    def __init__(self, crf: sklearn_crfsuite.CRF | None = None, use_pos_features: bool = True):
        self.use_pos_features = use_pos_features
        self.crf = (
            crf
            if crf is not None
            else sklearn_crfsuite.CRF(
                algorithm="lbfgs",
                c1=0.1,
                c2=0.1,
                max_iterations=150,
                all_possible_transitions=True,
            )
        )

    def fit(
        self,
        tokenized_samples: list[tuple[list[NormToken], list[str], list[bool], list[bool], list[dict]]],
    ) -> "CRFNERModel":
        X = []
        y = []
        for tokens, pos_tags, mb, mi, gold_entities in tokenized_samples:
            X.append(extract_sentence_features(tokens, pos_tags, mb, mi, use_pos_features=self.use_pos_features))
            y.append(project_entities_to_bio(tokens, gold_entities))
        self.crf.fit(X, y)
        return self

    def predict(
        self,
        raw_nfc: str,
        tokens: list[NormToken],
        pos_tags: list[str],
        mwe_begin: list[bool],
        mwe_inside: list[bool],
        use_post_fusion: bool = True,
    ) -> list[EntitySpan]:
        if not tokens:
            return []
        feats = extract_sentence_features(tokens, pos_tags, mwe_begin, mwe_inside, use_pos_features=self.use_pos_features)
        tags = self.crf.predict_single(feats)
        entities = decode_bio_to_entities(raw_nfc, tokens, tags)
        if use_post_fusion:
            entities = apply_post_fusion(raw_nfc, tokens, entities)
        return entities

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"crf": self.crf, "use_pos_features": self.use_pos_features}, p)

    @classmethod
    def load(cls, path: str | Path) -> "CRFNERModel":
        data = joblib.load(path)
        return cls(crf=data["crf"], use_pos_features=data["use_pos_features"])
