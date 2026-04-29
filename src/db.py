"""Shared SQLite database layer — used by api_server and submission_processor.

Breaks what would otherwise be a circular import between the two modules.
"""

import json
import os
import time

import aiosqlite

_db: aiosqlite.Connection | None = None
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tasks.db")


async def get_db() -> aiosqlite.Connection:
    if _db is None:
        raise RuntimeError("数据库未初始化")
    return _db


async def init_db() -> None:
    global _db
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    _db = await aiosqlite.connect(DB_PATH)
    await _db.execute("PRAGMA journal_mode=WAL;")
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            data TEXT NOT NULL DEFAULT '{}',
            started_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            ts REAL NOT NULL,
            event_data TEXT NOT NULL
        );
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            submission_id TEXT PRIMARY KEY,
            conference TEXT NOT NULL DEFAULT '',
            committee TEXT NOT NULL DEFAULT '',
            student_name TEXT NOT NULL DEFAULT '',
            delegate_id TEXT NOT NULL DEFAULT '',
            blind_code TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'RECEIVED',
            paper_id TEXT NOT NULL DEFAULT ''
        );
    """)
    try:
        await _db.execute("ALTER TABLE submissions ADD COLUMN paper_id TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass  # Column already exists (migration from older schema)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_submissions_paper ON submissions(paper_id);
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS question_tasks (
            task_id TEXT PRIMARY KEY,
            submission_id TEXT NOT NULL,
            question_id TEXT NOT NULL DEFAULT 'Q1',
            reviewer_id TEXT NOT NULL DEFAULT '',
            ai_evaluation_json TEXT NOT NULL DEFAULT '{}',
            human_score REAL,
            status TEXT NOT NULL DEFAULT 'PENDING_REVIEW',
            paper_id TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (submission_id) REFERENCES submissions(submission_id)
        );
    """)
    try:
        await _db.execute("ALTER TABLE question_tasks ADD COLUMN paper_id TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_question_tasks_submission
        ON question_tasks(submission_id);
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_question_tasks_paper
        ON question_tasks(paper_id);
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS grading_sessions (
            session_id TEXT PRIMARY KEY,
            paper_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'idle',
            config_json TEXT NOT NULL DEFAULT '{}',
            started_at REAL NOT NULL,
            stopped_at REAL,
            updated_at REAL NOT NULL,
            FOREIGN KEY (paper_id) REFERENCES papers(paper_id)
        );
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_grading_sessions_paper
        ON grading_sessions(paper_id);
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'grader',
            display_name TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        );
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS papers (
            paper_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft',
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS paper_questions (
            question_id TEXT PRIMARY KEY,
            paper_id TEXT NOT NULL,
            question_number INTEGER NOT NULL,
            question_text TEXT NOT NULL DEFAULT '',
            teacher_answer TEXT NOT NULL DEFAULT '',
            max_total_score REAL NOT NULL DEFAULT 100.0,
            rubric_status TEXT NOT NULL DEFAULT 'pending',
            rubric_json TEXT NOT NULL DEFAULT '{}',
            rubric_error TEXT,
            raw_teacher_input TEXT NOT NULL DEFAULT '',
            compiler_notes TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            FOREIGN KEY (paper_id) REFERENCES papers(paper_id)
        );
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_paper_questions_paper
        ON paper_questions(paper_id);
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS grading_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            override_type TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            operator TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        );
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_grading_overrides_task
        ON grading_overrides(task_id);
    """)
    await _db.commit()


async def close_db() -> None:
    global _db
    if _db is not None:
        await _db.close()
        _db = None


# --- Submissions & QuestionTasks helpers (Module 2) ---


async def submission_upsert(record: dict) -> None:
    """Insert or replace a row in the submissions table."""
    db = await get_db()
    await db.execute(
        """INSERT OR REPLACE INTO submissions
           (submission_id, conference, committee, student_name, delegate_id, blind_code, status, paper_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record["submission_id"],
            record.get("conference", ""),
            record.get("committee", ""),
            record.get("student_name", ""),
            record.get("delegate_id", ""),
            record.get("blind_code", ""),
            record.get("status", "RECEIVED"),
            record.get("paper_id", ""),
        ),
    )
    await db.commit()


