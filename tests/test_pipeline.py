import unicodedata
from pathlib import Path

import pytest

from app.nlp.normalizer import normalize_comment
from app.nlp.pipeline import OrderExtractionPipeline
from app.nlp.segmenter import segment_and_pos_tag

ROOT = Path(__file__).resolve().parent.parent
SPEC_KEYS = {"comment_id", "user_id", "intent", "entities", "items", "sdt", "dia_chi", "thieu"}


@pytest.fixture(scope="module")
def pipeline() -> OrderExtractionPipeline:
    return OrderExtractionPipeline()


def test_pdf_c001_exact_contract(pipeline: OrderExtractionPipeline):
    text = "c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L, ship q7 nha 0900000000"
    res = pipeline.process_comment("c001", "u01", text)
    pred = res.prediction.to_spec_dict()

    assert set(pred.keys()) == SPEC_KEYS
    assert pred["comment_id"] == "c001"
    assert pred["user_id"] == "u01"
    assert pred["intent"] == "DAT_HANG"

    expected_entities = [
        {"nhan": "SL", "text": "2", "start": 11, "end": 12},
        {"nhan": "SP", "text": "áo thun", "start": 13, "end": 20},
        {"nhan": "MAU", "text": "đen", "start": 21, "end": 24},
        {"nhan": "SIZE", "text": "M", "start": 28, "end": 29},
        {"nhan": "SL", "text": "1", "start": 33, "end": 34},
        {"nhan": "SP", "text": "quần jean", "start": 35, "end": 44},
        {"nhan": "SIZE", "text": "L", "start": 45, "end": 46},
        {"nhan": "DIA_CHI", "text": "q7", "start": 53, "end": 55},
        {"nhan": "SDT", "text": "0900000000", "start": 60, "end": 70},
    ]
    assert pred["entities"] == expected_entities

    raw_nfc = unicodedata.normalize("NFC", text)
    for ent in pred["entities"]:
        assert raw_nfc[ent["start"] : ent["end"]] == ent["text"]

    assert pred["items"] == [
        {"san_pham": "áo thun", "ma": None, "mau": "đen", "size": "M", "so_luong": 2},
        {"san_pham": "quần jean", "ma": None, "mau": None, "size": "L", "so_luong": 1},
    ]
    assert pred["sdt"] == "0900000000"
    assert pred["dia_chi"] == "Quận 7"
    assert pred["thieu"] == ["items[1].mau", "dia_chi_chi_tiet"]

    assert res.metadata.order_action == "NEEDS_INFO"
    assert res.metadata.suggested_question is not None


def test_normalizer_offsets_and_segmenter_alignment():
    samples = [
        "lấy 1 mã AT-01 (size M), 12/5 Lê Lợi Q11 0911222333",
        "ao den m 2 cai nha c oi",
        "",
        "!!! ... ???",
    ]
    for s in samples:
        norm = normalize_comment(s)
        for tok in norm.tokens:
            assert norm.raw_nfc[tok.raw_start : tok.raw_end] == tok.raw_text
        _, pos_tags, mb, mi = segment_and_pos_tag(norm.tokens)
        assert len(pos_tags) == len(norm.tokens) == len(mb) == len(mi)


def test_inquiry_and_khac_and_huy_don_contracts(pipeline: OrderExtractionPipeline):
    # Inquiry still extracts entities unconditionally, but items=[] and thieu=[]
    inq = pipeline.process_comment("t_inq1", "u1", "quần jean ống rộng còn size 29 ko c?").prediction.to_spec_dict()
    assert inq["intent"] == "HOI_THONG_TIN"
    assert inq["items"] == []
    assert inq["thieu"] == []
    assert len(inq["entities"]) >= 1

    inq2 = pipeline.process_comment("t_inq2", "u2", "ship tỉnh thì mấy ngày tới nơi vậy ad?").prediction.to_spec_dict()
    assert inq2["intent"] == "HOI_THONG_TIN"
    assert inq2["items"] == []
    assert inq2["thieu"] == []

    khac = pipeline.process_comment("t_khac", "u3", "shop nay live sớm quá, chị chủ xinh ghê").prediction.to_spec_dict()
    assert khac["intent"] == "KHAC"
    assert khac["items"] == []
    assert khac["thieu"] == []

    huy = pipeline.process_comment("t_huy", "u4", "cho c hủy đơn nãy nha shop").prediction.to_spec_dict()
    assert huy["intent"] == "HUY_DON"
    assert huy["items"] == []
    assert huy["thieu"] == []


