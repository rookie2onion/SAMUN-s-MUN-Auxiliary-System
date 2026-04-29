"""End-to-end grading test: rubric compile -> extract -> score -> annotate.

Tests the full v3.1 pipeline on the Voting Rights Act question + student answer.
"""

import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_loader import get_config
from http_client import init_http_client, close_http_client
from rubric_compiler import RubricCompiler
from feature_extractor import FeatureExtractor, generate_annotated_text
from scoring_engine_v3 import ScoringEngineV3
from schemas import StudentPaper, CompiledRubric

# ---- Teacher rubric + student answer ----

TEACHER_INPUT = """评分标准：1965年《投票权法案》是美国联邦政府干预州级选举制度的重要立法，其通过禁止种族歧视，保障了非裔等少数群体的投票权，具有深远影响。（5分）后续如2021年提出的《约翰·刘易斯投票权促进法案》则意图恢复和强化对有"压制"历史州份的联邦监督，以应对新一代选民身份认证、选区划分等限制性措施。或者如《自由投票法案》则意图在全国范围内设立统一的选举准则，以限制各州因党派利益操控投票制度的空间，从而保障早期投票、邮寄投票等投票便利措施，遏制选区划分的不公，增强选举的透明度与公正性。（5分）这类法案反映了美国两党在选举公平议题上的根本分歧：民主党主张通过扩大投票渠道（如邮寄投票、提前投票）来提升少数族群与年轻选民的参与度；共和党则强调选举安全与防范舞弊，反对联邦干预州权。这种分歧不仅体现为政策主张的（10分）同时也体现了联邦与州权之间的权利争夺；族群政治上的本质分歧，投票权改革往往与非裔、拉丁裔参与挂钩，政策承载族群动员意涵；也能从侧面看出来民主党更依赖少数族群与年轻选民，故支持降低门槛而共和党更倾向稳定中老年白人票仓。（三点答出一点3分，两点7分，三点满分）"""

STUDENT_TEXT = """《1965年投票权法案》（Voting Rights Act of 1965）及其后续修订，如2021年的《约翰·刘易斯投票权促进法案》（John Lewis Voting Rights Act of 2021），是美国联邦政府在选举公平性议题上最具代表性的立法干预案例之一。这些法案反映了联邦政府与州政府之间复杂的关系，也体现了美国两党在选举公平性问题上的根本分歧。

---

### 一、联邦政府如何通过立法干预各州选举规则

1. **保障少数群体的投票权利**
   1965年的《选举权法》直接禁止了种族歧视，在投票过程中对非裔美国人实施了法律保护。这一立法不仅解决了当时社会面临的种族隔离问题，也确立了联邦政府对选举制度的监督权力。

2. **推动选举安全和程序透明**
   在该法案之后，联邦政府通过其他立法（如2021年的《约翰·刘易斯投票权促进法案》）进一步强化了对选举过程的监管。例如，该法案要求所有投票站必须遵守严格的投票安全标准，并限制暴力或非法行为的影响。这表明联邦政府试图通过立法手段确保选举的公平性。

3. **平衡州权与联邦干预**
   联邦政府在立法时往往需要考虑如何在维护选举公平的同时，不完全剥夺州的自治权。例如，在1965年法案后，虽然联邦政府对少数群体的投票权进行了保护，但并未强制要求所有州都实施相同的投票规则，而是通过法律框架来实现这一目标。

---

### 二、反映美国两党在选举公平性议题上的根本分歧

1. **联邦政府的立场**
   - **支持种族平等**：联邦政府始终强调少数群体的权利，认为这是实现社会正义的基础。例如，1965年的法案直接针对种族歧视，体现了其对种族平等的承诺。
   - **追求政治合法性**：尽管存在种族歧视，但联邦政府通常会通过立法来维持其在选举中的主导地位，避免因种族问题引发社会动荡。

2. **州政府的立场**
   - **维护州主权**：许多州在选举规则制定中拥有较大的自主权，尤其是那些经济较发达的州。他们倾向于通过本地法律来解决选民权利的问题，而不是直接参与联邦立法。
   - **利益驱动**：部分州可能因党派关系而优先考虑自身的政治利益，而非公平的选举规则。例如，一些州可能更倾向于简化投票流程以提高公众参与度，而不是严格审查选民资格。

3. **选举安全的争议**
   - **联邦干预 vs. 群体安全**：2021年的法案强调"选举安全"，即防止暴力事件对选民造成伤害。这与传统上州政府的"维护自由"理念相冲突，凸显了两者的根本分歧。

---

### 三、总结

《1965年投票权法案》及后续修订反映了联邦政府在选举公平性问题上的坚定立场，同时也暴露了两党在政策取向上的分歧。联邦政府通过立法干预，旨在保障少数群体的投票权利，同时平衡州权与民主程序的公平性。然而，这种干预往往伴随着对州自主权的牺牲，最终成为美国选举制度演变的重要历史节点。"""


