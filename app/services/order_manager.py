from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.nlp.linker import _build_suggested_question, link_entities_to_order, needs_detailed_address
from app.nlp.normalizer import normalize_comment, strip_accents, to_nfc
from app.nlp.pipeline import OrderExtractionPipeline
from app.nlp.segmenter import segment_and_pos_tag
from app.schemas import AnalyzeResponse, EntitySpan, OrderAction, OrderItem, PipelineMetadata

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DEMO_CSV_PATH = PROJECT_ROOT / "data" / "comments_demo.csv"
DEFAULT_USERS_JSON_PATH = PROJECT_ROOT / "data" / "users_demo.json"

OrderStatus = Literal["DRAFT", "CONFIRMED", "CANCELLED"]
ORDER_RELEVANT_LABELS = {"SP", "MA", "MAU", "SIZE", "SL", "SDT", "DIA_CHI"}
ITEM_RELEVANT_LABELS = {"SP", "MA", "MAU", "SIZE", "SL"}


class OrderNotFoundError(Exception):
    """Raised when an order_id does not exist."""


class OrderStateConflictError(Exception):
    """Raised when an operation is attempted on a non-DRAFT order."""


class OrderValidationError(Exception):
    """Raised when seller edit payload is invalid."""


class OrderHistoryEntry(BaseModel):
    timestamp: str
    action: str
    comment_id: str | None = None
    detail: str


class UserCommentSummary(BaseModel):
    comment_id: str
    user_id: str
    user_name: str
    timestamp: str
    content: str
    intent: str
    order_action: str
    draft_order_id: str | None = None


VN_PHONE_RE = re.compile(r"^0\d{9,10}$")
ADD_ITEMS_DEMO_CSV_PATH = PROJECT_ROOT / "data" / "comments_add_items_demo.csv"
ADDITIVE_ORDER_RE = re.compile(
    r"\b(?:bổ\s+sung|bo\s+sung|lấy\s+thêm|lay\s+them|đặt\s+thêm|dat\s+them|mua\s+thêm|mua\s+them|"
    r"gộp\s+thêm|gop\s+them|gom\s+đơn|gom\s+don|gộp\s+đơn|gop\s+don|lấy\s+nữa|lay\s+nua|"
    r"đặt\s+nữa|dat\s+nua|kèm\s+theo|kem\s+theo|kèm\s+\d+|thêm|them)\b",
    re.IGNORECASE,
)
EDIT_NEGATION_RE = re.compile(
    r"\b(?:không|khong|đừng|dung|bỏ|bo|nhầm|nham|thôi|thoi|trừ|tru|đổi|doi|sửa|sua|chuyển|chuyen|sang|qua|thay|thành|thanh)\b",
    re.IGNORECASE,
)


def _normalize_phone(sdt: str | None) -> str | None:
    if not sdt:
        return None
    cleaned = re.sub(r"[\s.\-]", "", sdt.strip())
    return cleaned or None


def _is_valid_vn_phone(sdt: str | None) -> bool:
    cleaned = _normalize_phone(sdt)
    return bool(cleaned and VN_PHONE_RE.fullmatch(cleaned))


def _has_additive_cue(raw_text: str) -> bool:
    return bool(ADDITIVE_ORDER_RE.search(to_nfc(raw_text)))


class OrderRecord(BaseModel):
    order_id: str
    user_id: str
    user_name: str = ""
    status: OrderStatus = "DRAFT"
    items: list[OrderItem] = Field(default_factory=list)
    item_prices: list[int | None] = Field(default_factory=list)
    item_stock: list[int | None] = Field(default_factory=list)
    estimated_total: int | None = None
    price_complete: bool = False
    sdt: str | None = None
    dia_chi: str | None = None
    source_comment_ids: list[str] = Field(default_factory=list)
    source_comments: list[UserCommentSummary] = Field(default_factory=list)
    history: list[OrderHistoryEntry] = Field(default_factory=list)
    duplicate_warning: bool = False
    auto_filled_contact: bool = False
    catalog_warnings: list[str] = Field(default_factory=list)
    stock_warnings: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class PendingSession(BaseModel):
    user_id: str
    user_name: str = ""
    items: list[OrderItem] = Field(default_factory=list)
    sdt: str | None = None
    dia_chi: str | None = None
    thieu: list[str] = Field(default_factory=list)
    suggested_question: str | None = None
    source_comment_ids: list[str] = Field(default_factory=list)
    source_comments: list[UserCommentSummary] = Field(default_factory=list)
    catalog_warnings: list[str] = Field(default_factory=list)
    stock_warnings: list[str] = Field(default_factory=list)
    updated_at: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm_text(val: str | None) -> str:
    if not val:
        return ""
    return re.sub(r"\s+", " ", strip_accents(to_nfc(val)).lower()).strip()


def _products_compatible(sp_existing: str | None, sp_incoming: str | None) -> bool:
    if not sp_existing or not sp_incoming:
        return False
    a = _norm_text(sp_existing)
    b = _norm_text(sp_incoming)
    if not a or not b:
        return False
    if a == b:
        return True
    toks_a = a.split()
    toks_b = b.split()
    return all(t in toks_a for t in toks_b) or all(t in toks_b for t in toks_a)


def _merge_product_name(sp_existing: str | None, sp_incoming: str | None) -> str | None:
    if sp_existing and not sp_incoming:
        return sp_existing
    if sp_incoming and not sp_existing:
        return sp_incoming
    if not sp_existing and not sp_incoming:
        return None
    assert sp_existing is not None and sp_incoming is not None
    a = _norm_text(sp_existing)
    b = _norm_text(sp_incoming)
    # Prefer the more specific product name when one is a hypernym/prefix of the other
    if a != b and all(t in a.split() for t in b.split()):
        return sp_existing
    return sp_incoming


def _compute_thieu(items: list[OrderItem], sdt: str | None, dia_chi: str | None) -> list[str]:
    thieu: list[str] = []
    if not items:
        thieu.append("items")
    else:
        for idx, it in enumerate(items):
            if not it.mau:
                thieu.append(f"items[{idx}].mau")
            if not it.size:
                thieu.append(f"items[{idx}].size")
    if not sdt:
        thieu.append("sdt")
    if not dia_chi:
        thieu.append("dia_chi")
    elif needs_detailed_address(dia_chi):
        thieu.append("dia_chi_chi_tiet")
    return thieu


def _merge_dia_chi(existing: str | None, incoming: str | None) -> str | None:
    if not incoming:
        return existing
    if not existing:
        return incoming
    if not needs_detailed_address(incoming):
        return incoming
    if needs_detailed_address(existing):
        return incoming
    # Existing is already detailed; avoid overwriting street info with just district unless absent
    if _norm_text(incoming) in _norm_text(existing):
        return existing
    return f"{existing}, {incoming}"


