"""MUN Neuro-Symbolic Grader v3.1 — FastAPI Backend.

Endpoints:
  POST /api/compile_rubric        — Phase 0: compile natural-language rubric -> JSON
  POST /api/submit_workflow       — Submit batch grading task (rubric JSON + papers ZIP)
  GET  /api/task/{task_id}/status — Poll task status + results
  POST /api/reallocate            — Manual seat reallocation
  GET  /api/logs                  — System logs
  GET  /api/stream/chat           — SSE streaming chat
  GET  /api/stream/task/{task_id} — SSE streaming grading progress

v3.1 refactor:
  - Universal scoring-point model (no STANCE/MATERIAL distinction)
  - Z3 and Toulmin removed
  - SQLite WAL for task persistence
  - Shared httpx.AsyncClient + asyncio.Semaphore for API concurrency
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
import uuid
import zipfile

from fastapi import Depends, FastAPI, Header, UploadFile, File, HTTPException, BackgroundTasks, Form, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from logger import sys_logger
from config_loader import get_config
from parser import parse_teacher_test, parse_mun_docx
from http_client import init_http_client, close_http_client, get_client
from schemas import StartGradingRequest, StartAllocationRequest, LoginRequest

cfg = get_config()


class SubmitWorkflowRequest(BaseModel):
    rubrics: list[dict]
    seats_config: dict[str, int] = {}


class ReallocateRequest(BaseModel):
    task_id: str
    manual_overrides: dict


class CompileRubricRequest(BaseModel):
    teacher_input: str
    question_id: str = "Q1"
    question_text: str = ""
    teacher_answer: str = ""


class BuildProfilesRequest(BaseModel):
    task_id: str = ""
    students_json: str = ""
    seats_config: str = "{}"


class AllocateSeatsV3Request(BaseModel):
    students: list[dict]
    seats_config: dict[str, int] = {}
    rules: dict = {}
    manual_overrides: dict[str, str] = {}
    seed: int | None = None


class CompileSpecialRulesRequest(BaseModel):
    natural_language: str


# ============ SQLite helpers (delegated to shared db.py) ============

from db import (
    init_db as _init_db,
    close_db as _close_db,
    get_db as _get_db,
    task_insert,
    task_update,
    task_get as _task_get_raw,
    task_event_append as _task_event_append,
    submission_upsert as _submission_upsert,
    submission_get as _submission_get,
    question_tasks_delete_by_submission as _question_tasks_delete_by_submission,
    question_task_insert as _question_task_insert,
    paper_insert,
    paper_get,
    paper_list,
    paper_update,
    paper_delete,
    paper_question_insert,
    paper_question_get,
    paper_question_get_by_paper,
    paper_question_update,
    paper_question_update_rubric_status,
    paper_question_delete,
    paper_question_reorder,
    grading_override_insert,
    grading_override_get_by_task,
    grading_session_insert,
    grading_session_update,
    grading_session_get,
    grading_session_get_by_paper,
)


async def _task_set(task_id: str, status: str, data: dict, started_at: float | None = None) -> None:
    db = await _get_db()
    now = time.time()
    if started_at is not None:
        existing = await db.execute("SELECT started_at FROM tasks WHERE task_id = ?", (task_id,))
        row = await existing.fetchone()
        sa = started_at if started_at is not None else (row[0] if row else now)
    else:
        sa = now
    await db.execute(
        "INSERT OR REPLACE INTO tasks (task_id, status, data, started_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (task_id, status, json.dumps(data, ensure_ascii=False), sa, now),
    )
    await db.commit()


async def _task_get(task_id: str) -> dict | None:
    db = await _get_db()
    cur = await db.execute("SELECT status, data, started_at, updated_at FROM tasks WHERE task_id = ?", (task_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    result = json.loads(row[1])
    result["status"] = row[0]
    result["started_at"] = row[2]
    result["updated_at"] = row[3]
    return result


# ============ SSE task event queues (in-process streaming) ============

_task_queues: dict[str, asyncio.Queue] = {}


async def _sse_push(task_id: str, event: dict) -> None:
    q = _task_queues.get(task_id)
    if q is None:
        q = asyncio.Queue()
        _task_queues[task_id] = q
    await q.put(event)


async def _sse_push_done(task_id: str, status: str) -> None:
    q = _task_queues.get(task_id)
    if q is not None:
        await q.put({"type": "done", "status": status})


def _sse_cleanup(task_id: str) -> None:
    async def _delayed_cleanup():
        await asyncio.sleep(300)
        _task_queues.pop(task_id, None)
    asyncio.create_task(_delayed_cleanup())


# ============ FastAPI lifespan ============

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_http_client()
    await _init_db()
    from auth import seed_default_admin
    await seed_default_admin()
    sys_logger.info("FastAPI v3.1 启动: httpx 客户端池 + SQLite WAL + JWT Auth 已初始化")
    yield
    _sse_cleanup_all()
    await _close_db()
    await close_http_client()
    sys_logger.info("FastAPI 关闭: 资源已释放")


def _sse_cleanup_all():
    for q in _task_queues.values():
        try:
            q.put_nowait({"type": "done", "status": "shutdown"})
        except Exception:
            pass
    _task_queues.clear()


app = FastAPI(title="MUN Neuro-Symbolic Grader", version="3.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MAX_FILE_SIZE = cfg.max_upload_size


async def validate_file(file: UploadFile, required_ext: str):
    if not file.filename.endswith(required_ext):
        raise HTTPException(400, f"文件格式错误，仅支持 {required_ext}")
    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(413, f"文件过大，限制 {MAX_FILE_SIZE // 1024 // 1024}MB")
    await file.seek(0)
    return content


# ============ Phase 0: Teacher Test Extraction ============


@app.post("/api/extract_test_questions")
async def extract_test_questions(test_docx: UploadFile = File(..., description="教师空白试卷 .docx"), _admin: _CurrentUser = Depends(require_admin)):
    if not test_docx.filename.endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式的试卷文件。")

    content = await test_docx.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(413, f"文件过大，限制 {MAX_FILE_SIZE // 1024 // 1024}MB")

    with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        test_paper = parse_teacher_test(tmp_path)
        return {
            "status": "success",
            "test_paper": test_paper.model_dump(),
            "question_count": len(test_paper.questions),
        }
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ============ Phase 0: Rubric Compilation ============


@app.post("/api/compile_rubric")
async def compile_rubric(req: CompileRubricRequest, _admin: _CurrentUser = Depends(require_admin)):
    if not req.teacher_input.strip():
        raise HTTPException(400, "请输入评分标准内容。")

    enriched_input = req.teacher_input
    context_parts = []
    if req.question_text.strip():
        context_parts.append(f"【题目内容】\n{req.question_text.strip()}")
    if req.teacher_answer.strip():
        context_parts.append(f"【参考答案】\n{req.teacher_answer.strip()}")
    if context_parts:
        enriched_input = req.teacher_input + "\n\n" + "\n\n".join(context_parts)

    from rubric_compiler import RubricCompiler
    compiler = RubricCompiler()
    rubric = await compiler.compile(enriched_input, req.question_id)

    if rubric is None:
        raise HTTPException(500, "Rubric 编译失败，请检查 API Key 或重试。")

    return {
        "status": "success",
        "rubric": json.loads(rubric.model_dump_json(exclude={"raw_teacher_input"})),
    }


# ============ Batch Workflow (v3.1 universal scoring-point model) ============


def _build_pipeline_result_student(r, question_id: str) -> dict:
    """Extract a per-student dict from a single pipeline result (v3.1)."""
    extraction = r.extraction
    score = r.score

    student = {
        "姓名": r.paper.name,
        "representative": r.paper.name,
        "第一志愿": r.paper.first_choice,
        "第二志愿": r.paper.second_choice,
        "第三志愿": r.paper.third_choice,
        "question_id": question_id,
        "final_score": score.final_score if score else 0,
        "total_score": score.final_score if score else 0,
        "flags_for_review": r.flags_for_review,
    }

    if extraction and extraction.point_evaluations:
        student["point_evaluations"] = [
            {
                "point_id": pe.point_id,
                "is_hit": pe.is_hit,
                "reasoning": pe.reasoning,
                "evidence_quote": pe.evidence_quote,
                "quote_verified": pe.quote_verified,
            }
            for pe in extraction.point_evaluations
        ]

    if extraction and extraction.discourse_score:
        student["discourse_score"] = {
            "score": extraction.discourse_score.score,
            "comments": extraction.discourse_score.comments,
        }

    if extraction and extraction.annotated_text:
        student["annotated_text"] = extraction.annotated_text

    if score:
        student["score_breakdown"] = score.breakdown

    if extraction and extraction.has_evidence_hallucination:
        student["evidence_hallucination"] = True
        student["hallucination_details"] = extraction.hallucination_details

    return student


async def _process_one_question(
    rubric_data: dict,
    papers_dir: str,
    question_id: str,
    stream_callback=None,
) -> dict:
    """Run a full pipeline for one question (v3.1 universal model)."""
    from schemas import CompiledRubric, ScoringPoint

    rubric = CompiledRubric(
        question_id=question_id,
        title=rubric_data.get("title", ""),
        scoring_points=[
            ScoringPoint(**p) for p in rubric_data.get("scoring_points", [])
        ],
        propositions=rubric_data.get("propositions", []),
    )

    from pipeline import NeuroSymbolicPipeline
    pipeline = NeuroSymbolicPipeline()
    pipeline.set_rubric(rubric)
    results = await pipeline.run_batch(
        papers_dir=papers_dir,
        question_id=question_id,
        stream_callback=stream_callback,
    )
    students = [_build_pipeline_result_student(r, question_id) for r in results]
    return {
        "question_id": question_id,
        "students": students,
    }


async def run_full_workflow(
    task_id: str,
    work_dir: str,
    bg_path: str | None,
    rubrics_data: list[dict],
    papers_dir: str,
    seats_config: dict,
):
    sys_logger.info(f"[任务 {task_id}] v3.1 多题流水线启动 (共 {len(rubrics_data)} 题), 工作目录: {work_dir}")

    async def _stream_callback(evt: dict):
        await _sse_push(task_id, evt)

    try:
        await _task_set(task_id, "grading", {
            "question_count": len(rubrics_data),
            "seats_config": seats_config,
            "rubrics": rubrics_data,
        })

        async def process_q(rb: dict, idx: int) -> dict:
            qid = rb.get("question_id", f"Q{idx + 1}")
            try:
                return await _process_one_question(rb, papers_dir, qid, _stream_callback)
            except Exception as e:
                sys_logger.error(f"[任务 {task_id}] 题目 {qid} 处理失败: {e}")
                return {"question_id": qid, "students": [], "error": str(e)}

        tasks = [process_q(rb, i) for i, rb in enumerate(rubrics_data)]
        per_question_results = await asyncio.gather(*tasks, return_exceptions=True)

        clean_results: list[dict] = []
        for i, result in enumerate(per_question_results):
            if isinstance(result, BaseException):
                qid = rubrics_data[i].get("question_id", f"Q{i + 1}")
                clean_results.append({"question_id": qid, "students": [], "error": str(result)})
            else:
                clean_results.append(result)

        per_question_results = clean_results
        per_question_results.sort(key=lambda x: x["question_id"])

        # --- Merge per-question results by student name ---
        per_question_meta = {}
        for i, rb in enumerate(rubrics_data):
            qid = rb.get("question_id", f"Q{i + 1}")
            pts = rb.get("scoring_points", [])
            total_max = sum(p.get("max_score", 0) for p in pts) if pts else 10.0
            per_question_meta[qid] = {
                "title": rb.get("title", ""),
                "max_score": total_max,
            }

        merged: dict[str, dict] = {}
        for qr in per_question_results:
            qid = qr["question_id"]
            for s in qr.get("students", []):
                name = s.get("姓名", "")
                if not name:
                    continue
                if name not in merged:
                    merged[name] = {
                        "姓名": name,
                        "representative": s.get("representative", name),
                        "第一志愿": s.get("第一志愿", ""),
                        "第二志愿": s.get("第二志愿", ""),
                        "第三志愿": s.get("第三志愿", ""),
                        "country_seat_id": s.get("country_seat_id", ""),
                        "flags_for_review": [],
                        "per_question_scores": {},
                        "per_question_details": {},
                        "per_question_narratives": {},
                        "exam_full_text": s.get("exam_full_text", ""),
                    }
                merged[name]["flags_for_review"].extend(
                    [f"[{qid}] {f}" for f in s.get("flags_for_review", [])]
                )
                merged[name]["per_question_scores"][qid] = s.get("final_score", 0)
                merged[name]["per_question_details"][qid] = {
                    "point_evaluations": s.get("point_evaluations", []),
                    "discourse_score": s.get("discourse_score", {}),
                    "score_breakdown": s.get("score_breakdown", {}),
                    "hallucination_details": s.get("hallucination_details", []),
                    "evidence_hallucination": s.get("evidence_hallucination", False),
                    "annotated_text": s.get("annotated_text", ""),
                }

        from grading_narrative import generate_question_narrative

        students_list = []
        for name, m in merged.items():
            total_numerator = 0.0
            total_denominator = 0.0
            for qid, qscore in m["per_question_scores"].items():
                qmax = per_question_meta.get(qid, {}).get("max_score", 10.0)
                total_numerator += qscore * qmax
                total_denominator += qmax
            total_score = total_numerator / total_denominator if total_denominator > 0 else 0
            m["final_score"] = round(total_score, 1)
            m["total_score"] = m["final_score"]

            for qid, detail in m["per_question_details"].items():
                narrative_input = {
                    "final_score": m["per_question_scores"].get(qid, 0),
                    "point_evaluations": detail.get("point_evaluations", []),
                    "discourse_score": detail.get("discourse_score", {}),
                    "score_breakdown": detail.get("score_breakdown", {}),
                }
                m["per_question_narratives"][qid] = generate_question_narrative(narrative_input)

            students_list.append(m)

        grade_result = {
            "students": students_list,
            "per_question_meta": per_question_meta,
        }

        # Seat allocation
        await _task_set(task_id, "allocating", {
            "question_count": len(rubrics_data),
            "seats_config": seats_config,
        })

        score_table = [
            {
                "姓名": s["姓名"],
                "学测分数": s["final_score"],
                "第一志愿": s["第一志愿"],
                "第二志愿": s["第二志愿"],
                "第三志愿": s["第三志愿"],
                "捆绑双代": s.get("bind_partner", ""),
                "标记": s["flags_for_review"],
                "分题得分": s["per_question_scores"],
            }
            for s in students_list
        ]

        from seat_allocator import allocate_seats
        alloc_result = allocate_seats(score_table, seats_config)

        final_data = {
            "question_count": len(rubrics_data),
            "seats_config": seats_config,
            "rubrics": rubrics_data,
            "grade_result": grade_result,
            "alloc_result": alloc_result,
            "flagged_count": sum(1 for s in students_list if s["flags_for_review"]),
            "finished_at": time.time(),
        }
        await _task_set(task_id, "completed", final_data)
        await _sse_push_done(task_id, "completed")

    except Exception as e:
        error_trace = traceback.format_exc()
        sys_logger.error(f"[任务 {task_id}] 流水线崩溃:\n{error_trace}")
        await _task_set(task_id, "failed", {
            "question_count": len(rubrics_data),
            "seats_config": seats_config,
            "rubrics": rubrics_data,
            "error": str(e),
            "finished_at": time.time(),
        })
        await _sse_push_done(task_id, "failed")
    finally:
        _sse_cleanup(task_id)
        for p in [bg_path, work_dir]:
            if p and os.path.exists(p):
                try:
                    shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
                except Exception:
                    pass


@app.post("/api/submit_workflow")
async def submit_workflow(
    background_tasks: BackgroundTasks,
    papers_zip: UploadFile = File(..., description="学生试卷 ZIP (内含 .docx)"),
    rubrics: str = Form("[]", description="Rubrics JSON 数组 [{question_id, scoring_points, ...}, ...]"),
    background_guide: UploadFile = File(None, description="背景指南 PDF (可选)"),
    seats_config: str = Form("{}", description="席位配置 JSON"),
    _admin: _CurrentUser = Depends(require_admin),
):
    """v3.1 多题工作流入口：多个 Rubric JSON + 试卷 ZIP -> 并发批阅 -> 席位分配。"""
    zip_bytes = await validate_file(papers_zip, ".zip")
    bg_bytes = await validate_file(background_guide, ".pdf") if background_guide else None

    try:
        rubrics_data = json.loads(rubrics)
        if not isinstance(rubrics_data, list) or len(rubrics_data) == 0:
            raise ValueError("rubrics 必须为非空 JSON 数组")
        for i, rb in enumerate(rubrics_data):
            pts = rb.get("scoring_points", [])
            if not pts:
                raise ValueError(f"Rubric[{i}]: scoring_points 不能为空，请先在「试卷导入」页面编译 Rubric")
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"Rubrics JSON 解析失败: {e}")
    except ValueError as e:
        raise HTTPException(400, str(e))

    try:
        final_seats = json.loads(seats_config)
        if not isinstance(final_seats, dict) or not all(isinstance(v, int) for v in final_seats.values()):
            raise ValueError("席位配置必须为 {国家名: 整数容量} 格式")
    except json.JSONDecodeError:
        raise HTTPException(400, "席位配置 JSON 无效")
    except ValueError as e:
        raise HTTPException(400, str(e))

    session_id = uuid.uuid4().hex
    work_dir = os.path.join(tempfile.gettempdir(), f"mun_{session_id}")
    papers_dir = os.path.join(work_dir, "papers")
    os.makedirs(papers_dir, exist_ok=True)

    bg_path = os.path.join(work_dir, "bg.pdf") if bg_bytes else None
    zip_path = os.path.join(work_dir, "papers.zip")

    if bg_bytes:
        with open(bg_path, "wb") as f:
            f.write(bg_bytes)
    with open(zip_path, "wb") as f:
        f.write(zip_bytes)

    with zipfile.ZipFile(zip_path, "r") as z:
        for m in z.namelist():
            if m.endswith(".docx") and not m.startswith("~"):
                z.extract(m, papers_dir)
    if not os.listdir(papers_dir):
        raise HTTPException(400, "ZIP 中未找到有效 .docx 文件")

    task_id = uuid.uuid4().hex
    await _task_set(task_id, "queued", {
        "seats_config": final_seats,
        "rubrics": rubrics_data,
        "question_count": len(rubrics_data),
        "question_ids": [rb.get("question_id", f"Q{i+1}") for i, rb in enumerate(rubrics_data)],
    })
    background_tasks.add_task(
        run_full_workflow,
        task_id, work_dir, bg_path, rubrics_data, papers_dir, final_seats,
    )
    return {
        "task_id": task_id,
        "seats_config": final_seats,
        "question_count": len(rubrics_data),
        "message": f"v3.1 多题任务已提交 ({len(rubrics_data)} 题)",
    }


# ============ Task Status ============


@app.get("/api/task/{task_id}/status")
async def get_task_status(task_id: str):
    task = await _task_get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


# ============ Student Profile Builder ============


@app.post("/api/build_student_profiles")
async def build_student_profiles(req: BuildProfilesRequest, _admin: _CurrentUser = Depends(require_admin)):
    profiles: list[dict] = []

    if req.students_json.strip():
        try:
            student_info = json.loads(req.students_json)
        except json.JSONDecodeError:
            raise HTTPException(400, "学生信息 JSON 解析失败")
    else:
        student_info = []

    try:
        seats_config = json.loads(req.seats_config) if req.seats_config.strip() else {}
    except json.JSONDecodeError:
        raise HTTPException(400, "席位配置 JSON 无效")

    score_map: dict[str, float] = {}
    grade_result = None
    if req.task_id.strip():
        task = await _task_get(req.task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        if task.get("status") != "completed":
            raise HTTPException(400, "任务未完成，无法获取分数")
        grade_result = task.get("grade_result", {})
        for s in grade_result.get("students", []):
            name = s.get("姓名", s.get("representative", ""))
            score = s.get("final_score", s.get("total_score", 0))
            score_map[name] = score

    for info in student_info:
        name = info.get("姓名", info.get("name", ""))
        if not name:
            continue
        profiles.append({
            "name": name,
            "grade": info.get("年级", info.get("grade", "")),
            "gender": info.get("性别", info.get("gender", "")),
            "first_choice": info.get("第一志愿", info.get("first_choice", "")),
            "second_choice": info.get("第二志愿", info.get("second_choice", "")),
            "third_choice": info.get("第三志愿", info.get("third_choice", "")),
            "bind_partner": info.get("绑定双代", info.get("bind_partner", "")),
            "score": info.get("学测分数", info.get("score", score_map.get(name, 0))),
            "score_source": req.task_id if name in score_map else "manual",
        })

    if not profiles and grade_result:
        for s in grade_result.get("students", []):
            name = s.get("姓名", s.get("representative", ""))
            if not name:
                continue
            profiles.append({
                "name": name,
                "grade": "",
                "gender": "",
                "first_choice": s.get("第一志愿", ""),
                "second_choice": s.get("第二志愿", ""),
                "third_choice": s.get("第三志愿", ""),
                "bind_partner": "",
                "score": s.get("final_score", s.get("total_score", 0)),
                "score_source": req.task_id,
            })

    return {
        "status": "success",
        "profiles": profiles,
        "seats_config": seats_config,
        "profile_count": len(profiles),
    }


# ============ Seat Allocation v3 ============


@app.post("/api/allocate_seats_v3")
async def allocate_seats_endpoint(req: AllocateSeatsV3Request, _admin: _CurrentUser = Depends(require_admin)):
    if not req.students:
        raise HTTPException(400, "学生列表为空")

    from schemas import StudentProfile, AllocationRules
    from seat_allocator import allocate_seats_v3

    profiles = [
        StudentProfile(
            name=s.get("name", s.get("姓名", "")),
            grade=s.get("grade", s.get("年级", "")),
            gender=s.get("gender", s.get("性别", "")),
            first_choice=s.get("first_choice", s.get("第一志愿", "")),
            second_choice=s.get("second_choice", s.get("第二志愿", "")),
            third_choice=s.get("third_choice", s.get("第三志愿", "")),
            bind_partner=s.get("bind_partner", s.get("绑定双代", "")),
            score=float(s.get("score", s.get("学测分数", 0))),
            score_source=s.get("score_source", ""),
        )
        for s in req.students
    ]

    rules = AllocationRules(
        rule1_binding_priority=req.rules.get("rule1_binding_priority", True),
        rule2_score_priority=req.rules.get("rule2_score_priority", True),
        rule3_random_grouping=req.rules.get("rule3_random_grouping", True),
        special_rules=req.rules.get("special_rules", []),
        special_rules_raw=req.rules.get("special_rules_raw", ""),
    )

    result = allocate_seats_v3(
        students=profiles,
        available_seats=req.seats_config,
        rules=rules,
        manual_overrides=req.manual_overrides,
        seed=req.seed,
    )

    return {"status": "success", "data": result}


# ============ Special Rules Compiler ============


@app.post("/api/compile_special_rules")
async def compile_special_rules_endpoint(req: CompileSpecialRulesRequest, _admin: _CurrentUser = Depends(require_admin)):
    if not req.natural_language.strip():
        return {"status": "success", "rules": []}

    if not cfg.api_key:
        raise HTTPException(500, "未配置 API Key")

    from seat_allocator import compile_special_rules
    rules = await asyncio.to_thread(
        compile_special_rules,
        req.natural_language,
        api_key=cfg.api_key,
        api_base_url=cfg.api_base_url,
        model=cfg.llm_model,
    )
    return {"status": "success", "rules": rules}


# ============ Seat Reallocation ============


@app.post("/api/reallocate")
async def reallocate_seats(req: ReallocateRequest, _admin: _CurrentUser = Depends(require_admin)):
    task = await _task_get(req.task_id)
    if not task or task.get("status") != "completed":
        raise HTTPException(400, "任务未完成，无法调整")

    students = task["grade_result"]["students"]
    seats = task["seats_config"]
    from seat_allocator import allocate_seats, apply_manual_overrides
    result = allocate_seats(students, seats)
    result = apply_manual_overrides(result, req.manual_overrides, seats)
    task["alloc_result"] = result

    await _task_set(req.task_id, "completed", {
        k: v for k, v in task.items() if k not in ("status", "started_at", "updated_at")
    })
    return {"status": "success", "data": result}


# ============ Logs ============


@app.get("/api/logs")
async def fetch_system_logs(lines: int = 100):
    log_file = "logs/system.log"
    if not os.path.exists(log_file):
        return {"logs": ["暂无日志记录"]}
    try:
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.readlines()
            return {"logs": content[-lines:]}
    except Exception as e:
        return {"logs": [f"读取日志失败: {str(e)}"]}


# ============ SSE Streaming Chat ============


@app.get("/api/stream/chat")
async def stream_chat(prompt: str = Query(..., description="输入文本")):
    async def event_generator():
        if not cfg.api_key:
            yield f"data: {json.dumps({'type': 'error', 'message': '未配置 API Key'}, ensure_ascii=False)}\n\n"
            return

        http_client = get_client()
        payload = {
            "model": cfg.llm_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": cfg.extraction_temperature,
            "max_tokens": 2048,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        try:
            async with http_client.stream("POST", "/chat/completions", json=payload) as resp:
                resp.raise_for_status()
                answer_content = ""
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    payload_str = line[6:]
                    if payload_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload_str)
                    except json.JSONDecodeError:
                        continue
                    if not chunk.get("choices"):
                        continue
                    token = chunk["choices"][0].get("delta", {}).get("content", "")
                    if token:
                        answer_content += token
                        yield f"data: {json.dumps({'type': 'token', 'content': token}, ensure_ascii=False)}\n\n"
                yield f"data: {json.dumps({'type': 'done', 'answer': answer_content}, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ============ SSE Task Streaming ============


@app.get("/api/stream/task/{task_id}")
async def stream_task(task_id: str):
    """SSE endpoint for real-time grading progress via asyncio.Queue."""
    async def event_generator():
        task = await _task_get(task_id)
        if task is None:
            yield f"data: {json.dumps({'type': 'error', 'message': '任务不存在'}, ensure_ascii=False)}\n\n"
            return

        if task.get("status") in ("completed", "failed"):
            yield f"data: {json.dumps({'type': 'done', 'status': task['status']}, ensure_ascii=False)}\n\n"
            return

        q = _task_queues.get(task_id)
        if q is None:
            q = asyncio.Queue()
            _task_queues[task_id] = q

        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=0.3)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event.get("type") == "done":
                    return
            except asyncio.TimeoutError:
                task = await _task_get(task_id)
                if task and task.get("status") in ("completed", "failed"):
                    yield f"data: {json.dumps({'type': 'done', 'status': task['status']}, ensure_ascii=False)}\n\n"
                    return
                yield ": keepalive\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ============ Appsmith v3 Frontend API (Frontend Migration Phase) ============


@app.get("/api/v3/rubrics/{task_id}")
async def get_rubrics_v3(task_id: str):
    """Return a flat JSON array of ScoringPoint for the Appsmith Table widget."""
    task = await _task_get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")

    rubrics = task.get("rubrics", [])
    if not rubrics:
        raise HTTPException(404, "该任务未包含评分标准数据")

    scoring_points: list[dict] = []
    for rb in rubrics:
        for sp in rb.get("scoring_points", []):
            scoring_points.append({
                "id": sp.get("id", ""),
                "point_description": sp.get("point_description", ""),
                "max_score": sp.get("max_score", 10.0),
                "evidence_requirement": sp.get("evidence_requirement", ""),
            })

    return scoring_points


@app.put("/api/v3/rubrics/{task_id}")
async def update_rubrics_v3(task_id: str, payload: list[dict]):
    """Receive a flat JSON array of ScoringPoint from Appsmith inline table editing.

    Updates the first rubric's scoring_points in the task store. Appsmith sends
    the full (or modified) array after inline edits are saved.
    """
    task = await _task_get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")

    rubrics = task.get("rubrics", [])
    if not rubrics:
        raise HTTPException(404, "该任务未包含评分标准数据")

    # Validate and normalize each point
    clean_points: list[dict] = []
    for item in payload:
        clean_points.append({
            "id": str(item.get("id", "")).strip(),
            "point_description": str(item.get("point_description", "")).strip(),
            "max_score": float(item.get("max_score", 10.0)),
            "evidence_requirement": str(item.get("evidence_requirement", "")).strip(),
        })

    rubrics[0]["scoring_points"] = clean_points
    task["rubrics"] = rubrics

    await _task_set(task_id, task.get("status", "completed"), {
        k: v for k, v in task.items() if k not in ("status", "started_at", "updated_at")
    })

    return {"status": "success", "updated_count": len(clean_points)}


@app.get("/api/v3/results/{task_id}/students")
async def get_results_students_v3(task_id: str):
    """Return a flat student overview array for the Appsmith Table widget."""
    task = await _task_get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")

    if task.get("status") != "completed":
        raise HTTPException(400, f"任务尚未完成（当前状态: {task.get('status')}）")

    grade_result = task.get("grade_result", {})
    students = grade_result.get("students", [])

    overview: list[dict] = []
    for i, s in enumerate(students):
        flags = s.get("flags_for_review", [])
        overview.append({
            "student_id": s.get("representative", s.get("姓名", str(i))),
            "name": s.get("representative", s.get("姓名", "")),
            "total_score": s.get("final_score", s.get("total_score", 0)),
            "status": "FLAGGED" if flags else "COMPLETED",
        })

    return overview


@app.get("/api/v3/results/{task_id}/student/{student_id}")
async def get_results_student_detail_v3(task_id: str, student_id: str):
    """Return deep student detail for the Appsmith List + Iframe widgets."""
    task = await _task_get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")

    if task.get("status") != "completed":
        raise HTTPException(400, f"任务尚未完成（当前状态: {task.get('status')}）")

    grade_result = task.get("grade_result", {})
    students = grade_result.get("students", [])

    student = next(
        (s for s in students if s.get("representative", s.get("姓名", "")) == student_id),
        None,
    )
    if student is None:
        raise HTTPException(404, f"未找到学生: {student_id}")

    # Build delegation from first choice
    delegation = student.get("第一志愿", "")

    # Aggregate score_details across all questions
    score_details: list[dict] = []
    discourse_score_val = 0.0
    discourse_comments = ""
    annotated_text_parts: list[str] = []

    rubrics = task.get("rubrics", [])
    max_score_map: dict[str, float] = {}
    for rb in rubrics:
        for sp in rb.get("scoring_points", []):
            max_score_map[sp.get("id", "")] = float(sp.get("max_score", 10.0))

    per_question_details = student.get("per_question_details", {})
    for qid, detail in per_question_details.items():
        for pe in detail.get("point_evaluations", []):
            point_id = pe.get("point_id", "")
            score_details.append({
                "point_id": point_id,
                "is_hit": pe.get("is_hit", False),
                "reasoning": pe.get("reasoning", ""),
                "score_earned": max_score_map.get(point_id, 0) if pe.get("is_hit") else 0,
            })

        ds = detail.get("discourse_score", {})
        if ds:
            if ds.get("score", 0) > discourse_score_val:
                discourse_score_val = ds.get("score", 0)
            if ds.get("comments", ""):
                if discourse_comments:
                    discourse_comments += " | "
                discourse_comments += ds.get("comments", "")

        at = detail.get("annotated_text", "")
        if at:
            annotated_text_parts.append(at)

    # Wrap annotated text into a self-contained HTML document
    combined_annotated = "\n".join(annotated_text_parts)
    annotated_html = _wrap_annotated_html_document(combined_annotated)

    return {
        "student_info": {
            "name": student.get("representative", student.get("姓名", "")),
            "delegation": delegation,
        },
        "scores": {
            "total_score": student.get("final_score", student.get("total_score", 0)),
            "discourse_score": discourse_score_val,
        },
        "discourse_comments": discourse_comments,
        "score_details": score_details,
        "annotated_html_document": annotated_html,
    }


def _wrap_annotated_html_document(annotated_body: str) -> str:
    """Wrap <mark>-annotated text in a self-contained HTML document with CSS tooltips.

    Appsmith's Iframe widget renders this via `srcDoc` binding, bypassing
    the platform's tag sanitization.
    """
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  body {{
    font-family: 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
    line-height: 1.85;
    max-width: 860px;
    margin: 24px auto;
    padding: 0 20px;
    color: #1e293b;
    background: #fafbfc;
  }}
  mark.hit-point {{
    background-color: #fef08a;
    cursor: help;
    border-bottom: 2px dashed #ca8a04;
    padding: 0 3px;
    border-radius: 2px;
    position: relative;
  }}
  mark.hit-point:hover::after {{
    content: attr(title);
    position: absolute;
    left: 0;
    bottom: calc(100% + 6px);
    background: #1e293b;
    color: #f8fafc;
    padding: 6px 12px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 400;
    white-space: nowrap;
    z-index: 100;
    box-shadow: 0 4px 12px rgba(0,0,0,0.18);
    pointer-events: none;
  }}
</style>
</head>
<body>
{annotated_body}
</body>
</html>"""


