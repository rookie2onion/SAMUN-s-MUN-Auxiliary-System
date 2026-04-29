"""Rubric compilation service — async background compilation with SSE progress.

After a teacher submits a question's natural-language rubric, this service
fires an asyncio.create_task that compiles the rubric in the background,
updating the paper_questions row as it progresses.
"""

import asyncio
import json
from typing import Optional

from config_loader import get_config
from db import paper_question_get, paper_question_update_rubric_status
from http_client import init_http_client, close_http_client
from logger import sys_logger
from rubric_compiler import RubricCompiler

# SSE queues keyed by question_id
_rubric_queues: dict[str, asyncio.Queue] = {}


def _get_or_create_queue(question_id: str) -> asyncio.Queue:
    q = _rubric_queues.get(question_id)
    if q is None:
        q = asyncio.Queue()
        _rubric_queues[question_id] = q
    return q


def remove_rubric_queue(question_id: str) -> None:
    q = _rubric_queues.pop(question_id, None)
    if q is not None:
        for _ in range(q.qsize()):
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                break


async def _push_event(question_id: str, event: dict) -> None:
    q = _rubric_queues.get(question_id)
    if q is not None:
        await q.put(event)


async def compile_rubric_async(question_id: str) -> None:
    """Fire-and-forget: compile rubric for a question in the background.

    Called from the API endpoint right after inserting a question row.
    DOES NOT raise — all errors are caught and stored in the DB.
    """
    cfg = get_config()
    question = await paper_question_get(question_id)
    if question is None:
        sys_logger.error(f"compile_rubric_async: question {question_id} not found")
        return

    teacher_input = question.get("raw_teacher_input", "")
    if not teacher_input.strip():
        await paper_question_update_rubric_status(
            question_id, "failed", rubric_error="评分标准文本为空"
        )
        await _push_event(question_id, {"type": "error", "message": "评分标准文本为空"})
        return

    max_total = question.get("max_total_score", 100.0)

    # Ensure http_client is initialized (no-op if already)
    try:
        await init_http_client()
    except Exception:
        pass

    compiler = RubricCompiler()

    # Mark compiling
    await paper_question_update_rubric_status(question_id, "compiling")
    await _push_event(question_id, {"type": "status", "status": "compiling"})

    sys_logger.info(f"[RubricService] 开始编译 question_id={question_id}")

    # Use streaming compile to push tokens
    compiled = None
    try:
        compiled = await compiler.compile_streaming(
            teacher_input=teacher_input,
            question_id=f"Q{question.get('question_number', 1)}",
            max_total_score=int(max_total),
            on_token=lambda token: asyncio.ensure_future(
                _push_event(question_id, {"type": "token", "content": token})
            ),
        )
    except Exception as e:
        sys_logger.error(f"[RubricService] 编译异常 question_id={question_id}: {e}")
        await paper_question_update_rubric_status(
            question_id, "failed", rubric_error=str(e)
        )
        await _push_event(question_id, {"type": "error", "message": str(e)})
        return

    if compiled is None:
        sys_logger.error(f"[RubricService] 编译返回 None, question_id={question_id}")
        await paper_question_update_rubric_status(
            question_id, "failed", rubric_error="LLM 未返回有效结果，已达重试上限"
        )
        await _push_event(question_id, {"type": "error", "message": "编译失败，已达重试上限"})
        return

    # Success — store the compiled rubric
    rubric_dict = json.loads(compiled.model_dump_json(exclude={"raw_teacher_input"}))
    await paper_question_update_rubric_status(
        question_id, "ready",
        rubric_json=rubric_dict,
        compiler_notes=compiled.compiler_notes,
    )
    await _push_event(question_id, {"type": "done", "rubric": rubric_dict})
    sys_logger.info(
        f"[RubricService] 编译完成 question_id={question_id}, "
        f"得分点数={len(compiled.scoring_points)}, discourse_weight={compiled.discourse_weight}"
    )


def trigger_compile(question_id: str) -> asyncio.Task:
    """Schedule a background compilation task. Returns the Task handle."""
    return asyncio.create_task(compile_rubric_async(question_id))
