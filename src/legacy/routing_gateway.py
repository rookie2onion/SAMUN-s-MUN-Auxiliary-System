"""Phase 1.5: Dynamic Routing Gateway.

Routes each student paper to the correct extraction schema based on
the rubric's question_type (STANCE → Schema 1, MATERIAL → Schema 2).

Never mixes both schemas in a single LLM prompt.
"""

from dataclasses import dataclass

from schemas import CompiledRubric, ExtractionResult, StudentPaper


@dataclass
class RouteDecision:
    question_type: str          # "STANCE" or "MATERIAL"
    rubric: CompiledRubric
    schema_version: int          # 1 or 2


class RoutingGateway:
    """Decides which extraction schema to use for a given rubric."""

    def __init__(self):
        self._rubrics: dict[str, CompiledRubric] = {}

    def register_rubric(self, rubric: CompiledRubric):
        """Register a compiled rubric for routing."""
        self._rubrics[rubric.question_id] = rubric
        self._rubrics[rubric.question_type.value] = rubric  # Also index by type

    def get_rubric(self, question_id: str) -> CompiledRubric | None:
        return self._rubrics.get(question_id)

    def route(self, paper: StudentPaper, question_id: str) -> RouteDecision | None:
        """Determine the processing route for a single paper.

        Returns None if no rubric is registered for this question.
        """
        rubric = self._rubrics.get(question_id)
        if rubric is None:
            return None

        return RouteDecision(
            question_type=rubric.question_type.value,
            rubric=rubric,
            schema_version=1 if rubric.question_type.value == "STANCE" else 2,
        )

    def route_all(
        self, papers: list[StudentPaper], question_id: str
    ) -> list[tuple[StudentPaper, RouteDecision | None]]:
        """Batch-route all papers."""
        return [(p, self.route(p, question_id)) for p in papers]

    def partition(
        self, papers: list[StudentPaper], question_id: str
    ) -> tuple[list[tuple[StudentPaper, RouteDecision]], list[StudentPaper]]:
        """Split papers into: (routable, unroutable).

        Routable papers have a registered rubric; unroutable ones don't.
        """
        routed: list[tuple[StudentPaper, RouteDecision]] = []
        unrouted: list[StudentPaper] = []

        for p in papers:
            decision = self.route(p, question_id)
            if decision is not None:
                routed.append((p, decision))
            else:
                unrouted.append(p)

        return routed, unrouted