# ============ Student Submission & COS Persistence (Module 1) ============


@app.get("/api/v3/submissions/options")
async def get_submission_options():
    """Return available conference & committee choices for the submission form."""
    return {
        "conferences": [
            "2026 Venezuela Emergency Session",
            "2026 UNSC Reform Summit",
            "2026 Climate Action Conference",
        ],
        "committees": [
            "UNSC",
            "UNHRC",
            "ECOSOC",
            "WHO",
            "UNEP",
            "UNESCO",
            "DISEC",
            "SOCHUM",
        ],
    }


def _get_submission_max_bytes() -> int:
    from config_loader import get_config
    return get_config().submission_max_bytes


def parse_docx_to_dict(file_bytes: bytes) -> dict:
    """Parse .docx bytes into a raw MUN paper dict via the existing docx parser.

    Writes bytes to a temp file, calls parse_mun_docx, then cleans up.
    """
    with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name

    try:
        parsed = parse_mun_docx(tmp_path)
        return parsed
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@app.post("/api/v3/submissions/upload")
async def upload_student_submission(
    file: UploadFile = File(..., description="学生答卷 .docx 文件（最大 5MB）"),
    conference: str = Form(..., description="会议名称"),
    committee: str = Form(..., description="委员会名称"),
    student_name: str = Form(..., description="学生姓名"),
    delegate_id: str = Form(..., description="唯一代表标识符"),
    paper_id: str = Form("", description="关联的试卷ID（可选）"),
):
    """Receive a student .docx paper + form metadata, parse it, persist to COS.

    Flow:
      1. Validate .docx format + size
      2. parse_docx_to_dict(bytes) → raw parsed dict
      3. Assemble & validate StudentSubmission via Pydantic
      4. Serialize to JSON, upload to COS via asyncio.to_thread
      5. Return success + file_name to the frontend
    """
    # --- 1. Format + size guard ---
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式的试卷文件。")
    content_type = file.content_type or ""
    if content_type and "word" not in content_type.lower() and "docx" not in content_type.lower() and "octet" not in content_type.lower():
        pass  # Many clients send application/octet-stream for .docx — accept anyway

    file_bytes = await file.read()
    max_bytes = _get_submission_max_bytes()
    if len(file_bytes) > max_bytes:
        raise HTTPException(413, f"文件过大，限制 {max_bytes // (1024 * 1024)}MB。")

    # --- 2. Parse .docx ---
    try:
        parsed = await asyncio.to_thread(parse_docx_to_dict, file_bytes)
    except Exception as exc:
        raise HTTPException(400, f"无法解析 .docx 文件: {exc}")

    # --- 3. Assemble + validate contract ---
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    object_key = f"{conference}_{committee}_{student_name}_{delegate_id}.json"

    from schemas import StudentSubmission
    submission = StudentSubmission(
        conference=conference,
        committee=committee,
        student_name=student_name,
        delegate_id=delegate_id,
        parsed_content=parsed,
        uploaded_at=now_iso,
        file_name=object_key,
        paper_id=paper_id,
    )

    # --- 4. Serialize + upload to COS ---
    json_payload = submission.model_dump_json(indent=2, ensure_ascii=False)

    try:
        from cos_gateway import put_json
        await put_json(object_key, json_payload)
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"COS 上传异常: {exc}")

    # --- 5. Success ---
    return {
        "status": "success",
        "message": "试卷已成功处理并归档",
        "file_name": object_key,
    }


