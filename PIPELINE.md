# MUN 混合神经符号评阅引擎 — 处理管线说明

> **面向**: 开发人员 | **版本**: v3.0 | **更新**: 2026-04-27

---

## 一、项目目标与核心原理

### 1.1 目标

构建针对模拟联合国（MUN）学术测试的**全自动批改与席位分配系统**。系统接收教师上传的空白试卷（.docx）和学生答卷（.docx），自动完成：题目提取 → 评分标准编译 → 学生试卷批改 → 逻辑一致性验证 → 得分计算 → 自然语言评语生成 → 席位分配。

### 1.2 核心原则

> **语义提取归模型，逻辑验证归符号，最终分值归代码。**

| 环节 | 实现方式 | 理由 |
|---|---|---|
| 特征提取（Phase 2） | LLM（Qwen 3.6-Plus） | 自然语言理解需要语义能力，代码无法处理开放性论述 |
| 逻辑一致性验证（Phase 3） | Z3 SMT Solver | 符号推理（命题逻辑）确定性强，LLM 不可靠 |
| 评分计算（Phase 4） | 纯Python函数 | 数学公式直接计算，无随机性，100%可复现 |
| 自然语言总结 | Python模板函数 | 比LLM更快（零延迟）、更可靠（无幻觉）、零成本 |

### 1.3 创新点

1. **证据溯源（Evidence Trace）**: LLM提取的每一个论点必须有原文逐字引证，Python代码在后台执行 `exact_quote in student_answer` 验证；验证失败标记为「证据幻觉」送人工审核
2. **Z3符号验证**: 对STANCE（立场推演）题型，将学生立场转化为布尔命题，检查是否与教师定义的「不可接受结果」（逻辑矛盾）冲突
3. **路由网关（Routing Gateway）**: 根据题目类型（STANCE/MATERIAL）自动选择不同的提取Schema和评分公式，避免混合Prompt导致LLM输出不稳定

---

## 二、系统架构图

```
┌──────────────────────────────────────────────────────────────────┐
│                        API Server (FastAPI)                       │
│   submit_workflow() → run_full_workflow()  [后台任务]              │
│   端点: /api/compile_rubric, /api/submit_workflow,                │
│         /api/task/{id}/status, /api/allocate_seats_v3              │
└──────────────┬───────────────────────────────────────────────────┘
               │
    ┌──────────▼──────────┐
    │   Pipeline (主管线)  │   ThreadPoolExecutor(max_workers=6)
    │   NeuroSymbolicPipeline  │  每道题一个独立线程并行运行
    └──────────┬──────────┘
               │
  ┌────────────┼────────────┬────────────┐
  ▼            ▼            ▼            ▼
 Q1 Pipeline  Q2 Pipeline  Q3 Pipeline  ... (最多6题)
  │            │            │
  ├─ parser.py (docx→StudentPaper)
  ├─ semantic_cache.py (FAISS去重)
  ├─ routing_gateway.py (题型路由)
  ├─ feature_extractor.py (LLM提取)
  ├─ z3_validator.py (Z3验证，仅STANCE)
  ├─ scoring_engine_v3.py (确定性计分)
  └─→ per-question results
       │
       ▼
  ┌────────────────────┐
  │  Merge & Score     │  按学生姓名合并分题得分
  │  Σ(q_score×q_max)  │  加权总分公式
  │  ───────────────── │
  │  Σ(q_max)          │
  └────────┬───────────┘
           ▼
  ┌────────────────────┐
  │ grading_narrative  │  自然语言总结（Python模板，无LLM）
  └────────┬───────────┘
           ▼
  ┌────────────────────┐
  │  Seat Allocator    │  优先级席位分配
  │  Rule1: 双代优先    │
  │  Rule2: 分数优先    │
  │  Rule3: 随机分配    │
  └────────────────────┘
```

---

## 三、Phase 详解

### Phase 0: 评分标准编译（Rubric Compiler）

