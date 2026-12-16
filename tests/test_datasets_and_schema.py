import csv
import json
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

VALID_INTENTS = {"DAT_HANG", "SUA_DON", "HUY_DON", "HOI_THONG_TIN", "KHAC"}
VALID_ENTITY_LABELS = {"SP", "MA", "MAU", "SIZE", "SL", "SDT", "DIA_CHI"}
HARD_CATEGORIES = {
    "inquiry",
    "negation_edit",
    "diacritic_less",
    "multi_product",
    "ambiguous_number",
}
VALID_CATEGORIES = HARD_CATEGORIES | {"standard"}


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def strip_accents(text: str) -> str:
    text = nfc(text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def normalize_for_dedup(text: str) -> str:
    return re.sub(r"\s+", " ", strip_accents(text.lower())).strip()


def masked_template(text: str, entities: list[dict]) -> str:
    out = []
    cur = 0
    for ent in sorted(entities, key=lambda e: e["start"]):
        out.append(text[cur : ent["start"]])
        out.append(f"<{ent['nhan']}>")
        cur = ent["end"]
    out.append(text[cur:])
    return normalize_for_dedup("".join(out))


def load_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def verify_entities(text: str, entities: list[dict], context: str) -> None:
    text_nfc = nfc(text)
    assert text == text_nfc, f"{context}: text is not Unicode NFC normalized"
    prev_end = 0
    for ent in sorted(entities, key=lambda e: (e["start"], e["end"])):
        assert set(ent.keys()) == {"nhan", "text", "start", "end"}, f"{context}: bad entity keys {ent}"
        assert ent["nhan"] in VALID_ENTITY_LABELS, f"{context}: invalid label {ent['nhan']}"
        start, end = ent["start"], ent["end"]
        assert isinstance(start, int) and isinstance(end, int)
        assert 0 <= start < end <= len(text_nfc), f"{context}: invalid bounds {start}..{end} for len {len(text_nfc)}"
        assert start >= prev_end, f"{context}: overlapping entity spans in {entities}"
        assert text_nfc[start:end] == ent["text"], (
            f"{context}: offset mismatch {text_nfc[start:end]!r} != {ent['text']!r}"
        )
        prev_end = end


def test_catalog_schema_and_c001_ambiguity():
    catalog_path = DATA_DIR / "catalog.csv"
    assert catalog_path.exists()
    with catalog_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == ["ma", "ten", "mau", "size", "gia", "ton_kho"]
        rows = list(reader)

    assert len(rows) >= 20
    ma_set = set()
    ao_thun_den_m = []
    quan_jean_l = []
    for row in rows:
        for val in row.values():
            assert val == nfc(val), f"Catalog row not NFC: {row}"
        assert row["ma"] not in ma_set, f"Duplicate ma: {row['ma']}"
        ma_set.add(row["ma"])
        gia = int(row["gia"])
        ton = int(row["ton_kho"])
        assert gia > 0
        assert ton >= 0

        ten_low = row["ten"].lower()
        if "áo thun" in ten_low and row["mau"].lower() == "đen" and row["size"].upper() == "M":
            ao_thun_den_m.append(row["ma"])
        if "quần jean" in ten_low and row["size"].upper() == "L":
            quan_jean_l.append(row["ma"])

    # Guarantee c001 resolves ma: null for both áo thun đen M and quần jean L
    assert len(ao_thun_den_m) >= 2, f"Need >=2 áo thun đen M SKUs, got {ao_thun_den_m}"
    assert len(quan_jean_l) >= 2, f"Need >=2 quần jean L SKUs, got {quan_jean_l}"


def test_comments_demo_contract():
    demo_path = DATA_DIR / "comments_demo.csv"
    assert demo_path.exists()
    with demo_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == ["comment_id", "user_id", "timestamp", "content"]
        rows = list(reader)

    assert 40 <= len(rows) <= 60
    row1 = rows[0]
    assert row1["comment_id"] == "c001"
    assert row1["user_id"] == "u01"
    assert row1["timestamp"] == "2026-12-16T20:00:01"
    assert row1["content"] == "c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L, ship q7 nha 0900000000"

    for r in rows:
        assert r["content"] == nfc(r["content"])
        for phone in re.findall(r"0\d{9,10}", r["content"]):
            assert phone[:4] in {"0900", "0911", "0988"}, f"Non-synthetic phone prefix in demo: {phone}"


def test_train_test_counts_and_schema():
    train = load_jsonl(DATA_DIR / "train.jsonl")
    test = load_jsonl(DATA_DIR / "test.jsonl")
    iaa = load_jsonl(DATA_DIR / "iaa_50.jsonl")

    assert len(train) >= 520, f"Expected >= 520 train samples, got {len(train)}"
    assert len(test) >= 120, f"Expected >= 120 test samples, got {len(test)}"
    assert len(iaa) == 50, f"Expected 50 IAA samples, got {len(iaa)}"

    required_keys = {
        "comment_id",
        "user_id",
        "text",
        "intent",
        "entities",
        "expected_items",
        "expected_sdt",
        "expected_dia_chi",
        "category",
    }

    for split_name, records in [("train", train), ("test", test)]:
        intents = set()
        labels = set()
        for r in records:
            assert set(r.keys()) == required_keys, f"{split_name}/{r.get('comment_id')}: bad keys"
            assert r["intent"] in VALID_INTENTS
            assert r["category"] in VALID_CATEGORIES
            intents.add(r["intent"])
            verify_entities(r["text"], r["entities"], f"{split_name}/{r['comment_id']}")
            for e in r["entities"]:
                labels.add(e["nhan"])

            if r["intent"] in {"HOI_THONG_TIN", "KHAC", "HUY_DON"}:
                assert r["expected_items"] == [], f"{split_name}/{r['comment_id']} must have empty expected_items"
            else:
                for it in r["expected_items"]:
                    assert set(it.keys()) == {"san_pham", "ma", "mau", "size", "so_luong"}
                    assert isinstance(it["so_luong"], int) and it["so_luong"] >= 1

            if r["expected_sdt"] is not None:
                assert r["expected_sdt"][:4] in {"0900", "0911", "0988"}, f"Non-synthetic phone: {r['expected_sdt']}"

        assert intents == VALID_INTENTS, f"{split_name} missing intents: {VALID_INTENTS - intents}"
        assert labels == VALID_ENTITY_LABELS, f"{split_name} missing entity labels: {VALID_ENTITY_LABELS - labels}"

    # Hard-category coverage in test.jsonl
    cat_counts = Counter(r["category"] for r in test)
    for cat in HARD_CATEGORIES:
        assert cat_counts[cat] >= 18, f"test.jsonl category {cat} count {cat_counts[cat]} < 18"


def test_train_test_disjoint_and_template_isolation():
    train = load_jsonl(DATA_DIR / "train.jsonl")
    test = load_jsonl(DATA_DIR / "test.jsonl")

    train_ids = {r["comment_id"] for r in train}
    test_ids = {r["comment_id"] for r in test}
    assert train_ids.isdisjoint(test_ids)

    train_norms = {normalize_for_dedup(r["text"]) for r in train}
    test_norms = {normalize_for_dedup(r["text"]) for r in test}
    assert train_norms.isdisjoint(test_norms), "Normalized text overlap between train and test!"

    c001_norm = normalize_for_dedup("c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L, ship q7 nha 0900000000")
    assert c001_norm not in train_norms, "c001 must not appear in train.jsonl"

    # Masked-template disjointness guard (ensures test is not slot-swapped train copies)
    train_masks = {masked_template(r["text"], r["entities"]) for r in train if r["entities"]}
    test_masks = {masked_template(r["text"], r["entities"]) for r in test if r["entities"]}
    collisions = train_masks & test_masks
    assert not collisions, f"Masked-template collision between train and test: {collisions}"

    # Near-duplicate masked-template similarity guard
    for tm in test_masks:
        best = max(SequenceMatcher(None, tm, trm).ratio() for trm in train_masks)
        assert best < 0.85, f"Test masked template too similar ({best:.2f}) to train: {tm}"


def test_iaa_50_schema_and_offsets():
    iaa = load_jsonl(DATA_DIR / "iaa_50.jsonl")
    assert len(iaa) == 50
    for r in iaa:
        assert set(r.keys()) == {"comment_id", "user_id", "text", "annotator_a", "annotator_b", "category"}
        assert r["category"] in VALID_CATEGORIES
        for ann_key in ("annotator_a", "annotator_b"):
            ann = r[ann_key]
            assert set(ann.keys()) == {"intent", "entities"}
            assert ann["intent"] in VALID_INTENTS
            verify_entities(r["text"], ann["entities"], f"iaa/{r['comment_id']}/{ann_key}")
