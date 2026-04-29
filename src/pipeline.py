"""Main Pipeline Orchestrator — v3.1 Universal Scoring-Point Model.

Ties together all phases:

  parser (docx->JSON)
    -> Phase 2: feature extraction (point evaluations + discourse score)
    -> Phase 4: deterministic scoring (point_total + discourse_contribution)
    -> Phase 5 output: flagged papers + score table
    -> seat_allocator: allocate seats from final score table

Phase 1 (semantic cache) removed — all answers must go through LLM extraction
so that the grading workbench can display AI scoring-point annotations for every submission.

v3.1 refactor: Z3 logic verification and Toulmin/Routing removed.
All questions share a single unified scoring-point evaluation pipeline.
"""

import asyncio
import os
import time
import traceback
from typing import Callable

from config_loader import get_config
from logger import sys_logger
from parser import parse_batch_to_json

from feature_extractor import FeatureExtractor, generate_annotated_text
from scoring_engine_v3 import ScoringEngineV3
from schemas import (
    BatchReviewResult,
    CompiledRubric,
    ExtractionResult,
    FinalScore,
    HumanReviewEntry,
    PipelineResult,
    StudentPaper,
)
from seat_allocator import allocate_seats


class NeuroSymbolicPipeline:
    """v3.1 pipeline: parse -> extract -> score -> review."""

    def __init__(self):
        cfg = get_config()
        self.extractor = FeatureExtractor()
        self.scorer = ScoringEngineV3()
        self.max_workers = cfg.batch_max_workers
        self._results: list[PipelineResult] = []
        self._rubric: CompiledRubric | None = None

    def set_rubric(self, rubric: CompiledRubric):
        """Register a compiled rubric for the extraction prompt."""
        self._rubric = rubric

    async def run_batch(
        self,
        papers_dir: str,
        question_id: str = "Q1",
        stream_callback: Callable | None = None,
        progress_callback: Callable | None = None,
    ) -> list[PipelineResult]:
        """Run the full pipeline on a batch of papers using asyncio.gather.

        Returns list of PipelineResult -- pass to Phase 5 or seat allocator.
        """
        if self._rubric is None:
            raise RuntimeError("Rubric 未设置，请先调用 set_rubric()")
        if not os.path.isdir(papers_dir):
            raise FileNotFoundError(f"试卷目录不存在: {papers_dir}")

        # Parse all papers (CPU-bound, fast)
        sys_logger.info(f"解析试卷目录: {papers_dir}")
        papers = parse_batch_to_json(papers_dir)
        if not papers:
            raise ValueError(f"未在 {papers_dir} 中找到有效 .docx 文件")

        total = len(papers)
        sys_logger.info(f"已解析 {total} 份试卷，开始流水线处理 (v3.1 通用得分点模型)")

        self._results = []
        start_time = time.time()

        completed_count = 0

        async def process_one(paper: StudentPaper) -> PipelineResult:
            nonlocal completed_count
            try:
                result = await self._process_single(paper, stream_callback)
            except Exception as e:
                sys_logger.error(f"处理 {paper.name} 失败: {e}")
                result = PipelineResult(paper=paper, error=str(e))
            completed_count += 1
            if progress_callback:
                progress_callback(completed_count, total, None)
            return result

        tasks = [process_one(paper) for paper in papers]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for r in results:
            if isinstance(r, BaseException):
                sys_logger.error(f"异步任务崩溃: {r}")
            else:
                self._results.append(r)

        elapsed = time.time() - start_time
        sys_logger.info(f"流水线完成: {total} 份试卷, 耗时 {elapsed:.1f}s")

        return self._results

    async def process_single(
        self,
        paper: StudentPaper,
        stream_callback: Callable | None = None,
    ) -> PipelineResult:
        """Public entry point: grade a single paper through the full pipeline.

        Used by webhook-triggered auto-grading (Module 2).
        """
        return await self._process_single(paper, stream_callback)

    async def _process_single(
        self,
        paper: StudentPaper,
        stream_callback: Callable | None = None,
    ) -> PipelineResult:
        """Process one paper through extract -> score."""
        try:
            # Phase 2: Extract features (point evaluations + discourse score)
            extraction = await self.extractor.extract(
                paper, self._rubric,
                stream_callback=(
                    lambda token: stream_callback({
                        "type": "token",
                        "student": paper.name,
                        "content": token,
                    })
                ) if stream_callback else None,
            )

            # Generate HTML-annotated text for frontend highlighting
            extraction.annotated_text = generate_annotated_text(
                paper.exam_full_text, extraction.point_evaluations
            )

            # Phase 4: Scoring (deterministic, with rubric context for max_scores)
            score = self.scorer.compute_with_rubric(extraction, self._rubric.scoring_points)

            # Collect flags for Phase 5 human review
            flags: list[str] = []
            if extraction.has_evidence_hallucination:
                flags.extend(extraction.hallucination_details)
                flags.append("EVIDENCE_HALLUCINATION")
            for f in score.flags_for_human_review:
                if f not in flags:
                    flags.append(f)

            return PipelineResult(
                paper=paper,
                extraction=extraction,
                score=score,
                flags_for_review=flags,
            )

        except Exception as e:
            sys_logger.error(f"处理 {paper.name} 时异常: {e}\n{traceback.format_exc()}")
            return PipelineResult(paper=paper, error=str(e))

    def get_score_table(self) -> list[dict]:
        """Get flat score table ready for seat allocation."""
        table: list[dict] = []
        for r in self._results:
            table.append({
                "姓名": r.paper.name,
                "学测分数": r.score.final_score if r.score else 0,
                "第一志愿": r.paper.first_choice,
                "第二志愿": r.paper.second_choice,
                "第三志愿": r.paper.third_choice,
                "捆绑双代": r.paper.bind_partner,
                "标记": r.flags_for_review,
            })
        return table

    def get_flagged(self) -> list[HumanReviewEntry]:
        """Return all papers flagged for Phase 5 human review."""
        entries: list[HumanReviewEntry] = []
        for r in self._results:
            if not r.flags_for_review:
                continue
            entries.append(HumanReviewEntry(
                student_name=r.paper.name,
                country_seat_id=r.paper.first_choice or "",
                question_id=self._rubric.question_id if self._rubric else "Q1",
                trigger_reasons=r.flags_for_review,
                hallucination_details=(
                    r.extraction.hallucination_details if r.extraction else []
                ),
                student_full_text=r.paper.exam_full_text,
            ))
        return entries

    def run_seat_allocation(
        self,
        seats_config: dict[str, int],
        manual_overrides: dict | None = None,
    ) -> dict:
        """Run seat allocation on the final score table."""
        score_table = self.get_score_table()
        result = allocate_seats(score_table, seats_config)
        if manual_overrides:
            from seat_allocator import apply_manual_overrides
            result = apply_manual_overrides(result, manual_overrides, seats_config)
        return result
