from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterator

from app.nlp.catalog import CatalogMatcher
from app.nlp.intent import IntentClassifier
from app.nlp.linker import link_entities_to_order
from app.nlp.ner import CRFNERModel
from app.nlp.normalizer import normalize_comment, strip_accents
from app.nlp.segmenter import segment_and_pos_tag
from app.schemas import (
    AnalyzeResponse,
    OrderAction,
    PipelineMetadata,
    PipelinePrediction,
    PipelineResult,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CATALOG_PATH = PROJECT_ROOT / "data" / "catalog.csv"
DEFAULT_INTENT_PATH = PROJECT_ROOT / "artifacts" / "intent_model.joblib"
DEFAULT_NER_POS_PATH = PROJECT_ROOT / "artifacts" / "ner_crf_pos.joblib"
DEFAULT_NER_NOPOS_PATH = PROJECT_ROOT / "artifacts" / "ner_crf_nopos.joblib"


INQUIRY_GUARD_RE = re.compile(
    r"\?|\b(bao nhieu|may ngay|may hom|chat|vai|gia|hoi|tu van|co gian|nhan|giat|phai mau|khong|chua)\b"
)
CANCEL_EDIT_GUARD_RE = re.compile(r"\b(huy|xoa|doi|sua|thay|chuyen|nham|bo don|khoan)\b")
CHAT_GUARD_RE = re.compile(r"\b(hello|chao|xinh|dep|lag|chuc|cam on|tuong tac|view|nhan duoc|nghin don)\b")
ORDER_VERB_RE = re.compile(r"\b(chot|dat|lay|mua|len don|bo gio|giu cho|giu giup|de cho)\b")


def _reconcile_terse_order_intent(
    intent: str,
    intent_conf: float,
    normalized_text: str,
    entities: list,
) -> str:
    """Reconcile low-confidence KHAC predictions when NER detects clear terse purchase entities."""
    if intent != "KHAC" or intent_conf >= 0.78:
        return intent

    ascii_norm = strip_accents(normalized_text).lower()
    if INQUIRY_GUARD_RE.search(ascii_norm) or CANCEL_EDIT_GUARD_RE.search(ascii_norm) or CHAT_GUARD_RE.search(ascii_norm):
        return intent

    labels = {e.nhan for e in entities}
    has_product = "SP" in labels or "MA" in labels
    has_order_slot = bool(labels & {"SL", "SIZE", "SDT", "DIA_CHI"}) or ("SP" in labels and "MAU" in labels)
    has_order_verb = bool(ORDER_VERB_RE.search(ascii_norm))
    has_item_attr = bool(labels & {"SL", "SIZE", "MAU", "SP", "MA"})
    if (has_product and has_order_slot) or (has_order_verb and has_item_attr):
        return "DAT_HANG"
    return intent


class OrderExtractionPipeline:
    def __init__(
        self,
        catalog_path: str | Path = DEFAULT_CATALOG_PATH,
        intent_model_path: str | Path = DEFAULT_INTENT_PATH,
        ner_model_path: str | Path = DEFAULT_NER_POS_PATH,
        use_pos_linking: bool = True,
        use_post_fusion: bool = True,
        catalog: CatalogMatcher | None = None,
        intent_classifier: IntentClassifier | None = None,
        ner_model: CRFNERModel | None = None,
    ):
        self.catalog = catalog if catalog is not None else CatalogMatcher(catalog_path)
        self.intent_classifier = (
            intent_classifier if intent_classifier is not None else IntentClassifier.load(intent_model_path)
        )
        self.ner_model = ner_model if ner_model is not None else CRFNERModel.load(ner_model_path)
        self.use_pos_linking = use_pos_linking
        self.use_post_fusion = use_post_fusion

    def process_comment(self, comment_id: str, user_id: str, text: str) -> PipelineResult:
        norm = normalize_comment(text)
        _, pos_tags, mwe_begin, mwe_inside = segment_and_pos_tag(norm.tokens)
        intent, intent_conf = self.intent_classifier.predict(norm.normalized_text)

        # NER runs unconditionally on every comment regardless of predicted intent
        entities = self.ner_model.predict(
            norm.raw_nfc,
            norm.tokens,
            pos_tags,
            mwe_begin,
            mwe_inside,
            use_post_fusion=self.use_post_fusion,
        )

        intent = _reconcile_terse_order_intent(intent, intent_conf, norm.normalized_text, entities)

        linked = link_entities_to_order(
            norm_comment=norm,
            pos_tags=pos_tags,
            intent=intent,
            entities=entities,
            catalog=self.catalog,
            use_pos_linking=self.use_pos_linking,
        )

        order_action: OrderAction
        if intent in {"HOI_THONG_TIN", "KHAC"}:
            order_action = "NO_ORDER"
        elif intent == "HUY_DON":
            order_action = "NO_DRAFT_TO_CANCEL"
        elif intent == "SUA_DON":
            order_action = "NO_DRAFT_TO_MODIFY"
        else:
            order_action = "DRAFT_CREATED" if not linked.thieu else "NEEDS_INFO"

        prediction = PipelinePrediction(
            comment_id=comment_id,
            user_id=user_id,
            intent=intent,  # type: ignore[arg-type]
            entities=entities,
            items=linked.items,
            sdt=linked.sdt,
            dia_chi=linked.dia_chi,
            thieu=linked.thieu,
        )
        metadata = PipelineMetadata(
            raw_text=norm.raw_nfc,
            normalized_text=norm.normalized_text,
            intent_confidence=round(intent_conf, 4),
            suggested_question=linked.suggested_question,
            order_action=order_action,
            draft_order_id=None,
            warning=None,
        )
        return AnalyzeResponse(prediction=prediction, metadata=metadata)

    def stream_csv(self, csv_path: str | Path) -> Iterator[PipelineResult]:
        with Path(csv_path).open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                yield self.process_comment(
                    comment_id=row["comment_id"],
                    user_id=row["user_id"],
                    text=row["content"],
                )
