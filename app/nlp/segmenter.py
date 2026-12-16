from __future__ import annotations

from dataclasses import dataclass
from underthesea import pos_tag, word_tokenize

from app.nlp.normalizer import NormToken

NUMBER_WORDS = {
    "một",
    "hai",
    "ba",
    "bốn",
    "tư",
    "năm",
    "sáu",
    "bảy",
    "tám",
    "chín",
    "mười",
}


@dataclass(frozen=True)
class SegmentedToken:
    token: NormToken
    pos: str
    is_mwe_begin: bool
    is_mwe_inside: bool


def _fallback_pos(tok: NormToken) -> str:
    if tok.is_punct:
        return "CH"
    low = tok.text.lower()
    if tok.text.isdecimal() or low in NUMBER_WORDS:
        return "M"
    return "N"


def segment_and_pos_tag(tokens: list[NormToken]) -> tuple[list[str], list[str], list[bool], list[bool]]:
    """Run underthesea word_tokenize + pos_tag and deterministically align to NormTokens."""
    if not tokens:
        return [], [], [], []

    norm_text = " ".join(t.text for t in tokens)
    try:
        wt_units: list[str] = word_tokenize(norm_text)
    except Exception:
        wt_units = [t.text for t in tokens]

    try:
        pos_pairs: list[tuple[str, str]] = pos_tag(norm_text)
    except Exception:
        pos_pairs = [(t.text, _fallback_pos(t)) for t in tokens]

    n = len(tokens)
    pos_tags: list[str | None] = [None] * n
    mwe_begin = [False] * n
    mwe_inside = [False] * n

    # Build character-level mapping over whitespace-free normalized tokens
    char_to_tok: list[int] = []
    norm_no_space_parts: list[str] = []
    for idx, tok in enumerate(tokens):
        piece = tok.text.replace(" ", "")
        norm_no_space_parts.append(piece)
        char_to_tok.extend([idx] * len(piece))
    norm_no_space = "".join(norm_no_space_parts)
    total_chars = len(norm_no_space)

    c_pos = 0
    for surface, tag in pos_pairs:
        piece = "".join(surface.split())
        if not piece or c_pos >= total_chars:
            continue

        # Greedy character-cursor alignment with small bounded lookahead
        match_start = -1
        if norm_no_space.startswith(piece, c_pos):
            match_start = c_pos
        else:
            lookahead = norm_no_space.find(piece, c_pos, min(total_chars, c_pos + len(piece) + 16))
            if lookahead != -1:
                match_start = lookahead

        if match_start == -1:
            # Try matching first token at current char cursor by prefix/case-insensitive
            cur_tok_idx = char_to_tok[c_pos]
            cur_piece = tokens[cur_tok_idx].text.replace(" ", "")
            if piece.lower() == cur_piece.lower():
                match_start = c_pos
            else:
                continue

        match_end = min(total_chars, match_start + len(piece))
        covered_indices = []
        seen = set()
        for ci in range(match_start, match_end):
            ti = char_to_tok[ci]
            if ti not in seen:
                seen.add(ti)
                covered_indices.append(ti)

        if covered_indices:
            is_mwe = len(covered_indices) > 1 or (" " in surface.strip())
            for k, ti in enumerate(covered_indices):
                if pos_tags[ti] is None:
                    pos_tags[ti] = tag
                    if is_mwe and len(covered_indices) > 1:
                        if k == 0:
                            mwe_begin[ti] = True
                        else:
                            mwe_inside[ti] = True
        c_pos = match_end

    # Deterministic fallback for any unaligned tokens
    final_pos: list[str] = []
    for i, tok in enumerate(tokens):
        p = pos_tags[i]
        if p is None or not p.strip():
            p = _fallback_pos(tok)
        final_pos.append(p)

    return wt_units, final_pos, mwe_begin, mwe_inside
