# MUN Neuro-Symbolic Grader & Allocator v3.1 — Coding Agent Guide

> **Purpose**: Give any coding agent a complete mental model of this codebase in under 5 minutes.
> **Project**: Automated MUN (Model UN) academic test grading + delegate seat allocation.
> **Version**: v3.1 | **Language**: Python 3.12+ | **Stack**: FastAPI + Vue 3 SPA (in progress) + SQLite WAL

---

## 1. Directory Map

```
mun-allocator-dev/
├── config/
│   ├── .env                      # API keys (gitignored — use .env.example as template)
│   ├── .env.example              # Template: DASHSCOPE_API_KEY, COS_* vars
│   ├── settings.json             # All config: model, scoring, allocation, cache, submission
│   ├── seats.json                # Default seat capacities (17 countries)
│   ├── seat_aliases.json         # Country name aliases (currently empty)
│   └── structured_answers.json   # Reference answers for auto-grading (Module 2)
├── src/
│   ├── db.py                     # Shared SQLite layer (breaks circular import between api_server + submission_processor)
│   ├── api_server.py             # FastAPI app: 18+ endpoints + SSE streaming + SQLite tasks
│   ├── pipeline.py               # NeuroSymbolicPipeline: parse→cache→extract→score
│   ├── schemas.py                # Pydantic models — ALL data shapes (active + legacy)
│   ├── config_loader.py          # AppConfig singleton: settings.json + .env
│   ├── logger.py                 # Rotating file logger (logs/system.log)
│   ├── http_client.py            # Shared httpx.AsyncClient + asyncio.Semaphore
│   ├── parser.py                 # .docx → StudentPaper / TeacherTestPaper
│   ├── rubric_compiler.py        # Phase 0: LLM compiles natural-language rubric → ScoringPoints
│   ├── semantic_cache.py         # Phase 1: FAISS embedding cache (skip duplicate answers)
│   ├── feature_extractor.py      # Phase 2: LLM extraction + exact-quote verification + HTML annotation
│   ├── scoring_engine_v3.py      # Phase 4: deterministic scoring (pure Python, no LLM)
│   ├── grading_narrative.py      # Structured results → Chinese natural language (template, no LLM)
│   ├── seat_allocator.py         # Priority-based MUN seat allocation (binding→score→random)
│   ├── submission_processor.py   # Module 2: COS webhook → auto-grading + per-question task split
│   ├── cos_gateway.py            # Tencent Cloud COS async wrapper (Module 2)
│   └── legacy/
│       ├── z3_validator.py       # LEGACY v2 — NOT imported or used in v3.1
│       ├── routing_gateway.py    # LEGACY v2 — NOT imported or used in v3.1
│       └── 标准答案.md            # LEGACY v2 answer bank (superseded by structured_answers.json)
├── frontend/                     # Vue 3 + Vite SPA (in progress, replacing static/)
│   ├── index.html
│   ├── package.json
│   ├── vite.config.js
│   └── src/
│       ├── main.js, App.vue, style.css
│       ├── api/request.js        # Axios instance with JWT interceptor
│       ├── router/index.js       # /login, /workspace, 404 redirect
│       ├── store/user.js         # Pinia store (token, login, logout)
│       └── views/
│           ├── LoginView.vue     # JWT token input
│           └── WorkspaceView.vue # Double-blind grading workbench
├── static/
│   └── index.html                # LEGACY 6-page SPA (~2000 lines vanilla JS) — being replaced by frontend/
├── streamlit_app/
│   ├── phase0_rubric.py          # Standalone rubric compiler UI
│   └── phase5_review.py          # Standalone human review UI
├── tests/
│   ├── test_annotated_text.py    # Unit tests for interval merging annotation algorithm
│   ├── test_grading_demo.py      # End-to-end grading test (no server needed)
│   ├── test_input.txt            # Sample teacher rubric (Voting Rights Act)
│   └── test_grading_output.txt   # Sample grading output
├── logs/
├── requirements.txt
└── CODE_AGENT.md
```

## 2. Module Dependency Graph

