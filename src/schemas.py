"""Pydantic data models for the Neuro-Symbolic MUN grading pipeline v3.1.

Phase 2 refactor: removed Toulmin/Z3 models, switched to universal scoring-point
evaluation with discourse scoring.
"""

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# ============ Phase 0: Rubric Compiler Types ============


class ScoringPoint(BaseModel):
    """A single gradable scoring point defined by the teacher / compiled by LLM."""
    id: str = Field(..., description="e.g. 'P1', 'P2'")
    point_description: str = Field(..., description="描述该得分点要求学生做到什么")
    max_score: float = Field(default=10.0, description="该得分点的满分值")
    evidence_requirement: str = Field(
        default="",
        description="对证据的要求，例如'需要原文引用'或'需要数据支撑'"
    )


class CompiledRubric(BaseModel):
    """Output of Phase 0: LLM-compiled rubric ready for the pipeline."""
    question_id: str = Field(default="Q1")
    title: str = ""
    raw_teacher_input: str = Field(default="", description="Original natural-language input from teacher")
    scoring_points: list[ScoringPoint] = Field(default_factory=list)
    discourse_weight: float = Field(default=20.0, description="分数中拨给论述水平的总权重")
    compiler_notes: str = Field(default="", description="编译日志：分数分配说明")
    # Backward-compat: legacy proposition list (kept for reference)
    propositions: list[dict] = Field(default_factory=list)


# ============ Phase 0: Teacher Test Extraction ============


class ExtractedQuestion(BaseModel):
    """A single question extracted from a teacher's test .docx."""
    question_number: int
    question_id: str = Field(default="", description="Auto-generated e.g. 'Q1', 'Q2'")
    question_text: str = Field(default="", description="The question content")
    max_score: float = Field(default=0.0, description="Max score for this question")
    teacher_answer: str = Field(default="", description="Teacher's correct answer")
    teacher_rubric_input: str = Field(default="", description="Teacher's natural language rubric")
    compiled_rubric: dict | None = Field(default=None, description="Compiled rubric JSON after LLM processing")


class TeacherTestPaper(BaseModel):
    """Parsed teacher test paper containing extracted questions."""
    title: str = Field(default="", description="Test title / venue name")
    background_material: str = Field(default="", description="Background/context text")
    instructions: str = Field(default="", description="Test instructions")
    questions: list[ExtractedQuestion] = Field(default_factory=list)


# ============ Phase 1: Semantic Cache ============


class CacheEntry(BaseModel):
    """A stored grading result keyed by embedding vector."""
    vector_id: str
    question_id: str
    pipeline_result: dict = Field(default_factory=dict)
    similarity_score: float = Field(default=1.0)


# ============ Phase 2: Feature Extraction Types ============


class PointEvaluation(BaseModel):
    """Per-scoring-point evaluation by the LLM."""
    point_id: str = Field(..., description="Matches ScoringPoint.id in the rubric")
    is_hit: bool = Field(default=False, description="Whether the student covered this point")
    reasoning: str = Field(default="", description="LLM reasoning for the hit/miss decision")
    evidence_quote: str = Field(
        default="",
        description="Verbatim substring from the student's answer that supports the evaluation"
    )
    quote_verified: bool = Field(default=False, description="Set by Python after substring match")
    verification_error: str = Field(default="", description="Reason if verification failed")


class DiscourseScore(BaseModel):
    """LLM evaluation of the student's overall discourse quality."""
    score: float = Field(default=0.0, ge=0.0, le=100.0, description="论述水平分 (0-100)")
    comments: str = Field(default="", description="对论证逻辑、专业性、文采的综合评价")


class ExtractionResult(BaseModel):
    """Unified extraction output for a single paper (v3.1 — all question types)."""
    point_evaluations: list[PointEvaluation] = Field(default_factory=list)
    discourse_score: DiscourseScore = Field(default_factory=DiscourseScore)
    has_evidence_hallucination: bool = Field(default=False)
    hallucination_details: list[str] = Field(default_factory=list)
    annotated_text: str = Field(
        default="",
        description="学生答卷原文的 HTML 高亮版本，命中得分点以 <mark> 标签标注"
    )


# ============ Phase 3: (REMOVED — Z3 Logic Verification) ============
# Z3Validator and related types have been removed in v3.1.
# All questions use the same scoring-point evaluation pipeline.


# ============ Phase 4: Scoring Types ============


