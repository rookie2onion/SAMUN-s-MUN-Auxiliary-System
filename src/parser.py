import json
import os
import re
import sys
from typing import Optional

import docx

from schemas import StudentPaper, TeacherTestPaper, ExtractedQuestion


def parse_mun_docx(file_path: str) -> dict:
    """Parse a .docx MUN paper into a raw dict.

    Returns dict with keys: 会场, 姓名, 第一志愿, 第二志愿, 第三志愿,
    绑定双代, 席位列表, 试卷全文.
    """
    try:
        doc = docx.Document(file_path)
    except Exception as e:
        print(f"无法读取文件: {e}")
        sys.exit(1)
        
    parsed_data = {
        "会场": "",
        "姓名": "",
        "第一志愿": "",
        "第二志愿": "",
        "第三志愿": "",
        "绑定双代": "",
        "席位列表": [],
        "试卷全文": ""
    }
    
    title_lines = []
    seat_matrix_lines = []
    exam_content_lines = []
    
    found_first_header = False
    is_in_seat_matrix = False
    is_skipping_instructions = False
    
    keywords = {
        "姓名": ["姓名", "代表姓名", "学生姓名"],
        "第一志愿": ["第一志愿", "志愿一", "一志愿"],
        "第二志愿": ["第二志愿", "志愿二", "二志愿"],
        "第三志愿": ["第三志愿", "志愿三", "三志愿"],
        "绑定双代": ["绑定双代", "绑定双待", "双代表绑定", "双代绑定", "双代表"],
    }

    def _clean_field_value(text: str, aliases: list[str]) -> str:
        """Remove label prefixes and parenthetical notes from a field value."""
        clean = text
        for alias in aliases:
            clean = clean.replace(alias, "")
        clean = re.sub(r'[\(（].*?[\)）]', '', clean)
        clean = clean.replace("：", "").replace(":", "").strip()
        if clean in ("无", "无则忽略", "/", "无绑定", "否", "没有", "未绑定"):
            clean = ""
        return clean

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
            
        matched_key = None
        for key, aliases in keywords.items():
            if any(alias in text for alias in aliases) and len(text) < 50:
                matched_key = key
                break
        
        if matched_key:
            if not parsed_data.get(matched_key):
                found_first_header = True
                clean_text = _clean_field_value(text, keywords[matched_key])
                # Handle 双代 where name might follow the label on same line
                if matched_key == "绑定双代" and not clean_text:
                    # Check if the label was followed by a name (e.g. "双代表：张三")
                    for alias in keywords[matched_key]:
                        if alias in text:
                            remainder = text.split(alias, 1)[-1]
                            remainder = re.sub(r'[\(（].*?[\)）]', '', remainder)
                            remainder = remainder.replace("：", "").replace(":", "").strip()
                            if remainder and remainder not in ("无", "无则忽略", "/"):
                                clean_text = remainder
                            break
                parsed_data[matched_key] = clean_text
                continue

        if not found_first_header:
            title_lines.append(text)
            continue

        if "席位表" in text or "席位列表" in text:
            is_in_seat_matrix = True
            is_skipping_instructions = False
            continue

        if "注意事项" in text or "答题说明" in text:
            is_in_seat_matrix = False
            is_skipping_instructions = True
            continue

        if (
            text.startswith("一、")
            or text.startswith("1.")
            or text.startswith("1、")
            or "材料题" in text
            or "测试内容" in text
        ):
            is_in_seat_matrix = False
            is_skipping_instructions = False

        if is_in_seat_matrix:
            seat_name = text.split(",")[0].split("，")[0].strip()
            seat_matrix_lines.append(seat_name)
        elif is_skipping_instructions:
            pass
        else:
            exam_content_lines.append(text)
                
    parsed_data["会场"] = " ".join(title_lines).strip()
    parsed_data["试卷全文"] = "\n".join(exam_content_lines).strip()
    parsed_data["席位列表"] = seat_matrix_lines

    return parsed_data


def parse_to_student_paper(file_path: str) -> Optional[StudentPaper]:
    """Parse a .docx and return a StudentPaper Pydantic model."""
    try:
        raw = parse_mun_docx(file_path)
    except Exception:
        return None
    return StudentPaper(
        venue=raw.get("会场", ""),
        name=raw.get("姓名", "未知姓名"),
        first_choice=raw.get("第一志愿", ""),
        second_choice=raw.get("第二志愿", ""),
        third_choice=raw.get("第三志愿", ""),
        bind_partner=raw.get("绑定双代", ""),
        seat_list=raw.get("席位列表", []),
        exam_full_text=raw.get("试卷全文", ""),
    )


def parse_batch_to_json(papers_dir: str) -> list[StudentPaper]:
    """Parse all .docx files in a directory, return StudentPaper list."""
    if not os.path.isdir(papers_dir):
        raise FileNotFoundError(f"试卷目录不存在: {papers_dir}")
    docx_files = sorted(
        f for f in os.listdir(papers_dir)
        if f.endswith(".docx") and not f.startswith("~")
    )
    papers: list[StudentPaper] = []
    for fname in docx_files:
        paper = parse_to_student_paper(os.path.join(papers_dir, fname))
        if paper is not None:
            papers.append(paper)
    return papers


