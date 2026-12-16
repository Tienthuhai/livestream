from __future__ import annotations

import json
from pathlib import Path

from app.nlp.intent import IntentClassifier
from app.nlp.ner import CRFNERModel
from app.nlp.normalizer import normalize_comment
from app.nlp.segmenter import segment_and_pos_tag

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TRAIN_PATH = PROJECT_ROOT / "data" / "train.jsonl"
ARTIFACTS_DIR = PROJECT_ROOT / "artifacts"


def load_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def train_all(
    train_path: Path = TRAIN_PATH,
    artifacts_dir: Path = ARTIFACTS_DIR,
) -> dict[str, str]:
    records = load_jsonl(train_path)
    texts = [r["text"] for r in records]
    intents = [r["intent"] for r in records]

    print(f"Loaded {len(records)} training records from {train_path}")

    # 1. Train Intent Classifier
    intent_clf = IntentClassifier().fit(texts, intents)
    intent_path = artifacts_dir / "intent_model.joblib"
    intent_clf.save(intent_path)
    print(f"Saved intent classifier -> {intent_path}")

    # 2. Prepare tokenized + POS-tagged corpus for NER CRF models
    tokenized_samples = []
    for r in records:
        norm = normalize_comment(r["text"])
        _, pos_tags, mb, mi = segment_and_pos_tag(norm.tokens)
        tokenized_samples.append((norm.tokens, pos_tags, mb, mi, r["entities"]))

    # 3. Train NER CRF without POS features
    ner_nopos = CRFNERModel(use_pos_features=False).fit(tokenized_samples)
    ner_nopos_path = artifacts_dir / "ner_crf_nopos.joblib"
    ner_nopos.save(ner_nopos_path)
    print(f"Saved NER CRF (no POS) -> {ner_nopos_path}")

    # 4. Train NER CRF with POS features
    ner_pos = CRFNERModel(use_pos_features=True).fit(tokenized_samples)
    ner_pos_path = artifacts_dir / "ner_crf_pos.joblib"
    ner_pos.save(ner_pos_path)
    print(f"Saved NER CRF (with POS) -> {ner_pos_path}")

    return {
        "intent_model": str(intent_path),
        "ner_crf_nopos": str(ner_nopos_path),
        "ner_crf_pos": str(ner_pos_path),
    }


if __name__ == "__main__":
    train_all()