```
schemas.py          ← ZERO project imports (pure Pydantic, dependency root)
config_loader.py    ← stdlib only
logger.py           ← stdlib only
db.py               ← stdlib + aiosqlite (shared SQLite layer)
http_client.py      ← config_loader

parser.py           ← schemas, config_loader
rubric_compiler.py  ← config_loader, schemas, http_client, logger
semantic_cache.py   ← config_loader, schemas, http_client, logger
feature_extractor.py← config_loader, schemas, http_client, logger
scoring_engine_v3.py← config_loader, schemas, logger
grading_narrative.py← schemas
cos_gateway.py      ← stdlib (optional: qcloud_cos)

pipeline.py         ← parser, semantic_cache, feature_extractor, scoring_engine_v3, schemas, logger
seat_allocator.py   ← schemas, logger, config_loader (lazy)
submission_processor.py ← db, logger, cos_gateway, pipeline, schemas
api_server.py       ← db, pipeline, seat_allocator, grading_narrative, rubric_compiler, parser, http_client, schemas, submission_processor
```

**Rule**: `schemas.py` is the dependency root. `db.py` provides the shared SQLite layer that breaks the circular dependency between `api_server.py` and `submission_processor.py`.

## 3. Data Flow: The Complete v3.1 Pipeline

```
TEACHER INPUT
  │
  ├─ Teacher .docx ──→ parser.parse_teacher_test() ──→ TeacherTestPaper (LLM-extracted questions)
  │
  └─ Natural-language rubric ──→ RubricCompiler.compile() ──→ CompiledRubric
         │                                                     │
         │    ScoringPoint(id, point_description,              │
         │                  max_score, evidence_requirement)   │
         │    discourse_weight (LLM-assigned)                 │
         │                                                     │
STUDENT PAPERS (.docx files in ZIP)                            │
  │                                                             │
  └─→ parser.parse_batch_to_json() ──→ list[StudentPaper]      │
         │                                                      │
         │  StudentPaper(name, first_choice, ...,               │
         │               exam_full_text)                        │
         │                                                      │
         ├─→ Phase 1: SemanticCache.query()                    │
         │     FAISS cosine similarity ≥ threshold → skip LLM   │
         │                                                      │
         └─→ Phase 2: FeatureExtractor.extract()  ←────────────┘
               │   One LLM call per paper (unified prompt)
               │   Returns ExtractionResult:
               │     point_evaluations: list[PointEvaluation]
               │       (point_id, is_hit, reasoning, evidence_quote,
               │        quote_verified, verification_error)
               │     discourse_score: DiscourseScore(score: 0-100, comments)
               │     has_evidence_hallucination: bool
               │
               ├─→ generate_annotated_text() — interval merging algorithm
               │     Produces HTML with <mark> tags at verified hit positions
               │     extraction.annotated_text = safe HTML string
               │
               ├─→ Phase 4: ScoringEngineV3.compute_with_rubric()
               │     point_total = sum(max_score for each hit point)
               │     discourse_contribution = discourse_score × discourse_weight
               │     final_score = clamp(point_total + discourse_contribution, floor, ceiling)
               │
               └─→ grading_narrative.generate_question_narrative()
                     Template-based Chinese summary (no LLM)

MULTI-QUESTION MERGE (api_server.run_full_workflow)
  │  Merge per-question results by student name
  │  Weighted total: Σ(q_score × q_max) / Σ(q_max)
  │  Per-student: per_question_scores, per_question_details, per_question_narratives

SEAT ALLOCATION (seat_allocator.allocate_seats_v3)
  │  Priority order:
  │    1. 双代优先 (binding partner pairs)
  │    2. 分数优先 (higher score wins same-choice conflict)
  │    3. 随机分配 (grade/gender balanced random assignment)
  │    4. 人在回路 (manual overrides + LLM-compiled special rules)

DOUBLE-BLIND REVIEW (Module 3)
  │  Student names replaced with blind codes
  │  Human reviewers score without knowing identity
  │  /api/v3/grading/next_task → GET next pending review
  │  /api/v3/grading/tasks/{id}/submit → POST human score
```

## 4. Active Schema Models (v3.1 — what to use)