**输入**: 教师的自然语言评分标准（如「Data要素5分：学生需提供事实依据。Warrant 3分：推理链条清晰」）  
**输出**: `CompiledRubric` 结构化 JSON  
**位置**: [rubric_compiler.py](src/rubric_compiler.py)  
**实现**: LLM将自由文本编译为：
- `strict_entities`: Z3变量定义（逻辑上必须区分的概念，如 E1=国家主权, E2=不干涉义务）
- `unacceptable_outcomes`: 不可接受的逻辑矛盾（如 E1成立 且 NOT E2成立）
- `scoring_points`: 评分点列表（T1/T2/T3 for STANCE, P1/P2/P3 for MATERIAL）
- `propositions`: MATERIAL类型标准答案的命题分解

### Phase 1: 语义缓存（Semantic Cache）

**输入**: 学生答卷文本  
**输出**: 缓存命中（跳过批改）/ 缓存未命中（继续后续流程）  
**位置**: [semantic_cache.py](src/semantic_cache.py)  
**实现**: FAISS向量索引 + DashScope text-embedding-v4。缓存命中时直接返回历史批改结果，避免重复LLM调用。

### Phase 1.5: 路由网关（Routing Gateway）

**输入**: `CompiledRubric.question_type`  
**输出**: `RouteDecision`（schema_version=1 for STANCE, =2 for MATERIAL）  
**位置**: [routing_gateway.py](src/routing_gateway.py)  
**关键逻辑**:
```python
if rubric.question_type == STANCE → Schema 1 (Toulmin)
elif rubric.question_type == MATERIAL → Schema 2 (Proposition)
```

### Phase 2: 特征提取（Feature Extraction）

**输入**: 学生答卷文本 + CompiledRubric  
**输出**: `ExtractionResult`（含 ToulminExtraction 或 MaterialExtraction）  
**位置**: [feature_extractor.py](src/feature_extractor.py)  
**LLM**: DashScope Qwen 3.6-Plus, temperature=0.1, seed=42

**Schema 1 — STANCE（图尔敏论证模型）**:
- 核心三元组: Data（事实依据）/ Warrant（推理链条）/ Claim（主张结论）
- 扩展要素: Backing（支撑）/ Qualifier（限定词）/ Rebuttal（反驳）
- 每个要素包含: `extracted_claim`（LLM提取的论点）+ `exact_quote`（逐字引证）

**Schema 2 — MATERIAL（命题覆盖）**:
- 对每个标准答案命题判断: FULL_COVERAGE / PARTIAL_MENTION / MISSING
- Novel insight detection: 是否提出超出标准答案的新颖见解

**关键安全机制 — 证据溯源**:
```python
# 在 feature_extractor.py 中，每行 LLM 输出后：
for trace in all_evidence_traces:
    trace.quote_verified = trace.exact_quote in student_answer  # Python 逐字验证
    if not trace.quote_verified:
        result.has_evidence_hallucination = True
        result.hallucination_details.append(f"{trace.extracted_claim}: 引用「{trace.exact_quote}」不存在于原文")
```

### Phase 3: Z3 逻辑验证

**输入**: ExtractionResult（仅 STANCE）+ CompiledRubric  
**输出**: `Z3Diagnostic` {SAT, UNSAT, HUMAN_REQUIRED}  
**位置**: [z3_validator.py](src/z3_validator.py)  
**实现**:
1. 将 `strict_entities` 映射为 Z3 Bool 变量
2. 将学生立场 (`inferred_position`) 编码为逻辑断言
3. 将 `unacceptable_outcomes` 编码为 NOT(contradiction_formula)
4. 调用 Z3 Solver.check() → SAT（一致）、UNSAT（矛盾）
5. **策略**: Z3发现矛盾时，不自动扣分，而是标记为 HUMAN_REQUIRED → 推送到 Phase 5 人工审核
6. MATERIAL 题型跳过此阶段

### Phase 4: 确定性计分