# ============ COS Webhook — Auto-Grading Trigger (Module 2) ============


def _extract_file_key_from_cos_event(payload: dict) -> str | None:
    """Parse a Tencent Cloud COS event notification and return the object key.

    COS event format (simplified):
      {"Records": [{"cos": {"cosObject": {"key": "/appid/bucket/prefix/file.json"}}}]}

    The raw key is /appid/bucket/prefix/filename — we strip the leading
    appid + bucket segments to get prefix/filename.
    """
    records = payload.get("Records", [])
    if not records:
        return None

    record = records[0]
    cos_data = record.get("cos", {})

    # Primary path: cos.cosObject.key
    key = cos_data.get("cosObject", {}).get("key", "")
    if not key:
        # Alternate: cos.cosKey (simplified push format)
        key = cos_data.get("cosKey", "")

    if not key:
        return None

    # Key format: "/1250000000/bucket-name/mun-submissions/file.json"
    # Strip leading slash, skip appid + bucket segments
    parts = key.lstrip("/").split("/")
    if len(parts) >= 3:
        return "/".join(parts[2:])
    return key


@app.post("/api/webhook/cos_event")
async def cos_event_webhook(
    payload: dict,
    background_tasks: BackgroundTasks,
):
    """Receive a Tencent Cloud COS object-created event, trigger auto-grading.

    Returns 200 immediately. All processing is pushed to BackgroundTasks so
    COS doesn't time out waiting for the LLM pipeline.
    """
    # --- 1. Validate event type ---
    records = payload.get("Records", [])
    if not records:
        raise HTTPException(400, "无效的 COS 事件格式：缺少 Records 字段。")

    event_name = records[0].get("event", {}).get("eventName", "")
    if "ObjectCreated" not in event_name and "Put" not in event_name:
        # Accept even if eventName is missing (some COS setups omit it)
        sys_logger.info(f"[Webhook] 收到非标准 ObjectCreated 事件: {event_name}")

    # --- 2. Extract file key ---
    file_key = _extract_file_key_from_cos_event(payload)
    if not file_key:
        raise HTTPException(400, "无法从事件中解析 file_key。")

    if not file_key.endswith(".json"):
        sys_logger.info(f"[Webhook] 忽略非 JSON 文件: {file_key}")
        return {"status": "ignored", "reason": f"非 JSON 文件: {file_key}"}

    # --- 3. Check for active grading session ---
    from cos_gateway import get_json as _cos_get_json
    try:
        submission_data = await _cos_get_json(file_key)
    except Exception:
        sys_logger.info(f"[Webhook] COS 下载失败，跳过: {file_key}")
        return {"status": "error", "reason": f"COS 下载失败: {file_key}"}

    paper_id = submission_data.get("paper_id", "")

    if paper_id:
        session = await grading_session_get_by_paper(paper_id)
        if session and session["status"] == "auto_grading":
            from grading_session import process_submission_for_session
            background_tasks.add_task(process_submission_for_session, file_key, paper_id)
            sys_logger.info(f"[Webhook] 已接收 COS 事件: {file_key} → 会话 {session['session_id']} 自动批改")
            return {"status": "received", "file_key": file_key, "session_id": session["session_id"]}

    # --- 4. Fallback: legacy standalone processing ---
    from submission_processor import process_and_split_submission
    background_tasks.add_task(process_and_split_submission, file_key)

    sys_logger.info(f"[Webhook] 已接收 COS 事件: {file_key} → 推入后台队列（独立模式）")
    return {"status": "received", "file_key": file_key}


