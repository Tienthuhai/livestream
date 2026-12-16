from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from rapidfuzz import fuzz

from app.nlp.normalizer import strip_accents, to_nfc


@dataclass(frozen=True)
class CatalogItem:
    ma: str
    ten: str
    mau: str
    size: str
    gia: int
    ton_kho: int
    ten_norm: str
    mau_norm: str
    size_norm: str


def _norm_key(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", strip_accents(to_nfc(text)).lower()).strip()


class CatalogMatcher:
    def __init__(self, catalog_path: str | Path, threshold: float = 78.0):
        self.catalog_path = Path(catalog_path)
        self.threshold = threshold
        self.items: list[CatalogItem] = []
        self.by_ma: dict[str, CatalogItem] = {}
        self._load()

    def _load(self) -> None:
        with self.catalog_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ma = to_nfc(row["ma"]).strip().upper()
                ten = to_nfc(row["ten"]).strip()
                mau = to_nfc(row["mau"]).strip()
                size = to_nfc(row["size"]).strip()
                item = CatalogItem(
                    ma=ma,
                    ten=ten,
                    mau=mau,
                    size=size,
                    gia=int(row["gia"]),
                    ton_kho=int(row["ton_kho"]),
                    ten_norm=_norm_key(ten),
                    mau_norm=_norm_key(mau),
                    size_norm=_norm_key(size),
                )
                self.items.append(item)
                self.by_ma[ma] = item

    def list_items(self) -> list[dict]:
        return [
            {
                "ma": it.ma,
                "ten": it.ten,
                "mau": it.mau,
                "size": it.size,
                "gia": it.gia,
                "ton_kho": it.ton_kho,
            }
            for it in self.items
        ]

    def lookup_ma(self, ma_code: str | None) -> CatalogItem | None:
        if not ma_code:
            return None
        cleaned = re.sub(r"[^A-Za-z0-9]", "", ma_code).upper()
        return self.by_ma.get(cleaned)

    def match_product_candidates(self, san_pham: str) -> list[CatalogItem]:
        sp_norm = _norm_key(san_pham)
        if not sp_norm:
            return []

        exact = [it for it in self.items if it.ten_norm == sp_norm]
        sp_tokens = sp_norm.split()

        subset_matches: list[CatalogItem] = []
        fuzzy_scored: list[tuple[float, CatalogItem]] = []
        for it in self.items:
            ten_tokens = it.ten_norm.split()
            is_subset = all(t in ten_tokens for t in sp_tokens) or all(t in sp_tokens for t in ten_tokens)
            if is_subset:
                subset_matches.append(it)
            else:
                wr = fuzz.WRatio(sp_norm, it.ten_norm)
                if wr >= max(self.threshold, 85.0):
                    fuzzy_scored.append((wr, it))

        if subset_matches:
            return subset_matches
        if exact:
            return exact
        if not fuzzy_scored:
            return []

        top_score = max(s for s, _ in fuzzy_scored)
        return [it for s, it in fuzzy_scored if s >= top_score - 5.0]

    def resolve_ma(
        self,
        san_pham: str | None,
        ma: str | None,
        mau: str | None,
        size: str | None,
    ) -> tuple[str | None, str | None]:
        """Return (resolved_ma, resolved_san_pham) per SKU uniqueness contract."""
        if ma:
            cat = self.lookup_ma(ma)
            if cat is not None:
                return cat.ma, san_pham or cat.ten
            return ma.upper(), san_pham

        if not san_pham:
            return None, san_pham

        candidates = self.match_product_candidates(san_pham)
        if not candidates:
            return None, san_pham

        if mau:
            mau_k = _norm_key(mau)
            candidates = [it for it in candidates if it.mau_norm == mau_k]
        if size:
            size_k = _norm_key(size)
            candidates = [it for it in candidates if it.size_norm == size_k]

        if len(candidates) == 1:
            return candidates[0].ma, san_pham
        return None, san_pham

    def diagnose_item(
        self,
        san_pham: str | None,
        ma: str | None,
        mau: str | None,
        size: str | None,
    ) -> tuple[str, str | None]:
        """Return (status, human_warning) explaining SKU match, ambiguity, or missing catalog variant."""
        if ma:
            cat = self.lookup_ma(ma)
            if cat is None:
                return "unknown_sku", f"Mã SKU '{ma}' không tồn tại trong danh mục."
            if mau and _norm_key(mau) != cat.mau_norm:
                return (
                    "variant_unavailable",
                    f"Mã {cat.ma} ({cat.ten}) là màu '{cat.mau}', không phải '{mau}'.",
                )
            if size and _norm_key(size) != cat.size_norm:
                return (
                    "variant_unavailable",
                    f"Mã {cat.ma} ({cat.ten}) là size '{cat.size}', không phải '{size}'.",
                )
            return "matched", None

        if not san_pham:
            return "unknown_product", "Chưa xác định tên sản phẩm trong danh mục."

        candidates = self.match_product_candidates(san_pham)
        if not candidates:
            return "unknown_product", f"Sản phẩm '{san_pham}' chưa có trong danh mục SKU."

        if mau:
            mau_k = _norm_key(mau)
            color_hits = [it for it in candidates if it.mau_norm == mau_k]
            if not color_hits:
                avail_colors = ", ".join(dict.fromkeys(it.mau for it in candidates))
                return (
                    "variant_unavailable",
                    f"'{san_pham}' không có màu '{mau}' trong danh mục (hiện có: {avail_colors}).",
                )
            candidates = color_hits

        if size:
            size_k = _norm_key(size)
            size_hits = [it for it in candidates if it.size_norm == size_k]
            if not size_hits:
                avail_sizes = ", ".join(dict.fromkeys(it.size for it in candidates))
                color_desc = f" màu '{mau}'" if mau else ""
                return (
                    "variant_unavailable",
                    f"'{san_pham}'{color_desc} không có size '{size}' trong danh mục (hiện có: {avail_sizes}).",
                )
            candidates = size_hits

        if len(candidates) == 1:
            return "matched", None

        sku_list = ", ".join(it.ma for it in candidates[:4])
        suffix = "..." if len(candidates) > 4 else ""
        return (
            "ambiguous_sku",
            f"'{san_pham}' khớp {len(candidates)} SKU ({sku_list}{suffix}) — cần người bán chọn mã chính xác.",
        )
