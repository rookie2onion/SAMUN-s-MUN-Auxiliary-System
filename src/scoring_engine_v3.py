"""Phase 4: Deterministic Scoring Engine (v3.1 simplified).

Pure Python scoring — no LLM involvement, no Z3, no Toulmin.

Formula:
  final_score = point_total + discourse_contribution
  where:
    point_total = sum(max_score for each scoring_point where is_hit=True)
    discourse_contribution = discourse_score.score × discourse_weight

Values are bounded by score_floor / score_ceiling from config.
"""

from config_loader import get_config
from logger import sys_logger
from schemas import ExtractionResult, FinalScore


class ScoringEngineV3:
    """Deterministic scoring for v3.1 pipeline — universal scoring-point model."""

    def __init__(self):
        cfg = get_config()
        self.score_floor = cfg.scoring_floor
        self.score_ceiling = cfg.scoring_ceiling
        self.discourse_weight = cfg.discourse_weight

    def compute_with_rubric(
        self,
        extraction: ExtractionResult,
        scoring_points: list,  # list of ScoringPoint from rubric
    ) -> FinalScore:
        """Compute final score with rubric context for per-point max_scores."""
        flags: list[str] = []

        # Build max_score lookup from rubric scoring points
        max_score_map: dict[str, float] = {
            sp["id"] if isinstance(sp, dict) else sp.id: (
                sp["max_score"] if isinstance(sp, dict) else sp.max_score
            )
            for sp in scoring_points
        }

        # 1. Sum scores of all hit points
        point_total = 0.0
        max_point_total = sum(max_score_map.values())
        hit_count = 0
        breakdown_points: list[dict] = []

        for pe in extraction.point_evaluations:
            point_max = max_score_map.get(pe.point_id, 0.0)
            earned = point_max if pe.is_hit else 0.0
            point_total += earned
            if pe.is_hit:
                hit_count += 1
            breakdown_points.append({
                "point_id": pe.point_id,
                "is_hit": pe.is_hit,
                "max_score": point_max,
                "earned": earned,
                "quote_verified": pe.quote_verified,
            })

        # 2. Discourse contribution
        ds = extraction.discourse_score
        discourse_raw = ds.score if ds else 0.0
        discourse_contribution = discourse_raw * self.discourse_weight

        # 3. Evidence hallucination flag
        if extraction.has_evidence_hallucination:
            flags.extend(extraction.hallucination_details)
            flags.append("EVIDENCE_HALLUCINATION")

        # Check if any hit point has unverified evidence
        for pe in extraction.point_evaluations:
            if pe.is_hit and not pe.quote_verified:
                flags.append(f"得分点 [{pe.point_id}] 证据未通过验证")

        raw_total = point_total + discourse_contribution
        final = round(max(self.score_floor, min(self.score_ceiling, raw_total)), 1)

        return FinalScore(
            point_total=round(point_total, 1),
            max_point_total=round(max_point_total, 1),
            discourse_score=round(discourse_raw, 1),
            discourse_contribution=round(discourse_contribution, 1),
            final_score=final,
            flags_for_human_review=flags,
            breakdown={
                "formula": "point_total + discourse_contribution",
                "point_total": round(point_total, 1),
                "max_point_total": round(max_point_total, 1),
                "discourse_score": round(discourse_raw, 1),
                "discourse_weight": self.discourse_weight,
                "discourse_contribution": round(discourse_contribution, 1),
                "hit_count": hit_count,
                "total_points": len(extraction.point_evaluations),
                "score_floor": self.score_floor,
                "score_ceiling": self.score_ceiling,
                "point_breakdown": breakdown_points,
            },
        )