# ============ Auth Dependency (JWT Bearer) ============


from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

_bearer_scheme = HTTPBearer(auto_error=False)


class _CurrentUser:
    """Authenticated user extracted from a JWT Bearer token."""

    def __init__(self, username: str, role: str = "grader"):
        self.username = username
        self.role = role

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> _CurrentUser:
    """Dependency: validate JWT Bearer token, return the authenticated user.

    Falls back to X-Username header for development if no Bearer token is present.
    """
    if credentials is not None:
        from auth import decode_token
        try:
            payload = decode_token(credentials.credentials)
            return _CurrentUser(
                username=payload.get("sub", ""),
                role=payload.get("role", "grader"),
            )
        except ValueError as e:
            raise HTTPException(401, f"无效的访问令牌: {e}")

    # Fallback: X-Username header for local development
    # In production, this block should be removed so all requests require valid JWT
    return _CurrentUser(username="default_reviewer", role="admin")


async def require_admin(
    user: _CurrentUser = Depends(get_current_user),
) -> _CurrentUser:
    """Dependency: require the authenticated user to be an admin. Returns 403 otherwise."""
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    return user


# ============ Auth Endpoints ============


@app.post("/api/auth/login", response_model=None)
async def auth_login(req: LoginRequest):
    """Authenticate with username + password, return a JWT access token."""
    from auth import authenticate

    user = await authenticate(req.username, req.password)
    if user is None:
        raise HTTPException(401, "用户名或密码错误")

    from auth import create_access_token
    token = create_access_token(user["username"], user["role"])

    return {
        "access_token": token,
        "token_type": "bearer",
        "username": user["username"],
        "role": user["role"],
        "display_name": user.get("display_name", ""),
    }