async def main():
    cfg = get_config()
    print(f"API Base: {cfg.api_base_url}")
    print(f"Model: {cfg.llm_model}")
    print(f"Discourse Weight: {cfg.discourse_weight}")
    print()

    # 1. Init HTTP client
    print("=" * 60)
    print("Step 1: 初始化 HTTP 客户端...")
    await init_http_client()
    print("OK")

    # 2. Compile rubric
    print("\n" + "=" * 60)
    print("Step 2: 编译评分标准 (Rubric Compiler)...")
    compiler = RubricCompiler()
    rubric = await compiler.compile(TEACHER_INPUT, question_id="Q1")
    if rubric is None:
        print("ERROR: Rubric 编译失败")
        await close_http_client()
        return

    print(f"  题目ID: {rubric.question_id}")
    print(f"  论述权重 (discourse_weight): {rubric.discourse_weight}")
    print(f"  编译器备注: {rubric.compiler_notes}")
    print(f"  得分点数量: {len(rubric.scoring_points)}")
    for sp in rubric.scoring_points:
        print(f"    [{sp.id}] max={sp.max_score} | {sp.point_description}")
        print(f"         证据要求: {sp.evidence_requirement}")

    # 3. Feature extraction
    print("\n" + "=" * 60)
    print("Step 3: 特征提取 (Feature Extraction)...")

    paper = StudentPaper(
        venue="测试会场",
        name="06B测试代表",
        first_choice="美国",
        exam_full_text=STUDENT_TEXT,
    )

    extractor = FeatureExtractor()
    extraction = await extractor.extract(paper, rubric)
    print(f"  提取完成, 共 {len(extraction.point_evaluations)} 个得分点评估:")
    for pe in extraction.point_evaluations:
        status = "[HIT]" if pe.is_hit else "[MISS]"
        verif = "[VERIFIED]" if pe.quote_verified else f"[UNVERIFIED] {pe.verification_error}"
        quote_preview = (pe.evidence_quote or "")[:60]
        print(f"    [{pe.point_id}] {status} | {verif}")
        print(f"       推理: {(pe.reasoning or '')[:100]}")
        if pe.evidence_quote:
            print(f"       引用: {quote_preview}...")

    ds = extraction.discourse_score
    print(f"\n  论述水平分: {ds.score}/100")
    print(f"  论述评语: {ds.comments}")
    print(f"  证据幻觉: {extraction.has_evidence_hallucination}")
    if extraction.hallucination_details:
        for h in extraction.hallucination_details:
            print(f"    [WARN] {h}")

    # 4. Scoring
    print("\n" + "=" * 60)
    print("Step 4: 评分计算 (Scoring Engine)...")
    scorer = ScoringEngineV3()
    score = scorer.compute_with_rubric(extraction, rubric.scoring_points)
    print(f"  得分点总分: {score.point_total}/{score.max_point_total}")
    print(f"  命中数: {score.breakdown['hit_count']}/{score.breakdown['total_points']}")
    print(f"  论述分: {score.discourse_score} × {score.breakdown['discourse_weight']} = {score.discourse_contribution}")
    print(f"  最终得分: {score.final_score}")
    print(f"  公式: {score.breakdown['formula']}")

    print("\n  逐点明细:")
    for bp in score.breakdown['point_breakdown']:
        status = "[OK]" if bp['is_hit'] else "[MISS]"
        print(f"    [{bp['point_id']}] {status} 得分 {bp['earned']}/{bp['max_score']} (已验证: {bp['quote_verified']})")

    if score.flags_for_human_review:
        print(f"\n  ⚠ 需要人工复核:")
        for f in score.flags_for_human_review:
            print(f"    🚩 {f}")

    # 5. Annotated text
    print("\n" + "=" * 60)
    print("Step 5: 生成高亮标注文本 (Annotated Text)...")
    annotated = generate_annotated_text(paper.exam_full_text, extraction.point_evaluations)
    if annotated != paper.exam_full_text:
        import re
        mark_count = len(re.findall(r"<mark\s", annotated))
        print(f"  已生成 {mark_count} 个高亮区间")
        # Show the annotated text (raw HTML)
        print("\n--- Annotated HTML (前800字) ---")
        print(annotated[:800])
        if len(annotated) > 800:
            print("  ... (截断)")
    else:
        print("  未生成任何高亮（无命中得分点或无有效引用）")

    # Clean up
    await close_http_client()
    print("\n" + "=" * 60)
    print("测试完成。")


if __name__ == "__main__":
    asyncio.run(main())
