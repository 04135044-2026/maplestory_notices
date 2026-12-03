"""Synthetic org-v2 contracts; no network or real model calls."""

import hashlib
from copy import deepcopy

import pytest
from pydantic import ValidationError
from test_player_qa import FakeChat, generator

from app.organization import PROMPT as ORG_V1
from app.summary_content import (
    PROMPT,
    PROMPT_FROZEN_SHA256,
    STANDARD_CLAUSES,
    SummaryOutput,
    clause_kind,
    prepare_input,
    summarize_method,
)


def test_reviewed_org_v2_prompt_is_frozen():
    assert hashlib.sha256(PROMPT.encode()).hexdigest() == PROMPT_FROZEN_SHA256


@pytest.mark.parametrize("kind,text", list(STANDARD_CLAUSES.items()))
def test_issue08_standard_clauses_match_only_whole_blocks(kind, text):
    assert clause_kind("3." + text + "。") == kind
    assert clause_kind(text + "。本活動獎品僅寄送台澎金馬。") is None


def context(blocks):
    return {
        "method_id": "m",
        "notice_title": "公告",
        "activity_name": "活動",
        "method_name": "方法",
        "blocks": blocks,
    }


@pytest.mark.parametrize(
    "text,kind",
    [
        ("遊戲橘子保留修改、終止本活動之權利。", "changes"),
        ("如有任何問題，請聯絡客服中心。", "support"),
        ("其他規定以活動網頁公佈為準。", "other_rules"),
        ("若利用遊戲異常取得道具，本公司將回收。", "recovery"),
    ],
)
def test_four_whole_block_clauses_are_excluded_and_recorded(text, kind):
    source = context(
        [{"id": "b", "text": text}, {"id": "keep", "text": "每週可領取十枚測試幣"}]
    )
    original = deepcopy(source)
    prepared = prepare_input(source)
    assert prepared["excluded_blocks"] == [{"id": "b", "reason": kind, "text": text}]
    assert [b["id"] for b in prepared["input"]["blocks"]] == ["keep"]
    assert source == original


@pytest.mark.parametrize(
    "text",
    [
        "滑鼠墊僅寄送台澎金馬。",
        "如有任何問題，請聯絡客服中心。每個帳號只可領取一次。",
        "遊戲橘子保留修改、終止本活動之權利。滑鼠墊僅寄送台澎金馬。",
        "客服中心將寄送本活動獎勵。",
        "遊戲異常取得道具時，須於七日內申請補發。",
    ],
)
def test_specific_conditions_and_mixed_blocks_are_never_filtered(text):
    assert clause_kind(text) is None
    assert not prepare_input(context([{"id": "b", "text": text}]))["no_text"]


def test_images_not_sent_and_metadata_only_never_calls_model():
    source = context(
        [
            {"id": "h", "text": "方法"},
            {"id": "subheading", "text": "獎勵外觀", "kind": "heading"},
            {"id": "date", "text": "活動期間：2026/01/01～2026/02/01"},
            {"id": "elig", "text": "活動資格：50級以上角色，每個帳號"},
            {
                "id": "pic",
                "text": "圖片替代文字",
                "kind": "image",
                "image": "https://example.test/image.png",
            },
        ]
    )
    model = FakeChat(outputs=[], calls=[])
    result = summarize_method(generator(model), source)
    assert result["status"] == "no_text" and result["has_images"]
    assert model.calls == []
    assert all(b["id"] != "pic" for b in result["input"]["blocks"])


def test_mixed_image_and_text_keeps_text_and_table_and_validates_all_citations():
    source = context(
        [
            {"id": "a", "text": "每帳號每週領取一次", "images": ["image"]},
            {"id": "table", "text": "測試幣 | 10", "kind": "table"},
        ]
    )
    value = {
        "facts": [
            {"kind": "reward", "text": "測試幣", "block_ids": ["a", "table"]},
            {"kind": "limits", "text": "虛構限制", "block_ids": ["a", "invented"]},
            {"kind": "uncertain", "text": "領取方式未寫明。", "block_ids": ["table"]},
        ],
        "missing_information": "領取方式未寫明",
    }
    model = FakeChat(outputs=[value], calls=[])
    result = summarize_method(generator(model), source)
    assert result["status"] == "generated" and result["has_images"]
    assert result["facts"][0]["block_ids"] == ["a", "table"]
    assert len(result["rejected_facts"]) == 1 and result["missing_information"] == ""
    assert result["output"] == value
    messages, options = model.calls[0]
    assert '"kind": "image"' not in messages[1].content
    assert options["schema"]["title"] == "SummaryOutput"
    assert result["trace"]["actual_model"] == "fake-version"
    assert result["prompt_version"] == "org-v2"


@pytest.mark.parametrize("kind", ["participation", "claim", "opening", "effect"])
def test_period_kinds_rejected(kind):
    with pytest.raises(ValidationError):
        SummaryOutput.model_validate(
            {
                "facts": [{"kind": kind, "text": "date", "block_ids": ["a"]}],
                "missing_information": "",
            }
        )


def test_complete_removed_and_old_prompt_not_changed():
    with pytest.raises(ValidationError):
        SummaryOutput.model_validate(
            {"facts": [], "missing_information": "", "complete": True}
        )
    assert "complete" in ORG_V1 and "participation" in ORG_V1


def test_input_hash_changes_with_model_input_and_is_deterministic():
    source = context([{"id": "a", "text": "測試幣十枚"}])
    assert (
        prepare_input(source)["input_hash"]
        == prepare_input(deepcopy(source))["input_hash"]
    )
    changed = deepcopy(source)
    changed["blocks"][0]["text"] = "測試幣十一枚"
    assert prepare_input(source)["input_hash"] != prepare_input(changed)["input_hash"]