def _item_signature(it: OrderItem) -> tuple[str, str, str, int]:
    return (
        _norm_text(it.san_pham),
        _norm_text(it.mau),
        _norm_text(it.size),
        int(it.so_luong),
    )


def _extract_negated_cues(raw_text: str, entities: list[EntitySpan]) -> dict[str, set[str]]:
    """Extract negated SP/MAU/SIZE tokens appearing inside negation scope in raw_text."""
    norm = normalize_comment(raw_text)
    negated: dict[str, set[str]] = {"SP": set(), "MAU": set(), "SIZE": set()}
    tokens = norm.tokens
    neg_start: int | None = None
    neg_end: int | None = None

    for idx, tok in enumerate(tokens):
        low = tok.text.lower()
        if neg_start is None:
            if low in {"không", "đừng", "bỏ", "nhầm", "thôi", "trừ", "từ"}:
                if low == "bỏ" and idx + 1 < len(tokens) and tokens[idx + 1].text.lower() in {"giỏ", "vào"}:
                    continue
                neg_start = tok.raw_start
        else:
            if low in {"sang", "qua", "thành", "bằng", "nữa", ","}:
                neg_end = tok.raw_end
                break

    if neg_start is None:
        return negated
    if neg_end is None:
        neg_end = len(norm.raw_nfc)

    for ent in entities:
        if ent.start >= neg_start and ent.end <= neg_end and ent.nhan in negated:
            negated[ent.nhan].add(_norm_text(ent.text))
    return negated


