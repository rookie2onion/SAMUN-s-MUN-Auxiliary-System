"""Phase 5: Human-in-the-Loop Review — Streamlit Interface.

Displays papers flagged by:
  1. Evidence hallucination (exact_quote not found in student text)
  2. Z3 logic collision (UNSAT / HUMAN_REQUIRED)
  3. Novel insight detection

Teacher reviews each flagged paper, then generates the final score table.
"""

import json
import os
import sys

import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from schemas import (
    BatchReviewResult,
    HumanReviewEntry,
    ReviewVerdict,
)

st.set_page_config(
    page_title="Phase 5 — 人工审核",
    page_icon="🔍",
    layout="wide",
)

st.title("🔍 Phase 5: Human-in-the-Loop 人工审核")
st.caption("审核被系统标记的问题试卷，确认或修改评分后生成最终得分表。")

# -- Load batch results --
st.sidebar.header("📂 数据加载")

uploaded_json = st.sidebar.file_uploader(
    "上传批阅结果 JSON（含 pipeline_results + z3_diagnostics）",
    type=["json"],
)

if "review_entries" not in st.session_state:
    st.session_state.review_entries = []
if "review_index" not in st.session_state:
    st.session_state.review_index = 0
if "final_scores" not in st.session_state:
    st.session_state.final_scores = {}


def build_review_entries(data: list[dict]) -> list[HumanReviewEntry]:
    """Convert raw pipeline results to review entries."""
    entries: list[HumanReviewEntry] = []
    for item in data:
        flags = item.get("flags_for_review", [])
        if not flags:
            continue

        z3_raw = item.get("z3_diagnostic", {})
        z3_diag = None
        if z3_raw:
            from schemas import Z3Diagnostic, Z3Verdict
            z3_diag = Z3Diagnostic(
                verdict=Z3Verdict(z3_raw.get("verdict", "HUMAN_REQUIRED")),
                collision_found=z3_raw.get("collision_found", ""),
                solver_log=z3_raw.get("solver_log", ""),
                human_required=z3_raw.get("human_required", True),
                entities_mapped=z3_raw.get("entities_mapped", {}),
                constraints_checked=z3_raw.get("constraints_checked", []),
            )

        entry = HumanReviewEntry(
            student_name=item.get("student_name", item.get("paper", {}).get("name", "未知")),
            country_seat_id=item.get("country_seat_id", ""),
            question_id=item.get("question_id", "Q1"),
            trigger_reasons=flags,
            hallucination_details=item.get("hallucination_details", []),
            z3_diagnostic=z3_diag,
            has_novel_insight=item.get("has_novel_insight", False),
            novel_insight_description=item.get("novel_insight_description", ""),
            student_full_text=item.get("student_full_text", ""),
            rubric_context=item.get("rubric_context", {}),
        )
        entries.append(entry)
    return entries


if uploaded_json is not None:
    try:
        raw_data = json.loads(uploaded_json.read())
        if isinstance(raw_data, dict):
            raw_list = raw_data.get("results", raw_data.get("students", []))
        else:
            raw_list = raw_data

        if st.session_state.review_entries is None or not st.session_state.review_entries:
            st.session_state.review_entries = build_review_entries(raw_list)
            st.session_state.review_index = 0

        # Also build final score table from all results
        st.session_state.final_scores = {}
        for item in raw_list:
            name = item.get("student_name", item.get("paper", {}).get("name", ""))
            score = item.get("final_score", item.get("score", {}).get("final_score", 0))
            st.session_state.final_scores[name] = score

        st.sidebar.success(f"已加载 {len(raw_list)} 条结果，{len(st.session_state.review_entries)} 条待审核")
    except Exception as e:
        st.sidebar.error(f"加载失败: {e}")

# -- Main layout --
if not st.session_state.review_entries:
    st.info("请通过左侧上传批阅结果 JSON 文件开始审核。")
    st.markdown("""
    ### 预期 JSON 格式
    ```json
    {
      "results": [
        {
          "student_name": "张三",
          "country_seat_id": "中国",
          "flags_for_review": ["Z3 逻辑验证未通过"],
          "hallucination_details": [...],
          "z3_diagnostic": {...},
          "student_full_text": "...",
          "final_score": 72.5,
          "score": {"final_score": 72.5}
        }
      ]
    }
    ```
    """)
