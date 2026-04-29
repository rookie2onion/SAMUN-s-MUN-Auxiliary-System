"""Module 2: Webhook-triggered auto-grading & per-question task splitting.

Receives a COS file_key from the webhook, downloads the student submission JSON,
runs the v3.1 grading pipeline on all configured questions in parallel, and
persists per-question `question_tasks` rows keyed by blind_code for
double-blind reviewer distribution.
"""

import asyncio
import json
import os
import time
import traceback
import uuid

from logger import sys_logger


# ============ Reviewer Mapping (in-memory, admin-settable) ============

_reviewer_mapping: dict[str, str] | None = None


def get_reviewer_mapping() -> dict[str, str]:
    """Return a copy of the current reviewer mapping (loads from config on first call)."""
    global _reviewer_mapping
    if _reviewer_mapping is None:
        from config_loader import get_config
        _reviewer_mapping = dict(get_config().reviewer_mapping)
    return dict(_reviewer_mapping)


def set_reviewer_mapping(mapping: dict[str, str]) -> None:
    """Replace the in-memory reviewer mapping atomically."""
    global _reviewer_mapping
    _reviewer_mapping = dict(mapping)
    sys_logger.info(f"审阅人映射已更新: {_reviewer_mapping}")


# ============ Rubric Loading ============


