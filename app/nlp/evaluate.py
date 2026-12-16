from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from sklearn.metrics import classification_report, cohen_kappa_score, f1_score

from app.nlp.catalog import CatalogMatcher
from app.nlp.intent import INTENT_CLASSES, IntentClassifier
from app.nlp.ner import CRFNERModel, ENTITY_LABELS
from app.nlp.normalizer import to_nfc
from app.nlp.pipeline import OrderExtractionPipeline

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
ARTIFACTS_DIR = PROJECT_ROOT / "artifacts"
REPORTS_DIR = PROJECT_ROOT / "reports"

HARD_CATEGORIES = [
    "inquiry",
    "negation_edit",
    "diacritic_less",
    "multi_product",
    "ambiguous_number",
]
ALL_CATEGORIES = ["standard"] + HARD_CATEGORIES


def load_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _canon_str(val: str | None) -> str | None:
    if val is None:
        return None
    s = re.sub(r"\s+", " ", to_nfc(val).lower()).strip()
    return s if s else None


def _canon_sdt(val: str | None) -> str | None:
    if val is None:
        return None
    d = re.sub(r"\D", "", val)
    return d if d else None


def _canon_items(items: list[dict]) -> list[tuple]:
    out = []
    for it in items:
        out.append(
            (
                _canon_str(it.get("san_pham")),
                _canon_str(it.get("mau")),
                _canon_str(it.get("size")),
                int(it.get("so_luong", 1)),
            )
        )
    return out


def exact_order_match(pred_dict: dict, gold_record: dict) -> bool:
    if pred_dict["intent"] != gold_record["intent"]:
        return False
    if _canon_sdt(pred_dict["sdt"]) != _canon_sdt(gold_record["expected_sdt"]):
        return False
    if _canon_str(pred_dict["dia_chi"]) != _canon_str(gold_record["expected_dia_chi"]):
        return False
    if _canon_items(pred_dict["items"]) != _canon_items(gold_record["expected_items"]):
        return False
    return True


def compute_span_metrics(
    pred_spans_list: list[list[dict]],
    gold_spans_list: list[list[dict]],
) -> dict:
    tp_total = 0
    pred_total = 0
    gold_total = 0
    per_label = {lbl: {"tp": 0, "pred": 0, "gold": 0} for lbl in ENTITY_LABELS}

    for preds, golds in zip(pred_spans_list, gold_spans_list):
        p_set = {(e["start"], e["end"], e["nhan"]) for e in preds}
        g_set = {(e["start"], e["end"], e["nhan"]) for e in golds}

        tp_total += len(p_set & g_set)
        pred_total += len(p_set)
        gold_total += len(g_set)

        for _, _, lbl in p_set:
            if lbl in per_label:
                per_label[lbl]["pred"] += 1
        for _, _, lbl in g_set:
            if lbl in per_label:
                per_label[lbl]["gold"] += 1
        for _, _, lbl in (p_set & g_set):
            if lbl in per_label:
                per_label[lbl]["tp"] += 1

    def _prf(tp: int, p: int, g: int) -> dict[str, float]:
        prec = tp / p if p > 0 else 0.0
        rec = tp / g if g > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        return {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "support": g,
        }

    overall = _prf(tp_total, pred_total, gold_total)
    by_label = {lbl: _prf(c["tp"], c["pred"], c["gold"]) for lbl, c in per_label.items()}
    return {"overall": overall, "per_label": by_label}


def evaluate_iaa(iaa_records: list[dict]) -> dict:
    intents_a = [r["annotator_a"]["intent"] for r in iaa_records]
    intents_b = [r["annotator_b"]["intent"] for r in iaa_records]
    agree = sum(1 for a, b in zip(intents_a, intents_b) if a == b)
    pct_agree = agree / len(iaa_records) if iaa_records else 0.0
    kappa = float(cohen_kappa_score(intents_a, intents_b))

    ents_a = [r["annotator_a"]["entities"] for r in iaa_records]
    ents_b = [r["annotator_b"]["entities"] for r in iaa_records]
    span_stats = compute_span_metrics(ents_a, ents_b)
    return {
        "num_samples": len(iaa_records),
        "methodology": "simulated_dual_pass_consistency_check",
        "intent_agreement": round(pct_agree, 4),
        "intent_cohens_kappa": round(kappa, 4),
        "entity_span_f1": span_stats["overall"]["f1"],
        "entity_span_precision": span_stats["overall"]["precision"],
        "entity_span_recall": span_stats["overall"]["recall"],
    }


