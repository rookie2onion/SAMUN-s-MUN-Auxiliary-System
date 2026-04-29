"""Convert structured grading results into natural-language Chinese summaries (v3.1).

Pure Python templating — no LLM involved. Faster, deterministic, cost-free.
"""


def generate_question_narrative(student_result: dict) -> str:
    """Convert a single question's v3.1 grading result into 2-4 sentence Chinese summary.

    Args:
        student_result: dict with keys: final_score, point_evaluations,
                        discourse_score, score_breakdown
    """
    score = student_result.get("final_score", 0)
    point_evals = student_result.get("point_evaluations", []) or []
    discourse = student_result.get("discourse_score", {}) or {}
    breakdown = student_result.get("score_breakdown", {}) or {}

    parts = []

    # Scoring points summary
    if point_evals:
        hit = [p for p in point_evals if p.get("is_hit")]
        miss = [p for p in point_evals if not p.get("is_hit")]
        total = len(point_evals)

        parts.append(f"在 {total} 个得分点中，命中 {len(hit)} 个，未命中 {len(miss)} 个。")

        if hit:
            hit_ids = "、".join(p.get("point_id", "?") for p in hit)
            parts.append(f"命中得分点：{hit_ids}。")
        if miss:
            miss_ids = "、".join(p.get("point_id", "?") for p in miss)
            parts.append(f"未命中得分点：{miss_ids}。")

        # Evidence verification
        unverified = [p for p in point_evals if p.get("is_hit") and not p.get("quote_verified")]
        if unverified:
            uv_ids = "、".join(p.get("point_id", "?") for p in unverified)
            parts.append(f"警告：{len(unverified)} 个命中得分点的引用证据未能通过原文验证（{uv_ids}），可能存在证据幻觉。")
    else:
        parts.append("未提取到得分点评估信息。")

    # Discourse score
    if discourse:
        ds = discourse.get("score", 0)
        comments = discourse.get("comments", "")
        level = _discourse_level(ds)
        parts.append(f"论述水平：{level}（{ds}/100 分）。")
        if comments:
            parts.append(f"评语：{comments}")

    # Score formula
    if breakdown:
        pt = breakdown.get("point_total", 0)
        mpt = breakdown.get("max_point_total", 0)
        dc = breakdown.get("discourse_contribution", 0)
        dw = breakdown.get("discourse_weight", 0)
        parts.append(f"评分：得分点合计 {pt}/{mpt} + 论述加权 {dc}（权重 {dw}）= {score:.1f} 分。")
    else:
        parts.append(f"最终得分：{score:.1f} 分。")

    return "".join(parts)


def _discourse_level(score: float) -> str:
    if score >= 90:
        return "论证严密，逻辑闭环，表达专业流畅"
    elif score >= 70:
        return "论证基本完整，逻辑有小瑕疵，表达通顺"
    elif score >= 50:
        return "论证有碎片化倾向，逻辑跳跃，表达一般"
    else:
        return "论证混乱，缺乏逻辑链条，表达不通顺"


def generate_student_full_narrative(student: dict) -> dict[str, str]:
    """Generate natural-language narratives for ALL questions of a student.

    Returns dict like {"Q1": "narrative text", "Q2": "..."}
    """
    narratives = {}
    grading_narratives = student.get("grading_narrative", {})
    if grading_narratives:
        return grading_narratives

    per_question_details = student.get("per_question_details", {}) or {}
    per_question_scores = student.get("per_question_scores", {}) or {}

    for qid, detail in per_question_details.items():
        narratives[qid] = generate_question_narrative({
            "final_score": per_question_scores.get(qid, 0),
            "point_evaluations": detail.get("point_evaluations", []),
            "discourse_score": detail.get("discourse_score", {}),
            "score_breakdown": detail.get("score_breakdown", {}),
        })

    return narratives