def _load_rubrics_from_structured_answers() -> list[dict]:
    """Load compiled-rubric-shaped dicts from config/structured_answers.json.

    Converts universal_scoring_points → ScoringPoint-shaped dicts.
    Returns a list of rubric dicts (one entry; multi-question support via meta.questions).
    """
    from config_loader import get_config
    cfg = get_config()

    answers_path = cfg.structured_answers_path
    if not os.path.isfile(answers_path):
        sys_logger.warning(f"未找到 structured_answers.json ({answers_path})，使用空评分标准")
        return []

    with open(answers_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    meta = data.get("meta", {})
    question_ids = meta.get("questions", ["Q1"])

    universal = data.get("universal_scoring_points", [])
    rubrics: list[dict] = []

    for qid in question_ids:
        scoring_points = []
        for usp in universal:
            scoring_points.append({
                "id": usp.get("point_id", ""),
                "point_description": usp.get("description", ""),
                "max_score": float(usp.get("base_weight", 1.0)) * 10.0,
                "evidence_requirement": usp.get("rubric_note", ""),
            })
        rubrics.append({
        "question_id": qid,
        "title": meta.get("conference", ""),
        "question_text": f"{meta.get('conference', '')} — {qid}",
        "scoring_points": scoring_points,
        "discourse_weight": 20.0,
        "compiler_notes": "从 structured_answers.json 自动构建",
        "propositions": [],
    })

    return rubrics


async def _load_rubrics() -> list[dict]:
    """Async wrapper — loads rubrics in a thread to avoid blocking."""
    return await asyncio.to_thread(_load_rubrics_from_structured_answers)


def _wrap_html(annotated_body: str) -> str:
    """Wrap <mark>-annotated text in a self-contained HTML document with CSS tooltips."""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  body {{
    font-family: 'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;
    line-height:1.85;max-width:860px;margin:24px auto;padding:0 20px;
    color:#1e293b;background:#fafbfc;
  }}
  mark.hit-point {{
    background-color:#fef08a;cursor:help;border-bottom:2px dashed #ca8a04;
    padding:0 3px;border-radius:2px;position:relative;
  }}
  mark.hit-point:hover::after {{
    content:attr(title);position:absolute;left:0;bottom:calc(100% + 6px);
    background:#1e293b;color:#f8fafc;padding:6px 12px;border-radius:6px;
    font-size:13px;white-space:nowrap;z-index:100;
    box-shadow:0 4px 12px rgba(0,0,0,0.18);pointer-events:none;
  }}
</style>
</head>
<body>
{annotated_body}
</body>
</html>"""


# ============ Core Background Task ============


async def process_and_split_submission(file_key: str) -> None:
    """Download a student submission from COS, grade all questions, split into tasks.

    Called by the webhook via FastAPI BackgroundTasks. Runs entirely in the
    background — the webhook returns 200 immediately.

    Flow:
      1. Download + parse submission JSON from COS
      2. Upsert submissions row (with blind_code), delete old question_tasks if re-upload
      3. Load rubrics, build StudentPaper from parsed content
      4. Grade every question in parallel via NeuroSymbolicPipeline
      5. Insert one question_tasks row per question, assigned to reviewer
      6. Mark submission COMPLETED (or FAILED on error)
    """
    from cos_gateway import get_json
    from schemas import StudentPaper

    from db import (
        submission_upsert,
        submission_get,
        question_tasks_delete_by_submission,
        question_task_insert,
    )

    sys_logger.info(f"[Submissions] 开始处理: {file_key}")

    # ---- 1. Download + parse ----
    try:
        submission_data = await get_json(file_key)
    except Exception as exc:
        sys_logger.error(f"[Submissions] COS 下载失败 [{file_key}]: {exc}")
        return

    parsed = submission_data.get("parsed_content", {})
    conference = submission_data.get("conference", "")
    committee = submission_data.get("committee", "")
    student_name = submission_data.get("student_name", "")
    delegate_id = submission_data.get("delegate_id", "")
    paper_id = submission_data.get("paper_id", "")

    # ---- 2. Upsert with blind_code ----
    blind_code = uuid.uuid4().hex[:6].upper()

    existing = await submission_get(file_key)
    if existing is not None:
        deleted = await question_tasks_delete_by_submission(file_key)
        sys_logger.info(
            f"[Submissions] 覆盖模式: 删除 {deleted} 条旧 QuestionTasks (submission={file_key})"
        )
        blind_code = existing.get("blind_code", blind_code)

    await submission_upsert({
        "submission_id": file_key,
        "conference": conference,
        "committee": committee,
        "student_name": student_name,
        "delegate_id": delegate_id,
        "blind_code": blind_code,
        "status": "GRADING",
        "paper_id": paper_id,
    })

    # ---- 3. Build StudentPaper ----
    paper = StudentPaper(
        venue=parsed.get("会场", ""),
        name=parsed.get("姓名", student_name),
        first_choice=parsed.get("第一志愿", ""),
        second_choice=parsed.get("第二志愿", ""),
        third_choice=parsed.get("第三志愿", ""),
        bind_partner=parsed.get("绑定双代", ""),
        seat_list=parsed.get("席位列表", []),
        exam_full_text=parsed.get("试卷全文", ""),
    )

    # ---- 4. Load rubrics ----
    rubrics = await _load_rubrics()
    if not rubrics:
        sys_logger.error(f"[Submissions] 无可用评分标准，无法批改 [{file_key}]")
        await submission_upsert({**existing_or_empty(file_key), "status": "FAILED"})
        return

    # ---- 5. Grade all questions in parallel ----
    from pipeline import NeuroSymbolicPipeline
    from schemas import CompiledRubric, ScoringPoint

    async def grade_one(rb: dict):
        qid = rb["question_id"]
        rubric = CompiledRubric(
            question_id=qid,
            title=rb.get("title", ""),
            scoring_points=[ScoringPoint(**sp) for sp in rb.get("scoring_points", [])],
            discourse_weight=float(rb.get("discourse_weight", 20.0)),
            compiler_notes=rb.get("compiler_notes", ""),
            propositions=rb.get("propositions", []),
        )

        pipeline = NeuroSymbolicPipeline()
        pipeline.set_rubric(rubric)

        try:
            result = await pipeline.process_single(paper)
        except Exception as exc:
            sys_logger.error(f"[Submissions] 批改失败 [{file_key} / {qid}]: {exc}")
            return {"question_id": qid, "error": str(exc)}

        extraction = result.extraction
        score = result.score

        annotated_raw = extraction.annotated_text if extraction else ""
        return {
            "question_id": qid,
            "question_text": rb.get("question_text", f"{rb.get('title', '')} — {qid}"),
            "student_name": paper.name,
            "final_score": score.final_score if score else 0,
            "point_evaluations": [
                {
                    "point_id": pe.point_id,
                    "is_hit": pe.is_hit,
                    "reasoning": pe.reasoning,
                    "evidence_quote": pe.evidence_quote,
                    "quote_verified": pe.quote_verified,
                }
                for pe in (extraction.point_evaluations if extraction else [])
            ],
            "discourse_score": {
                "score": extraction.discourse_score.score if extraction else 0,
                "comments": extraction.discourse_score.comments if extraction else "",
            },
            "score_breakdown": score.breakdown if score else {},
            "annotated_text": annotated_raw,
            "annotated_html_document": _wrap_html(annotated_raw) if annotated_raw else "",
            "has_evidence_hallucination": extraction.has_evidence_hallucination if extraction else False,
            "flags_for_review": result.flags_for_review,
        }

    tasks = [grade_one(rb) for rb in rubrics]
    per_question_results = await asyncio.gather(*tasks, return_exceptions=True)

    # ---- 6. Insert QuestionTasks with reviewer assignment ----
    reviewer_map = get_reviewer_mapping()
    inserted = 0

    for i, result in enumerate(per_question_results):
        if isinstance(result, BaseException):
            qid = rubrics[i]["question_id"] if i < len(rubrics) else f"Q{i+1}"
            sys_logger.error(f"[Submissions] 异步任务崩溃 [{file_key} / {qid}]: {result}")
            continue

        qid = result.get("question_id", f"Q{i + 1}")
        reviewer = reviewer_map.get(qid, reviewer_map.get("default", "unassigned"))

        task_record = {
            "task_id": uuid.uuid4().hex,
            "submission_id": file_key,
            "question_id": qid,
            "reviewer_id": reviewer,
            "ai_evaluation_json": result,
            "human_score": None,
            "status": "PENDING_REVIEW",
            "paper_id": paper_id,
        }

        try:
            await question_task_insert(task_record)
            inserted += 1
        except Exception as exc:
            sys_logger.error(f"[Submissions] 写入 QuestionTask 失败 [{file_key} / {qid}]: {exc}")

    # ---- 7. Mark complete ----
    await submission_upsert({
        "submission_id": file_key,
        "conference": conference,
        "committee": committee,
        "student_name": student_name,
        "delegate_id": delegate_id,
        "blind_code": blind_code,
        "status": "COMPLETED" if inserted > 0 else "FAILED",
        "paper_id": paper_id,
    })

    sys_logger.info(
        f"[Submissions] 处理完成: {file_key} "
        f"(blind={blind_code}, 题目数={len(rubrics)}, 入库={inserted})"
    )


def existing_or_empty(file_key: str) -> dict:
    """Minimal fallback record when a submission row wasn't found yet."""
    return {
        "submission_id": file_key,
        "conference": "", "committee": "",
        "student_name": "", "delegate_id": "",
        "blind_code": "", "status": "FAILED",
        "paper_id": "",
    }