def run_evaluation(
    data_dir: Path = DATA_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
    reports_dir: Path = REPORTS_DIR,
) -> dict:
    reports_dir.mkdir(parents=True, exist_ok=True)
    test_records = load_jsonl(data_dir / "test.jsonl")
    iaa_records = load_jsonl(data_dir / "iaa_50.jsonl")

    catalog = CatalogMatcher(data_dir / "catalog.csv")
    intent_clf = IntentClassifier.load(artifacts_dir / "intent_model.joblib")
    ner_nopos = CRFNERModel.load(artifacts_dir / "ner_crf_nopos.joblib")
    ner_pos = CRFNERModel.load(artifacts_dir / "ner_crf_pos.joblib")

    configs = {
        "no_pos": OrderExtractionPipeline(
            catalog=catalog,
            intent_classifier=intent_clf,
            ner_model=ner_nopos,
            use_pos_linking=False,
            use_post_fusion=False,
        ),
        "with_pos": OrderExtractionPipeline(
            catalog=catalog,
            intent_classifier=intent_clf,
            ner_model=ner_pos,
            use_pos_linking=True,
            use_post_fusion=False,
        ),
        "hybrid_with_pos": OrderExtractionPipeline(
            catalog=catalog,
            intent_classifier=intent_clf,
            ner_model=ner_pos,
            use_pos_linking=True,
            use_post_fusion=True,
        ),
    }

    gold_intents = [r["intent"] for r in test_records]
    gold_entities = [r["entities"] for r in test_records]

    ablation_results: dict[str, dict] = {}
    predictions_by_cfg: dict[str, list[dict]] = {}

    for cfg_name, pipe in configs.items():
        preds = [pipe.process_comment(r["comment_id"], r["user_id"], r["text"]).prediction.to_spec_dict() for r in test_records]
        predictions_by_cfg[cfg_name] = preds

        pred_entities = [p["entities"] for p in preds]
        span_metrics = compute_span_metrics(pred_entities, gold_entities)
        exact_matches = [exact_order_match(p, g) for p, g in zip(preds, test_records)]
        exact_rate = sum(exact_matches) / len(test_records)

        # Also check SKU `ma` exactness rate across items
        ma_correct = 0
        ma_total = 0
        for p, g in zip(preds, test_records):
            if p["intent"] == g["intent"] and len(p["items"]) == len(g["expected_items"]):
                for pi, gi in zip(p["items"], g["expected_items"]):
                    ma_total += 1
                    if pi["ma"] == gi["ma"]:
                        ma_correct += 1

        ablation_results[cfg_name] = {
            "span_ner_precision": span_metrics["overall"]["precision"],
            "span_ner_recall": span_metrics["overall"]["recall"],
            "span_ner_f1": span_metrics["overall"]["f1"],
            "per_entity_label": span_metrics["per_label"],
            "exact_order_match_rate": round(exact_rate, 4),
            "exact_order_matches": sum(exact_matches),
            "total_samples": len(test_records),
            "catalog_ma_accuracy_on_aligned_items": round(ma_correct / ma_total, 4) if ma_total > 0 else 0.0,
        }

    # Intent metrics (shared across all 3 configs)
    hybrid_preds = predictions_by_cfg["hybrid_with_pos"]
    pred_intents = [p["intent"] for p in hybrid_preds]
    intent_macro_f1 = float(f1_score(gold_intents, pred_intents, labels=list(INTENT_CLASSES), average="macro"))
    intent_acc = sum(1 for g, p in zip(gold_intents, pred_intents) if g == p) / len(test_records)
    intent_report = classification_report(
        gold_intents,
        pred_intents,
        labels=list(INTENT_CLASSES),
        output_dict=True,
        zero_division=0,
    )

    # Per-category breakdown & error analysis
    by_category: dict[str, dict] = {}
    error_examples: dict[str, list[dict]] = defaultdict(list)

    for cat in ALL_CATEGORIES:
        idxs = [i for i, r in enumerate(test_records) if r["category"] == cat]
        if not idxs:
            continue
        cat_gold_intents = [gold_intents[i] for i in idxs]
        cat_pred_intents = [pred_intents[i] for i in idxs]
        cat_intent_acc = sum(1 for g, p in zip(cat_gold_intents, cat_pred_intents) if g == p) / len(idxs)

        cat_entry: dict[str, object] = {
            "count": len(idxs),
            "intent_accuracy": round(cat_intent_acc, 4),
        }
        for cfg_name in ("no_pos", "with_pos", "hybrid_with_pos"):
            cfg_preds = [predictions_by_cfg[cfg_name][i] for i in idxs]
            cfg_golds = [test_records[i] for i in idxs]
            sp = compute_span_metrics([p["entities"] for p in cfg_preds], [g["entities"] for g in cfg_golds])
            em = sum(1 for p, g in zip(cfg_preds, cfg_golds) if exact_order_match(p, g)) / len(idxs)
            cat_entry[cfg_name] = {
                "span_ner_f1": sp["overall"]["f1"],
                "exact_order_match_rate": round(em, 4),
            }

        # Collect up to 3 representative errors (or challenging samples if 0 errors)
        for i in idxs:
            p = hybrid_preds[i]
            g = test_records[i]
            if not exact_order_match(p, g) and len(error_examples[cat]) < 3:
                error_examples[cat].append(
                    {
                        "comment_id": g["comment_id"],
                        "text": g["text"],
                        "gold_intent": g["intent"],
                        "pred_intent": p["intent"],
                        "gold_items": g["expected_items"],
                        "pred_items": p["items"],
                        "gold_sdt": g["expected_sdt"],
                        "pred_sdt": p["sdt"],
                        "gold_dia_chi": g["expected_dia_chi"],
                        "pred_dia_chi": p["dia_chi"],
                    }
                )
        by_category[cat] = cat_entry

    # IAA metrics
    iaa_metrics = evaluate_iaa(iaa_records)

    # Generate predictions_demo.json using hybrid_with_pos
    demo_pipe = configs["hybrid_with_pos"]
    demo_preds = [res.prediction.to_spec_dict() for res in demo_pipe.stream_csv(data_dir / "comments_demo.csv")]
    demo_out_path = reports_dir / "predictions_demo.json"
    with demo_out_path.open("w", encoding="utf-8") as f:
        json.dump(demo_preds, f, ensure_ascii=False, indent=2)

    report = {
        "dataset": {
            "test_samples": len(test_records),
            "category_counts": dict(Counter(r["category"] for r in test_records)),
            "intent_counts": dict(Counter(r["intent"] for r in test_records)),
        },
        "intent_classification": {
            "accuracy": round(intent_acc, 4),
            "macro_f1": round(intent_macro_f1, 4),
            "per_class": {
                lbl: {
                    "precision": round(intent_report[lbl]["precision"], 4),
                    "recall": round(intent_report[lbl]["recall"], 4),
                    "f1": round(intent_report[lbl]["f1-score"], 4),
                    "support": int(intent_report[lbl]["support"]),
                }
                for lbl in INTENT_CLASSES
            },
        },
        "ablation": ablation_results,
        "pos_ablation_delta": {
            "pure_crf_ner_f1_gain": round(
                ablation_results["with_pos"]["span_ner_f1"] - ablation_results["no_pos"]["span_ner_f1"], 4
            ),
            "pure_crf_e2e_gain": round(
                ablation_results["with_pos"]["exact_order_match_rate"]
                - ablation_results["no_pos"]["exact_order_match_rate"],
                4,
            ),
            "hybrid_ner_f1_gain_over_nopos": round(
                ablation_results["hybrid_with_pos"]["span_ner_f1"] - ablation_results["no_pos"]["span_ner_f1"], 4
            ),
            "hybrid_e2e_gain_over_nopos": round(
                ablation_results["hybrid_with_pos"]["exact_order_match_rate"]
                - ablation_results["no_pos"]["exact_order_match_rate"],
                4,
            ),
        },
        "category_breakdown": by_category,
        "error_analysis": dict(error_examples),
        "iaa": iaa_metrics,
    }

    json_path = reports_dir / "evaluation_report.json"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    md_path = reports_dir / "evaluation_report.md"
    with md_path.open("w", encoding="utf-8") as f:
        f.write(_render_markdown_report(report))

    return report