# ---------------------------------------------------------------------------
# LLM-based teacher test parsing (Phase 0 — question extraction)
# ---------------------------------------------------------------------------

_QUESTION_EXTRACTION_PROMPT = (
    "你是一位考试命题专家。你的任务是从学术测试文档中提取所有题目。\n\n"
    "## 提取规则\n"
    "1. 只提取题目本身，忽略学生的作答内容\n"
    "2. 忽略文档中的无效信息：QQ号、微信号、手机号、链接URL、格式说明、注意事项\n"
    "3. 如果文档中有「材料题」「测试内容」「一、材料题」等标记，题目在该标记之后\n"
    "4. 题目通常以数字编号（1. / 2. / 一、/ 二、）开头\n"
    "5. 尽量识别每道题的分值标注（如「（20分）」「共40分」），未标注则默认10分\n"
    "6. 如果文档含有标题（如「2026XX会议学术测试」），提取为 title\n"
    "7. 如果文档含有背景材料（「背景材料」「阅读材料」之后的内容），提取为 background_material\n"
    "8. 如果文档含有答题说明，提取为 instructions\n\n"
    "## 输出格式\n"
    "严格输出合法 JSON（无 Markdown 代码块），结构如下：\n"
    "{\n"
    '  "title": "试卷标题（没有则为空字符串）",\n'
    '  "background_material": "背景材料全文（没有则为空字符串）",\n'
    '  "instructions": "答题说明/注意事项（没有则为空字符串）",\n'
    '  "questions": [\n'
    '    {\n'
    '      "question_number": 1,\n'
    '      "question_id": "Q1",\n'
    '      "question_text": "完整的题目内容（只含题目，不含学生答案）",\n'
    '      "max_score": 25.0\n'
    '    }\n'
    '  ]\n'
    "}\n"
)


def _extract_raw_text(file_path: str) -> str:
    """Extract all text from a .docx file (paragraphs + tables)."""
    doc = docx.Document(file_path)
    parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                text = cell.text.strip()
                if text:
                    parts.append(text)
    return "\n".join(parts)


def _parse_llm_json(raw: str) -> dict | None:
    """Parse LLM output into a dict, handling markdown fences and trailing commas."""
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    # Strip ```json ... ``` fences
    m = re.match(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Find first { ... }
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        candidate = re.sub(r",\s*([}\]])", r"\1", m.group(0))
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    return None


def extract_questions_with_llm(
    file_path: str,
    api_key: str | None = None,
    model: str | None = None,
) -> TeacherTestPaper | None:
    """Extract and classify questions from a teacher test .docx using LLM.

    Sends the raw document text to the LLM for structured question extraction.
    Falls back to treating the whole text as a single question on failure.
    """
    import time as _time

    from openai import OpenAI

    from config_loader import get_config

    raw_text = _extract_raw_text(file_path)
    if not raw_text:
        return None

    cfg = get_config()
    actual_key = api_key or cfg.api_key
    actual_model = model or cfg.llm_model

    if not actual_key:
        # No API key available — fallback: return raw text as single question
        return TeacherTestPaper(
            title="", background_material="", instructions="",
            questions=[
                ExtractedQuestion(
                    question_number=1, question_id="Q1",
                    question_text=raw_text,
                )
            ],
        )

    client = OpenAI(api_key=actual_key, base_url=cfg.api_base_url)
    user_message = f"<文档原文>\n{raw_text}\n</文档原文>"

    for attempt in range(3):
        try:
            completion = client.chat.completions.create(
                model=actual_model,
                messages=[
                    {"role": "system", "content": _QUESTION_EXTRACTION_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                response_format={"type": "json_object"},
                temperature=0.1,
                seed=42,
            )
            raw_output = completion.choices[0].message.content or ""
            data = _parse_llm_json(raw_output)
            if data and isinstance(data.get("questions"), list) and len(data["questions"]) > 0:
                questions = []
                for item in data["questions"]:
                    questions.append(ExtractedQuestion(
                        question_number=item.get("question_number", len(questions) + 1),
                        question_id=item.get("question_id", f"Q{len(questions) + 1}"),
                        question_text=item.get("question_text", ""),
                        max_score=float(item.get("max_score", 10.0)),
                    ))
                return TeacherTestPaper(
                    title=data.get("title", ""),
                    background_material=data.get("background_material", ""),
                    instructions=data.get("instructions", ""),
                    questions=questions,
                )
            raise ValueError("LLM returned empty or invalid question list")
        except Exception as e:
            if attempt == 2:
                # Final fallback: treat whole text as a single question
                return TeacherTestPaper(
                    title="", background_material="", instructions="",
                    questions=[
                        ExtractedQuestion(
                            question_number=1, question_id="Q1",
                            question_text=raw_text,
                        )
                    ],
                )
            _time.sleep(2 ** attempt)

    return None  # unreachable


def parse_teacher_test(file_path: str) -> TeacherTestPaper:
    """Parse a teacher's test .docx — uses LLM for question extraction.

    The LLM handles: noise removal, question boundary detection, and preamble classification.
    """
    result = extract_questions_with_llm(file_path)
    if result is None:
        raise ValueError("无法从试卷中提取题目，请检查文件格式。")
    return result


if __name__ == "__main__":
    result = parse_mun_docx("test.docx")
    print(json.dumps(result, ensure_ascii=False, indent=2))