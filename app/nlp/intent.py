from __future__ import annotations

import re
from pathlib import Path
import joblib
import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import FeatureUnion, Pipeline

from app.nlp.normalizer import normalize_comment, strip_accents

INTENT_CLASSES = ("DAT_HANG", "SUA_DON", "HUY_DON", "HOI_THONG_TIN", "KHAC")


class AccentStripTransformer(BaseEstimator, TransformerMixin):
    def fit(self, X, y=None):
        return self

    def transform(self, X):
        return [strip_accents(str(x)).lower() for x in X]


class LowercaseNFCTransformer(BaseEstimator, TransformerMixin):
    def fit(self, X, y=None):
        return self

    def transform(self, X):
        return [str(x).lower() for x in X]


class IntentCueFeatures(BaseEstimator, TransformerMixin):
    """Domain-general Vietnamese linguistic cues for livestream intent disambiguation."""

    def fit(self, X, y=None):
        return self

    def transform(self, X):
        rows = []
        for x in X:
            s = strip_accents(str(x)).lower()
            has_qmark = float("?" in s)
            has_wh = float(bool(re.search(r"\b(bao nhieu|may ngay|may hom|chat gi|vai gi|gia sao|the nao|o dau|khi nao|bao lau|co giãn|co gian)\b", s)))
            has_yn_q = float(bool(re.search(r"\b(khong|chua|vay|nhi|ha)\s*\?*$", s)) and (has_qmark or bool(re.search(r"\b(con|co|duoc|ship)\b", s))))
            has_cancel = float(bool(re.search(r"\b(huy|xoa)\s*(giup|gium|cho)?\s*(don|em|minh|chi|c|e)?\b", s)) or bool(re.search(r"\bbo\s+don\b", s)))
            has_edit = float(bool(re.search(r"\b(doi|sua|thay|chuyen|nham|cap nhat|khoan|tru|thoi dung|khong lay .* nua|khong chot .* nua|bo mau|bo size|tu .* sang)\b", s)))
            has_replace_marker = float(bool(re.search(r"\b(sang|qua|thay bang|giu)\b", s)))
            has_order = float(bool(re.search(r"\b(chot|dat|lay|mua|len don|bo gio|goi|gui|giu cho|giu giup|de cho)\b", s)))
            has_phone_or_addr = float(bool(re.search(r"\b0\d{8,10}\b", s)) or bool(re.search(r"\b(quan|phuong|duong|ship|giao)\b", s)))
            has_product = float(bool(re.search(r"\b(ao|quan|vay|dam|tui|giay|mu|set)\b", s)) or bool(re.search(r"\b[a-z]{1,3}\d{2,4}\b", s)))
            has_attr = float(
                bool(re.search(r"\b(size|sz|co|s|m|l|xl|xxl|freesize|den|trang|vang|hong|nau|xam|reu|kem|be|xanh)\b", s))
                or bool(re.search(r"\b(\d+|mot|hai|ba|bon|nam)\s*(cai|chiec|doi|bo)\b", s))
            )
            has_terse_order = float((has_product or has_order) and has_attr and not has_qmark and not has_wh and not has_yn_q and not has_cancel and not has_edit)
            has_chat = float(bool(re.search(r"\b(hello|chao|xinh|dep|lag|chuc|cam on|tuong tac|view|nhan duoc|nghin don|dong khach)\b", s)))
            rows.append([
                has_qmark,
                has_wh,
                has_yn_q,
                has_cancel,
                has_edit,
                has_replace_marker,
                has_order,
                has_phone_or_addr,
                has_terse_order,
                has_chat,
            ])
        return np.asarray(rows, dtype=float)


def build_intent_pipeline() -> Pipeline:
    word_norm = Pipeline(
        [
            ("prep", LowercaseNFCTransformer()),
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)),
        ]
    )
    word_ascii = Pipeline(
        [
            ("prep", AccentStripTransformer()),
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)),
        ]
    )
    char_ascii = Pipeline(
        [
            ("prep", AccentStripTransformer()),
            ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, min_df=2)),
        ]
    )
    features = FeatureUnion(
        [
            ("word_norm", word_norm),
            ("word_ascii", word_ascii),
            ("char_ascii", char_ascii),
            ("cues", IntentCueFeatures()),
        ]
    )
    return Pipeline(
        [
            ("features", features),
            ("clf", LogisticRegression(class_weight="balanced", max_iter=1000, random_state=42)),
        ]
    )


class IntentClassifier:
    def __init__(self, model: Pipeline | None = None):
        self.model: Pipeline = model if model is not None else build_intent_pipeline()

    def fit(self, texts: list[str], labels: list[str]) -> "IntentClassifier":
        normalized = [normalize_comment(t).normalized_text for t in texts]
        self.model.fit(normalized, labels)
        return self

    def predict(self, normalized_text: str) -> tuple[str, float]:
        probs = self.model.predict_proba([normalized_text])[0]
        classes = self.model.classes_
        best_idx = int(probs.argmax())
        return str(classes[best_idx]), float(probs[best_idx])

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self.model, p)

    @classmethod
    def load(cls, path: str | Path) -> "IntentClassifier":
        model = joblib.load(path)
        return cls(model=model)
