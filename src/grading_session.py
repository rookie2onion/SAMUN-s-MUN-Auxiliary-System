"""Grading Session Orchestrator — unified COS-based batch + auto-grading.

Replaces the ZIP-based run_full_workflow for paper-scoped grading sessions.
When an admin starts a grading session for a paper:
  1. Existing COS submissions are batch-graded (catch-up phase)
  2. New COS arrivals are auto-graded while the session is active
  3. All results go to question_tasks (consumed by the double-blind workbench)
  4. Admin stops the session, then triggers seat allocation separately.
"""

import asyncio
import json
import os
import time
import traceback
import uuid

from logger import sys_logger


# ============ SSE Session Queues (in-process streaming) ============

_session_queues: dict[str, asyncio.Queue] = {}


def _get_or_create_session_queue(session_id: str) -> asyncio.Queue:
    if session_id not in _session_queues:
        _session_queues[session_id] = asyncio.Queue()
    return _session_queues[session_id]


async def _sse_push_session(session_id: str, event: dict) -> None:
    q = _get_or_create_session_queue(session_id)
    await q.put(event)


def _sse_cleanup_session(session_id: str) -> None:
    async def _delayed():
        await asyncio.sleep(300)
        q = _session_queues.pop(session_id, None)
        if q:
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
    asyncio.create_task(_delayed())


def get_session_queue(session_id: str) -> asyncio.Queue | None:
    return _session_queues.get(session_id)


# ============ Rubric Loading ============


async def _build_rubrics_from_paper_questions(paper_id: str) -> list[dict]:
    """Load compiled rubrics from paper_questions table for all questions on a paper."""
    from db import paper_question_get_by_paper

    questions = await paper_question_get_by_paper(paper_id)
    if not questions:
        raise ValueError(f"试卷 {paper_id} 没有题目")

    rubrics: list[dict] = []
    for q in sorted(questions, key=lambda x: x["question_number"]):
        rubric_json = q["rubric_json"]
        if isinstance(rubric_json, str):
            rubric_json = json.loads(rubric_json)
        qid = f"Q{q['question_number']}"
        rubric_json["question_id"] = qid
        rubric_json["question_text"] = q["question_text"]
        rubrics.append(rubric_json)

    return rubrics


# ============ Grader Assignment ============


def _assign_graders(question_ids: list[str], grader_ids: list[str]) -> dict[str, str]:
    """Round-robin assignment of graders to questions.

    If grader_ids has exactly 1 entry, all questions go to that grader.
    """
    if not grader_ids:
        return {qid: "unassigned" for qid in question_ids}
    if len(grader_ids) == 1:
        return {qid: grader_ids[0] for qid in question_ids}
    return {qid: grader_ids[i % len(grader_ids)] for i, qid in enumerate(question_ids)}


# ============ HTML Wrapping ============


def _wrap_html(annotated_body: str) -> str:
    if not annotated_body:
        return ""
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


# ============ Single-Submission Grading ============