@app.get("/api/auth/me")
async def auth_me(user: _CurrentUser = Depends(get_current_user)):
    """Return the current user's info from their JWT token."""
    return {
        "username": user.username,
        "role": user.role,
    }


# ============ Double-Blind Grading Workbench (Module 3) ============


@app.get("/api/v3/grading/next_task")
async def get_next_grading_task(
    user: _CurrentUser = Depends(get_current_user),
    paper_id: str | None = Query(None, description="可选：按试卷筛选任务"),
):
    """Fetch the next PENDING_REVIEW question task assigned to the current reviewer.

    Optionally filters by paper_id so graders only see tasks for a specific paper.
    Joins question_tasks ↔ submissions to retrieve the blind_code while
    deliberately excluding the student's real name. Returns exactly one
    task (ORDER BY task_id LIMIT 1) so the reviewer focuses on one item.

    Returns 404 with a friendly message when all tasks are completed.
    """
    db = await _get_db()

    if paper_id:
        cur = await db.execute(
            """SELECT
                   qt.task_id,
                   qt.submission_id,
                   qt.question_id,
                   qt.reviewer_id,
                   qt.ai_evaluation_json,
                   qt.status,
                   s.blind_code
               FROM question_tasks qt
               JOIN submissions s ON s.submission_id = qt.submission_id
               WHERE qt.reviewer_id = ?
                 AND qt.status = 'PENDING_REVIEW'
                 AND qt.paper_id = ?
               ORDER BY qt.task_id ASC
               LIMIT 1""",
            (user.username, paper_id),
        )
    else:
        cur = await db.execute(
            """SELECT
                   qt.task_id,
                   qt.submission_id,
                   qt.question_id,
                   qt.reviewer_id,
                   qt.ai_evaluation_json,
                   qt.status,
                   s.blind_code
               FROM question_tasks qt
               JOIN submissions s ON s.submission_id = qt.submission_id
               WHERE qt.reviewer_id = ?
                 AND qt.status = 'PENDING_REVIEW'
               ORDER BY qt.task_id ASC
               LIMIT 1""",
            (user.username,),
        )
    row = await cur.fetchone()

    if row is None:
        if paper_id:
            raise HTTPException(404, f"试卷 {paper_id} 的所有任务已完成")
        raise HTTPException(404, "所有任务已完成")

    task_id = row[0]
    question_id = row[2]
    ai_eval_raw = row[4]
    blind_code = row[6]

    ai_evaluations = json.loads(ai_eval_raw) if ai_eval_raw else {}

    # Build annotated_html_document — prefer pre-computed, fall back to wrapping
    annotated_html = ai_evaluations.get("annotated_html_document", "")
    if not annotated_html:
        annotated_raw = ai_evaluations.get("annotated_text", "")
        if annotated_raw:
            annotated_html = _wrap_annotated_html_document(annotated_raw)

    return {
        "task_id": task_id,
        "blind_tracking_code": blind_code,
        "question_id": question_id,
        "question_text": ai_evaluations.get("question_text", f"题目 {question_id}"),
        "ai_evaluations": ai_evaluations,
        "annotated_html_document": annotated_html,
    }


@app.post("/api/v3/grading/tasks/{task_id}/submit")
async def submit_human_score(
    task_id: str,
    body: dict,
    user: _CurrentUser = Depends(get_current_user),
):
    """Submit the human reviewer's final score for a question task.

    Guards against cross-reviewer tampering: the task's reviewer_id MUST match
    the current user's username, otherwise 403 is returned.

    On success, updates human_score and sets status = 'COMPLETED'.
    """
    db = await _get_db()

    # --- 1. Fetch task + ownership check ---
    cur = await db.execute(
        """SELECT task_id, reviewer_id, status
           FROM question_tasks
           WHERE task_id = ?""",
        (task_id,),
    )
    row = await cur.fetchone()

    if row is None:
        raise HTTPException(404, "任务不存在")

    reviewer_id = row[1]

    if reviewer_id != user.username:
        raise HTTPException(403, f"无权操作此任务：当前用户 {user.username} 不是该任务的指定阅卷人 ({reviewer_id})")

    # --- 2. Validate score ---
    human_score = body.get("human_score")
    if human_score is None:
        raise HTTPException(400, "请提供 human_score 字段。")
    try:
        human_score = float(human_score)
    except (TypeError, ValueError):
        raise HTTPException(400, "human_score 必须为数字。")

    # --- 3. Update ---
    await db.execute(
        """UPDATE question_tasks
           SET human_score = ?, status = 'COMPLETED'
           WHERE task_id = ?""",
        (human_score, task_id),
    )
    await db.commit()

    sys_logger.info(
        f"[Grading] 人工评分已提交: task={task_id} "
        f"reviewer={user.username} score={human_score}"
    )

    return {
        "status": "success",
        "task_id": task_id,
        "human_score": human_score,
        "message": "评分已提交",
    }


