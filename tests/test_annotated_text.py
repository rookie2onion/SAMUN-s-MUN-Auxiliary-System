"""Tests for generate_annotated_text() — interval merging algorithm.

Validates correct handling of:
  - complete overlap (identical quotes)
  - partial overlap (interleaving ranges)
  - containment (one quote fully inside another)
  - missing quote (str.find returns -1 => warning, no crash)
  - disjoint quotes (no overlap => separate <mark> tags)
"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from schemas import PointEvaluation
from feature_extractor import generate_annotated_text


def make_pe(point_id: str, is_hit: bool = True, verified: bool = True,
            quote: str = "", reasoning: str = "") -> PointEvaluation:
    """Factory for a PointEvaluation with minimal boilerplate."""
    return PointEvaluation(
        point_id=point_id,
        is_hit=is_hit,
        reasoning=reasoning,
        evidence_quote=quote,
        quote_verified=verified,
    )


def count_marks(html: str) -> int:
    """Count <mark ...> opening tags in output."""
    import re
    return len(re.findall(r"<mark\s", html))


def test_identical_quotes():
    """Two points share the exact same quote — should produce ONE merged mark."""
    text = "美国联邦政府通过立法干预各州选举规则。"
    pes = [
        make_pe("P1", quote="美国联邦政府通过立法干预各州选举规则", reasoning="联邦立法干预"),
        make_pe("P2", quote="美国联邦政府通过立法干预各州选举规则", reasoning="州选举规则"),
    ]
    result = generate_annotated_text(text, pes)
    assert count_marks(result) == 1, f"Expected 1 mark, got {count_marks(result)}"
    assert 'data-point-ids="P1,P2"' in result, f"Missing merged point-ids: {result}"
    assert "<mark " in result
    assert "</mark>" in result
    print("  PASS test_identical_quotes")


def test_partial_overlap():
    """Two quotes overlap partially (A ends inside B) — should merge into one block."""
    text = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    # Quote P1: positions 2..8  = "CDEFGHI"
    # Quote P2: positions 5..14 = "FGHIJKLMN"
    pes = [
        make_pe("P1", quote="CDEFGHI", reasoning="前半段"),
        make_pe("P2", quote="FGHIJKLMN", reasoning="后半段"),
    ]
    result = generate_annotated_text(text, pes)
    assert count_marks(result) == 1, f"Expected 1 merged mark, got {count_marks(result)}"
    assert 'data-point-ids="P1,P2"' in result
    # The merged segment should cover P1.start..P2.end = 2..14
    assert "CDEFGHIJKLMN" in result.replace("</mark>", "").replace('<mark class="hit-point" data-point-ids="P1,P2" title="', "").split(">")[-1].split("<")[0]
    print("  PASS test_partial_overlap")


def test_containment():
    """One quote is fully contained inside another — should merge into one larger block."""
    text = "1965年《投票权法案》是美国联邦政府干预州级选举制度的重要立法"
    # P1 (outer): positions 0..26 = whole sentence
    # P2 (inner): positions 6..14 = "投票权法案》是美国"
    pes = [
        make_pe("P1", quote="1965年《投票权法案》是美国联邦政府干预州级选举制度的重要立法", reasoning="完整立法陈述"),
        make_pe("P2", quote="投票权法案》是美国", reasoning="核心法案引用"),
    ]
    result = generate_annotated_text(text, pes)
    assert count_marks(result) == 1, f"Expected 1 merged mark for containment, got {count_marks(result)}"
    assert 'data-point-ids="P1,P2"' in result
    print("  PASS test_containment")


def test_missing_quote():
    """A quote not present in the text should be skipped gracefully (no crash)."""
    text = "民主党主张扩大投票渠道。"
    pes = [
        make_pe("P1", quote="民主党主张扩大投票渠道", reasoning="正常命中"),
        make_pe("P2", quote="这段文字不在原文中XYZ123", reasoning="幻觉引用"),
    ]
    result = generate_annotated_text(text, pes)
    # Only P1 should produce a mark; P2 is silently dropped
    assert count_marks(result) == 1, f"Expected 1 mark (hallucination skipped), got {count_marks(result)}"
    assert 'P2' not in (result or "").split('data-point-ids="')[1].split('"')[0] if 'data-point-ids="' in result else True
    print("  PASS test_missing_quote")


def test_disjoint_quotes():
    """Non-overlapping quotes should produce separate <mark> tags."""
    text = ("1965年《投票权法案》保障了非裔等少数群体的投票权。"
            "2021年《约翰·刘易斯投票权促进法案》则意图恢复联邦监督。")
    pes = [
        make_pe("P1", quote="1965年《投票权法案》", reasoning="1965法案"),
        make_pe("P2", quote="2021年《约翰·刘易斯投票权促进法案》", reasoning="2021法案"),
    ]
    result = generate_annotated_text(text, pes)
    assert count_marks(result) == 2, f"Expected 2 separate marks, got {count_marks(result)}"
    assert "P1" in result
    assert "P2" in result
    assert "P1,P2" not in result  # should NOT be merged
    print("  PASS test_disjoint_quotes")


def test_no_hits():
    """No hit points => return original text unchanged."""
    text = "这是学生的答卷内容。"
    pes = [
        make_pe("P1", is_hit=False, quote="不会出现"),
    ]
    result = generate_annotated_text(text, pes)
    assert result == text, f"Expected unchanged text, got {result!r}"
    print("  PASS test_no_hits")


def test_empty_inputs():
    """Empty text and empty point_evaluations should not crash."""
    assert generate_annotated_text("", []) == ""
    assert generate_annotated_text("hello", []) == "hello"
    print("  PASS test_empty_inputs")


if __name__ == "__main__":
    print("=== generate_annotated_text 区间合并算法测试 ===\n")
    test_identical_quotes()
    test_partial_overlap()
    test_containment()
    test_missing_quote()
    test_disjoint_quotes()
    test_no_hits()
    test_empty_inputs()
    print("\n所有测试通过。")
