# MUN Neuro-Symbolic Grader v3.1 — 完整处理管线结构

> 最后更新: 2026-04-28

---

## 目录

1. [系统架构总览](#1-系统架构总览)
2. [数据模型](#2-数据模型)
3. [两条批阅管线](#3-两条批阅管线)
4. [Phase 0: 评分标准编译](#4-phase-0-评分标准编译)
5. [Phase 1: 语义缓存](#5-phase-1-语义缓存)
6. [Phase 2: 特征提取](#6-phase-2-特征提取)
7. [Phase 4: 确定性评分](#7-phase-4-确定性评分)
8. [Phase 5: 人工复核 + 席位分配](#8-phase-5-人工复核--席位分配)
9. [试卷管理系统](#9-试卷管理系统)
10. [前端页面架构](#10-前端页面架构)
11. [API 端点完整清单](#11-api-端点完整清单)
12. [配置文件](#12-配置文件)
13. [当前待完善项](#13-当前待完善项)

---

## 1. 系统架构总览

```
┌─────────────────────────────────────────────────────────────────┐
│                        前端 (Vue 3 + Vite)                        │
│  管理员界面: PaperList → PaperEditor → GradingOverview            │
│  批改员界面: Workspace (双盲评分工作台)                             │
└─────────────────────────────────────────────────────────────────┘
                                  │ FastAPI REST + SSE
                                  ▼
┌─────────────────────────────────────────────────────────────────┐
│                    api_server.py (FastAPI)                        │
│  · 试卷管理 API (CRUD + 编译 + 发放)                               │
│  · 批阅工作流 API (submit_workflow + task status)                 │
│  · 双盲评分 API (next_task + submit)                              │
│  · COS Webhook (学生交卷回调)                                     │
│  · SSE 流式推送 (编译进度 / 批阅进度)                                │
└─────────────────────────────────────────────────────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌──────────────┐  ┌──────────────────┐  ┌──────────────────┐
│rubric_service│  │ pipeline.py      │  │submission_       │
│ (异步编译)    │  │ NeuroSymbolic    │  │ processor.py     │
│              │  │ Pipeline (批量)   │  │ (单人自动批阅)    │
└──────────────┘  └──────────────────┘  └──────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌──────────────┐  ┌──────────────────┐  ┌──────────────────┐
│rubric_       │  │ feature_extractor│  │ cos_gateway.py   │
│compiler.py   │  │ (LLM 特征提取)    │  │ (腾讯云COS读写)   │
│(LLM 编译)    │  │                  │  │                  │
└──────────────┘  └──────────────────┘  └──────────────────┘
                           │
                           ▼
                  ┌──────────────────┐
                  │scoring_engine_v3 │
                  │ (确定性评分)      │
                  └──────────────────┘
                           │
                           ▼
                  ┌──────────────────┐
                  │ seat_allocator   │
                  │ (席位分配)        │
                  └──────────────────┘

共享基础设施:
  · db.py (SQLite WAL, 6 张表)
  · schemas.py (Pydantic 数据模型, 530+ 行)
  · http_client.py (共享 httpx.AsyncClient + Semaphore)
  · config_loader.py (YAML 配置)
  · semantic_cache.py (FAISS 语义缓存)
  · grading_narrative.py (中文评语生成模板)
  · parser.py (docx → JSON 解析)
```

---

## 2. 数据模型

### 2.1 SQLite 表结构 (db.py)

| 表名 | 用途 | 所属管线 |
|---|---|---|
| `tasks` | 批量批阅任务状态 + 结果 JSON | 管线 A |
| `task_events` | 任务事件日志 (SSE 历史) | 管线 A |
| `submissions` | 学生交卷记录 (含双盲码) | 管线 B |
| `question_tasks` | 逐题评分任务 (双盲分配) | 管线 B |
| `papers` | 试卷 (管理员创建) | 试卷管理 |
| `paper_questions` | 试卷题目 (含评分标准状态) | 试卷管理 |
| `grading_overrides` | 管理员干预审计日志 | 试卷管理 |

### 2.2 核心 Pydantic 模型 (schemas.py)

```
Phase 0 输入:
  CompiledRubric { question_id, scoring_points[], discourse_weight, compiler_notes }

Phase 2 中间:
  ExtractionResult { point_evaluations[], discourse_score, has_evidence_hallucination, annotated_text }
  PointEvaluation { point_id, is_hit, reasoning, evidence_quote, quote_verified }

Phase 4 输出:
  FinalScore { point_total, discourse_contribution, final_score, breakdown }

管线汇总:
  PipelineResult { paper, extraction, score, flags_for_review }
  StudentPaper { venue, name, first_choice, ..., exam_full_text }

席位分配:
  StudentProfile { name, grade, gender, choices, score }
  AllocationResult { delegate_results[], binding_issues[], unallocated[] }

双盲评分:
  QuestionTaskRecord { task_id, submission_id, question_id, reviewer_id, ai_evaluation_json, human_score }
  GradingNextTaskResponse { task_id, blind_tracking_code, ai_evaluations, annotated_html_document }
```

### 2.3 状态机

```
试卷状态:
  draft → rubrics_ready → confirmed → distributed → grading → completed
    ↑                      ↓           ↓
    └──────────────────────┴───────────┘  (任何非终态可回退)

题目评分标准状态 (每道题独立):
  pending → compiling → ready → confirmed
                ↓           ↓
              failed → compiling (重试)
```

---

## 3. 两条批阅管线

系统有两条独立的批阅处理管线，共享 Phase 0-5 的核心模块，但触发方式和任务粒度不同。

### 管线 A：批量批阅（教师主动发起）

```
触发: POST /api/submit_workflow (rubrics JSON + papers ZIP)
     POST /api/papers/{id}/distribute (试卷系统发放)

流程:
  parse_batch_to_json(dir) → 解析所有 .docx
  for each paper in parallel:
    SemanticCache.query()         ← Phase 1
    FeatureExtractor.extract()   ← Phase 2 (LLM)
    ScoringEngineV3.compute()    ← Phase 4 (确定性)
  merge per-question results by student name
  grading_narrative.generate()   ← 中文评语
  allocate_seats()               ← 席位分配
  → 结果写入 tasks 表 (JSON blob)

特点: 同步等待全部完成, 结果持久化在 tasks.data JSON 中
```

### 管线 B：单人自动批阅（COS 触发）

```
触发: POST /api/webhook/cos_event (腾讯云 COS 回调)
     → BackgroundTasks → submission_processor.process_and_split_submission()

流程:
  cos_gateway.get_json(file_key)     ← 从 COS 下载学生 JSON
  submission_upsert() + blind_code   ← 写入 submissions 表
  _load_rubrics()                    ← 从 structured_answers.json 加载评分标准
  for each question in parallel:
    NeuroSymbolicPipeline.process_single(paper)
      → SemanticCache.query()
      → FeatureExtractor.extract()
      → ScoringEngineV3.compute()
  question_task_insert() × N         ← 每条题目写入 question_tasks 表
  submission_upsert(status=COMPLETED)

特点: 异步后台处理, 结果按题拆分为 question_tasks, 分配给不同批改员双盲复核
```

### 管线对比

| 维度 | 管线 A (批量) | 管线 B (单人) |
|---|---|---|
| 入口 | `POST /api/submit_workflow` | COS Webhook |
| 评分标准来源 | 请求 body 直接传 rubrics JSON | `structured_answers.json` |
| 结果存储 | `tasks` 表 (JSON blob) | `question_tasks` 表 (逐行) |
| 并行粒度 | 按试卷并行 | 按题目并行 |
| 人工复核 | 无内置机制 | 双盲评分工作台 (Module 3) |
| 席位分配 | 内置 `allocate_seats()` | 不内置 |

---

## 4. Phase 0: 评分标准编译

### 4.1 模块: [rubric_compiler.py](src/rubric_compiler.py)

**职责**: 将教师自然语言评分标准 → 结构化 ScoringPoint 列表

```
输入: "提到投票权法案给15分，分析联邦与州权关系再给15分"
输出: CompiledRubric {
  scoring_points: [
    {id:"P1", point_description:"提到投票权法案", max_score:15, evidence_requirement:"..."},
    {id:"P2", point_description:"分析联邦与州权关系", max_score:15, evidence_requirement:"..."}
  ],
  discourse_weight: 20,
  compiler_notes: "..."
}
```

**核心机制**:
- LLM System Prompt 包含 4 条编译纪律（细粒度拆解/证据明确/忠实设定/分数校验）
- 指数退避重试（最多 N 次，可配置）
- 流式输出支持 (`compile_streaming()`) 用于实时推送 token 到前端
- JSON 解析容错：先试纯净 JSON → 再试 markdown code block → 再试正则提取大括号

### 4.2 模块: [rubric_service.py](src/rubric_service.py)

**职责**: 异步编译编排 + SSE 进度推送

```
POST /api/papers/{paper_id}/questions
  → paper_question_insert(rubric_status="pending")
  → trigger_compile(question_id)  # asyncio.create_task
  → 立即返回 { question_id, rubric_status: "compiling" }

后台任务 compile_rubric_async():
  → paper_question_update_rubric_status("compiling")
  → RubricCompiler.compile_streaming(on_token=push_sse)
  → 成功: rubric_json 写入 DB, status → "ready"
  → 失败: rubric_error 写入 DB, status → "failed"

SSE 流: GET /api/questions/{question_id}/rubric/stream
  → 事件类型: token | status | done | error
  → 30s 超时后检查 DB 状态兜底
```

**状态转换**:

```
pending ──→ compiling ──→ ready ──→ confirmed
                │                      ↑
                └──→ failed ──→ compiling (recompile)
```

---

## 5. Phase 1: 语义缓存

### 模块: [semantic_cache.py](src/semantic_cache.py)

**职责**: 用 FAISS 向量索引缓存已评分的学生答案，避免重复 LLM 调用

```
SemanticCache.query(student_text, question_id) → CacheEntry | None
  · 对 exam_full_text 做 embedding（调用 LLM API）
  · FAISS 索引余弦相似度搜索
  · 相似度 > 0.96 命中 → 直接返回缓存结果
  · 否则返回 None → 进入 Phase 2

SemanticCache.store(student_text, question_id, result)
  · 异步写入缓存
```

**当前状态**: 已实现在 `pipeline.py` 的 `_process_single()` 中集成。缓存命中后跳过 LLM 提取直接返回。

---

## 6. Phase 2: 特征提取

### 模块: [feature_extractor.py](src/feature_extractor.py)

**职责**: LLM 评估学生对每个得分点的覆盖情况 + 论述水平

```
输入: StudentPaper.exam_full_text + CompiledRubric.scoring_points
输出: ExtractionResult {
  point_evaluations: [
    {point_id:"P1", is_hit:true, reasoning:"...", evidence_quote:"学生原文原话"}
  ],
  discourse_score: {score: 82, comments: "论证严密，逻辑清晰..."},
  has_evidence_hallucination: false
}
```

**核心机制**:

1. **统一提取提示词** — 一个 Prompt 同时完成得分点核对 + 论述评价
2. **证据溯源要求** — LLM 必须在 `exact_quote` 字段提供学生原文的逐字原话
3. **证据验证** (`_verify_point_evidence`) — Python 端对每个 `evidence_quote` 做 `str.find()` 子串匹配。匹配失败 → `quote_verified = false` → Phase 5 标记
4. **HTML 标注生成** (`generate_annotated_text`) — 将命中的原文片段用 `<mark>` 标签高亮，包含重叠区间合并、工具提示（显示命中的得分点 ID + 推理逻辑）

**LLM 配置**: temperature/extraction_temperature, seed/extraction_seed, 指数退避重试

---

## 7. Phase 4: 确定性评分

> Phase 3 (Z3 / Toulmin) 在 v3.1 已移除。所有题目使用统一的得分点评分公式。

### 模块: [scoring_engine_v3.py](src/scoring_engine_v3.py)

**职责**: 纯 Python 确定性计算，不涉及 LLM

```
公式:
  point_total = Σ(max_score  for each scoring_point where is_hit=true)
  discourse_contribution = discourse_score.score × discourse_weight
  final_score = clamp(point_total + discourse_contribution, score_floor, score_ceiling)
```

**特殊标记**:
- 证据幻觉 → `EVIDENCE_HALLUCINATION` flag
- 命中点证据未通过验证 → 对应点 flag
- 所有 flag 汇总到 `PipelineResult.flags_for_review` → Phase 5

**配置项** (config_loader):
- `scoring_floor` / `scoring_ceiling`: 分数上下界
- `discourse_weight`: 论述权重系数（API 层面每道题可覆盖）

---

## 8. Phase 5: 人工复核 + 席位分配

### 8.1 人工复核标记

`pipeline.py` 中的 `get_flagged()` 方法筛选所有 `flags_for_review` 非空的 `PipelineResult`，生成 `HumanReviewEntry` 列表供教师审核。

### 8.2 中文评语生成

### 模块: [grading_narrative.py](src/grading_narrative.py)

纯模板引擎，根据得分点命中/未命中、论述分、分数细分等结构化数据生成 2-4 句中文总结。无 LLM 调用。

### 8.3 席位分配

### 模块: [seat_allocator.py](src/seat_allocator.py)

优先级规则（可开关）:
1. **双代优先** — 绑定代表分配到同一席位
2. **分数优先** — 同志愿分高者得
3. **随机分配** — 年级/性别分组
4. **人在回路超控** — 手动覆盖 + LLM 编译的特殊规则

---

## 9. 试卷管理系统

### 9.1 异步编译流程

```
教师添加题目
  → POST /api/papers/{id}/questions
  → 写入 paper_questions (rubric_status="pending")
  → asyncio.create_task(compile_rubric_async(question_id))
  → 立即返回 (不阻塞教师继续添加下一题)

后台:
  → rubric_status = "compiling"
  → RubricCompiler.compile_streaming()
  → 每收到 LLM token → push SSE 事件
  → 成功: rubric_json 写入 DB, status = "ready"
  → 失败: rubric_error 写入 DB, status = "failed"

前端:
  GET /api/questions/{id}/rubric/stream (SSE)
  或轮询 GET /api/papers/{id} (每 2 秒)
  → compiling: 显示 spinner + 实时 token 流
  → ready: 渲染 RubricEditor 得分点表单
  → failed: 显示错误 + 重试按钮
```

### 9.2 教师微调

```
PUT /api/questions/{question_id}/rubric
  → 教师修改 scoring_points (增删改得分点)
  → 调整 discourse_weight
  → status → "confirmed"
  → 分数校验: sum(max_score) + discourse_weight == max_total_score
```

### 9.3 发放流程

```
POST /api/papers/{paper_id}/distribute
  → 校验所有 rubric ∈ {ready, confirmed}
  → 自动确认 ready → confirmed
  → 解压学生试卷 ZIP
  → 构建 rubrics_data (从 paper_questions)
  → 创建 task (status="queued")
  → paper status → "distributed"
  → BackgroundTasks → run_full_workflow (管线 A)
```

### 9.4 批改管理

```
GET /api/papers/{paper_id}/grading
  → 查询 tasks 表中 paper_id 匹配的所有批改任务
  → 返回题目状态 + 任务状态 + 学生成绩

PUT /api/grading/tasks/{task_id}/override-score
  → 覆盖批改员分数
  → 写入 grading_overrides 审计日志

POST /api/grading/tasks/{task_id}/annotations
  → 管理员批注
  → 写入 grading_overrides (override_type="annotation")
```

---

## 10. 前端页面架构

### 10.1 路由表

| 路径 | 页面 | 权限 | 说明 |
|---|---|---|---|
| `/login` | LoginView | 无需登录 | 登录页 |
| `/workspace` | WorkspaceView | 需登录 | 批改员双盲工作台 |
| `/admin/papers` | PaperListView | 需登录 | 管理员试卷列表 |
| `/admin/papers/:id` | PaperEditorView | 需登录 | 试卷编辑器（核心） |
| `/admin/grading/:paperId` | GradingOverviewView | 需登录 | 批改进度管理 |

### 10.2 Pinia Store

| Store | 文件 | 职责 |
|---|---|---|
| `usePaperStore` | store/paper.js | 试卷 CRUD 状态、currentPaper、questions、自动保存 |
| `useRubricStore` | store/rubric.js | 评分标准状态 map、SSE 连接管理、编译进度 |
| `useUserStore` | store/user.js | 用户认证状态 |

### 10.3 共享组件

| 组件 | 文件 | 说明 |
|---|---|---|
| RubricStatusBadge | components/RubricStatusBadge.vue | 状态彩色标签（pending/compiling/ready/confirmed/failed/draft...） |
| RubricEditor | components/RubricEditor.vue | 得分点编辑表单 + 论述权重滑块 + 总分校验 |

### 10.4 API 层

| 模块 | 文件 | 端点 |
|---|---|---|
| papers | api/papers.js | 试卷 CRUD + 发放 + 批改管理 + 分数覆盖 + 批注 |
| rubrics | api/rubrics.js | 评分标准获取/更新/重编译/SSE URL |
| request | api/request.js | Axios 实例 + 拦截器 |

---

## 11. API 端点完整清单

### 11.1 Phase 0: 试卷解析 + Rubric 编译

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/extract_test_questions` | 解析教师 .docx 试卷 → 提取题目 |
| POST | `/api/compile_rubric` | 直接编译评分标准（独立使用，不关联试卷） |

### 11.2 管线 A: 批量批阅

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/submit_workflow` | 提交批量批阅任务 (rubrics JSON + papers ZIP) |
| GET | `/api/task/{task_id}/status` | 查询任务状态 + 结果 |
| GET | `/api/stream/task/{task_id}` | SSE 实时批阅进度 |

### 11.3 管线 B: 单人交卷 + 双盲评分

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v3/submissions/upload` | 学生上传 .docx → 解析 → 上传 COS |
| POST | `/api/webhook/cos_event` | COS 回调 → 触发自动批阅 (BackgroundTasks) |
| GET | `/api/v3/grading/next_task` | 批改员获取下一个待评分任务 (双盲) |
| POST | `/api/v3/grading/tasks/{task_id}/submit` | 批改员提交人工评分 |

### 11.4 Appsmith 前端兼容

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v3/rubrics/{task_id}` | 获取评分标准扁平数组 (Table widget) |
| PUT | `/api/v3/rubrics/{task_id}` | 内联编辑保存评分标准 |
| GET | `/api/v3/results/{task_id}/students` | 学生成绩概览 (Table widget) |
| GET | `/api/v3/results/{task_id}/student/{student_id}` | 学生详情 (annotated HTML + 得分明细) |

### 11.5 试卷管理系统 (Phase 0 新增)

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/papers` | 创建试卷 |
| GET | `/api/papers` | 试卷列表 (?status= 过滤) |
| GET | `/api/papers/{paper_id}` | 试卷详情 + 所有题目 |
| PUT | `/api/papers/{paper_id}` | 更新标题/配置 |
| DELETE | `/api/papers/{paper_id}` | 删除试卷 (仅 draft/rubrics_ready) |
| POST | `/api/papers/{paper_id}/questions` | 添加题目 (触发异步编译) |
| PUT | `/api/papers/{paper_id}/questions/{question_id}` | 修改题目 |
| DELETE | `/api/papers/{paper_id}/questions/{question_id}` | 删除题目 |
| PUT | `/api/papers/{paper_id}/questions/reorder` | 题目排序 |
| POST | `/api/papers/{paper_id}/confirm` | 确认所有评分标准 (校验分数) |
| GET | `/api/questions/{question_id}/rubric` | 获取评分标准详情 |
| PUT | `/api/questions/{question_id}/rubric` | 教师微调保存 |
| POST | `/api/questions/{question_id}/rubric/recompile` | 重新编译 |
| GET | `/api/questions/{question_id}/rubric/stream` | SSE 编译进度 |
| POST | `/api/papers/{paper_id}/distribute` | 发放试卷 (启动管线 A) |
| POST | `/api/papers/{paper_id}/redistribute` | 重新发放 |
| GET | `/api/papers/{paper_id}/grading` | 批改进度总览 |
| GET | `/api/papers/{paper_id}/results` | 最终批改结果 |
| PUT | `/api/grading/tasks/{task_id}/override-score` | 管理员覆盖分数 |
| POST | `/api/grading/tasks/{task_id}/annotations` | 管理员添加批注 |
| GET | `/api/grading/tasks/{task_id}/annotations` | 获取批注列表 |

### 11.6 其他

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/build_student_profiles` | 从任务结果构建学生档案 |
| POST | `/api/allocate_seats_v3` | 独立席位分配 |
| POST | `/api/compile_special_rules` | LLM 编译特殊分配规则 |
| POST | `/api/reallocate` | 手动调整席位分配 |
| GET | `/api/logs` | 系统日志 |
| GET | `/api/stream/chat` | SSE 通用 LLM 对话 |

---

## 12. 配置文件

模块 [config_loader.py](src/config_loader.py) 从 `config/.env` 加载配置。主要配置项:

| 配置项 | 说明 | 默认值 |
|---|---|---|
| `api_key` | LLM API Key (DashScope) | - |
| `api_base_url` | LLM API Base URL | - |
| `llm_model` | 模型名 | - |
| `extraction_temperature` | Phase 2 提取温度 | 0.1 |
| `extraction_seed` | Phase 2 提取种子 | 42 |
| `api_max_retries` | API 重试次数 | 3 |
| `batch_max_workers` | 批阅最大并发 | 4 |
| `max_upload_size` | 上传文件大小限制 | 50MB |
| `scoring_floor` | 分数下限 | 0 |
| `scoring_ceiling` | 分数上限 | 100 |
| `discourse_weight` | 论述权重系数 | 0.2 |
| `reviewer_mapping` | 批改员分配映射 | {} |
| `submission_max_bytes` | 交卷文件大小限制 | 5MB |
| `structured_answers_path` | 管线 B 评分标准路径 | config/structured_answers.json |
| `server_host` / `server_port` | FastAPI 监听地址 | 0.0.0.0 / 8000 |

---

## 13. 当前待完善项

### 13.1 安全

- **JWT 认证**: 当前使用 `X-Username` Header 存根。`get_current_user()` 依赖项需要替换为真实的 JWT Bearer Token 验证。
- **权限分离**: 管理员 vs 批改员角色未在前端路由守卫中区分（当前仅检查 token 存在性）。

### 13.2 管线 B 评分标准

- `submission_processor.py` 硬编码从 `structured_answers.json` 加载评分标准。试卷系统创建的标准尚未对接到管线 B。
- 需要一种机制将 `paper_questions.rubric_json` 注入到 `_load_rubrics()` 中，或将管线 B 迁移为使用试卷管理系统。

### 13.3 SSE 可靠性

- `rubric_service.py` 的 SSE 队列是进程内 `asyncio.Queue`，服务器重启后丢失。
- 30 秒超时 + DB 轮询是兜底方案，但不保证所有 token 都能送达。

### 13.4 前端完善

- PaperEditorView 的拖拽排序尚未实现（`paper_question_reorder` API 已就绪）。
- GradingOverviewView 当前仅展示批改任务状态，尚未实现逐学生/逐题的深度批改界面。
- RubricEditor 的得分点内联编辑 debounce 保存尚未对接 API。

### 13.5 测试

- `test_paper_api.py`: 16 个集成测试覆盖试卷 CRUD + 评分标准状态 + 覆盖审计。
- `test_annotated_text.py`: 7 个测试覆盖 HTML 标注逻辑。
- 缺少: API 端到端测试（需要真实 LLM Key）、前端组件测试。