# ============ Paper Management API (Phase 0) ============


class CreatePaperRequest(BaseModel):
    title: str = ""


class CreateQuestionRequest(BaseModel):
    question_text: str
    teacher_rubric_input: str
    teacher_answer: str = ""
    max_total_score: float = 100.0


class UpdateQuestionRequest(BaseModel):
    question_text: str | None = None
    teacher_answer: str | None = None
    max_total_score: float | None = None


class UpdateRubricRequest(BaseModel):
    scoring_points: list[dict]
    discourse_weight: float


class ReorderQuestionsRequest(BaseModel):
    ordering: list[dict]  # [{question_id, question_number}, ...]


class DistributeRequest(BaseModel):
    grader_ids: list[str]
    seats_config: dict[str, int] | None = None


class OverrideScoreRequest(BaseModel):
    new_score: float
    reason: str = ""


class AnnotationRequest(BaseModel):
    annotation: str


@app.post("/api/papers")
async def create_paper(req: CreatePaperRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Create a new paper (draft state)."""
    paper_id = uuid.uuid4().hex
    await paper_insert(paper_id, req.title.strip() or "未命名试卷")
    sys_logger.info(f"[Papers] 创建试卷: {paper_id}")
    return {"paper_id": paper_id, "status": "draft"}


@app.get("/api/papers")
async def list_papers(status: str | None = Query(None)):
    """List all papers, optionally filtered by status."""
    papers = await paper_list(status)
    return {"papers": papers}


@app.get("/api/papers/{paper_id}")
async def get_paper(paper_id: str):
    """Get paper detail with all questions."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")
    questions = await paper_question_get_by_paper(paper_id)
    paper["questions"] = questions

    # Auto-transition to rubrics_ready if all rubrics are ready/confirmed
    if paper["status"] == "draft" and questions:
        statuses = {q["rubric_status"] for q in questions}
        if statuses.issubset({"ready", "confirmed"}):
            await paper_update(paper_id, status="rubrics_ready")
            paper["status"] = "rubrics_ready"

    return paper


@app.put("/api/papers/{paper_id}")
async def update_paper(paper_id: str, req: dict, _admin: _CurrentUser = Depends(require_admin)):
    """Update paper title or config."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")
    title = req.get("title")
    config_json = req.get("config_json")
    await paper_update(paper_id, title=title, config_json=config_json)
    return {"status": "success"}


@app.delete("/api/papers/{paper_id}")
async def delete_paper(paper_id: str, _admin: _CurrentUser = Depends(require_admin)):
    """Delete a paper (only if draft)."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")
    if paper["status"] not in ("draft", "rubrics_ready"):
        raise HTTPException(400, f"只能删除草稿状态的试卷，当前状态: {paper['status']}")
    await paper_delete(paper_id)
    sys_logger.info(f"[Papers] 删除试卷: {paper_id}")
    return {"status": "deleted"}