| Model | Key Fields | Phase |
|---|---|---|
| `ScoringPoint` | `id, point_description, max_score, evidence_requirement` | 0 |
| `CompiledRubric` | `question_id, title, scoring_points, discourse_weight, compiler_notes` | 0 |
| `ExtractedQuestion` | `question_number, question_id, question_text, max_score, teacher_answer, teacher_rubric_input` | 0 |
| `TeacherTestPaper` | `title, questions` | 0 |
| `CacheEntry` | `vector_id, question_id, pipeline_result, similarity_score` | 1 |
| `StudentPaper` | `venue, name, first_choice, second_choice, third_choice, bind_partner, seat_list, exam_full_text` | 1 |
| `PointEvaluation` | `point_id, is_hit, reasoning, evidence_quote, quote_verified, verification_error` | 2 |
| `DiscourseScore` | `score` (0-100), `comments` | 2 |
| `ExtractionResult` | `point_evaluations, discourse_score, has_evidence_hallucination, hallucination_details, annotated_text` | 2 |
| `FinalScore` | `point_total, max_point_total, discourse_score, discourse_contribution, final_score, flags_for_human_review, breakdown` | 4 |
| `PipelineResult` | `paper, extraction, score, flags_for_review, error` | pipeline |
| `HumanReviewEntry` | `student_name, country_seat_id, question_id, trigger_reasons, hallucination_details, verdict` | 5 |
| `StudentProfile` | `name, grade, gender, first_choice~third_choice, bind_partner, score, per_question_scores` | seat |
| `AllocationRules` | `rule1~3_bool, special_rules, special_rules_raw` | seat |
| `AllocationResult` | `delegate_results, seats_overview, binding_issues, unallocated, allocation_log` | seat |
| `StudentSubmission` | `submission_id, conference, committee, student_name, delegate_id, blind_code, status` | Module 2 |
| `QuestionTaskRecord` | `task_id, submission_id, question_id, reviewer_id, ai_evaluation_json, human_score, status` | Module 2/3 |

**Legacy models (DO NOT USE)**: All classes with `Toulmin`, `Z3`, `Stance`, `Material`, `Proposition`, `NLI`, `Rhetoric`, `QuestionType` in their names are dead v2 code preserved only for backward compat. Legacy modules are in `src/legacy/`.

## 5. LLM Calling Pattern

All LLM calls use a **single shared connection pool**:

```python
# Startup (once, in FastAPI lifespan or test script):
from http_client import init_http_client
await init_http_client()  # creates httpx.AsyncClient + asyncio.Semaphore

# Inside any LLM module (RubricCompiler, FeatureExtractor, SemanticCache):
from http_client import get_client, get_semaphore
self._http = get_client()       # shared httpx.AsyncClient
self._sem = get_semaphore()     # shared asyncio.Semaphore(concurrency_limit)

# The retry pattern (used in all _call_llm methods):
async with self._sem:
    for attempt in range(self.max_retries + 1):
        resp = await self._http.post("/chat/completions", json=payload)
        if resp.status_code in {429, 500, 502, 504} and attempt < max_retries:
            await asyncio.sleep(min(2**attempt, 30))
            continue
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]
        data = self._parse_json(raw)  # handles ```json fences, trailing commas
        if data is not None:
            return data
        # JSON parse failure → retry
```

- **Retriable statuses**: 429, 500, 502, 504
- **Backoff**: exponential, capped at 30s (1s → 2s → 4s → ...)
- **JSON parse failure**: also triggers retry
- **All LLM payloads**: `response_format={"type": "json_object"}`, temperature=0.1, seed=42

## 6. Scoring Formula (scoring_engine_v3.py)

```
For each PointEvaluation where is_hit == True:
    earned = rubric.ScoringPoint[id].max_score
    point_total += earned

discourse_contribution = discourse_score.score × cfg.discourse_weight

raw_total    = point_total + discourse_contribution
final_score  = clamp(raw_total, cfg.scoring_floor, cfg.scoring_ceiling)
```

**Important**: `CompiledRubric.discourse_weight` (from LLM) is NOT used for scoring — it's informational only. The scoring engine always uses `cfg.discourse_weight` from `config/settings.json`. Only `compute_with_rubric()` is functional; the old `compute()` method was removed as it was a stub.

## 7. Evidence Verification (feature_extractor.py)

Every `evidence_quote` returned by the LLM is **physically verified** as a substring of the student's original text:

```python
@staticmethod
def _verify_point_evidence(pe: PointEvaluation, student_text: str) -> None:
    if pe.is_hit and not pe.evidence_quote:
        pe.quote_verified = False
        pe.verification_error = "is_hit=True but no evidence_quote provided"
    elif pe.evidence_quote and pe.evidence_quote.strip() not in student_text.strip():
        pe.quote_verified = False
        pe.verification_error = "evidence_quote not found in student text"
    else:
        pe.quote_verified = True