**输入**: ExtractionResult + Z3Diagnostic  
**输出**: `FinalScore`  
**位置**: [scoring_engine_v3.py](src/scoring_engine_v3.py)  
**实现**: 纯Python数学公式，不涉及LLM

**STANCE 计分公式**:
```
score = base_score × toulmin_completeness
base_score = 75.0 (configurable in settings.json)
toulmin_completeness = f(extracted triad completeness, 0.0~1.0)
仅当 Z3 判定为 SAT 时计分；UNSAT → 推送人工审核
```

**MATERIAL 计分公式**:
```
score = Σ(proposition_weight × coverage_weight) / Σ(proposition_weight) × 100
coverage_weight: FULL_COVERAGE=1.0, PARTIAL_MENTION=0.5, MISSING=0.0
novel_insight 标记但不加分
```

**多题总分合并**（在 [api_server.py](src/api_server.py) `run_full_workflow` 中）:
```
total = Σ(q_score × q_max_weight) / Σ(q_max_weight)
其中 q_max_weight 为每道题的满分权重
```

### Phase 5: 人工审核（Human-in-the-Loop Review）

**触发条件**:
- Z3 逻辑矛盾（UNSAT）
- 证据幻觉（Evidence Hallucination）
- Novel Insight 检测

**前端**: [static/index.html](static/index.html) 审核面板
- 自然语言批阅总结（`grading_narrative.py` 生成，非LLM）
- 图尔敏三要素网格 + 引证验证状态
- 命题覆盖表
- 教师可调整分数

### Seat Allocation: 席位分配

**位置**: [seat_allocator.py](src/seat_allocator.py)  
**三条优先级规则**（可分别开关）:
1. **双代优先** (Rule 1): 绑定代表分配到同一席位
2. **分数优先** (Rule 2): 同志愿内分数高者优先获得席位
3. **随机分配** (Rule 3): 基于年级/性别分组逻辑的随机分配

**特殊规则**: 教师可通过自然语言输入特殊分配规则 → LLM 编译为结构化规则

---

## 四、数据模型总览

所有数据模型定义在 [schemas.py](src/schemas.py)。核心类型：

| 模型 | Phase | 说明 |
|---|---|---|
| `CompiledRubric` | 0 | LLM编译的评分标准 |
| `StudentPaper` | — | 解析后的学生试卷 |
| `CacheEntry` | 1 | FAISS缓存条目 |
| `ExtractionResult` | 2 | 统一的特征提取输出（含 Toulmin/Material） |
| `ToulminExtraction` | 2 | STANCE题型：图尔敏论证结构 |
| `MaterialExtraction` | 2 | MATERIAL题型：命题覆盖结果 |
| `EvidenceTrace` | 2 | 证据溯源：claim + exact_quote + verified |
| `Z3Diagnostic` | 3 | Z3验证完整推理轨迹 |
| `FinalScore` | 4 | 统一打分输出 |
| `StudentProfile` | — | 席位分配用学生画像 |
| `AllocationResult` | — | 席位分配输出 |

---

## 五、关键技术决策

| 决策 | 选择 | 原因 |
|---|---|---|
| 后端框架 | FastAPI | 异步支持、自动API文档、文件上传 |
| 前端架构 | 单文件 SPA（无框架） | 无build步骤、部署简单、满足需求 |
| LLM Provider | DashScope (Alibaba) | 国内访问稳定、OpenAI兼容API |
| LLM Model | Qwen 3.6-Plus | 中文能力强、性价比高 |
| 向量数据库 | FAISS (CPU) | 轻量级、无需外部服务 |
| 逻辑验证 | Z3 SMT Solver | 学术界标准、Python绑定完善 |
| 数据验证 | Pydantic v2 | 类型安全、自动序列化 |
| 状态持久化 | localStorage (前端) + task_store dict (后端) | 无数据库依赖 |
| 批改并发 | ThreadPoolExecutor (多线程) | I/O密集型（等待LLM API），线程模型合适 |