async def _grade_one_submission(
    file_key: str,
    paper_id: str,
    rubrics: list[dict],
    grader_assignments: dict[str, str],
) -> int:
    """Download a COS submission, grade all questions, insert question_tasks rows.

    Returns the number of question_tasks rows inserted.
    """
    from cos_gateway import get_json
    from schemas import StudentPaper, CompiledRubric, ScoringPoint
    from db import submission_upsert, submission_get, question_tasks_delete_by_submission, question_task_insert
    from pipeline import NeuroSymbolicPipeline

    # 1. Download + parse
    try:
        submission_data = await get_json(file_key)
    except Exception as exc:
        sys_logger.error(f"[GradingSession] COS 下载失败 [{file_key}]: {exc}")
        return 0

    parsed = submission_data.get("parsed_content", {})
    conference = submission_data.get("conference", "")
    committee = submission_data.get("committee", "")
    student_name = submission_data.get("student_name", "")
    delegate_id = submission_data.get("delegate_id", "")

    # 2. Upsert with blind_code
    blind_code = uuid.uuid4().hex[:6].upper()
    existing = await submission_get(file_key)
    if existing is not None:
        deleted = await question_tasks_delete_by_submission(file_key)
        if deleted:
            sys_logger.info(f"[GradingSession] 覆盖: 删除 {deleted} 条旧 QuestionTasks ({file_key})")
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

    # 3. Build StudentPaper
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

    # 4. Grade all questions in parallel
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
            sys_logger.error(f"[GradingSession] 批改失败 [{file_key} / {qid}]: {exc}")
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
            "annotated_html_document": _wrap_html(annotated_raw),
            "has_evidence_hallucination": extraction.has_evidence_hallucination if extraction else False,
            "flags_for_review": result.flags_for_review,
        }

    tasks = [grade_one(rb) for rb in rubrics]
    per_question_results = await asyncio.gather(*tasks, return_exceptions=True)

    # 5. Insert question_tasks
    inserted = 0
    for i, result in enumerate(per_question_results):
        if isinstance(result, BaseException):
            qid = rubrics[i]["question_id"] if i < len(rubrics) else f"Q{i + 1}"
            sys_logger.error(f"[GradingSession] 异步任务崩溃 [{file_key} / {qid}]: {result}")
            continue

        qid = result.get("question_id", f"Q{i + 1}")
        reviewer = grader_assignments.get(qid, "unassigned")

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
            sys_logger.error(f"[GradingSession] 写入 QuestionTask 失败 [{file_key} / {qid}]: {exc}")

    # 6. Mark submission complete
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

    return inserted


# ============ Public API ============


async def start_grading_session(
    paper_id: str,
    session_id: str,
    grader_ids: list[str],
    seats_config: dict[str, int] | None = None,
) -> None:
    """Start a grading session: batch-grade existing COS submissions, then stay active.

    Called as a BackgroundTask from POST /api/papers/{paper_id}/grading/start.
    """
    from db import (
        grading_session_update,
        paper_update,
        paper_question_get_by_paper,
    )

    seats_config = seats_config or {}

    sys_logger.info(f"[GradingSession] 启动会话 {session_id} (paper={paper_id}, graders={grader_ids})")

    # 1. Load rubrics + assign graders
    rubrics = await _build_rubrics_from_paper_questions(paper_id)
    question_ids = [rb["question_id"] for rb in rubrics]
    grader_assignments = _assign_graders(question_ids, grader_ids)

    # Store assignments in session config
    await grading_session_update(session_id, status="auto_grading", config_json={
        "grader_ids": grader_ids,
        "grader_assignments": grader_assignments,
        "seats_config": seats_config,
        "question_ids": question_ids,
    })
    await paper_update(paper_id, status="grading")

    # 2. Fetch all COS submissions for this paper
    from db import get_db
    db = await get_db()
    cur = await db.execute(
        "SELECT submission_id FROM submissions WHERE paper_id = ? AND status != 'COMPLETED'",
        (paper_id,),
    )
    submission_rows = await cur.fetchall()
    submission_ids = [row[0] for row in submission_rows]

    total = len(submission_ids)
    sys_logger.info(f"[GradingSession] 会话 {session_id}: 发现 {total} 份已有 COS 提交")

    # 3. Batch grade each submission
    completed = 0
    for i, file_key in enumerate(submission_ids):
        try:
            inserted = await _grade_one_submission(file_key, paper_id, rubrics, grader_assignments)
            if inserted > 0:
                completed += 1
        except Exception as exc:
            sys_logger.error(f"[GradingSession] 批改失败 [{file_key}]: {exc}\n{traceback.format_exc()}")

        await _sse_push_session(session_id, {
            "type": "batch_progress",
            "graded": i + 1,
            "total": total,
            "submission_id": file_key,
        })

    # 4. Session stays in auto_grading for future webhook arrivals
    await grading_session_update(session_id, config_json={
        "grader_ids": grader_ids,
        "grader_assignments": grader_assignments,
        "seats_config": seats_config,
        "question_ids": question_ids,
        "catch_up_completed": completed,
        "catch_up_total": total,
    })

    await _sse_push_session(session_id, {
        "type": "session_status",
        "status": "auto_grading",
        "catch_up_completed": completed,
        "catch_up_total": total,
    })

    sys_logger.info(
        f"[GradingSession] 会话 {session_id} 追批完成: {completed}/{total}. "
        f"会话保持 auto_grading 等待新提交."
    )