async def submission_get(submission_id: str) -> dict | None:
    """Fetch a single submission row by PK."""
    db = await get_db()
    cur = await db.execute(
        "SELECT submission_id, conference, committee, student_name, delegate_id, blind_code, status, paper_id FROM submissions WHERE submission_id = ?",
        (submission_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "submission_id": row[0], "conference": row[1], "committee": row[2],
        "student_name": row[3], "delegate_id": row[4], "blind_code": row[5], "status": row[6],
        "paper_id": row[7],
    }


async def question_tasks_delete_by_submission(submission_id: str) -> int:
    """Delete all question_tasks for a submission. Returns deleted count."""
    db = await get_db()
    cur = await db.execute("SELECT COUNT(*) FROM question_tasks WHERE submission_id = ?", (submission_id,))
    count = (await cur.fetchone())[0]
    await db.execute("DELETE FROM question_tasks WHERE submission_id = ?", (submission_id,))
    await db.commit()
    return count


async def question_task_insert(record: dict) -> None:
    """Insert a single row into question_tasks."""
    db = await get_db()
    await db.execute(
        """INSERT INTO question_tasks (task_id, submission_id, question_id, reviewer_id, ai_evaluation_json, human_score, status, paper_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record["task_id"],
            record["submission_id"],
            record.get("question_id", "Q1"),
            record.get("reviewer_id", ""),
            json.dumps(record.get("ai_evaluation_json", {}), ensure_ascii=False),
            record.get("human_score"),
            record.get("status", "PENDING_REVIEW"),
            record.get("paper_id", ""),
        ),
    )
    await db.commit()


# --- Tasks helpers (Module 1 background tasks) ---


async def task_insert(task_id: str, status: str = "queued", data: dict | None = None) -> None:
    db = await get_db()
    now = time.time()
    await db.execute(
        "INSERT INTO tasks (task_id, status, data, started_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (task_id, status, json.dumps(data or {}, ensure_ascii=False), now, now),
    )
    await db.commit()


async def task_update(task_id: str, status: str, data: dict | None = None) -> None:
    db = await get_db()
    now = time.time()
    if data is not None:
        await db.execute("UPDATE tasks SET status = ?, data = ?, updated_at = ? WHERE task_id = ?", (status, json.dumps(data, ensure_ascii=False), now, task_id))
    else:
        await db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE task_id = ?", (status, now, task_id))
    await db.commit()


async def task_get(task_id: str) -> dict | None:
    db = await get_db()
    cur = await db.execute("SELECT task_id, status, data, started_at, updated_at FROM tasks WHERE task_id = ?", (task_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return {"task_id": row[0], "status": row[1], "data": json.loads(row[2]), "started_at": row[3], "updated_at": row[4]}


async def task_event_append(task_id: str, event_data: dict) -> None:
    db = await get_db()
    now = time.time()
    await db.execute("INSERT INTO task_events (task_id, ts, event_data) VALUES (?, ?, ?)", (task_id, now, json.dumps(event_data, ensure_ascii=False)))
    await db.commit()


# --- Grading Sessions helpers ---


async def grading_session_insert(session_id: str, paper_id: str, config_json: dict | None = None) -> None:
    db = await get_db()
    now = time.time()
    await db.execute(
        "INSERT INTO grading_sessions (session_id, paper_id, status, config_json, started_at, updated_at) VALUES (?, ?, 'idle', ?, ?, ?)",
        (session_id, paper_id, json.dumps(config_json or {}, ensure_ascii=False), now, now),
    )
    await db.commit()


async def grading_session_update(session_id: str, status: str | None = None,
                                  config_json: dict | None = None,
                                  stopped_at: float | None = None) -> None:
    db = await get_db()
    now = time.time()
    sets: list[str] = ["updated_at = ?"]
    params: list = [now]
    if status is not None:
        sets.append("status = ?")
        params.append(status)
    if config_json is not None:
        sets.append("config_json = ?")
        params.append(json.dumps(config_json, ensure_ascii=False))
    if stopped_at is not None:
        sets.append("stopped_at = ?")
        params.append(stopped_at)
    params.append(session_id)
    await db.execute(f"UPDATE grading_sessions SET {', '.join(sets)} WHERE session_id = ?", tuple(params))
    await db.commit()


async def grading_session_get(session_id: str) -> dict | None:
    db = await get_db()
    cur = await db.execute(
        "SELECT session_id, paper_id, status, config_json, started_at, stopped_at, updated_at FROM grading_sessions WHERE session_id = ?",
        (session_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "session_id": row[0], "paper_id": row[1], "status": row[2],
        "config_json": json.loads(row[3]), "started_at": row[4],
        "stopped_at": row[5], "updated_at": row[6],
    }


async def grading_session_get_by_paper(paper_id: str) -> dict | None:
    """Return the most recent session for a paper (by started_at DESC)."""
    db = await get_db()
    cur = await db.execute(
        "SELECT session_id, paper_id, status, config_json, started_at, stopped_at, updated_at FROM grading_sessions WHERE paper_id = ? ORDER BY started_at DESC LIMIT 1",
        (paper_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "session_id": row[0], "paper_id": row[1], "status": row[2],
        "config_json": json.loads(row[3]), "started_at": row[4],
        "stopped_at": row[5], "updated_at": row[6],
    }


# --- Users helpers ---


async def user_get(username: str) -> dict | None:
    """Fetch a single user by username."""
    db = await get_db()
    cur = await db.execute(
        "SELECT username, password_hash, role, display_name, created_at FROM users WHERE username = ?",
        (username,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "username": row[0], "password_hash": row[1], "role": row[2],
        "display_name": row[3], "created_at": row[4],
    }


async def user_upsert(username: str, password_hash: str, role: str = "grader",
                       display_name: str = "") -> None:
    """Insert or replace a user row."""
    db = await get_db()
    now = time.time()
    await db.execute(
        "INSERT OR REPLACE INTO users (username, password_hash, role, display_name, created_at) VALUES (?, ?, ?, ?, ?)",
        (username, password_hash, role, display_name, now),
    )
    await db.commit()


async def user_list() -> list[dict]:
    """List all users."""
    db = await get_db()
    cur = await db.execute(
        "SELECT username, password_hash, role, display_name, created_at FROM users ORDER BY created_at",
    )
    rows = await cur.fetchall()
    return [
        {"username": r[0], "password_hash": r[1], "role": r[2],
         "display_name": r[3], "created_at": r[4]}
        for r in rows
    ]


async def user_delete(username: str) -> bool:
    """Delete a user. Returns True if deleted, False if not found."""
    db = await get_db()
    cur = await db.execute("SELECT COUNT(*) FROM users WHERE username = ?", (username,))
    if (await cur.fetchone())[0] == 0:
        return False
    await db.execute("DELETE FROM users WHERE username = ?", (username,))
    await db.commit()
    return True


# --- Papers helpers ---


async def paper_insert(paper_id: str, title: str = "") -> None:
    db = await get_db()
    now = time.time()
    await db.execute(
        "INSERT INTO papers (paper_id, title, status, config_json, created_at, updated_at) VALUES (?, ?, 'draft', '{}', ?, ?)",
        (paper_id, title, now, now),
    )
    await db.commit()


async def paper_get(paper_id: str) -> dict | None:
    db = await get_db()
    cur = await db.execute(
        "SELECT paper_id, title, status, config_json, created_at, updated_at FROM papers WHERE paper_id = ?",
        (paper_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "paper_id": row[0], "title": row[1], "status": row[2],
        "config_json": json.loads(row[3]), "created_at": row[4], "updated_at": row[5],
    }


async def paper_list(status: str | None = None) -> list[dict]:
    db = await get_db()
    if status:
        cur = await db.execute(
            "SELECT p.paper_id, p.title, p.status, p.created_at, p.updated_at, "
            "(SELECT COUNT(*) FROM paper_questions pq WHERE pq.paper_id = p.paper_id) AS question_count "
            "FROM papers p WHERE p.status = ? ORDER BY p.created_at DESC",
            (status,),
        )
    else:
        cur = await db.execute(
            "SELECT p.paper_id, p.title, p.status, p.created_at, p.updated_at, "
            "(SELECT COUNT(*) FROM paper_questions pq WHERE pq.paper_id = p.paper_id) AS question_count "
            "FROM papers p ORDER BY p.created_at DESC",
        )
    rows = await cur.fetchall()
    return [
        {"paper_id": r[0], "title": r[1], "status": r[2], "created_at": r[3],
         "updated_at": r[4], "question_count": r[5]}
        for r in rows
    ]


async def paper_update(paper_id: str, title: str | None = None,
                       status: str | None = None, config_json: dict | None = None) -> None:
    db = await get_db()
    now = time.time()
    sets: list[str] = ["updated_at = ?"]
    params: list = [now]
    if title is not None:
        sets.append("title = ?")
        params.append(title)
    if status is not None:
        sets.append("status = ?")
        params.append(status)
    if config_json is not None:
        sets.append("config_json = ?")
        params.append(json.dumps(config_json, ensure_ascii=False))
    params.append(paper_id)
    await db.execute(f"UPDATE papers SET {', '.join(sets)} WHERE paper_id = ?", tuple(params))
    await db.commit()


async def paper_delete(paper_id: str) -> None:
    db = await get_db()
    await db.execute("DELETE FROM paper_questions WHERE paper_id = ?", (paper_id,))
    await db.execute("DELETE FROM papers WHERE paper_id = ?", (paper_id,))
    await db.commit()


# --- Paper Questions helpers ---


async def paper_question_insert(question_id: str, paper_id: str, question_number: int,
                                 question_text: str = "", teacher_answer: str = "",
                                 max_total_score: float = 100.0,
                                 raw_teacher_input: str = "",
                                 compiler_notes: str = "") -> None:
    db = await get_db()
    now = time.time()
    await db.execute(
        """INSERT INTO paper_questions
           (question_id, paper_id, question_number, question_text, teacher_answer,
            max_total_score, rubric_status, rubric_json, raw_teacher_input, compiler_notes,
            created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', '{}', ?, ?, ?, ?)""",
        (question_id, paper_id, question_number, question_text, teacher_answer,
         max_total_score, raw_teacher_input, compiler_notes, now, now),
    )
    await db.commit()


async def paper_question_get(question_id: str) -> dict | None:
    db = await get_db()
    cur = await db.execute(
        "SELECT question_id, paper_id, question_number, question_text, teacher_answer, "
        "max_total_score, rubric_status, rubric_json, rubric_error, raw_teacher_input, "
        "compiler_notes, created_at, updated_at FROM paper_questions WHERE question_id = ?",
        (question_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "question_id": row[0], "paper_id": row[1], "question_number": row[2],
        "question_text": row[3], "teacher_answer": row[4], "max_total_score": row[5],
        "rubric_status": row[6], "rubric_json": json.loads(row[7]) if row[7] else {},
        "rubric_error": row[8], "raw_teacher_input": row[9],
        "compiler_notes": row[10], "created_at": row[11], "updated_at": row[12],
    }


async def paper_question_get_by_paper(paper_id: str) -> list[dict]:
    db = await get_db()
    cur = await db.execute(
        "SELECT question_id, paper_id, question_number, question_text, teacher_answer, "
        "max_total_score, rubric_status, rubric_json, rubric_error, raw_teacher_input, "
        "compiler_notes, created_at, updated_at FROM paper_questions "
        "WHERE paper_id = ? ORDER BY question_number",
        (paper_id,),
    )
    rows = await cur.fetchall()
    return [
        {"question_id": r[0], "paper_id": r[1], "question_number": r[2],
         "question_text": r[3], "teacher_answer": r[4], "max_total_score": r[5],
         "rubric_status": r[6], "rubric_json": json.loads(r[7]) if r[7] else {},
         "rubric_error": r[8], "raw_teacher_input": r[9],
         "compiler_notes": r[10], "created_at": r[11], "updated_at": r[12]}
        for r in rows
    ]


async def paper_question_update(question_id: str, **kwargs) -> None:
    """Update question fields by keyword. Supports: question_text, teacher_answer,
    max_total_score, question_number, rubric_json, compiler_notes."""
    db = await get_db()
    now = time.time()
    allowed = {"question_text", "teacher_answer", "max_total_score", "question_number",
               "rubric_json", "compiler_notes"}
    sets: list[str] = ["updated_at = ?"]
    params: list = [now]
    for key, val in kwargs.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = ?")
        if key == "rubric_json":
            params.append(json.dumps(val, ensure_ascii=False))
        else:
            params.append(val)
    if len(sets) == 1:
        return
    params.append(question_id)
    await db.execute(f"UPDATE paper_questions SET {', '.join(sets)} WHERE question_id = ?", tuple(params))
    await db.commit()


async def paper_question_update_rubric_status(question_id: str, status: str,
                                                rubric_json: dict | None = None,
                                                rubric_error: str | None = None,
                                                compiler_notes: str | None = None) -> None:
    db = await get_db()
    now = time.time()
    sets = ["rubric_status = ?", "updated_at = ?"]
    params: list = [status, now]
    if rubric_json is not None:
        sets.append("rubric_json = ?")
        params.append(json.dumps(rubric_json, ensure_ascii=False))
    if rubric_error is not None:
        sets.append("rubric_error = ?")
        params.append(rubric_error)
    if compiler_notes is not None:
        sets.append("compiler_notes = ?")
        params.append(compiler_notes)
    params.append(question_id)
    await db.execute(f"UPDATE paper_questions SET {', '.join(sets)} WHERE question_id = ?", tuple(params))
    await db.commit()


async def paper_question_delete(question_id: str) -> None:
    db = await get_db()
    await db.execute("DELETE FROM paper_questions WHERE question_id = ?", (question_id,))
    await db.commit()


async def paper_question_reorder(paper_id: str, ordering: list[dict]) -> None:
    """Update question_number for questions. ordering: [{question_id, question_number}, ...]."""
    db = await get_db()
    now = time.time()
    for item in ordering:
        await db.execute(
            "UPDATE paper_questions SET question_number = ?, updated_at = ? WHERE question_id = ? AND paper_id = ?",
            (item["question_number"], now, item["question_id"], paper_id),
        )
    await db.commit()


# --- Grading Overrides helpers ---


async def grading_override_insert(task_id: str, override_type: str, new_value: str,
                                   operator: str = "", old_value: str | None = None,
                                   reason: str = "") -> None:
    db = await get_db()
    now = time.time()
    await db.execute(
        "INSERT INTO grading_overrides (task_id, override_type, old_value, new_value, operator, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, override_type, old_value, new_value, operator, reason, now),
    )
    await db.commit()


async def grading_override_get_by_task(task_id: str) -> list[dict]:
    db = await get_db()
    cur = await db.execute(
        "SELECT id, task_id, override_type, old_value, new_value, operator, reason, created_at "
        "FROM grading_overrides WHERE task_id = ? ORDER BY created_at DESC",
        (task_id,),
    )
    rows = await cur.fetchall()
    return [
        {"id": r[0], "task_id": r[1], "override_type": r[2], "old_value": r[3],
         "new_value": r[4], "operator": r[5], "reason": r[6], "created_at": r[7]}
        for r in rows
    ]