```

Unverified quotes set `has_evidence_hallucination=True` on the `ExtractionResult`, which flags the paper for human review.

## 8. Annotated Text Algorithm (feature_extractor.py)

`generate_annotated_text(original_text, point_evaluations)` produces HTML with `<mark>` tags highlighting hit scoring points. Uses **index-based interval merging** — never asks the LLM to produce HTML.

```
Step A (Locate): str.find() every verified hit quote → (start, end, point_id) intervals
Step B (Merge):  sort by start, merge overlapping/touching intervals, collect point_ids
Step C (Insert): iterate merged intervals right-to-left, splice <mark> tags at preserved indices
```

Output format:
```html
<mark class="hit-point" data-point-ids="P1,P2" title="得分点 P1,P2
P1: reasoning... | P2: reasoning...">merged overlapping text</mark>
```

Quotes not found via `str.find()` trigger a `sys_logger.warning` and are skipped — no crash.

## 9. Frontend

Two frontends coexist (migration in progress):

**`static/index.html`** — Legacy 6-page vanilla JS SPA:
| Page ID | Label | Purpose |
|---|---|---|
| `import` | 试卷导入 | Upload teacher .docx, extract questions, compile rubric per question |
| `scoring-points` | 确认得分点 | Editable scoring points table (add/remove/edit/recompile) |
| `seats` | 席位配置 | Country seat capacity grid with +/- controls |
| `grade` | 试卷批阅 | Upload papers ZIP, SSE progress, results with score drilldown |
| `students` | 代表导入 | Import student metadata (grade/gender/bind-partner), merge with scores |
| `alloc` | 席位分配 | Run allocation, view seat grid, manual overrides, export CSV |

**`frontend/`** — Vue 3 + Vite + Tailwind SPA (in progress):
- `/login` → JWT token input
- `/workspace` → Double-blind grading workbench (Module 3)
- Axios interceptors for auth, Pinia store, Vue Router

## 10. API Endpoints (api_server.py)

### Core Pipeline (v3.1)
| Route | Method | Purpose |
|---|---|---|
| `/api/extract_test_questions` | POST | Extract questions from teacher .docx via LLM |
| `/api/compile_rubric` | POST | Compile natural-language rubric → JSON scoring points |
| `/api/submit_workflow` | POST | Submit batch task: rubrics JSON + papers ZIP + seats config → background grading |
| `/api/task/{task_id}/status` | GET | Poll task status + full results |
| `/api/build_student_profiles` | POST | Merge grading scores with student metadata (grade, gender, etc.) |
| `/api/allocate_seats_v3` | POST | Standalone seat allocation with student profiles + rules |
| `/api/compile_special_rules` | POST | LLM: natural language → structured allocation rules |
| `/api/reallocate` | POST | Manual seat reallocation for completed task |
| `/api/logs` | GET | Last N lines of system log |
| `/api/stream/chat` | GET (SSE) | Streaming chat |
| `/api/stream/task/{task_id}` | GET (SSE) | Real-time grading progress events |

### Appsmith v3 API
| Route | Method | Purpose |
|---|---|---|
| `/api/v3/rubrics/{task_id}` | GET/PUT | Scoring points CRUD for Appsmith integration |
| `/api/v3/results/{task_id}/students` | GET | Student overview list |
| `/api/v3/results/{task_id}/student/{student_id}` | GET | Deep student detail with per-question breakdown |

### Module 2 (Auto-Grading via COS Webhook)
| Route | Method | Purpose |
|---|---|---|
| `/api/v3/submissions/upload` | POST | Upload student .docx → parse → persist to COS |
| `/api/webhook/cos_event` | POST | COS event webhook → trigger auto-grading |

### Module 3 (Double-Blind Grading)
| Route | Method | Purpose |
|---|---|---|
| `/api/v3/grading/next_task` | GET | Fetch next pending review task (blind code) |
| `/api/v3/grading/tasks/{task_id}/submit` | POST | Submit human reviewer's score |

## 11. Configuration Reference (settings.json)

| Section | Key | Default | Purpose |
|---|---|---|---|
| `api` | `base_url` | DashScope URL | LLM API endpoint |
| `api` | `concurrency_limit` | 5 | Max concurrent LLM calls |
| `api` | `max_retries` | 3 | Retry count for transient errors |
| `api` | `request_timeout_sec` | 120 | HTTP timeout per request |
| `models` | `llm` | qwen3.6-plus | LLM model name |
| `models` | `embedding` | text-embedding-v4 | Embedding model name |
| `scoring` | `score_floor` | 45.0 | Minimum final score |
| `scoring` | `score_ceiling` | 98.0 | Maximum final score |
| `scoring` | `discourse_weight` | 0.15 | Weight of discourse in final score |
| `scoring.extraction` | `temperature` | 0.1 | LLM temperature for extraction |
| `scoring.extraction` | `seed` | 42 | LLM seed for reproducibility |
| `allocation` | `grade_rank` | {初一:1, ...} | Grade → numeric rank mapping |
| `allocation` | `mixed_gender_grade_threshold` | 4 | Min grade rank for mixed-gender grouping |
| `allocation` | `default_grade_rank` | 3 | Fallback rank for unknown grades |
| `allocation` | `resolve_seat_name_threshold` | 0.7 | Fuzzy match threshold for country names |
| `submission` | `max_bytes` | 5242880 | Max upload size for student .docx |
| `submission` | `reviewer_mapping` | {Q1: "default_reviewer"} | Question → reviewer assignments |
| `cache` | `similarity_threshold` | 0.96 | FAISS cosine similarity threshold |

## 12. Key Design Facts

1. **No question_type**: v3.1 uses a universal scoring-point model. All questions go through the same `FeatureExtractor.extract()` path. No STANCE/MATERIAL branching.

2. **Phase 3 (Z3) is removed**: `z3_validator.py` and `routing_gateway.py` are in `src/legacy/`. Never import them.

3. **Scoring is deterministic**: Phase 4 uses pure Python arithmetic. No LLM calls in `scoring_engine_v3.py`. Only `compute_with_rubric()` is functional.

4. **Annotation is pure Python**: `generate_annotated_text()` uses string indexing + slicing. Never ask an LLM to insert HTML tags.

5. **Evidence verification is mandatory**: Every `evidence_quote` is substring-checked against `exam_full_text`. No verification = hallucination flag.

6. **Chinese-first**: All prompts, system messages, narratives, and frontend labels use Chinese. Code identifiers and comments may use English.

7. **Multi-question merge**: Weighted average across questions: `total = Σ(q_score × q_max) / Σ(q_max)`.

8. **All hardcoded values extracted to config**: Grade ranks, gender thresholds, reviewer mappings, cache thresholds, submission limits are all in `settings.json`.

9. **Shared db.py**: Breaks the circular dependency between `api_server.py` and `submission_processor.py`. Both modules import from `db.py` instead of from each other.

10. **Auth is token-based but stub**: The backend reads `X-Username` header (JWT token validation is not enforced). This is a known gap for production deployment.

## 13. Where to Edit for Common Tasks

| Task | File(s) |
|---|---|
| Change LLM model | `config/settings.json` → `models.llm` |
| Change LLM prompts | `rubric_compiler.py` (COMPILER_SYSTEM_PROMPT), `feature_extractor.py` (EVALUATOR_SYSTEM_PROMPT) |
| Change scoring weights | `config/settings.json` → `scoring.discourse_weight` / `score_floor` / `score_ceiling` |
| Change scoring formula | `scoring_engine_v3.py` → `compute_with_rubric()` |
| Change allocation rules | `config/settings.json` → `allocation.*` |
| Change reviewer mapping | `config/settings.json` → `submission.reviewer_mapping` |
| Change cache threshold | `config/settings.json` → `cache.similarity_threshold` |
| Change annotation behavior | `feature_extractor.py` → `generate_annotated_text()` |
| Add/change API endpoints | `api_server.py` |
| Add new data fields | `schemas.py` first, then update pipeline/api/frontend |
| Fix legacy frontend bugs | `static/index.html` |
| Fix new Vue frontend bugs | `frontend/src/` |
| Change narrative output | `grading_narrative.py` |
| Run unit tests | `python tests/test_annotated_text.py` |
| Run end-to-end grading test | `python tests/test_grading_demo.py` |

## 14. How to Run

```bash
# Install dependencies
pip install -r requirements.txt

# Set API key (copy template and edit)
cp config/.env.example config/.env
# Edit config/.env with your DASHSCOPE_API_KEY

# Start server
cd src && python api_server.py
# → http://127.0.0.1:8000

# End-to-end grading test (no server needed)
PYTHONPATH=src python tests/test_grading_demo.py

# Annotated text unit tests
PYTHONPATH=src python tests/test_annotated_text.py

# Vue frontend dev server (optional)
cd frontend && npm install && npm run dev
# → http://localhost:5173
```