async def process_submission_for_session(file_key: str, paper_id: str) -> None:
    """Auto-grade a newly arrived COS submission for an active grading session.

    Called by the webhook handler when a session is auto_grading.
    """
    from db import grading_session_get_by_paper

    session = await grading_session_get_by_paper(paper_id)
    if not session or session["status"] != "auto_grading":
        sys_logger.info(f"[GradingSession] 无活跃会话，跳过自动批改: {file_key}")
        return

    session_id = session["session_id"]
    config = session["config_json"]
    grader_assignments = config.get("grader_assignments", {})

    rubrics = await _build_rubrics_from_paper_questions(paper_id)

    sys_logger.info(f"[GradingSession] 会话 {session_id}: 自动批改新提交 {file_key}")
    inserted = await _grade_one_submission(file_key, paper_id, rubrics, grader_assignments)

    await _sse_push_session(session_id, {
        "type": "submission_graded",
        "submission_id": file_key,
        "questions_graded": inserted,
    })


async def stop_grading_session(paper_id: str) -> dict | None:
    """Stop auto-grading for a paper. Subsequent COS events will be ignored."""
    from db import grading_session_get_by_paper, grading_session_update, paper_update, get_db

    session = await grading_session_get_by_paper(paper_id)
    if not session:
        return None
    if session["status"] != "auto_grading":
        raise RuntimeError(f"会话状态为 {session['status']}，无法停止")

    now = time.time()
    await grading_session_update(session["session_id"], status="stopped", stopped_at=now)
    await paper_update(paper_id, status="grading_stopped")

    # Count progress
    db = await get_db()
    cur = await db.execute(
        "SELECT status, COUNT(*) FROM question_tasks WHERE paper_id = ? GROUP BY status",
        (paper_id,),
    )
    status_counts = {row[0]: row[1] for row in await cur.fetchall()}

    await _sse_push_session(session["session_id"], {
        "type": "session_status",
        "status": "stopped",
    })
    _sse_cleanup_session(session["session_id"])

    return {
        "session_id": session["session_id"],
        "paper_id": paper_id,
        "status": "stopped",
        "question_task_counts": status_counts,
    }


