"""Integration tests for the paper management API (Phase 0).

Tests paper CRUD, question CRUD, rubric status transitions, and grading overrides.
"""
import asyncio
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import db as _db_module

# Use a temp DB to avoid lock conflicts with running servers
import tempfile
tmp_db = os.path.join(tempfile.gettempdir(), f"test_paper_{uuid.uuid4().hex}.db")
_db_module.DB_PATH = tmp_db

from db import (
    init_db, close_db,
    paper_insert, paper_get, paper_list, paper_update, paper_delete,
    paper_question_insert, paper_question_get, paper_question_get_by_paper,
    paper_question_update, paper_question_update_rubric_status,
    paper_question_delete, paper_question_reorder,
    grading_override_insert, grading_override_get_by_task,
)


async def main():
    await init_db()
    print("DB initialized\n")

    # --- Test 1: Paper CRUD ---
    print("--- Test 1: Paper CRUD ---")
    paper_id = uuid.uuid4().hex[:16]
    await paper_insert(paper_id, "Test Paper")
    p = await paper_get(paper_id)
    assert p is not None, "paper_get should return a dict"
    assert p["title"] == "Test Paper"
    assert p["status"] == "draft"
    print("  PASS paper_insert + paper_get")

    papers = await paper_list()
    assert len(papers) > 0
    assert any(pp["paper_id"] == paper_id for pp in papers)
    print("  PASS paper_list")

    papers_draft = await paper_list("draft")
    assert all(pp["status"] == "draft" for pp in papers_draft)
    print("  PASS paper_list(status=draft)")

    await paper_update(paper_id, title="Updated Paper")
    p = await paper_get(paper_id)
    assert p["title"] == "Updated Paper"
    print("  PASS paper_update(title)")

    await paper_update(paper_id, status="rubrics_ready")
    p = await paper_get(paper_id)
    assert p["status"] == "rubrics_ready"
    print("  PASS paper_update(status)")

    # --- Test 2: Question CRUD ---
    print("\n--- Test 2: Question CRUD ---")
    q1_id = uuid.uuid4().hex[:16]
    await paper_question_insert(
        question_id=q1_id, paper_id=paper_id, question_number=1,
        question_text="What is the Voting Rights Act?",
        max_total_score=100.0,
        raw_teacher_input="Score based on historical accuracy and analysis.",
    )
    q = await paper_question_get(q1_id)
    assert q is not None
    assert q["rubric_status"] == "pending"
    assert q["question_number"] == 1
    print("  PASS paper_question_insert + get (pending)")

    q2_id = uuid.uuid4().hex[:16]
    await paper_question_insert(
        question_id=q2_id, paper_id=paper_id, question_number=2,
        question_text="Analyze the impact of federal legislation.",
        max_total_score=100.0,
        raw_teacher_input="Students should discuss federal vs state power.",
    )

    all_qs = await paper_question_get_by_paper(paper_id)
    assert len(all_qs) == 2
    assert all_qs[0]["question_number"] == 1
    assert all_qs[1]["question_number"] == 2
    print("  PASS paper_question_get_by_paper (ordering)")

    # Update question
    await paper_question_update(q1_id, question_text="Updated question text")
    q = await paper_question_get(q1_id)
    assert q["question_text"] == "Updated question text"
    print("  PASS paper_question_update")

    # Reorder
    await paper_question_reorder(paper_id, [
        {"question_id": q1_id, "question_number": 2},
        {"question_id": q2_id, "question_number": 1},
    ])
    qs_reordered = await paper_question_get_by_paper(paper_id)
    assert qs_reordered[0]["question_id"] == q2_id
    assert qs_reordered[1]["question_id"] == q1_id
    print("  PASS paper_question_reorder")

    # --- Test 3: Rubric Status Transitions ---
    print("\n--- Test 3: Rubric Status ---")
    # pending -> compiling
    await paper_question_update_rubric_status(q1_id, "compiling")
    q = await paper_question_get(q1_id)
    assert q["rubric_status"] == "compiling"
    print("  PASS pending -> compiling")

    # compiling -> ready with rubric data
    rubric_data = {
        "question_id": "Q1",
        "scoring_points": [
            {"id": "P1", "point_description": "Test point 1", "max_score": 40, "evidence_requirement": "Must mention X"},
            {"id": "P2", "point_description": "Test point 2", "max_score": 40, "evidence_requirement": "Must analyze Y"},
        ],
        "discourse_weight": 20,
        "compiler_notes": "Mock compilation output",
    }
    await paper_question_update_rubric_status(
        q1_id, "ready",
        rubric_json=rubric_data,
        compiler_notes="Mock compilation output",
    )
    q = await paper_question_get(q1_id)
    assert q["rubric_status"] == "ready"
    assert q["rubric_json"]["discourse_weight"] == 20
    assert len(q["rubric_json"]["scoring_points"]) == 2
    print("  PASS compiling -> ready with rubric data")

    # ready -> confirmed
    await paper_question_update_rubric_status(q1_id, "confirmed")
    q = await paper_question_get(q1_id)
    assert q["rubric_status"] == "confirmed"
    print("  PASS ready -> confirmed")

    # compiling -> failed
    await paper_question_update_rubric_status(q2_id, "failed", rubric_error="LLM timeout")
    q = await paper_question_get(q2_id)
    assert q["rubric_status"] == "failed"
    assert q["rubric_error"] == "LLM timeout"
    print("  PASS compiling -> failed with error")

    # --- Test 4: Grading Overrides ---
    print("\n--- Test 4: Grading Overrides ---")
    task_id = uuid.uuid4().hex[:16]
    await grading_override_insert(
        task_id=task_id, override_type="score",
        old_value="85", new_value="90", operator="admin", reason="Incorrect AI scoring",
    )
    await grading_override_insert(
        task_id=task_id, override_type="annotation",
        new_value="This student needs re-evaluation", operator="admin",
    )
    entries = await grading_override_get_by_task(task_id)
    assert len(entries) == 2
    assert entries[0]["override_type"] == "annotation"  # most recent first
    assert entries[1]["override_type"] == "score"
    assert entries[1]["old_value"] == "85"
    assert entries[1]["new_value"] == "90"
    print("  PASS grading_override_insert + get_by_task")

    # --- Test 5: Delete (cleanup) ---
    print("\n--- Test 5: Delete ---")
    await paper_question_delete(q2_id)
    qs = await paper_question_get_by_paper(paper_id)
    assert len(qs) == 1
    print("  PASS paper_question_delete")

    await paper_delete(paper_id)
    p = await paper_get(paper_id)
    assert p is None
    papers_after = await paper_list()
    assert not any(pp["paper_id"] == paper_id for pp in papers_after)
    print("  PASS paper_delete (cascades to questions)")

    await close_db()
    try:
        os.remove(tmp_db)
    except Exception:
        pass
    print("\nAll tests passed!")


if __name__ == "__main__":
    asyncio.run(main())