else:
    entries = st.session_state.review_entries
    idx = st.session_state.review_index

    # Progress bar
    st.progress((idx) / max(1, len(entries)), text=f"审核进度: {idx}/{len(entries)}")

    col_nav, col_review = st.columns([1, 3])

    with col_nav:
        st.subheader("📋 待审核列表")
        for i, entry in enumerate(entries):
            icon = "⏳" if entry.verdict == ReviewVerdict.PENDING else "✅"
            if st.button(
                f"{icon} {entry.student_name} ({entry.country_seat_id})",
                key=f"nav_{i}",
                use_container_width=True,
                type="primary" if i == idx else "secondary",
            ):
                st.session_state.review_index = i
                st.rerun()

    with col_review:
        entry = entries[idx]
        st.subheader(f"📝 {entry.student_name} — {entry.country_seat_id}")

        # Trigger reasons
        st.markdown("### 🚩 触发原因")
        for reason in entry.trigger_reasons:
            st.error(f"- {reason}")

        # Evidence hallucination display
        if entry.hallucination_details:
            st.markdown("### ⚠️ 证据捏造警告")
            for detail in entry.hallucination_details:
                st.markdown(f"🔴 **{detail}**")

        # Z3 diagnostic
        if entry.z3_diagnostic:
            st.markdown("### 🧠 Z3 逻辑诊断")
            with st.expander("Z3 推理日志", expanded=True):
                st.code(entry.z3_diagnostic.solver_log, language="text")
                if entry.z3_diagnostic.collision_found:
                    st.error(f"逻辑冲突: {entry.z3_diagnostic.collision_found}")

        # Novel insight
        if entry.has_novel_insight:
            st.markdown("### 💡 创新标记")
            st.info(entry.novel_insight_description)

        # Full student text with diff highlight
        if entry.student_full_text:
            st.markdown("### 📄 学生答卷全文")
            st.text_area(
                "学生原文",
                value=entry.student_full_text,
                height=200,
                disabled=True,
            )

        # Teacher verdict
        st.markdown("### ✏️ 教师裁决")

        c1, c2, c3 = st.columns(3)
        with c1:
            if st.button("✅ 通过（维持原分）", use_container_width=True, type="primary"):
                entry.verdict = ReviewVerdict.APPROVED
                st.session_state.review_index = min(idx + 1, len(entries) - 1)
                st.rerun()
        with c2:
            if st.button("❌ 驳回（标记为无效）", use_container_width=True):
                entry.verdict = ReviewVerdict.OVERRULED
                st.session_state.review_index = min(idx + 1, len(entries) - 1)
                st.rerun()
        with c3:
            adj_score = st.number_input(
                "调整分数",
                min_value=0.0,
                max_value=100.0,
                value=float(entry.adjusted_score or 0.0),
                step=0.5,
                key=f"adj_{idx}",
            )
            if st.button("🔧 修改分数", use_container_width=True):
                entry.verdict = ReviewVerdict.SCORE_ADJUSTED
                entry.adjusted_score = adj_score
                st.session_state.final_scores[entry.student_name] = adj_score
                st.session_state.review_index = min(idx + 1, len(entries) - 1)
                st.rerun()

        entry.teacher_notes = st.text_area(
            "教师备注",
            value=entry.teacher_notes,
            key=f"notes_{idx}",
        )

    # -- Final score table --
    st.divider()
    st.subheader("📊 最终得分表")

    if st.session_state.final_scores:
        df = pd.DataFrame(
            [
                {"姓名": name, "最终得分": score}
                for name, score in st.session_state.final_scores.items()
            ]
        )
        df = df.sort_values("最终得分", ascending=False)
        st.dataframe(df, use_container_width=True)

    c1, c2 = st.columns(2)
    with c1:
        if st.button("💾 导出审核报告 JSON", use_container_width=True):
            review_result = BatchReviewResult(
                question_id="Q1",
                total_papers=len(st.session_state.final_scores),
                flagged_count=len(entries),
                entries=entries,
                final_score_table=[
                    {"name": n, "score": s}
                    for n, s in st.session_state.final_scores.items()
                ],
            )
            st.download_button(
                "下载报告",
                data=review_result.model_dump_json(indent=2),
                file_name="phase5_review_report.json",
                mime="application/json",
            )
    with c2:
        if st.button("📋 导出最终得分 CSV", use_container_width=True):
            csv = "姓名,最终得分\n"
            for name, score in st.session_state.final_scores.items():
                csv += f"{name},{score}\n"
            st.download_button(
                "下载 CSV",
                data=csv,
                file_name="final_scores.csv",
                mime="text/csv",
            )

    # Statistics
    pending_count = sum(1 for e in entries if e.verdict == ReviewVerdict.PENDING)
    if pending_count > 0:
        st.warning(f"仍有 {pending_count} 条待审核记录。")
    else:
        st.success("所有标记记录已审核完毕！")