async def start_allocation_phase(
    paper_id: str,
    seats_config: dict[str, int] | None = None,
    rules: dict | None = None,
    manual_overrides: dict[str, str] | None = None,
    seed: int | None = None,
) -> dict:
    """Aggregate question_tasks scores, run seat allocation, mark session completed.

    Called from POST /api/papers/{paper_id}/allocation/start.
    """
    from db import (
        grading_session_get_by_paper,
        grading_session_update,
        paper_update,
        get_db,
    )
    from schemas import StudentProfile, AllocationRules
    from seat_allocator import allocate_seats_v3

    session = await grading_session_get_by_paper(paper_id)
    if not session:
        raise RuntimeError("未找到批改会话")
    if session["status"] not in ("stopped",):
        raise RuntimeError(f"会话状态为 {session['status']}，需先停止自动批改")

    seats_config = seats_config or session["config_json"].get("seats_config", {})
    rules = rules or {}
    manual_overrides = manual_overrides or {}

    await grading_session_update(session["session_id"], status="allocating")

    # Aggregate scores from question_tasks by student
    db = await get_db()
    cur = await db.execute(
        """SELECT qt.submission_id, qt.question_id, qt.ai_evaluation_json, qt.human_score,
                  s.student_name, s.blind_code
           FROM question_tasks qt
           JOIN submissions s ON s.submission_id = qt.submission_id
           WHERE qt.paper_id = ?
           ORDER BY s.student_name, qt.question_id""",
        (paper_id,),
    )
    rows = await cur.fetchall()

    if not rows:
        raise RuntimeError("没有可用的批改结果进行席位分配")

    # Aggregate per student
    students_map: dict[str, dict] = {}
    for row in rows:
        submission_id, question_id, ai_eval_json, human_score, student_name, blind_code = row
        ai_eval = json.loads(ai_eval_json) if isinstance(ai_eval_json, str) else ai_eval_json

        if student_name not in students_map:
            students_map[student_name] = {
                "name": student_name,
                "first_choice": "",
                "second_choice": "",
                "third_choice": "",
                "bind_partner": "",
                "score": 0.0,
                "per_question_scores": {},
                "question_count": 0,
            }

        # Use human_score if available, else AI score
        score = human_score if human_score is not None else ai_eval.get("final_score", 0)
        students_map[student_name]["per_question_scores"][question_id] = score
        students_map[student_name]["question_count"] += 1

    # Build StudentProfile list
    profiles: list[StudentProfile] = []
    for name, data in students_map.items():
        q_scores = data["per_question_scores"]
        if q_scores:
            avg_score = sum(q_scores.values()) / len(q_scores)
        else:
            avg_score = 0.0

        # Try to get preferences from the first submission's parsed content
        # Fall back to empty strings if not available
        profiles.append(StudentProfile(
            name=name,
            grade="",
            gender="",
            first_choice=data.get("first_choice", ""),
            second_choice=data.get("second_choice", ""),
            third_choice=data.get("third_choice", ""),
            bind_partner=data.get("bind_partner", ""),
            score=round(avg_score, 1),
            score_source="grading_session",
            per_question_scores=q_scores,
        ))

    # Get preferences from submissions for each student
    for profile in profiles:
        cur2 = await db.execute(
            "SELECT student_name FROM submissions WHERE paper_id = ? AND student_name = ? LIMIT 1",
            (paper_id, profile.name),
        )
        sub_row = await cur2.fetchone()
        if sub_row:
            # Try to get from COS
            try:
                from cos_gateway import get_json
                file_key = None
                cur3 = await db.execute(
                    "SELECT submission_id FROM submissions WHERE paper_id = ? AND student_name = ? LIMIT 1",
                    (paper_id, profile.name),
                )
                key_row = await cur3.fetchone()
                if key_row:
                    file_key = key_row[0]
                    sub_data = await get_json(file_key)
                    parsed = sub_data.get("parsed_content", {})
                    profile.first_choice = parsed.get("第一志愿", profile.first_choice)
                    profile.second_choice = parsed.get("第二志愿", profile.second_choice)
                    profile.third_choice = parsed.get("第三志愿", profile.third_choice)
                    profile.bind_partner = parsed.get("绑定双代", profile.bind_partner)
            except Exception:
                pass  # COS fetch failed, keep empty preferences

    # Run allocation
    alloc_rules = AllocationRules(
        rule1_binding_priority=rules.get("rule1_binding_priority", True),
        rule2_score_priority=rules.get("rule2_score_priority", True),
        rule3_random_grouping=rules.get("rule3_random_grouping", True),
        special_rules=rules.get("special_rules", []),
    )

    result = allocate_seats_v3(
        students=profiles,
        available_seats=seats_config,
        rules=alloc_rules,
        manual_overrides=manual_overrides,
        seed=seed,
    )

    # Finalize
    await grading_session_update(session["session_id"], status="completed",
                                  config_json={**session["config_json"],
                                               "allocation_result": result})
    await paper_update(paper_id, status="allocated")

    await _sse_push_session(session["session_id"], {
        "type": "session_status",
        "status": "completed",
    })
    _sse_cleanup_session(session["session_id"])

    return {
        "paper_id": paper_id,
        "session_id": session["session_id"],
        "status": "completed",
        "allocation": result,
    }