class OrderManager:
    def __init__(
        self,
        pipeline: OrderExtractionPipeline | None = None,
        demo_csv_path: str | Path = DEFAULT_DEMO_CSV_PATH,
        users_json_path: str | Path = DEFAULT_USERS_JSON_PATH,
    ):
        self.pipeline = pipeline if pipeline is not None else OrderExtractionPipeline()
        self.demo_csv_path = Path(demo_csv_path)
        self.users_json_path = Path(users_json_path)
        self.active_dataset: str = "default"
        self.demo_comments: list[dict[str, str]] = self._load_demo_csv(self.demo_csv_path)
        self._default_user_names: dict[str, str] = self._load_user_names(self.users_json_path)
        self.user_names: dict[str, str] = dict(self._default_user_names)
        self.cursor: int = 0
        self.orders: list[OrderRecord] = []
        self.orders_by_id: dict[str, OrderRecord] = {}
        self.pending_sessions: dict[str, PendingSession] = {}
        self.feed: list[AnalyzeResponse] = []
        self.comments_by_id: dict[str, UserCommentSummary] = {}
        self.stock_by_ma: dict[str, int] = self._initial_stock_map()
        self.customer_contacts: dict[str, dict[str, str | None]] = {}
        self._order_seq: int = 0

    def _initial_stock_map(self) -> dict[str, int]:
        return {ma: it.ton_kho for ma, it in self.pipeline.catalog.by_ma.items()}

    def switch_demo_dataset(self, dataset: str) -> dict:
        dataset_key = dataset.strip().lower()
        if dataset_key == "default":
            path = self.demo_csv_path
        elif dataset_key == "add_items":
            path = ADD_ITEMS_DEMO_CSV_PATH
        else:
            raise OrderValidationError(f"Unknown demo dataset '{dataset}'. Expected 'default' or 'add_items'.")
        self.active_dataset = dataset_key
        self.demo_comments = self._load_demo_csv(path)
        self.reset()
        return {"dataset": self.active_dataset, "cursor": self.cursor, "total": len(self.demo_comments)}

    def list_catalog_items(self) -> list[dict]:
        return [
            {
                **item,
                "ton_kho": self.stock_by_ma.get(item["ma"], item["ton_kho"]),
            }
            for item in self.pipeline.catalog.list_items()
        ]

    @staticmethod
    def _load_demo_csv(csv_path: Path) -> list[dict[str, str]]:
        if not csv_path.exists():
            return []
        with csv_path.open("r", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    @staticmethod
    def _load_user_names(json_path: Path) -> dict[str, str]:
        if not json_path.exists():
            return {}
        with json_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def resolve_user_name(self, user_id: str, explicit_name: str | None = None) -> str:
        if explicit_name and explicit_name.strip():
            cleaned = to_nfc(explicit_name).strip()
            self.user_names[user_id] = cleaned
            return cleaned
        if user_id in self.user_names:
            return self.user_names[user_id]
        fallback = f"Khách {user_id}"
        self.user_names[user_id] = fallback
        return fallback

    def _build_source_comments(self, comment_ids: list[str]) -> list[UserCommentSummary]:
        return [self.comments_by_id[cid] for cid in comment_ids if cid in self.comments_by_id]

    def reset(self) -> None:
        self.cursor = 0
        self.orders.clear()
        self.orders_by_id.clear()
        self.pending_sessions.clear()
        self.feed.clear()
        self.comments_by_id.clear()
        self.user_names = dict(self._default_user_names)
        self.stock_by_ma = self._initial_stock_map()
        self.customer_contacts.clear()
        self._order_seq = 0

    def _record_customer_contact(self, user_id: str, sdt: str | None, dia_chi: str | None) -> None:
        prof = self.customer_contacts.setdefault(user_id, {"sdt": None, "dia_chi": None})
        if sdt and _is_valid_vn_phone(sdt):
            prof["sdt"] = _normalize_phone(sdt)
        if dia_chi:
            prof["dia_chi"] = _merge_dia_chi(prof.get("dia_chi"), dia_chi)

    def _apply_saved_contact_if_missing(
        self,
        user_id: str,
        sdt: str | None,
        dia_chi: str | None,
    ) -> tuple[str | None, str | None, bool]:
        prof = self.customer_contacts.get(user_id)
        if not prof:
            return sdt, dia_chi, False
        used = False
        out_sdt = sdt
        out_dc = dia_chi
        if not out_sdt and prof.get("sdt"):
            out_sdt = prof["sdt"]
            used = True
        if not out_dc and prof.get("dia_chi"):
            out_dc = prof["dia_chi"]
            used = True
        elif out_dc and needs_detailed_address(out_dc) and prof.get("dia_chi") and not needs_detailed_address(prof["dia_chi"] or ""):
            out_dc = prof["dia_chi"]
            used = True
        return out_sdt, out_dc, used

    def _compute_items_diagnostics(
        self, items: list[OrderItem]
    ) -> tuple[list[int | None], list[int | None], int | None, bool, list[str], list[str]]:
        item_prices: list[int | None] = []
        item_stock: list[int | None] = []
        catalog_warnings: list[str] = []
        stock_warnings: list[str] = []
        total = 0
        price_complete = len(items) > 0
        qty_by_ma: dict[str, int] = {}

        for it in items:
            if it.ma:
                qty_by_ma[it.ma] = qty_by_ma.get(it.ma, 0) + it.so_luong

        for it in items:
            cat = self.pipeline.catalog.lookup_ma(it.ma) if it.ma else None
            if cat is not None:
                line_total = cat.gia * it.so_luong
                item_prices.append(line_total)
                total += line_total
                avail = self.stock_by_ma.get(cat.ma, cat.ton_kho)
                item_stock.append(avail)
            else:
                item_prices.append(None)
                item_stock.append(None)
                price_complete = False

            _, cat_warn = self.pipeline.catalog.diagnose_item(
                san_pham=it.san_pham,
                ma=it.ma,
                mau=it.mau,
                size=it.size,
            )
            if cat_warn and cat_warn not in catalog_warnings:
                catalog_warnings.append(cat_warn)

        for ma, req_qty in qty_by_ma.items():
            avail = self.stock_by_ma.get(ma)
            if avail is not None and req_qty > avail:
                cat = self.pipeline.catalog.lookup_ma(ma)
                sp_label = cat.ten if cat else ma
                stock_warnings.append(
                    f"Vượt tồn kho {ma} ({sp_label}): đặt {req_qty}, trong kho còn {avail}."
                )

        est_total = total if any(p is not None for p in item_prices) else None
        return item_prices, item_stock, est_total, price_complete, catalog_warnings, stock_warnings

    def _sync_order_metrics(self, order: OrderRecord) -> None:
        prices, stock, est_total, complete, cat_warns, stock_warns = self._compute_items_diagnostics(order.items)
        order.item_prices = prices
        order.item_stock = stock
        order.estimated_total = est_total
        order.price_complete = complete
        order.catalog_warnings = cat_warns
        order.stock_warnings = stock_warns

    def _refresh_all_draft_and_pending_metrics(self) -> None:
        for order in self.orders:
            if order.status == "DRAFT":
                self._sync_order_metrics(order)
        for sess in self.pending_sessions.values():
            _, _, _, _, cat_warns, stock_warns = self._compute_items_diagnostics(sess.items)
            sess.catalog_warnings = cat_warns
            sess.stock_warnings = stock_warns

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"ORD-{self._order_seq:04d}"

    def _find_latest_order_for_user(self, user_id: str, status: OrderStatus | None = None) -> OrderRecord | None:
        for order in reversed(self.orders):
            if order.user_id != user_id:
                continue
            if status is None or order.status == status:
                return order
        return None

    def _score_order_match(
        self,
        items: list[OrderItem],
        pred_items: list[OrderItem],
        raw_text: str,
        entities: list[EntitySpan],
    ) -> int:
        score = 0
        negated_cues = _extract_negated_cues(raw_text, entities)
        raw_norm = _norm_text(raw_text)
        for it in items:
            if it.ma and it.ma.lower() in raw_norm:
                score += 10
            if it.san_pham and _norm_text(it.san_pham) in raw_norm:
                score += 6
            for ent in entities:
                if ent.nhan == "MA" and it.ma and ent.text.strip().upper() == it.ma:
                    score += 10
                elif ent.nhan == "SP" and _products_compatible(it.san_pham, ent.text):
                    score += 6
                elif ent.nhan == "MAU" and it.mau and _norm_text(ent.text) == _norm_text(it.mau):
                    score += 2
                elif ent.nhan == "SIZE" and it.size and _norm_text(ent.text) == _norm_text(it.size):
                    score += 2
            for inc in pred_items:
                if inc.ma and it.ma == inc.ma:
                    score += 10
                if inc.san_pham and _products_compatible(it.san_pham, inc.san_pham):
                    score += 5
                if inc.mau and it.mau and _norm_text(inc.mau) == _norm_text(it.mau):
                    score += 2
                if inc.size and it.size and _norm_text(inc.size) == _norm_text(it.size):
                    score += 2
            if it.mau and _norm_text(it.mau) in negated_cues["MAU"]:
                score += 4
            if it.size and _norm_text(it.size) in negated_cues["SIZE"]:
                score += 4
            for neg_sp in negated_cues["SP"]:
                if _products_compatible(it.san_pham, neg_sp):
                    score += 6
        return score

    def _select_target_draft_order(
        self,
        user_id: str,
        raw_text: str,
        pred_items: list[OrderItem],
        entities: list[EntitySpan],
    ) -> OrderRecord | None:
        drafts = [o for o in self.orders if o.user_id == user_id and o.status == "DRAFT"]
        if not drafts:
            return None
        if len(drafts) == 1:
            return drafts[0]
        # Prefer the DRAFT order with strongest item/entity overlap (latest wins ties)
        best_order = drafts[-1]
        best_score = -1
        for o in reversed(drafts):
            sc = self._score_order_match(o.items, pred_items, raw_text, entities)
            if sc > best_score:
                best_score = sc
                best_order = o
        return best_order

    def _has_duplicate_items(self, user_id: str, items: list[OrderItem], exclude_order_id: str | None = None) -> bool:
        if not items:
            return False
        target_sigs = {_item_signature(it) for it in items}
        for other in self.orders:
            if other.user_id != user_id:
                continue
            if other.status == "CANCELLED":
                continue
            if exclude_order_id is not None and other.order_id == exclude_order_id:
                continue
            other_sigs = {_item_signature(it) for it in other.items}
            if target_sigs & other_sigs:
                return True
        return False

    def _refresh_duplicate_flags_for_user(self, user_id: str) -> None:
        for order in self.orders:
            if order.user_id != user_id or order.status == "CANCELLED":
                continue
            order.duplicate_warning = self._has_duplicate_items(
                user_id=user_id,
                items=order.items,
                exclude_order_id=order.order_id,
            )

    def _resolve_item(self, it: OrderItem, explicit_ma: str | None = None) -> OrderItem:
        resolved_ma, resolved_sp = self.pipeline.catalog.resolve_ma(
            san_pham=it.san_pham,
            ma=explicit_ma,
            mau=it.mau,
            size=it.size,
        )
        return OrderItem(
            san_pham=resolved_sp,
            ma=resolved_ma,
            mau=it.mau,
            size=it.size,
            so_luong=max(1, int(it.so_luong)),
        )

    def _create_draft_order(
        self,
        user_id: str,
        items: list[OrderItem],
        sdt: str | None,
        dia_chi: str | None,
        source_comment_ids: list[str],
        detail: str,
        comment_id: str,
        auto_filled_contact: bool = False,
    ) -> tuple[OrderRecord, str | None]:
        now = _utc_now_iso()
        order_id = self._next_order_id()
        resolved_items = [self._resolve_item(it, explicit_ma=it.ma) for it in items]
        normalized_sdt = _normalize_phone(sdt) if sdt else None
        is_dup = self._has_duplicate_items(user_id=user_id, items=resolved_items)
        order = OrderRecord(
            order_id=order_id,
            user_id=user_id,
            user_name=self.resolve_user_name(user_id),
            status="DRAFT",
            items=resolved_items,
            sdt=normalized_sdt,
            dia_chi=dia_chi,
            source_comment_ids=list(dict.fromkeys(source_comment_ids)),
            source_comments=self._build_source_comments(list(dict.fromkeys(source_comment_ids))),
            history=[
                OrderHistoryEntry(
                    timestamp=now,
                    action="DRAFT_CREATED",
                    comment_id=comment_id,
                    detail=detail,
                )
            ],
            duplicate_warning=is_dup,
            auto_filled_contact=auto_filled_contact,
            created_at=now,
            updated_at=now,
        )
        self._sync_order_metrics(order)
        self._record_customer_contact(user_id, normalized_sdt, dia_chi)
        self.orders.append(order)
        self.orders_by_id[order_id] = order
        self._refresh_duplicate_flags_for_user(user_id)
        warnings: list[str] = []
        if order.duplicate_warning:
            warnings.append(f"Cảnh báo trùng đơn: khách {user_id} đã có đơn khác chứa sản phẩm/màu/size/số lượng giống hệt.")
        if order.stock_warnings:
            warnings.extend(order.stock_warnings)
        if order.catalog_warnings:
            warnings.extend(order.catalog_warnings)
        warning = " | ".join(warnings) if warnings else None
        return order, warning

    def _same_variant(self, ex: OrderItem, inc: OrderItem) -> bool:
        if ex.ma and inc.ma:
            return ex.ma == inc.ma
        if ex.ma or inc.ma:
            return False
        if not _products_compatible(ex.san_pham, inc.san_pham):
            return False
        return _norm_text(ex.mau) == _norm_text(inc.mau) and _norm_text(ex.size) == _norm_text(inc.size)

    def _merge_items_into_list(
        self,
        existing_items: list[OrderItem],
        incoming_items: list[OrderItem],
        has_sl_entity: bool,
        additive_mode: bool = False,
    ) -> list[OrderItem]:
        merged = [it.model_copy(deep=True) for it in existing_items]
        for inc in incoming_items:
            inc_resolved = self._resolve_item(inc, explicit_ma=inc.ma)
            if additive_mode:
                if inc.san_pham is None and inc.ma is None:
                    # Attribute-only fragment -> fill incomplete item if any
                    target_idx = next(
                        (i for i, ex in enumerate(merged) if (inc.mau and ex.mau is None) or (inc.size and ex.size is None)),
                        None,
                    )
                    if target_idx is not None:
                        ex = merged[target_idx]
                        merged[target_idx] = self._resolve_item(
                            OrderItem(
                                san_pham=ex.san_pham,
                                ma=None,
                                mau=inc.mau if inc.mau is not None else ex.mau,
                                size=inc.size if inc.size is not None else ex.size,
                                so_luong=ex.so_luong,
                            ),
                            explicit_ma=None,
                        )
                    continue

                # 1. Exact same variant -> increment quantity
                same_idx = next((i for i, ex in enumerate(merged) if self._same_variant(ex, inc_resolved)), None)
                if same_idx is not None:
                    ex = merged[same_idx]
                    add_qty = inc_resolved.so_luong if has_sl_entity else 1
                    merged[same_idx] = self._resolve_item(
                        OrderItem(
                            san_pham=_merge_product_name(ex.san_pham, inc_resolved.san_pham),
                            ma=ex.ma or inc_resolved.ma,
                            mau=ex.mau,
                            size=ex.size,
                            so_luong=ex.so_luong + add_qty,
                        ),
                        explicit_ma=ex.ma or inc_resolved.ma,
                    )
                    continue

                # 2. Incomplete item of same product missing color/size -> complete it
                inc_idx = next(
                    (
                        i
                        for i, ex in enumerate(merged)
                        if _products_compatible(ex.san_pham, inc_resolved.san_pham)
                        and (ex.mau is None or ex.size is None)
                    ),
                    None,
                )
                if inc_idx is not None:
                    ex = merged[inc_idx]
                    merged[inc_idx] = self._resolve_item(
                        OrderItem(
                            san_pham=_merge_product_name(ex.san_pham, inc_resolved.san_pham),
                            ma=inc.ma,
                            mau=inc_resolved.mau if inc_resolved.mau is not None else ex.mau,
                            size=inc_resolved.size if inc_resolved.size is not None else ex.size,
                            so_luong=inc_resolved.so_luong if has_sl_entity else ex.so_luong,
                        ),
                        explicit_ma=inc.ma,
                    )
                    continue

                # 3. Different product OR different color/size/SKU -> append as a new line item!
                merged.append(inc_resolved)
                continue

            match_idx: int | None = None
            # 1. Try matching by product name / ma against an item (preferring incomplete ones first)
            if inc.san_pham or inc.ma:
                candidates = [
                    i
                    for i, ex in enumerate(merged)
                    if (inc.ma and ex.ma == inc.ma) or _products_compatible(ex.san_pham, inc.san_pham)
                ]
                if candidates:
                    # Prefer candidate missing mau or size
                    incomplete = [i for i in candidates if merged[i].mau is None or merged[i].size is None]
                    match_idx = incomplete[0] if incomplete else candidates[-1]
            else:
                # 2. Attribute-only follow-up (e.g. "màu đen nhé", "size L"): match item missing that attribute
                for i, ex in enumerate(merged):
                    if (inc.mau and ex.mau is None) or (inc.size and ex.size is None):
                        match_idx = i
                        break
                if match_idx is None and merged:
                    match_idx = len(merged) - 1

            if match_idx is not None:
                ex = merged[match_idx]
                new_sp = _merge_product_name(ex.san_pham, inc.san_pham)
                new_mau = inc.mau if inc.mau is not None else ex.mau
                new_size = inc.size if inc.size is not None else ex.size
                new_sl = inc.so_luong if has_sl_entity else ex.so_luong
                explicit_ma = inc.ma if inc.ma else (ex.ma if (inc.mau is None and inc.size is None) else None)
                merged[match_idx] = self._resolve_item(
                    OrderItem(
                        san_pham=new_sp,
                        ma=explicit_ma,
                        mau=new_mau,
                        size=new_size,
                        so_luong=new_sl,
                    ),
                    explicit_ma=explicit_ma,
                )
            else:
                merged.append(inc_resolved)
        return merged

    def _select_target_item_index(
        self,
        existing_items: list[OrderItem],
        rep: OrderItem,
        negated_cues: dict[str, set[str]],
    ) -> int | None:
        if not existing_items:
            return None
        # 1. Match by san_pham or ma
        if rep.ma:
            for i, ex in enumerate(existing_items):
                if ex.ma == rep.ma:
                    return i
        if rep.san_pham:
            for i, ex in enumerate(existing_items):
                if _products_compatible(ex.san_pham, rep.san_pham):
                    return i

        # 2. Match by negated attribute in raw_text (e.g., "không lấy áo đen nữa")
        for i, ex in enumerate(existing_items):
            if _norm_text(ex.mau) in negated_cues["MAU"] and _norm_text(ex.mau):
                return i
            if _norm_text(ex.size) in negated_cues["SIZE"] and _norm_text(ex.size):
                return i
            for neg_sp in negated_cues["SP"]:
                if _products_compatible(ex.san_pham, neg_sp):
                    return i

        # 3. Fallback to last item only when replacement does not introduce an unrelated new product
        if rep.san_pham is None:
            return len(existing_items) - 1
        return None

    def _apply_edit_items(
        self,
        existing_items: list[OrderItem],
        rep_items: list[OrderItem],
        raw_text: str,
        entities: list[EntitySpan],
    ) -> list[OrderItem]:
        updated = [it.model_copy(deep=True) for it in existing_items]
        has_sl = any(e.nhan == "SL" for e in entities)
        has_add_cue = _has_additive_cue(raw_text)
        has_edit_neg = bool(EDIT_NEGATION_RE.search(to_nfc(raw_text)))
        if has_add_cue and not has_edit_neg and rep_items:
            return self._merge_items_into_list(updated, rep_items, has_sl_entity=has_sl, additive_mode=True)
        negated_cues = _extract_negated_cues(raw_text, entities)

        if not rep_items:
            # Pure item removal cue on multi-item order (e.g. "bỏ áo đen đi")
            if len(updated) > 1 and any(negated_cues.values()):
                for i, ex in enumerate(updated):
                    if (
                        (_norm_text(ex.mau) in negated_cues["MAU"] and ex.mau)
                        or (_norm_text(ex.size) in negated_cues["SIZE"] and ex.size)
                        or any(_products_compatible(ex.san_pham, sp) for sp in negated_cues["SP"])
                    ):
                        updated.pop(i)
                        break
            return updated

        for rep in rep_items:
            idx = self._select_target_item_index(updated, rep, negated_cues)
            if idx is None:
                if has_add_cue or rep.san_pham is not None or not updated:
                    updated.append(self._resolve_item(rep, explicit_ma=rep.ma))
                    continue
                idx = len(updated) - 1

            ex = updated[idx]
            new_sp = _merge_product_name(ex.san_pham, rep.san_pham)
            new_mau = rep.mau if rep.mau is not None else ex.mau
            new_size = rep.size if rep.size is not None else ex.size
            new_sl = rep.so_luong if has_sl else ex.so_luong
            explicit_ma = rep.ma if rep.ma else None
            updated[idx] = self._resolve_item(
                OrderItem(
                    san_pham=new_sp,
                    ma=explicit_ma,
                    mau=new_mau,
                    size=new_size,
                    so_luong=new_sl,
                ),
                explicit_ma=explicit_ma,
            )
        return updated

    def _extract_order_payload_from_khac(self, raw_text: str, entities: list[EntitySpan]) -> tuple[list[OrderItem], str | None, str | None]:
        norm = normalize_comment(raw_text)
        _, pos_tags, _, _ = segment_and_pos_tag(norm.tokens)
        linked = link_entities_to_order(
            norm_comment=norm,
            pos_tags=pos_tags,
            intent="DAT_HANG",
            entities=entities,
            catalog=self.pipeline.catalog,
            use_pos_linking=self.pipeline.use_pos_linking,
        )
        return linked.items, linked.sdt, linked.dia_chi

    def analyze_comment(
        self,
        comment_id: str,
        user_id: str,
        content: str,
        user_name: str | None = None,
        timestamp: str | None = None,
    ) -> AnalyzeResponse:
        resolved_name = self.resolve_user_name(user_id, user_name)
        comment_ts = (timestamp or "").strip() or _utc_now_iso()
        res = self.pipeline.process_comment(comment_id=comment_id, user_id=user_id, text=content)
        pred = res.prediction
        meta = res.metadata
        raw_text = meta.raw_text
        intent = pred.intent

        has_pending = user_id in self.pending_sessions
        has_order_entities = any(e.nhan in ORDER_RELEVANT_LABELS for e in pred.entities)
        has_sl_entity = any(e.nhan == "SL" for e in pred.entities)

        order_action: OrderAction = meta.order_action
        draft_order_id: str | None = None
        suggested_question: str | None = meta.suggested_question
        warning: str | None = None

        # 1. DAT_HANG or KHAC follow-up carrying entities while user has active pending session
        if intent == "DAT_HANG" or (has_pending and intent == "KHAC" and has_order_entities):
            if intent == "KHAC":
                inc_items, inc_sdt, inc_dia_chi = self._extract_order_payload_from_khac(raw_text, pred.entities)
            else:
                inc_items, inc_sdt, inc_dia_chi = pred.items, pred.sdt, pred.dia_chi

            phone_warning: str | None = None
            if inc_sdt and not _is_valid_vn_phone(inc_sdt):
                phone_warning = f"SĐT '{inc_sdt}' chưa hợp lệ (cần 10–11 chữ số bắt đầu bằng 0)."
                inc_sdt = None
            elif inc_sdt:
                inc_sdt = _normalize_phone(inc_sdt)

            self._record_customer_contact(user_id, inc_sdt, inc_dia_chi)

            existing_draft = self._find_latest_order_for_user(user_id, status="DRAFT")
            # Additive order cue (e.g. "lấy thêm 1 áo thun trắng size L") merges into existing DRAFT when items have color+size
            if (
                not has_pending
                and intent == "DAT_HANG"
                and existing_draft is not None
                and _has_additive_cue(raw_text)
                and inc_items
                and all(it.mau and it.size for it in inc_items)
            ):
                existing_draft.items = self._merge_items_into_list(
                    existing_draft.items, inc_items, has_sl_entity=has_sl_entity, additive_mode=True
                )
                if inc_sdt:
                    existing_draft.sdt = inc_sdt
                if inc_dia_chi:
                    existing_draft.dia_chi = _merge_dia_chi(existing_draft.dia_chi, inc_dia_chi)
                if comment_id not in existing_draft.source_comment_ids:
                    existing_draft.source_comment_ids.append(comment_id)
                existing_draft.updated_at = _utc_now_iso()
                existing_draft.history.append(
                    OrderHistoryEntry(
                        timestamp=existing_draft.updated_at,
                        action="ADD_ITEMS",
                        comment_id=comment_id,
                        detail=f"Gộp thêm sản phẩm vào đơn DRAFT hiện có: {raw_text}",
                    )
                )
                self._sync_order_metrics(existing_draft)
                self._refresh_duplicate_flags_for_user(user_id)
                order_action = "DRAFT_UPDATED"
                draft_order_id = existing_draft.order_id
                suggested_question = None
                warn_parts = [w for w in [phone_warning, *existing_draft.stock_warnings, *existing_draft.catalog_warnings] if w]
                if existing_draft.duplicate_warning:
                    warn_parts.append(f"Cảnh báo trùng đơn: {existing_draft.order_id} trùng sản phẩm với đơn khác của {user_id}.")
                warning = " | ".join(warn_parts) if warn_parts else None
            else:
                auto_filled_contact = False
                if has_pending:
                    pending = self.pending_sessions[user_id]
                    merged_items = self._merge_items_into_list(
                        pending.items,
                        inc_items,
                        has_sl_entity=has_sl_entity,
                        additive_mode=_has_additive_cue(raw_text),
                    )
                    merged_sdt = inc_sdt or pending.sdt
                    merged_dc = _merge_dia_chi(pending.dia_chi, inc_dia_chi)
                    merged_sources = list(dict.fromkeys([*pending.source_comment_ids, comment_id]))
                else:
                    merged_items = [self._resolve_item(it, explicit_ma=it.ma) for it in inc_items]
                    merged_sdt, merged_dc, auto_filled_contact = self._apply_saved_contact_if_missing(
                        user_id, inc_sdt, inc_dia_chi
                    )
                    merged_sources = [comment_id]

                confirmed_before = (
                    not has_pending
                    and existing_draft is None
                    and _has_additive_cue(raw_text)
                    and self._find_latest_order_for_user(user_id, status="CONFIRMED") is not None
                )

                thieu = _compute_thieu(merged_items, merged_sdt, merged_dc)
                if not thieu:
                    self.pending_sessions.pop(user_id, None)
                    detail_msg = (
                        "Tạo đơn DRAFT mới cho hàng bổ sung vì đơn trước đã CONFIRMED"
                        if confirmed_before
                        else "Tạo đơn DRAFT tự động (tự điền SĐT/địa chỉ từ đơn trước của khách)"
                        if auto_filled_contact
                        else "Tạo đơn DRAFT tự động từ bình luận đủ thông tin"
                    )
                    order, order_warn = self._create_draft_order(
                        user_id=user_id,
                        items=merged_items,
                        sdt=merged_sdt,
                        dia_chi=merged_dc,
                        source_comment_ids=merged_sources,
                        detail=detail_msg,
                        comment_id=comment_id,
                        auto_filled_contact=auto_filled_contact,
                    )
                    order_action = "DRAFT_CREATED"
                    draft_order_id = order.order_id
                    suggested_question = None
                    confirmed_note = (
                        "Đơn trước của khách đã CONFIRMED nên hệ thống tạo đơn DRAFT mới cho phần hàng bổ sung."
                        if confirmed_before
                        else None
                    )
                    warn_parts = [w for w in [phone_warning, confirmed_note, order_warn] if w]
                    warning = " | ".join(warn_parts) if warn_parts else None
                else:
                    question = _build_suggested_question(thieu, merged_items)
                    _, _, _, _, cat_warns, stock_warns = self._compute_items_diagnostics(merged_items)
                    self.pending_sessions[user_id] = PendingSession(
                        user_id=user_id,
                        user_name=resolved_name,
                        items=merged_items,
                        sdt=merged_sdt,
                        dia_chi=merged_dc,
                        thieu=thieu,
                        suggested_question=question,
                        source_comment_ids=merged_sources,
                        source_comments=self._build_source_comments(merged_sources),
                        catalog_warnings=cat_warns,
                        stock_warnings=stock_warns,
                        updated_at=_utc_now_iso(),
                    )
                    order_action = "NEEDS_INFO"
                    draft_order_id = None
                    suggested_question = question
                    warn_parts = [w for w in [phone_warning, *stock_warns, *cat_warns] if w]
                    warning = " | ".join(warn_parts) if warn_parts else None

        # 2. SUA_DON -> modify matching pending_session or DRAFT order (never CONFIRMED!)
        elif intent == "SUA_DON":
            edit_sdt = _normalize_phone(pred.sdt) if pred.sdt and _is_valid_vn_phone(pred.sdt) else None
            phone_warning = (
                f"SĐT '{pred.sdt}' chưa hợp lệ (cần 10–11 chữ số bắt đầu bằng 0)."
                if pred.sdt and not edit_sdt
                else None
            )
            self._record_customer_contact(user_id, edit_sdt, pred.dia_chi)

            # Decide whether SUA_DON targets pending_session or an existing DRAFT order
            target_draft = self._select_target_draft_order(user_id, raw_text, pred.items, pred.entities)
            route_to_pending = has_pending
            if has_pending and target_draft is not None:
                pend_score = self._score_order_match(self.pending_sessions[user_id].items, pred.items, raw_text, pred.entities)
                draft_score = self._score_order_match(target_draft.items, pred.items, raw_text, pred.entities)
                if draft_score > pend_score:
                    route_to_pending = False

            if route_to_pending:
                pending = self.pending_sessions[user_id]
                updated_items = self._apply_edit_items(pending.items, pred.items, raw_text, pred.entities)
                merged_sdt = edit_sdt or pending.sdt
                merged_dc = _merge_dia_chi(pending.dia_chi, pred.dia_chi)
                merged_sources = list(dict.fromkeys([*pending.source_comment_ids, comment_id]))
                thieu = _compute_thieu(updated_items, merged_sdt, merged_dc)
                if not thieu:
                    self.pending_sessions.pop(user_id, None)
                    order, order_warn = self._create_draft_order(
                        user_id=user_id,
                        items=updated_items,
                        sdt=merged_sdt,
                        dia_chi=merged_dc,
                        source_comment_ids=merged_sources,
                        detail=f"Hoàn tất sau sửa phiên chờ ({comment_id})",
                        comment_id=comment_id,
                    )
                    order_action = "DRAFT_CREATED"
                    draft_order_id = order.order_id
                    suggested_question = None
                    warn_parts = [w for w in [phone_warning, order_warn] if w]
                    warning = " | ".join(warn_parts) if warn_parts else None
                else:
                    question = _build_suggested_question(thieu, updated_items)
                    _, _, _, _, cat_warns, stock_warns = self._compute_items_diagnostics(updated_items)
                    self.pending_sessions[user_id] = PendingSession(
                        user_id=user_id,
                        user_name=resolved_name,
                        items=updated_items,
                        sdt=merged_sdt,
                        dia_chi=merged_dc,
                        thieu=thieu,
                        suggested_question=question,
                        source_comment_ids=merged_sources,
                        source_comments=self._build_source_comments(merged_sources),
                        catalog_warnings=cat_warns,
                        stock_warnings=stock_warns,
                        updated_at=_utc_now_iso(),
                    )
                    order_action = "NEEDS_INFO"
                    draft_order_id = None
                    suggested_question = question
                    warn_parts = [w for w in [phone_warning, *stock_warns, *cat_warns] if w]
                    warning = " | ".join(warn_parts) if warn_parts else None
            else:
                draft = target_draft
                if draft is not None:
                    draft.items = self._apply_edit_items(draft.items, pred.items, raw_text, pred.entities)
                    if edit_sdt:
                        draft.sdt = edit_sdt
                    if pred.dia_chi:
                        draft.dia_chi = _merge_dia_chi(draft.dia_chi, pred.dia_chi)
                    if comment_id not in draft.source_comment_ids:
                        draft.source_comment_ids.append(comment_id)
                    draft.updated_at = _utc_now_iso()
                    draft.history.append(
                        OrderHistoryEntry(
                            timestamp=draft.updated_at,
                            action="SUA_DON",
                            comment_id=comment_id,
                            detail=f"Cập nhật đơn DRAFT theo bình luận: {raw_text}",
                        )
                    )
                    self._sync_order_metrics(draft)
                    self._refresh_duplicate_flags_for_user(user_id)
                    order_action = "DRAFT_UPDATED"
                    draft_order_id = draft.order_id
                    suggested_question = None
                    warn_parts = [w for w in [phone_warning, *draft.stock_warnings, *draft.catalog_warnings] if w]
                    if draft.duplicate_warning:
                        warn_parts.append(f"Cảnh báo trùng đơn: {draft.order_id} trùng sản phẩm với đơn khác của {user_id}.")
                    warning = " | ".join(warn_parts) if warn_parts else None
                else:
                    confirmed = self._find_latest_order_for_user(user_id, status="CONFIRMED")
                    order_action = "NO_DRAFT_TO_MODIFY"
                    draft_order_id = None
                    suggested_question = None
                    if confirmed is not None:
                        warning = (
                            f"Khách {user_id} chỉ có đơn {confirmed.order_id} đã CONFIRMED — "
                            "hệ thống không tự động sửa đơn đã xác nhận."
                        )
                    else:
                        warning = f"Không tìm thấy đơn DRAFT hoặc phiên chờ cho khách {user_id} để sửa."

        # 3. HUY_DON -> cancel ONLY active pending_session or matching DRAFT order (never CONFIRMED!)
        elif intent == "HUY_DON":
            target_draft = self._select_target_draft_order(user_id, raw_text, pred.items, pred.entities)
            cancel_pending = has_pending
            if has_pending and target_draft is not None:
                pend_score = self._score_order_match(self.pending_sessions[user_id].items, pred.items, raw_text, pred.entities)
                draft_score = self._score_order_match(target_draft.items, pred.items, raw_text, pred.entities)
                if draft_score > pend_score:
                    cancel_pending = False

            if cancel_pending:
                self.pending_sessions.pop(user_id, None)
                order_action = "ORDER_CANCELLED"
                draft_order_id = None
                suggested_question = None
            else:
                draft = target_draft
                if draft is not None:
                    draft.status = "CANCELLED"
                    if comment_id not in draft.source_comment_ids:
                        draft.source_comment_ids.append(comment_id)
                    draft.updated_at = _utc_now_iso()
                    draft.history.append(
                        OrderHistoryEntry(
                            timestamp=draft.updated_at,
                            action="HUY_DON",
                            comment_id=comment_id,
                            detail=f"Khách yêu cầu hủy đơn DRAFT: {raw_text}",
                        )
                    )
                    self._refresh_duplicate_flags_for_user(user_id)
                    order_action = "ORDER_CANCELLED"
                    draft_order_id = draft.order_id
                    suggested_question = None
                else:
                    confirmed = self._find_latest_order_for_user(user_id, status="CONFIRMED")
                    order_action = "NO_DRAFT_TO_CANCEL"
                    draft_order_id = None
                    suggested_question = None
                    if confirmed is not None:
                        warning = (
                            f"Khách {user_id} chỉ có đơn {confirmed.order_id} đã CONFIRMED — "
                            "hệ thống không tự động hủy đơn đã xác nhận."
                        )
                    else:
                        warning = f"Không tìm thấy đơn DRAFT hoặc phiên chờ cho khách {user_id} để hủy."

        # 4. HOI_THONG_TIN / standalone KHAC -> NO_ORDER
        else:
            order_action = "NO_ORDER"
            draft_order_id = None
            suggested_question = None

        summary = UserCommentSummary(
            comment_id=comment_id,
            user_id=user_id,
            user_name=resolved_name,
            timestamp=comment_ts,
            content=raw_text,
            intent=intent,
            order_action=order_action,
            draft_order_id=draft_order_id,
        )
        self.comments_by_id[comment_id] = summary
        if user_id in self.pending_sessions:
            sess = self.pending_sessions[user_id]
            sess.user_name = resolved_name
            sess.source_comments = self._build_source_comments(sess.source_comment_ids)
        if draft_order_id and draft_order_id in self.orders_by_id:
            ord_rec = self.orders_by_id[draft_order_id]
            ord_rec.user_name = resolved_name
            ord_rec.source_comments = self._build_source_comments(ord_rec.source_comment_ids)

        updated_response = AnalyzeResponse(
            prediction=pred,
            metadata=PipelineMetadata(
                raw_text=meta.raw_text,
                normalized_text=meta.normalized_text,
                intent_confidence=meta.intent_confidence,
                user_name=resolved_name,
                comment_timestamp=comment_ts,
                suggested_question=suggested_question,
                order_action=order_action,
                draft_order_id=draft_order_id,
                warning=warning,
            ),
        )
        self.feed.append(updated_response)
        return updated_response

    def get_user_history(self, user_id: str) -> dict:
        user_feed = [entry.model_dump() for entry in self.feed if entry.prediction.user_id == user_id]
        user_orders = [o.model_dump() for o in self.orders if o.user_id == user_id]
        pending = self.pending_sessions.get(user_id)
        return {
            "user_id": user_id,
            "user_name": self.resolve_user_name(user_id),
            "comment_count": len(user_feed),
            "comments": user_feed,
            "pending_session": pending.model_dump() if pending else None,
            "orders": user_orders,
        }

    def step_next(self) -> AnalyzeResponse | None:
        if self.cursor >= len(self.demo_comments):
            return None
        row = self.demo_comments[self.cursor]
        self.cursor += 1
        return self.analyze_comment(
            comment_id=row["comment_id"],
            user_id=row["user_id"],
            content=row["content"],
            timestamp=row.get("timestamp"),
        )

    def run_remaining(self) -> list[AnalyzeResponse]:
        results: list[AnalyzeResponse] = []
        while self.cursor < len(self.demo_comments):
            res = self.step_next()
            if res is not None:
                results.append(res)
        return results

    def _require_draft_order(self, order_id: str) -> OrderRecord:
        order = self.orders_by_id.get(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order '{order_id}' not found")
        if order.status != "DRAFT":
            raise OrderStateConflictError(
                f"Order '{order_id}' has status '{order.status}' and cannot be modified; only DRAFT orders can be modified."
            )
        return order

    def edit_order(
        self,
        order_id: str,
        items: list[OrderItem] | None = None,
        sdt: str | None = None,
        dia_chi: str | None = None,
    ) -> OrderRecord:
        order = self._require_draft_order(order_id)

        if items is not None:
            if len(items) == 0:
                raise OrderValidationError("items must contain at least 1 item")
            resolved_items: list[OrderItem] = []
            for it in items:
                if it.so_luong <= 0:
                    raise OrderValidationError("so_luong must be >= 1")
                resolved_items.append(self._resolve_item(it, explicit_ma=it.ma))
            order.items = resolved_items

        if sdt is not None:
            cleaned_sdt = _normalize_phone(sdt)
            if not cleaned_sdt:
                raise OrderValidationError("sdt cannot be empty")
            if not _is_valid_vn_phone(cleaned_sdt):
                raise OrderValidationError("Số điện thoại không hợp lệ (cần 10–11 chữ số bắt đầu bằng 0)")
            order.sdt = cleaned_sdt

        if dia_chi is not None:
            cleaned_dc = to_nfc(dia_chi).strip()
            if not cleaned_dc:
                raise OrderValidationError("dia_chi cannot be empty")
            order.dia_chi = cleaned_dc

        now = _utc_now_iso()
        order.updated_at = now
        order.history.append(
            OrderHistoryEntry(
                timestamp=now,
                action="SELLER_EDIT",
                comment_id=None,
                detail="Người bán chỉnh sửa thông tin đơn DRAFT",
            )
        )
        self._sync_order_metrics(order)
        self._record_customer_contact(order.user_id, order.sdt, order.dia_chi)
        self._refresh_duplicate_flags_for_user(order.user_id)
        return order

    def edit_pending_session(
        self,
        user_id: str,
        items: list[OrderItem] | None = None,
        sdt: str | None = None,
        dia_chi: str | None = None,
        promote_if_complete: bool = True,
    ) -> tuple[str, PendingSession | None, OrderRecord | None]:
        if user_id not in self.pending_sessions:
            raise OrderNotFoundError(f"Pending session for user '{user_id}' not found")
        sess = self.pending_sessions[user_id]

        new_items = sess.items
        if items is not None:
            if len(items) == 0:
                raise OrderValidationError("items must contain at least 1 item")
            resolved: list[OrderItem] = []
            for it in items:
                if it.so_luong <= 0:
                    raise OrderValidationError("so_luong must be >= 1")
                resolved.append(self._resolve_item(it, explicit_ma=it.ma))
            new_items = resolved

        new_sdt = sess.sdt
        if sdt is not None:
            cleaned_sdt = _normalize_phone(sdt)
            if cleaned_sdt:
                if not _is_valid_vn_phone(cleaned_sdt):
                    raise OrderValidationError("Số điện thoại không hợp lệ (cần 10–11 chữ số bắt đầu bằng 0)")
                new_sdt = cleaned_sdt
            else:
                new_sdt = None

        new_dc = sess.dia_chi
        if dia_chi is not None:
            cleaned_dc = to_nfc(dia_chi).strip()
            new_dc = cleaned_dc if cleaned_dc else None

        self._record_customer_contact(user_id, new_sdt, new_dc)
        thieu = _compute_thieu(new_items, new_sdt, new_dc)

        if not thieu and promote_if_complete:
            self.pending_sessions.pop(user_id, None)
            last_cid = sess.source_comment_ids[-1] if sess.source_comment_ids else "seller"
            order, _ = self._create_draft_order(
                user_id=user_id,
                items=new_items,
                sdt=new_sdt,
                dia_chi=new_dc,
                source_comment_ids=sess.source_comment_ids,
                detail="Người bán bổ sung thông tin và chuyển phiên chờ thành đơn DRAFT",
                comment_id=last_cid,
            )
            return "PROMOTED", None, order

        question = _build_suggested_question(thieu, new_items)
        _, _, _, _, cat_warns, stock_warns = self._compute_items_diagnostics(new_items)
        updated_sess = PendingSession(
            user_id=user_id,
            user_name=sess.user_name or self.resolve_user_name(user_id),
            items=new_items,
            sdt=new_sdt,
            dia_chi=new_dc,
            thieu=thieu,
            suggested_question=question,
            source_comment_ids=sess.source_comment_ids,
            source_comments=self._build_source_comments(sess.source_comment_ids),
            catalog_warnings=cat_warns,
            stock_warnings=stock_warns,
            updated_at=_utc_now_iso(),
        )
        self.pending_sessions[user_id] = updated_sess
        return "UPDATED", updated_sess, None

    def cancel_pending_session(self, user_id: str) -> dict:
        if user_id not in self.pending_sessions:
            raise OrderNotFoundError(f"Pending session for user '{user_id}' not found")
        self.pending_sessions.pop(user_id)
        return {"status": "cancelled", "user_id": user_id}

    def confirm_order(self, order_id: str) -> OrderRecord:
        order = self._require_draft_order(order_id)
        # Validate and deduct stock for all uniquely matched SKUs
        qty_by_ma: dict[str, int] = {}
        for it in order.items:
            if it.ma:
                qty_by_ma[it.ma] = qty_by_ma.get(it.ma, 0) + it.so_luong

        for ma, req_qty in qty_by_ma.items():
            avail = self.stock_by_ma.get(ma)
            if avail is not None and req_qty > avail:
                raise OrderStateConflictError(
                    f"Không đủ tồn kho cho mã {ma}: đặt {req_qty}, trong kho chỉ còn {avail}."
                )

        deducted_notes: list[str] = []
        for ma, req_qty in qty_by_ma.items():
            if ma in self.stock_by_ma:
                self.stock_by_ma[ma] -= req_qty
                deducted_notes.append(f"{ma} (-{req_qty}, còn {self.stock_by_ma[ma]})")

        now = _utc_now_iso()
        order.status = "CONFIRMED"
        order.updated_at = now
        stock_note = f" | Trừ kho: {', '.join(deducted_notes)}" if deducted_notes else ""
        order.history.append(
            OrderHistoryEntry(
                timestamp=now,
                action="SELLER_CONFIRM",
                comment_id=None,
                detail=f"Người bán xác nhận chốt đơn (DRAFT -> CONFIRMED){stock_note}",
            )
        )
        self._sync_order_metrics(order)
        self._refresh_all_draft_and_pending_metrics()
        return order

    def cancel_order(self, order_id: str) -> OrderRecord:
        order = self._require_draft_order(order_id)
        now = _utc_now_iso()
        order.status = "CANCELLED"
        order.updated_at = now
        order.history.append(
            OrderHistoryEntry(
                timestamp=now,
                action="SELLER_CANCEL",
                comment_id=None,
                detail="Người bán hủy đơn DRAFT (DRAFT -> CANCELLED)",
            )
        )
        self._refresh_duplicate_flags_for_user(order.user_id)
        return order