def _render_markdown_report(report: dict) -> str:
    lines: list[str] = [
        "# Evaluation & POS Ablation Report",
        "",
        f"- **Held-out Test Set**: `{report['dataset']['test_samples']}` comments (`data/test.jsonl`, strictly excluded from training and lexicon design)",
        f"- **Intent Accuracy**: `{report['intent_classification']['accuracy']:.4f}`",
        f"- **Intent Macro-F1**: `{report['intent_classification']['macro_f1']:.4f}`",
        "",
        "## 1. Intent Classification (Per-Class)",
        "",
        "| Intent | Precision | Recall | F1 | Support |",
        "|---|---:|---:|---:|---:|",
    ]
    for lbl in INTENT_CLASSES:
        m = report["intent_classification"]["per_class"][lbl]
        lines.append(f"| `{lbl}` | {m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} | {m['support']} |")

    lines.extend(
        [
            "",
            "## 2. POS Feature & Linking Ablation (NER + End-to-End)",
            "",
            "| Configuration | Span NER Precision | Span NER Recall | Span NER F1 | Exact Order Match Rate | Matches / Total |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for cfg in ("no_pos", "with_pos", "hybrid_with_pos"):
        a = report["ablation"][cfg]
        lines.append(
            f"| `{cfg}` | {a['span_ner_precision']:.4f} | {a['span_ner_recall']:.4f} | "
            f"{a['span_ner_f1']:.4f} | {a['exact_order_match_rate']:.4f} | "
            f"{a['exact_order_matches']} / {a['total_samples']} |"
        )

    delta = report["pos_ablation_delta"]
    lines.extend(
        [
            "",
            f"- **Pure POS gain (`with_pos` - `no_pos`)**: NER F1 `{delta['pure_crf_ner_f1_gain']:+.4f}`, End-to-End Exact Match `{delta['pure_crf_e2e_gain']:+.4f}`",
            f"- **Hybrid POS gain (`hybrid_with_pos` - `no_pos`)**: NER F1 `{delta['hybrid_ner_f1_gain_over_nopos']:+.4f}`, End-to-End Exact Match `{delta['hybrid_e2e_gain_over_nopos']:+.4f}`",
            "",
            "## 3. Difficult-Case Category Breakdown",
            "",
            "| Category | Count | Intent Acc | `no_pos` NER F1 | `with_pos` NER F1 | `hybrid_with_pos` NER F1 | `no_pos` E2E | `with_pos` E2E | `hybrid_with_pos` E2E |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for cat in ALL_CATEGORIES:
        if cat not in report["category_breakdown"]:
            continue
        c = report["category_breakdown"][cat]
        lines.append(
            f"| `{cat}` | {c['count']} | {c['intent_accuracy']:.4f} | "
            f"{c['no_pos']['span_ner_f1']:.4f} | {c['with_pos']['span_ner_f1']:.4f} | {c['hybrid_with_pos']['span_ner_f1']:.4f} | "
            f"{c['no_pos']['exact_order_match_rate']:.4f} | {c['with_pos']['exact_order_match_rate']:.4f} | {c['hybrid_with_pos']['exact_order_match_rate']:.4f} |"
        )

    iaa = report["iaa"]
    lines.extend(
        [
            "",
            "## 4. Inter-Annotator Agreement (`data/iaa_50.jsonl`)",
            "",
            f"- **Methodology**: `{iaa['methodology']}` (dual-pass consistency check across {iaa['num_samples']} comments)",
            f"- **Intent Agreement**: `{iaa['intent_agreement']:.4f}` (Cohen's kappa = `{iaa['intent_cohens_kappa']:.4f}`)",
            f"- **Entity Span F1**: `{iaa['entity_span_f1']:.4f}` (P = `{iaa['entity_span_precision']:.4f}`, R = `{iaa['entity_span_recall']:.4f}`)",
            "",
            "## 5. Error Analysis on Difficult Categories",
            "",
        ]
    )
    for cat in HARD_CATEGORIES:
        errs = report["error_analysis"].get(cat, [])
        lines.append(f"### `{cat}`")
        if not errs:
            lines.append("- No end-to-end exact match errors observed in this category on `hybrid_with_pos`.")
        else:
            for e in errs:
                lines.append(
                    f"- **`{e['comment_id']}`**: `{e['text']}` | "
                    f"intent `{e['pred_intent']}` (gold `{e['gold_intent']}`) | "
                    f"items={e['pred_items']} (gold={e['gold_items']}) | "
                    f"dia_chi=`{e['pred_dia_chi']}` (gold=`{e['gold_dia_chi']}`)"
                )
        lines.append("")

    return "\n".join(lines)


if __name__ == "__main__":
    rep = run_evaluation()
    print(f"Intent Macro-F1: {rep['intent_classification']['macro_f1']:.4f}")
    for cfg in ("no_pos", "with_pos", "hybrid_with_pos"):
        a = rep["ablation"][cfg]
        print(
            f"  [{cfg}] Span NER F1={a['span_ner_f1']:.4f}, "
            f"Exact Order Match={a['exact_order_match_rate']:.4f} ({a['exact_order_matches']}/{a['total_samples']})"
        )