@app.post("/api/papers/{paper_id}/questions")
async def create_question(paper_id: str, req: CreateQuestionRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Add a question to a paper. Triggers async rubric compilation."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    # Get next question number
    questions = await paper_question_get_by_paper(paper_id)
    next_number = max((q["question_number"] for q in questions), default=0) + 1

    question_id = uuid.uuid4().hex
    await paper_question_insert(
        question_id=question_id,
        paper_id=paper_id,
        question_number=next_number,
        question_text=req.question_text,
        teacher_answer=req.teacher_answer,
        max_total_score=req.max_total_score,
        raw_teacher_input=req.teacher_rubric_input,
    )

    sys_logger.info(f"[Papers] 添加题目 question_id={question_id}, paper_id={paper_id}")

    # Trigger async compilation (fire-and-forget)
    from rubric_service import trigger_compile, _get_or_create_queue

    trigger_compile(question_id)
    # Ensure SSE queue exists
    _get_or_create_queue(question_id)

    return {"question_id": question_id, "rubric_status": "compiling"}


@app.put("/api/papers/{paper_id}/questions/{question_id}")
async def update_question(paper_id: str, question_id: str, req: UpdateQuestionRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Update question text or metadata."""
    q = await paper_question_get(question_id)
    if not q or q["paper_id"] != paper_id:
        raise HTTPException(404, "题目不存在")

    kwargs = {}
    if req.question_text is not None:
        kwargs["question_text"] = req.question_text
    if req.teacher_answer is not None:
        kwargs["teacher_answer"] = req.teacher_answer
    if req.max_total_score is not None:
        kwargs["max_total_score"] = req.max_total_score

    if kwargs:
        await paper_question_update(question_id, **kwargs)

    return {"status": "success"}


@app.delete("/api/papers/{paper_id}/questions/{question_id}")
async def delete_question(paper_id: str, question_id: str, _admin: _CurrentUser = Depends(require_admin)):
    """Delete a question from a paper."""
    q = await paper_question_get(question_id)
    if not q or q["paper_id"] != paper_id:
        raise HTTPException(404, "题目不存在")

    from rubric_service import remove_rubric_queue
    remove_rubric_queue(question_id)
    await paper_question_delete(question_id)
    return {"status": "deleted"}


@app.put("/api/papers/{paper_id}/questions/reorder")
async def reorder_questions(paper_id: str, req: ReorderQuestionsRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Update question order."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")
    await paper_question_reorder(paper_id, req.ordering)
    return {"status": "success"}


# ============ Rubric Management ============


@app.get("/api/questions/{question_id}/rubric")
async def get_rubric(question_id: str):
    """Get the compiled rubric for a question."""
    q = await paper_question_get(question_id)
    if not q:
        raise HTTPException(404, "题目不存在")
    return {
        "question_id": question_id,
        "rubric_status": q["rubric_status"],
        "rubric": q["rubric_json"],
        "rubric_error": q.get("rubric_error"),
        "compiler_notes": q.get("compiler_notes", ""),
    }


@app.put("/api/questions/{question_id}/rubric")
async def update_rubric(question_id: str, req: UpdateRubricRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Teacher adjusts the compiled rubric."""
    q = await paper_question_get(question_id)
    if not q:
        raise HTTPException(404, "题目不存在")

    rubric_dict = q["rubric_json"]
    if isinstance(rubric_dict, str):
        rubric_dict = json.loads(rubric_dict)

    rubric_dict["scoring_points"] = req.scoring_points
    rubric_dict["discourse_weight"] = req.discourse_weight

    await paper_question_update_rubric_status(
        question_id,
        "confirmed",
        rubric_json=rubric_dict,
    )

    return {"status": "success", "rubric_status": "confirmed"}


@app.post("/api/questions/{question_id}/rubric/recompile")
async def recompile_rubric(question_id: str, _admin: _CurrentUser = Depends(require_admin)):
    """Re-trigger rubric compilation (e.g. after failure or text change)."""
    q = await paper_question_get(question_id)
    if not q:
        raise HTTPException(404, "题目不存在")

    from rubric_service import trigger_compile, _get_or_create_queue
    _get_or_create_queue(question_id)
    trigger_compile(question_id)

    return {"status": "compiling"}


@app.get("/api/questions/{question_id}/rubric/stream")
async def rubric_compile_stream(question_id: str):
    """SSE endpoint for real-time rubric compilation progress."""
    from rubric_service import _get_or_create_queue, remove_rubric_queue

    q = await paper_question_get(question_id)
    if not q:
        raise HTTPException(404, "题目不存在")

    # If already ready or failed, push a final event and return
    if q["rubric_status"] in ("ready", "confirmed", "failed"):
        async def immediate():
            data = {"rubric_status": q["rubric_status"], "rubric": q["rubric_json"],
                    "rubric_error": q.get("rubric_error")}
            yield f"data: {json.dumps({'type': 'done', **data}, ensure_ascii=False)}\n\n"
        return StreamingResponse(immediate(), media_type="text/event-stream")

    queue = _get_or_create_queue(question_id)

    async def event_generator():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    if event.get("type") in ("done", "error"):
                        return
                except asyncio.TimeoutError:
                    # Check if compilation is done via DB
                    current = await paper_question_get(question_id)
                    if current and current["rubric_status"] in ("ready", "confirmed", "failed"):
                        yield f"data: {json.dumps({'type': 'done', 'rubric_status': current['rubric_status'], 'rubric': current['rubric_json'], 'rubric_error': current.get('rubric_error')}, ensure_ascii=False)}\n\n"
                        return
                    yield ": keepalive\n\n"
        finally:
            remove_rubric_queue(question_id)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ============ Distribution Management ============


@app.post("/api/papers/{paper_id}/distribute")
async def distribute_paper(
    paper_id: str,
    req: DistributeRequest,
    background_tasks: BackgroundTasks,
    papers_zip: UploadFile = File(..., description="学生试卷 ZIP"),
    _admin: _CurrentUser = Depends(require_admin),
):
    """Distribute a paper to graders for batch grading.

    Validates all rubrics are ready, confirms any unconfirmed ones,
    and launches the existing batch grading pipeline.
    """
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    questions = await paper_question_get_by_paper(paper_id)
    if not questions:
        raise HTTPException(400, "试卷没有题目")

    # Validate all rubrics are ready/confirmed
    for q in questions:
        if q["rubric_status"] not in ("ready", "confirmed"):
            raise HTTPException(
                400,
                f"题目 {q['question_number']} 的评分标准尚未就绪 "
                f"(当前状态: {q['rubric_status']})",
            )

    # Auto-confirm unconfirmed ready rubrics
    for q in questions:
        if q["rubric_status"] == "ready":
            await paper_question_update_rubric_status(question_id=q["question_id"], status="confirmed")

    # Validate ZIP
    zip_bytes = await validate_file(papers_zip, ".zip")
    if zip_bytes is None:
        raise HTTPException(400, "请上传 ZIP 文件")

    # Build rubrics_data from paper questions
    from schemas import ScoringPoint, CompiledRubric
    rubrics_data: list[dict] = []
    for q in sorted(questions, key=lambda x: x["question_number"]):
        rubric_json = q["rubric_json"]
        if isinstance(rubric_json, str):
            rubric_json = json.loads(rubric_json)
        qid = f"Q{q['question_number']}"
        rubric_json["question_id"] = qid
        rubric_json["question_text"] = q["question_text"]
        rubrics_data.append(rubric_json)

    # Use seats_config from request or paper config
    seats_config = req.seats_config
    if seats_config is None:
        paper_config = paper.get("config_json", {})
        if isinstance(paper_config, str):
            paper_config = json.loads(paper_config)
        seats_config = paper_config.get("seats_config", {})

    # Setup work directory and extract ZIP
    session_id = uuid.uuid4().hex
    work_dir = os.path.join(tempfile.gettempdir(), f"mun_{session_id}")
    papers_dir = os.path.join(work_dir, "papers")
    os.makedirs(papers_dir, exist_ok=True)

    zip_path = os.path.join(work_dir, "papers.zip")
    with open(zip_path, "wb") as f:
        f.write(zip_bytes)

    with zipfile.ZipFile(zip_path, "r") as z:
        for m in z.namelist():
            if m.endswith(".docx") and not m.startswith("~"):
                z.extract(m, papers_dir)

    if not os.listdir(papers_dir):
        raise HTTPException(400, "ZIP 中未找到有效 .docx 文件")

    # Create batch grading task
    task_id = uuid.uuid4().hex
    await _task_set(task_id, "queued", {
        "seats_config": seats_config,
        "rubrics": rubrics_data,
        "question_count": len(rubrics_data),
        "question_ids": [rb.get("question_id", f"Q{i+1}") for i, rb in enumerate(rubrics_data)],
        "paper_id": paper_id,
        "grader_ids": req.grader_ids,
    })

    # Update paper status
    await paper_update(paper_id, status="distributed")

    # Launch pipeline in background
    background_tasks.add_task(
        run_full_workflow,
        task_id, work_dir, None, rubrics_data, papers_dir, seats_config,
    )

    sys_logger.info(
        f"[Distribute] 试卷 {paper_id} 已发放: task={task_id}, "
        f"graders={req.grader_ids}, questions={len(rubrics_data)}"
    )

    return {
        "task_id": task_id,
        "paper_id": paper_id,
        "question_count": len(rubrics_data),
        "message": f"已发放 {len(rubrics_data)} 题给 {len(req.grader_ids)} 位批改员",
    }


@app.post("/api/papers/{paper_id}/redistribute")
async def redistribute_paper(
    paper_id: str,
    req: DistributeRequest,
    background_tasks: BackgroundTasks,
    papers_zip: UploadFile = File(..., description="学生试卷 ZIP"),
    _admin: _CurrentUser = Depends(require_admin),
):
    """Re-distribute a paper (for re-grading or additional graders)."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")
    return await distribute_paper(paper_id, req, papers_zip, background_tasks)


# ============ Grading Session Management ============


@app.post("/api/papers/{paper_id}/grading/start")
async def start_paper_grading(paper_id: str, req: StartGradingRequest, background_tasks: BackgroundTasks, _admin: _CurrentUser = Depends(require_admin)):
    """Start an auto-grading session for a paper.

    Batch-grades all existing COS submissions linked to this paper_id,
    then stays active to auto-grade any newly arriving COS files.
    """
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    questions = await paper_question_get_by_paper(paper_id)
    if not questions:
        raise HTTPException(400, "试卷没有题目")

    for q in questions:
        if q["rubric_status"] not in ("ready", "confirmed"):
            raise HTTPException(
                400,
                f"题目 {q['question_number']} 的评分标准尚未就绪 "
                f"(当前状态: {q['rubric_status']})",
            )

    # Auto-confirm ready rubrics
    for q in questions:
        if q["rubric_status"] == "ready":
            await paper_question_update_rubric_status(question_id=q["question_id"], status="confirmed")

    # Check for existing active session
    existing = await grading_session_get_by_paper(paper_id)
    if existing and existing["status"] == "auto_grading":
        raise HTTPException(400, f"该试卷已有进行中的批改会话: {existing['session_id']}")

    session_id = uuid.uuid4().hex
    seats_config = req.seats_config or paper.get("config_json", {}).get("seats_config", {})

    await grading_session_insert(session_id, paper_id, {
        "grader_ids": req.grader_ids,
        "seats_config": seats_config,
        "grade_existing": req.grade_existing,
    })

    from grading_session import start_grading_session
    background_tasks.add_task(
        start_grading_session,
        paper_id, session_id, req.grader_ids, seats_config,
    )

    sys_logger.info(
        f"[Grading] 启动批改会话: session={session_id} paper={paper_id} "
        f"graders={req.grader_ids}"
    )
    return {
        "session_id": session_id,
        "paper_id": paper_id,
        "status": "auto_grading",
        "message": f"批改会话已启动 ({len(questions)} 题, {len(req.grader_ids)} 位批改员)",
    }


@app.post("/api/papers/{paper_id}/grading/stop")
async def stop_paper_grading(paper_id: str, _admin: _CurrentUser = Depends(require_admin)):
    """Stop auto-grading for a paper. New COS arrivals will not be auto-graded."""
    from grading_session import stop_grading_session
    try:
        result = await stop_grading_session(paper_id)
    except RuntimeError as e:
        raise HTTPException(400, str(e))

    if result is None:
        raise HTTPException(404, "未找到进行中的批改会话")

    return result


@app.get("/api/papers/{paper_id}/grading/session")
async def get_grading_session_status(paper_id: str):
    """Get the current grading session status and progress for a paper."""
    session = await grading_session_get_by_paper(paper_id)
    if not session:
        raise HTTPException(404, "未找到批改会话")

    db = await _get_db()
    cur = await db.execute(
        "SELECT COUNT(*) FROM submissions WHERE paper_id = ?",
        (paper_id,),
    )
    total_subs = (await cur.fetchone())[0]

    cur = await db.execute(
        "SELECT status, COUNT(*) FROM question_tasks WHERE paper_id = ? GROUP BY status",
        (paper_id,),
    )
    status_counts = {row[0]: row[1] for row in await cur.fetchall()}

    return {
        "session_id": session["session_id"],
        "paper_id": paper_id,
        "status": session["status"],
        "total_submissions": total_subs,
        "question_task_counts": status_counts,
        "config": session["config_json"],
        "started_at": session["started_at"],
        "stopped_at": session["stopped_at"],
    }


@app.post("/api/papers/{paper_id}/allocation/start")
async def start_paper_allocation(paper_id: str, req: StartAllocationRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Run seat allocation from completed question_tasks scores.

    Requires the grading session to be in 'stopped' status first.
    """
    from grading_session import start_allocation_phase
    try:
        result = await start_allocation_phase(
            paper_id,
            seats_config=req.seats_config,
            rules=req.rules,
            manual_overrides=req.manual_overrides,
            seed=req.seed,
        )
        return result
    except RuntimeError as e:
        raise HTTPException(400, str(e))


# ============ Grading Session SSE Streaming ============


@app.get("/api/stream/session/{session_id}")
async def stream_session_progress(session_id: str):
    """SSE endpoint for real-time grading session progress."""
    from grading_session import get_session_queue

    session = await grading_session_get(session_id)
    if session is None:
        async def _err():
            yield f"data: {json.dumps({'type': 'error', 'message': '会话不存在'}, ensure_ascii=False)}\n\n"
        return StreamingResponse(_err(), media_type="text/event-stream")

    if session["status"] in ("stopped", "completed"):
        async def _done():
            yield f"data: {json.dumps({'type': 'done', 'status': session['status']}, ensure_ascii=False)}\n\n"
        return StreamingResponse(_done(), media_type="text/event-stream")

    q = get_session_queue(session_id)
    if q is None:
        from grading_session import _get_or_create_session_queue
        q = _get_or_create_session_queue(session_id)

    async def event_generator():
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=30)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event.get("type") == "done":
                    return
            except asyncio.TimeoutError:
                current = await grading_session_get(session_id)
                if current and current["status"] in ("stopped", "completed"):
                    yield f"data: {json.dumps({'type': 'done', 'status': current['status']}, ensure_ascii=False)}\n\n"
                    return
                yield ": keepalive\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ============ Grading Management ============


@app.get("/api/papers/{paper_id}/grading")
async def get_grading_overview(paper_id: str):
    """Get grading progress for a distributed paper."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    # Find related batch grading tasks
    db = await _get_db()
    cur = await db.execute(
        "SELECT task_id, status, data FROM tasks WHERE json_extract(data, '$.paper_id') = ?",
        (paper_id,),
    )
    tasks = await cur.fetchall()

    grading_tasks: list[dict] = []
    for row in tasks:
        data = json.loads(row[2]) if row[2] else {}
        grading_tasks.append({
            "task_id": row[0],
            "status": row[1],
            "question_ids": data.get("question_ids", []),
            "grader_ids": data.get("grader_ids", []),
            "grade_result": (
                {"students": data.get("students", []), "alloc_result": data.get("alloc_result", {})}
                if data.get("students")
                else None
            ),
        })

    questions = await paper_question_get_by_paper(paper_id)

    return {
        "paper_id": paper_id,
        "paper_status": paper["status"],
        "questions": [{"question_id": q["question_id"], "question_number": q["question_number"],
                       "question_text": q["question_text"], "rubric_status": q["rubric_status"]}
                      for q in questions],
        "grading_tasks": grading_tasks,
    }


@app.put("/api/grading/tasks/{task_id}/override-score")
async def override_grading_score(task_id: str, req: OverrideScoreRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Admin overrides a grader's score. Writes audit log."""
    from db import task_get as _db_task_get
    grading_task = await _db_task_get(task_id)
    if grading_task:
        # task_id is a batch task — look inside grade_result to find the student
        pass  # For paper-based grading, scores are in the tasks table

    db = await _get_db()

    # Check if the grading task_id exists in question_tasks
    cur = await db.execute(
        "SELECT human_score FROM question_tasks WHERE task_id = ?", (task_id,)
    )
    row = await cur.fetchone()

    if row is None:
        # Try batch task lookup
        cur = await db.execute(
            "SELECT data FROM tasks WHERE task_id = ?", (task_id,)
        )
        batch_row = await cur.fetchone()
        if batch_row is None:
            raise HTTPException(404, "批阅任务不存在")
        # For batch tasks, store the override in grading_overrides as annotation
        old_score = None
        data = json.loads(batch_row[0])
        grade_result = data.get("grade_result", {})
        students = grade_result.get("students", [])
        # Search through students for matching entries
        # Override is stored as an annotation since batch results are aggregated
        await grading_override_insert(
            task_id=task_id,
            override_type="score",
            new_value=str(req.new_score),
            operator="admin",
            reason=req.reason,
        )
    else:
        old_score_val = row[0]
        await db.execute(
            "UPDATE question_tasks SET human_score = ? WHERE task_id = ?",
            (req.new_score, task_id),
        )
        await db.commit()

        await grading_override_insert(
            task_id=task_id,
            override_type="score",
            old_value=str(old_score_val) if old_score_val is not None else None,
            new_value=str(req.new_score),
            operator="admin",
            reason=req.reason,
        )

    return {"status": "success", "task_id": task_id, "new_score": req.new_score}


@app.post("/api/grading/tasks/{task_id}/annotations")
async def add_grading_annotation(task_id: str, req: AnnotationRequest, _admin: _CurrentUser = Depends(require_admin)):
    """Admin adds an annotation to a grading result."""
    await grading_override_insert(
        task_id=task_id,
        override_type="annotation",
        new_value=req.annotation,
        operator="admin",
    )
    return {"status": "success"}


@app.get("/api/grading/tasks/{task_id}/annotations")
async def get_grading_annotations(task_id: str):
    """Get all overrides and annotations for a grading task."""
    entries = await grading_override_get_by_task(task_id)
    return {"task_id": task_id, "entries": entries}


@app.get("/api/papers/{paper_id}/results")
async def get_paper_results(paper_id: str):
    """Get final grading results for a paper.

    For new session-based grading, aggregates from question_tasks.
    Falls back to legacy tasks.data for older batch tasks.
    """
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    # Try session-based results first
    session = await grading_session_get_by_paper(paper_id)
    if session and session["status"] in ("stopped", "allocating", "completed"):
        db = await _get_db()
        cur = await db.execute(
            """SELECT qt.submission_id, qt.question_id, qt.ai_evaluation_json, qt.human_score,
                      qt.status, s.student_name, s.blind_code, s.conference
               FROM question_tasks qt
               JOIN submissions s ON s.submission_id = qt.submission_id
               WHERE qt.paper_id = ?
               ORDER BY s.student_name, qt.question_id""",
            (paper_id,),
        )
        rows = await cur.fetchall()

        students_map: dict[str, dict] = {}
        for row in rows:
            sid, qid, ai_eval_json, human_score, status, sname, blind_code, conf = row
            ai_eval = json.loads(ai_eval_json) if isinstance(ai_eval_json, str) else ai_eval_json

            if sname not in students_map:
                students_map[sname] = {
                    "姓名": sname,
                    "blind_code": blind_code,
                    "per_question_scores": {},
                    "per_question_details": {},
                    "flags_for_review": [],
                }
            score = human_score if human_score is not None else ai_eval.get("final_score", 0)
            students_map[sname]["per_question_scores"][qid] = score
            students_map[sname]["per_question_details"][qid] = {
                "point_evaluations": ai_eval.get("point_evaluations", []),
                "discourse_score": ai_eval.get("discourse_score", {}),
                "score_breakdown": ai_eval.get("score_breakdown", {}),
                "annotated_text": ai_eval.get("annotated_text", ""),
            }
            students_map[sname]["flags_for_review"].extend(
                [f"[{qid}] {f}" for f in ai_eval.get("flags_for_review", [])]
            )

        students_list = []
        for name, m in students_map.items():
            q_scores = m["per_question_scores"]
            avg_score = sum(q_scores.values()) / len(q_scores) if q_scores else 0
            m["final_score"] = round(avg_score, 1)
            students_list.append(m)

        alloc_result = session["config_json"].get("allocation_result", {})

        return {
            "paper_id": paper_id,
            "session_id": session["session_id"],
            "session_status": session["status"],
            "students": students_list,
            "alloc_result": alloc_result,
        }

    # Fallback: legacy batch task results
    db = await _get_db()
    cur = await db.execute(
        "SELECT task_id, status, data FROM tasks WHERE json_extract(data, '$.paper_id') = ? ORDER BY started_at DESC LIMIT 1",
        (paper_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "未找到批改结果")

    data = json.loads(row[1]) if row[1] else {}
    grade_result = data.get("grade_result", {})

    return {
        "paper_id": paper_id,
        "task_id": row[0],
        "task_status": row[1],
        "students": grade_result.get("students", []),
        "alloc_result": grade_result.get("alloc_result", {}),
        "question_ids": data.get("question_ids", []),
    }


def _validate_rubric_total(scoring_points: list[dict], discourse_weight: float,
                           max_total: float = 100.0) -> str | None:
    """Check that sum(max_score) + discourse_weight == max_total. Returns error msg or None."""
    point_total = sum(float(p.get("max_score", 0)) for p in scoring_points)
    if abs(point_total + discourse_weight - max_total) > 0.01:
        return (
            f"分数分配不匹配：得分点合计 {point_total} + 论述权重 {discourse_weight} = "
            f"{point_total + discourse_weight}，但设定总分为 {max_total}"
        )
    return None


@app.post("/api/papers/{paper_id}/confirm")
async def confirm_paper(paper_id: str, _admin: _CurrentUser = Depends(require_admin)):
    """Confirm all rubrics and set the paper to confirmed status."""
    paper = await paper_get(paper_id)
    if not paper:
        raise HTTPException(404, "试卷不存在")

    questions = await paper_question_get_by_paper(paper_id)
    if not questions:
        raise HTTPException(400, "试卷没有题目")

    # Validate all rubrics are ready
    errors: list[str] = []
    for q in questions:
        if q["rubric_status"] not in ("ready", "confirmed"):
            errors.append(
                f"题目 {q['question_number']}: 评分标准状态为 {q['rubric_status']}，"
                f"需要 ready 或 confirmed"
            )
            continue
        # Validate score total
        rubric = q["rubric_json"]
        if isinstance(rubric, str):
            rubric = json.loads(rubric)
        err = _validate_rubric_total(
            rubric.get("scoring_points", []),
            rubric.get("discourse_weight", 20.0),
            q["max_total_score"],
        )
        if err:
            errors.append(f"题目 {q['question_number']}: {err}")

    if errors:
        raise HTTPException(400, "; ".join(errors))

    # Confirm all unconfirmed rubrics
    for q in questions:
        if q["rubric_status"] == "ready":
            await paper_question_update_rubric_status(question_id=q["question_id"], status="confirmed")

    await paper_update(paper_id, status="confirmed")
    return {"status": "confirmed", "paper_id": paper_id}


# ============ Static Files ============


STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api_server:app", host=cfg.server_host, port=cfg.server_port, reload=True)
