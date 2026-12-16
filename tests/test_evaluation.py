import csv
import json
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = ROOT / "artifacts"
REPORTS_DIR = ROOT / "reports"
DATA_DIR = ROOT / "data"

SPEC_KEYS = {"comment_id", "user_id", "intent", "entities", "items", "sdt", "dia_chi", "thieu"}
HARD_CATEGORIES = {
    "inquiry",
    "negation_edit",
    "diacritic_less",
    "multi_product",
    "ambiguous_number",
}


def test_artifacts_exist():
    for fname in ("intent_model.joblib", "ner_crf_pos.joblib", "ner_crf_nopos.joblib"):
        p = ARTIFACTS_DIR / fname
        assert p.exists() and p.stat().st_size > 0, f"Missing artifact: {p}"


def test_evaluation_report_integrity():
    json_path = REPORTS_DIR / "evaluation_report.json"
    md_path = REPORTS_DIR / "evaluation_report.md"
    assert json_path.exists()
    assert md_path.exists()

    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["dataset"]["test_samples"] >= 120

    intent_cls = report["intent_classification"]
    assert intent_cls["macro_f1"] >= 0.75
    assert set(intent_cls["per_class"].keys()) == {"DAT_HANG", "SUA_DON", "HUY_DON", "HOI_THONG_TIN", "KHAC"}

    ablation = report["ablation"]
    assert set(ablation.keys()) == {"no_pos", "with_pos", "hybrid_with_pos"}
    for cfg in ("no_pos", "with_pos", "hybrid_with_pos"):
        assert 0.0 <= ablation[cfg]["span_ner_f1"] <= 1.0
        assert 0.0 <= ablation[cfg]["exact_order_match_rate"] <= 1.0

    # Verify POS + hybrid outperform or match no_pos baseline on end-to-end exact match
    assert ablation["with_pos"]["exact_order_match_rate"] >= ablation["no_pos"]["exact_order_match_rate"]
    assert ablation["hybrid_with_pos"]["exact_order_match_rate"] >= ablation["no_pos"]["exact_order_match_rate"]
    assert ablation["hybrid_with_pos"]["span_ner_f1"] >= ablation["no_pos"]["span_ner_f1"]

    breakdown = report["category_breakdown"]
    for cat in HARD_CATEGORIES | {"standard"}:
        assert cat in breakdown
        assert breakdown[cat]["count"] >= 18

    iaa = report["iaa"]
    assert iaa["num_samples"] == 50
    assert iaa["intent_cohens_kappa"] >= 0.80
    assert iaa["entity_span_f1"] >= 0.85


def test_predictions_demo_strict_schema():
    demo_json = REPORTS_DIR / "predictions_demo.json"
    assert demo_json.exists()
    preds = json.loads(demo_json.read_text(encoding="utf-8"))

    with (DATA_DIR / "comments_demo.csv").open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(preds) == len(rows) == 50
    for pred, row in zip(preds, rows):
        assert set(pred.keys()) == SPEC_KEYS
        assert pred["comment_id"] == row["comment_id"]
        assert pred["user_id"] == row["user_id"]
        raw_nfc = unicodedata.normalize("NFC", row["content"])
        prev_end = 0
        for ent in pred["entities"]:
            assert set(ent.keys()) == {"nhan", "text", "start", "end"}
            assert ent["start"] >= prev_end
            assert raw_nfc[ent["start"] : ent["end"]] == ent["text"]
            prev_end = ent["end"]

    # Check c001 specifically
    c001 = preds[0]
    assert c001["comment_id"] == "c001"
    assert c001["intent"] == "DAT_HANG"
    assert c001["sdt"] == "0900000000"
    assert c001["dia_chi"] == "Quận 7"
    assert c001["thieu"] == ["items[1].mau", "dia_chi_chi_tiet"]
    assert c001["items"] == [
        {"san_pham": "áo thun", "ma": None, "mau": "đen", "size": "M", "so_luong": 2},
        {"san_pham": "quần jean", "ma": None, "mau": None, "size": "L", "so_luong": 1},
    ]