class FinalScore(BaseModel):
    """Unified Phase 4 output — v3.1 simplified scoring formula.

    final_score = point_total + discourse_contribution
    where discourse_contribution = discourse_score.score × discourse_weight
    """
    point_total: float = Field(default=0.0, description="Sum of max_score for all hit points")
    max_point_total: float = Field(default=0.0, description="Sum of max_score for all points")
    discourse_score: float = Field(default=0.0, description="Discourse evaluation score (0-100)")
    discourse_contribution: float = Field(default=0.0, description="discourse_score × weight")
    final_score: float = Field(default=0.0)
    flags_for_human_review: list[str] = Field(default_factory=list)
    breakdown: dict = Field(default_factory=dict)


# ============ Phase 5: Human Review Types ============


class ReviewVerdict(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    OVERRULED = "OVERRULED"
    SCORE_ADJUSTED = "SCORE_ADJUSTED"


class HumanReviewEntry(BaseModel):
    """A single paper flagged for human review."""
    student_name: str
    country_seat_id: str
    question_id: str
    trigger_reasons: list[str] = Field(default_factory=list)
    hallucination_details: list[str] = Field(default_factory=list)
    has_novel_insight: bool = Field(default=False)
    novel_insight_description: str = Field(default="")
    verdict: ReviewVerdict = Field(default=ReviewVerdict.PENDING)
    teacher_notes: str = Field(default="")
    adjusted_score: float | None = None
    student_full_text: str = Field(default="")
    rubric_context: dict = Field(default_factory=dict)


class BatchReviewResult(BaseModel):
    """Aggregated Phase 5 output for the whole venue."""
    question_id: str
    total_papers: int
    flagged_count: int
    entries: list[HumanReviewEntry] = Field(default_factory=list)
    final_score_table: list[dict] = Field(default_factory=list)


# ============ Seat Allocation Types (v3) ============


class StudentProfile(BaseModel):
    """Student profile for seat allocation — combines grading results + teacher input."""
    name: str
    grade: str = Field(default="", description="年级, e.g. 高一, 高二, 初三")
    gender: str = Field(default="", description="性别: 男/女")
    first_choice: str = ""
    second_choice: str = ""
    third_choice: str = ""
    bind_partner: str = Field(default="", description="Binding partner name (双代)")
    score: float = Field(default=0.0, description="学测分数")
    score_source: str = Field(default="", description="Which grading task produced this score")
    per_question_scores: dict = Field(default_factory=dict, description="{Q1: score, Q2: score, ...}")


class BindingIssue(BaseModel):
    """A binding-related issue that requires human review."""
    issue_type: str = Field(default="", description="CHAIN / DIVERGENT_PREFERENCES / PARTNER_NOT_FOUND")
    delegates: list[str] = Field(default_factory=list)
    description: str = ""


class AllocationRules(BaseModel):
    """Toggleable rules for seat allocation."""
    rule1_binding_priority: bool = Field(default=True, description="双代优先：绑定代表分配到同一席位")
    rule2_score_priority: bool = Field(default=True, description="分数优先：同志愿分高者得")
    rule3_random_grouping: bool = Field(default=True, description="随机分配：年级/性别分组逻辑")
    special_rules: list[dict] = Field(default_factory=list, description="LLM 编译的特殊规则列表")
    special_rules_raw: str = Field(default="", description="教师输入的自然语言特殊规则")


class AllocationRequest(BaseModel):
    """Input to the seat allocation engine."""
    students: list[StudentProfile]
    seats_config: dict[str, int] = Field(default_factory=dict)
    rules: AllocationRules = Field(default_factory=AllocationRules)
    manual_overrides: dict[str, str] = Field(default_factory=dict)
    seed: int | None = None


class AllocationResult(BaseModel):
    """Output from the seat allocation engine."""
    delegate_results: list[dict] = Field(default_factory=list)
    seats_overview: dict = Field(default_factory=dict)
    binding_issues: list[BindingIssue] = Field(default_factory=list)
    human_review_required: list[dict] = Field(default_factory=list)
    unallocated: list[dict] = Field(default_factory=list)
    allocation_log: list[str] = Field(default_factory=list)


# ============ Pipeline Core Types ============


class StudentPaper(BaseModel):
    """Parsed paper ready for the pipeline."""
    venue: str = ""
    name: str = ""
    first_choice: str = ""
    second_choice: str = ""
    third_choice: str = ""
    bind_partner: str = ""
    seat_list: list[str] = Field(default_factory=list)
    exam_full_text: str = ""


class PipelineResult(BaseModel):
    """Full per-student result through the pipeline."""
    paper: StudentPaper
    extraction: ExtractionResult | None = None
    score: FinalScore | None = None
    flags_for_review: list[str] = Field(default_factory=list)
    error: str | None = None


# ============ Legacy v2 Types (preserved for backward compat) ============


class QuestionType(str, Enum):
    STANCE = "STANCE"
    MATERIAL = "MATERIAL"


class StrictEntity(BaseModel):
    id: str = Field(..., description="e.g. 'E1'")
    name: str
    formal_def: str = Field(default="")


class UnacceptableOutcome(BaseModel):
    id: str = Field(default="U1")
    description: str
    z3_expression_hint: str = Field(default="")
    involved_entities: list[str] = Field(default_factory=list)


class RubricScoringPoint(BaseModel):
    point_id: str
    description: str
    base_weight: float = Field(default=1.0)
    toulmin_role: str = Field(default="")
    required_quote_domain: str = Field(default="")


class ToulminElement(str, Enum):
    DATA = "Data"
    WARRANT = "Warrant"
    CLAIM = "Claim"
    BACKING = "Backing"
    QUALIFIER = "Qualifier"
    REBUTTAL = "Rebuttal"


class EvidenceTrace(BaseModel):
    extracted_claim: str
    exact_quote: str = ""
    quote_verified: bool = Field(default=False)
    verification_error: str = Field(default="")


class ToulminExtraction(BaseModel):
    inferred_position: str = Field(default="")
    data_element: EvidenceTrace = Field(default_factory=lambda: EvidenceTrace(extracted_claim="", exact_quote=""))
    warrant_element: EvidenceTrace = Field(default_factory=lambda: EvidenceTrace(extracted_claim="", exact_quote=""))
    claim_element: EvidenceTrace = Field(default_factory=lambda: EvidenceTrace(extracted_claim="", exact_quote=""))
    backing_element: EvidenceTrace | None = None
    qualifier_element: EvidenceTrace | None = None
    rebuttal_element: EvidenceTrace | None = None
    toulmin_completeness: float = Field(default=0.0, ge=0.0, le=1.0)


class PropositionCoverage(str, Enum):
    FULL_COVERAGE = "FULL_COVERAGE"
    PARTIAL_MENTION = "PARTIAL_MENTION"
    MISSING = "MISSING"


class PropositionHit(BaseModel):
    scoring_point_id: str
    coverage: PropositionCoverage
    evidence: EvidenceTrace
    novel_insight_flag: bool = Field(default=False)


class MaterialExtraction(BaseModel):
    core_propositions: list[PropositionHit] = Field(default_factory=list)
    novel_insight_flag: bool = Field(default=False)
    novel_insight_description: str = Field(default="")


class Z3Verdict(str, Enum):
    SAT = "SAT"
    UNSAT = "UNSAT"
    HUMAN_REQUIRED = "HUMAN_REQUIRED"


class Z3Diagnostic(BaseModel):
    verdict: Z3Verdict
    entities_mapped: dict[str, str] = Field(default_factory=dict)
    constraints_checked: list[str] = Field(default_factory=list)
    collision_found: str = Field(default="")
    solver_log: str = Field(default="")
    human_required: bool = Field(default=True)


class StanceScore(BaseModel):
    base_target_score: float = Field(default=75.0)
    z3_passed: bool = Field(default=False)
    toulmin_coefficient: float = Field(default=1.0)
    final_score: float = Field(default=0.0)
    breakdown: dict = Field(default_factory=dict)


class MaterialScore(BaseModel):
    total_weighted: float = Field(default=0.0)
    max_possible: float = Field(default=0.0)
    final_score: float = Field(default=0.0)
    proposition_details: list[dict] = Field(default_factory=list)
    novel_insight_noted: bool = Field(default=False)


class PropositionResult(BaseModel):
    scoring_point_id: str
    coverage: PropositionCoverage
    evidence_snippet: str = ""


class LogicCoherence(str, Enum):
    STRONG_CLOSED_LOOP = "STRONG_CLOSED_LOOP"
    MINOR_GAP = "MINOR_GAP"
    FRAGMENTED = "FRAGMENTED"


class NLIStance(str, Enum):
    ENTAILMENT = "ENTAILMENT"
    NEUTRAL = "NEUTRAL"
    CONTRADICTION = "CONTRADICTION"


class RhetoricalDensity(str, Enum):
    DIPLOMATIC_FORMAL = "DIPLOMATIC_FORMAL"
    ADEQUATE = "ADEQUATE"
    COLLOQUIAL = "COLLOQUIAL"


class LegacyScoringPoint(BaseModel):
    point_id: str
    description: str
    base_weight: float = Field(default=1.0)
    is_veto: bool = Field(default=False)
    rubric_note: str = ""


class DelegateQuery(BaseModel):
    delegate_speech_text: str
    country_seat_id: str
    question_id: str = Field(default="Q1")


class RAGContext(BaseModel):
    reference_chunks: list[str] = Field(default_factory=list)
    question_text: str = ""
    country_position: str = ""
    scoring_points: list[LegacyScoringPoint] = Field(default_factory=list)
    country_seat_id: str = ""
    question_id: str = ""


class SemanticExtraction(BaseModel):
    country_seat_id: str = ""
    question_id: str = ""
    propositions: list[PropositionResult] = Field(default_factory=list)
    logic_coherence: LogicCoherence = LogicCoherence.MINOR_GAP
    nli_stance: NLIStance = NLIStance.NEUTRAL
    rhetorical_density: RhetoricalDensity = RhetoricalDensity.ADEQUATE
    external_knowledge_count: int = Field(default=0, ge=0, le=10)
    legal_citation_count: int = Field(default=0, ge=0, le=10)
    extracted_rationale: str = ""


class DimensionScore(BaseModel):
    dimension: str
    raw_value: float
    weight: float
    weighted: float
    explanation: str


class ScoringResult(BaseModel):
    total_score: float
    base_proposition_score: float
    coherence_multiplier: float
    rhetoric_multiplier: float
    external_knowledge_bonus: float
    legal_citation_bonus: float
    nli_penalty: float
    dimension_breakdown: list[DimensionScore] = Field(default_factory=list)
    stance_warning: str | None = None


class SentenceComment(BaseModel):
    sentence_index: int
    text: str
    comment: str
    severity: str = "info"


class FeedbackReport(BaseModel):
    student_name: str
    country_seat_id: str = ""
    question_id: str = ""
    total_score: float = 0.0
    dimension_scores: list[DimensionScore] = Field(default_factory=list)
    stance_warning: str | None = None
    per_sentence_comments: list[SentenceComment] = Field(default_factory=list)
    overall_comment: str = ""
    evidence_summary: str = ""


class CountryStandardAnswer(BaseModel):
    country_seat_id: str
    question_id: str
    stance_summary: str = ""
    scoring_points: list[LegacyScoringPoint] = Field(default_factory=list)
    nli_reference_text: str = ""
    suggested_vocabulary: list[str] = Field(default_factory=list)


# ============ Appsmith v3 API Types (Frontend Migration Phase) ============


class StudentOverviewItem(BaseModel):
    """Flat student overview row for Appsmith Table widget."""
    student_id: str = Field(..., description="Unique identifier for the student")
    name: str = Field(..., description="Student name / representative name")
    total_score: float = Field(default=0.0, description="Weighted total score across all questions")
    status: str = Field(default="COMPLETED", description="Grading status: COMPLETED / PENDING / FLAGGED")


class StudentDetailResponse(BaseModel):
    """Deep student detail for Appsmith List + Iframe widgets."""
    student_info: dict = Field(default_factory=dict, description="{name, delegation}")
    scores: dict = Field(default_factory=dict, description="{total_score, discourse_score}")
    discourse_comments: str = Field(default="", description="Natural-language discourse evaluation")
    score_details: list[dict] = Field(default_factory=list, description="Per-point: {point_id, is_hit, reasoning, score_earned}")
    annotated_html_document: str = Field(default="", description="Self-contained HTML document with <mark> highlights + CSS tooltips")


# ============ COS Submission Types (Module 1) ============


class StudentSubmission(BaseModel):
    """A student paper submission with parsed .docx content and form metadata.

    Validated before upload to Tencent Cloud COS. The parsed_content dict
    carries the full output of the docx parser (venue, name, exam text, etc.).
    """
    conference: str = Field(..., min_length=1, description="会议名称, e.g. '2026 Venezuela Emergency Session'")
    committee: str = Field(..., min_length=1, description="委员会名称, e.g. 'UNSC'")
    student_name: str = Field(..., min_length=1, description="学生姓名")
    delegate_id: str = Field(..., min_length=1, description="唯一代表标识符, e.g. 'US-001'")
    parsed_content: dict = Field(default_factory=dict, description="Parsed .docx content from parse_docx_to_dict()")
    uploaded_at: str = Field(default="", description="ISO 8601 upload timestamp")
    file_name: str = Field(default="", description="COS object key / filename")
    paper_id: str = Field(default="", description="关联的试卷ID (FK → papers.paper_id)")


# ============ Module 2: Webhook Auto-Grading Pipeline Types ============


class SubmissionRecord(BaseModel):
    """Row in the `submissions` table — one per uploaded student paper."""
    submission_id: str = Field(..., description="Primary key, equals the COS file_key / object name")
    conference: str = Field(default="")
    committee: str = Field(default="")
    student_name: str = Field(default="")
    delegate_id: str = Field(default="")
    blind_code: str = Field(default="", description="Temporary double-blind code, e.g. UUID prefix")
    status: str = Field(default="RECEIVED", description="RECEIVED | GRADING | COMPLETED | FAILED")
    paper_id: str = Field(default="", description="FK → papers.paper_id")


class QuestionTaskRecord(BaseModel):
    """Row in the `question_tasks` table — one per question per submission."""
    task_id: str = Field(..., description="Primary key, generated UUID")
    submission_id: str = Field(..., description="FK → submissions.submission_id")
    question_id: str = Field(default="Q1", description="e.g. Q1, Q2, ...")
    reviewer_id: str = Field(default="", description="Assigned reviewer account (from reviewer_mapping)")
    ai_evaluation_json: dict = Field(default_factory=dict, description="Full AI grading output: annotated HTML, point evaluations, scores")
    human_score: float | None = Field(default=None, description="Human overridden score, nullable")
    status: str = Field(default="PENDING_REVIEW", description="PENDING_REVIEW | REVIEWING | COMPLETED")
    paper_id: str = Field(default="", description="FK → papers.paper_id")


# ============ Grading Session Types ============


class GradingSessionStatus(str, Enum):
    IDLE = "idle"
    AUTO_GRADING = "auto_grading"
    STOPPED = "stopped"
    ALLOCATING = "allocating"
    COMPLETED = "completed"


class GradingSession(BaseModel):
    session_id: str = Field(..., description="Primary key UUID")
    paper_id: str = Field(..., description="FK → papers.paper_id")
    status: GradingSessionStatus = Field(default=GradingSessionStatus.IDLE)
    config_json: dict = Field(default_factory=dict)
    started_at: float = Field(default=0.0)
    stopped_at: float | None = None
    updated_at: float = Field(default=0.0)


class StartGradingRequest(BaseModel):
    grader_ids: list[str] = Field(..., min_length=1, description="批改员用户名列表")
    seats_config: dict[str, int] = Field(default_factory=dict, description="席位配置")
    grade_existing: bool = Field(default=True, description="是否立即批改已有的COS提交")


class StartAllocationRequest(BaseModel):
    seats_config: dict[str, int] = Field(default_factory=dict, description="席位配置")
    rules: dict = Field(default_factory=dict, description="分配规则开关")
    manual_overrides: dict[str, str] = Field(default_factory=dict, description="手动覆盖 {学生名: 席位名}")
    seed: int | None = Field(default=None, description="随机种子")


# ============ Module 3: Double-Blind Grading Workbench Types ============


class GradingNextTaskResponse(BaseModel):
    """Response for GET /api/v3/grading/next_task — one task ready for human review.

    Deliberately excludes the student's real name. Only the blind_code is exposed.
    """
    task_id: str = Field(..., description="QuestionTasks.task_id")
    blind_tracking_code: str = Field(..., description="Double-blind code from submissions.blind_code")
    question_id: str = Field(default="Q1")
    question_text: str = Field(default="", description="The question the student answered")
    ai_evaluations: dict = Field(default_factory=dict, description="Full AI grading payload: point_evaluations, discourse_score, score_breakdown, flags")
    annotated_html_document: str = Field(default="", description="Self-contained HTML with <mark> highlights for Iframe rendering")


class SubmitHumanScoreRequest(BaseModel):
    """Request body for POST /api/v3/grading/tasks/{task_id}/submit."""
    human_score: float = Field(..., description="The human reviewer's final score for this question task")


# ============ Auth Types ============


class UserRole(str, Enum):
    ADMIN = "admin"
    GRADER = "grader"


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: UserRole
    display_name: str = ""


class UserInfo(BaseModel):
    username: str
    role: UserRole
    display_name: str
