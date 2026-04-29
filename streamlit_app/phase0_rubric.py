"""Phase 0: Rubric Compiler — Streamlit Interface.

Teachers enter their scoring rubric in natural language.
The LLM compiles it into structured JSON ready for the pipeline.
"""

import json
import os
import sys

import streamlit as st

# Ensure src/ is on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from rubric_compiler import RubricCompiler
from config_loader import get_config

cfg = get_config()

st.set_page_config(
    page_title="Phase 0 — Rubric 编译器",
    page_icon="📋",
    layout="wide",
)

st.title("📋 Phase 0: Rubric 编译器")
st.caption("将教师的自然语言评分标准编译为结构化 JSON，供下游流水线使用。")

# -- Sidebar: config summary --
with st.sidebar:
    st.header("⚙️ 当前配置")
    st.metric("LLM 模型", cfg.llm_model)
    st.metric("API 端点", cfg.api_base_url)
    st.divider()
    st.header("📖 使用说明")
    st.markdown("""
    1. 在左侧文本区输入评分标准（自然语言）
    2. 点击「编译 Rubric」
    3. 检查右侧生成的 JSON
    4. 可手动编辑 JSON 后保存
    """)

# -- Layout: left = input, right = output --
col_left, col_right = st.columns([1, 1])

with col_left:
    st.subheader("📝 教师输入")

    question_id = st.text_input("题目 ID", value="Q1", help="如 Q1, Q2, Q3")

    teacher_input = st.text_area(
        "评分标准（自然语言）",
        height=300,
        placeholder=(
            "示例 STANCE 题型：\n"
            "本题为委内瑞拉紧急会议立场推演题。学生需代表本国推演在联合国安理会上的正式立场。\n"
            "核心不可接受结论：同时主张国家主权绝对性和人道主义干涉义务——这构成逻辑矛盾。\n"
            "评分维度：\n"
            "1. 数据要素(Data) - 是否准确引用背景文件中的事实（权重30%）\n"
            "2. 保证要素(Warrant) - 推理链条是否完整（权重40%）\n"
            "3. 主张要素(Claim) - 结论是否清晰可操作（权重30%）\n\n"
            "示例 MATERIAL 题型：\n"
            "本题为国际法材料解析题。学生需从背景文件中提取关键法律论据。\n"
            "评分维度：\n"
            "1. 识别《联合国宪章》第七章适用条件（权重25%）\n"
            "2. 识别人道主义干涉的先例约束（权重25%）\n"
            "3. 识别安理会决议的约束力层级（权重25%）\n"
            "4. 识别区域组织授权的合法性边界（权重25%）"
        ),
    )

    compile_btn = st.button("🔨 编译 Rubric", type="primary", use_container_width=True)

    if "compiled_json_str" not in st.session_state:
        st.session_state.compiled_json_str = ""
    if "compiled_rubric" not in st.session_state:
        st.session_state.compiled_rubric = None

with col_right:
    st.subheader("📊 编译结果")

    if compile_btn:
        if not teacher_input.strip():
            st.error("请先输入评分标准。")
        else:
            with st.spinner("正在调用 LLM 编译 Rubric..."):
                compiler = RubricCompiler()
                rubric = compiler.compile(teacher_input, question_id)

                if rubric is None:
                    st.error("Rubric 编译失败，请检查 API Key 或重试。")
                else:
                    st.session_state.compiled_rubric = rubric
                    st.session_state.compiled_json_str = rubric.model_dump_json(
                        indent=2, exclude={"raw_teacher_input"}
                    )
                    st.success("编译成功！请检查并编辑下方 JSON。")

    if st.session_state.compiled_json_str:
        edited_json = st.text_area(
            "Rubric JSON（可手动编辑）",
            value=st.session_state.compiled_json_str,
            height=400,
            key="rubric_json_editor",
        )

        # Validate edited JSON
        try:
            json.loads(edited_json)
            st.success("JSON 格式有效 ✓")
        except json.JSONDecodeError as e:
            st.error(f"JSON 格式错误: {e}")

        c1, c2 = st.columns(2)
        with c1:
            if st.button("💾 保存 Rubric", use_container_width=True):
                try:
                    validated = json.loads(edited_json)
                    validated["question_id"] = question_id
                    validated["raw_teacher_input"] = teacher_input
                    save_dir = os.path.join(os.path.dirname(__file__), "..", "config", "rubrics")
                    os.makedirs(save_dir, exist_ok=True)
                    save_path = os.path.join(save_dir, f"rubric_{question_id}.json")
                    with open(save_path, "w", encoding="utf-8") as f:
                        json.dump(validated, f, ensure_ascii=False, indent=2)
                    st.session_state.compiled_json_str = json.dumps(validated, ensure_ascii=False, indent=2)
                    st.success(f"已保存至 {save_path}")
                except Exception as e:
                    st.error(f"保存失败: {e}")
        with c2:
            if st.button("📋 复制 JSON", use_container_width=True):
                # Streamlit doesn't have native clipboard, show it
                st.info("请选中上方 JSON 文本后 Ctrl+C 复制")

# -- Bottom: preview parsed structure --
if st.session_state.compiled_rubric:
    st.divider()
    st.subheader("🔍 编译结果结构化预览")
    rubric = st.session_state.compiled_rubric
    c1, c2, c3 = st.columns(3)

    with c1:
        st.metric("题目类型", rubric.question_type.value)
        st.metric("题目 ID", rubric.question_id)
        st.metric("标题", rubric.title or "（未设置）")

    with c2:
        st.markdown("**严格实体 (Z3 变量)**")
        if rubric.strict_entities:
            for e in rubric.strict_entities:
                st.markdown(f"- `{e.id}`: {e.name} (`{e.formal_def}`)")
        else:
            st.caption("（无）")

    with c3:
        st.markdown("**不可接受结论**")
        if rubric.unacceptable_outcomes:
            for o in rubric.unacceptable_outcomes:
                st.markdown(f"- `{o.id}`: {o.description}")
        else:
            st.caption("（无）")

    st.markdown("**评分点**")
    if rubric.scoring_points:
        import pandas as pd

        rows = []
        for p in rubric.scoring_points:
            rows.append({
                "ID": p.point_id,
                "描述": p.description,
                "权重": p.base_weight,
                "图尔敏角色": p.toulmin_role or "-",
                "溯源域": p.required_quote_domain or "-",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True)