def test_negation_edit_and_sua_don(pipeline: OrderExtractionPipeline):
    res1 = pipeline.process_comment("t_ed1", "u5", "shop ơi đổi sang size L nha cho đơn nãy").prediction.to_spec_dict()
    assert res1["intent"] == "SUA_DON"
    assert res1["thieu"] == []
    assert len(res1["items"]) == 1
    assert res1["items"][0]["san_pham"] is None
    assert res1["items"][0]["size"] == "L"
    assert res1["items"][0]["so_luong"] == 1

    res2 = pipeline.process_comment("t_ed2", "u6", "không lấy áo đen nữa, lấy trắng nha shop").prediction.to_spec_dict()
    assert res2["intent"] == "SUA_DON"
    assert res2["thieu"] == []
    assert len(res2["items"]) == 1
    assert res2["items"][0]["mau"] == "trắng"


def test_diacritic_less_and_ambiguous_number_and_multi_product(pipeline: OrderExtractionPipeline):
    # Diacritic-less terse order (PDF p.7 / SPEC.md §4.7 literal example)
    dl_pdf = pipeline.process_comment("t_dl_pdf", "u7a", "ao den m 2 cai").prediction.to_spec_dict()
    assert dl_pdf["intent"] == "DAT_HANG"
    assert len(dl_pdf["items"]) == 1
    assert "áo" in (dl_pdf["items"][0]["san_pham"] or "").lower()
    assert dl_pdf["items"][0]["mau"] == "đen"
    assert dl_pdf["items"][0]["size"] == "M"
    assert dl_pdf["items"][0]["so_luong"] == 2

    # Diacritic-less with polite suffix
    dl = pipeline.process_comment("t_dl", "u7", "ao den m 2 cai nha c oi").prediction.to_spec_dict()
    assert dl["intent"] == "DAT_HANG"
    assert len(dl["items"]) == 1
    assert dl["items"][0]["mau"] == "đen"
    assert dl["items"][0]["size"] == "M"
    assert dl["items"][0]["so_luong"] == 2

    # Ambiguous number: terse PDF p.7 example ("lấy 2 cái size 29")
    amb_terse = pipeline.process_comment("t_amb0", "u8a", "lấy 2 cái size 29").prediction.to_spec_dict()
    assert amb_terse["intent"] == "DAT_HANG"
    assert len(amb_terse["items"]) == 1
    assert amb_terse["items"][0]["so_luong"] == 2
    assert amb_terse["items"][0]["size"] == "29"

    # Ambiguous number: 2 cái size 29 -> so_luong=2, size="29"
    amb = pipeline.process_comment(
        "t_amb", "u8", "lấy 2 cái size 29 quần tây công sở đen, giao 88 Hai Bà Trưng, Q1 0911334455"
    ).prediction.to_spec_dict()
    assert amb["intent"] == "DAT_HANG"
    assert amb["items"] == [
        {"san_pham": "quần tây công sở", "ma": "QT01", "mau": "đen", "size": "29", "so_luong": 2}
    ]
    assert amb["sdt"] == "0911334455"
    assert amb["dia_chi"] == "88 Hai Bà Trưng, Quận 1"
    assert amb["thieu"] == []

    # Multi-product + explicit SKU
    mp = pipeline.process_comment(
        "t_mp", "u9", "lấy 1 áo thun cổ tròn trắng S và 1 chân váy xếp ly đen S, ship 30 Võ Văn Tần Q3 0911445566"
    ).prediction.to_spec_dict()
    assert mp["intent"] == "DAT_HANG"
    assert len(mp["items"]) == 2
    assert mp["items"][0]["ma"] == "AT03"
    assert mp["items"][1]["ma"] == "CV01"
    assert mp["thieu"] == []

    # Explicit SKU code A12
    sku = pipeline.process_comment(
        "t_sku", "u10", "lấy 1 mã A12 nâu M giao 99 Cách Mạng Tháng 8 Q10 0900445566"
    ).prediction.to_spec_dict()
    assert sku["items"][0]["ma"] == "A12"
    assert sku["items"][0]["san_pham"] == "áo len cổ lọ"
    assert sku["thieu"] == []


def test_stream_demo_csv(pipeline: OrderExtractionPipeline):
    results = list(pipeline.stream_csv(ROOT / "data" / "comments_demo.csv"))
    assert len(results) == 50
    for r in results:
        d = r.prediction.to_spec_dict()
        assert set(d.keys()) == SPEC_KEYS
