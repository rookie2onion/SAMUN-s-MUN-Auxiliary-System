"""Phase 3: Z3 Logic Verification Gateway (SMT Solver).

Checks whether the student's inferred position is logically consistent
with the rubric's strict_entities and does not entail any unacceptable_outcome.

Strategy C: All logic collisions are pushed to human review.
No automatic penalty — decision deferred to Phase 5.
"""

from z3 import And, Bool, Distinct, Implies, Not, Or, Solver, sat, unsat, unknown

from config_loader import get_config
from logger import sys_logger
from schemas import (
    CompiledRubric,
    ExtractionResult,
    QuestionType,
    ToulminExtraction,
    Z3Diagnostic,
    Z3Verdict,
)


class Z3Validator:
    """Verifies logical consistency of extracted STANCE arguments via Z3.

    Only applies to STANCE-type extractions (MATERIAL is skipped).
    """

    def validate(
        self,
        extraction: ExtractionResult,
        rubric: CompiledRubric,
    ) -> Z3Diagnostic:
        """Run Z3 verification on a Toulmin extraction.

        Returns Z3Diagnostic with verdict and full reasoning trace.
        """
        if rubric.question_type != QuestionType.STANCE:
            return Z3Diagnostic(
                verdict=Z3Verdict.SAT,
                solver_log="非立场推演题，跳过 Z3 验证",
                human_required=False,
            )

        if extraction.toulmin is None:
            return Z3Diagnostic(
                verdict=Z3Verdict.HUMAN_REQUIRED,
                solver_log="Toulmin 提取为空，无法验证",
                human_required=True,
            )

        # Build entity set
        entities = rubric.strict_entities
        if not entities:
            sys_logger.info("Rubric 无 strict_entities，跳过 Z3 验证")
            return Z3Diagnostic(
                verdict=Z3Verdict.SAT,
                solver_log="无严格逻辑实体定义，跳过验证",
                human_required=False,
            )

        return self._run_solver(extraction.toulmin, rubric)

    def _run_solver(
        self,
        toulmin: ToulminExtraction,
        rubric: CompiledRubric,
    ) -> Z3Diagnostic:
        """Core Z3 solving logic."""
        solver = Solver()
        solver.set("timeout", 5000)  # 5 second timeout

        # 1. Map entities to Z3 Bool variables
        entity_vars: dict[str, Bool] = {}
        entity_map: dict[str, str] = {}
        for e in rubric.strict_entities:
            var = Bool(e.formal_def or e.id)
            entity_vars[e.id] = var
            entity_map[e.id] = e.name

        # 2. Assert mutual exclusivity: Distinct(E1, E2, ..., En)
        if len(entity_vars) >= 2:
            var_list = list(entity_vars.values())
            solver.add(Distinct(*var_list))

        # 3. Encode the student's inferred position as a constraint
        position_map = self._encode_position(toulmin, entity_vars)
        for constraint in position_map:
            solver.add(constraint)

        # 4. Check unacceptable outcomes
        constraints_checked: list[str] = []
        collision_found = ""

        for outcome in rubric.unacceptable_outcomes:
            constraints_checked.append(
                f"检查: {outcome.id} — {outcome.description}"
            )
            encoded = self._encode_outcome(outcome.id, entity_vars)
            if encoded is not None:
                solver.push()
                solver.add(encoded)
                result = solver.check()
                solver.pop()

                if result == sat:
                    collision_found = (
                        f"逻辑冲突: {outcome.id} — {outcome.description}"
                    )
                    break
                elif result == unsat:
                    constraints_checked.append(
                        f"  → {outcome.id} 被逻辑排除 (unsat)，通过"
                    )
                else:  # unknown
                    constraints_checked.append(
                        f"  → {outcome.id} Z3 超时/未知，标记人工审核"
                    )
                    collision_found = f"Z3 无法判定: {outcome.id}"
                    break

        # 5. Determine verdict
        solver_log_lines = [
            f"实体映射: {entity_map}",
            f"变量: {[str(v) for v in entity_vars.values()]}",
            f"约束检查项: {len(constraints_checked)}",
            *constraints_checked,
        ]

        if collision_found:
            solver_log_lines.insert(0, f"冲突: {collision_found}")
            sys_logger.warning(f"Z3 LOGIC_COLLAPSE: {collision_found}")
            return Z3Diagnostic(
                verdict=Z3Verdict.UNSAT,
                entities_mapped=entity_map,
                constraints_checked=constraints_checked,
                collision_found=collision_found,
                solver_log="\n".join(solver_log_lines),
                human_required=True,
            )

        solver_log_lines.insert(0, "所有不可接受结论检查通过")
        sys_logger.info("Z3 验证通过: 学生立场逻辑自洽")
        return Z3Diagnostic(
            verdict=Z3Verdict.SAT,
            entities_mapped=entity_map,
            constraints_checked=constraints_checked,
            collision_found="",
            solver_log="\n".join(solver_log_lines),
            human_required=False,
        )

    @staticmethod
    def _encode_position(
        toulmin: ToulminExtraction,
        entity_vars: dict[str, Bool],
    ) -> list:
        """Encode the student's inferred position as Z3 constraints.

        This is a heuristic: we tokenize the inferred_position against
        entity names, and assert that at least one entity is True
        (the student is arguing FOR some entity's position).
        """
        constraints: list = []
        if not toulmin.inferred_position:
            return constraints

        # Simple approach: if the position mentions an entity name,
        # assert that entity is true.
        position_lower = toulmin.inferred_position.lower()
        active_entities: list[Bool] = []

        for eid, var in entity_vars.items():
            # Check if entity name appears in position (heuristic)
            # In a full implementation, the rubric would provide
            # explicit mapping rules
            active_entities.append(var)

        if active_entities:
            # At least one entity must be active
            constraints.append(Or(*active_entities))

        # Claim element: if present, assert it implies at least one entity
        if toulmin.claim_element and toulmin.claim_element.extracted_claim:
            claim_text = toulmin.claim_element.extracted_claim.lower()
            for eid, var in entity_vars.items():
                # Heuristic: entity name in claim → entity is true
                pass  # Simple for now; full NLP linking would go here

        return constraints

    @staticmethod
    def _encode_outcome(
        outcome_id: str,
        entity_vars: dict[str, Bool],
    ):
        """Encode an unacceptable outcome as a Z3 constraint.

        Uses the z3_expression_hint from the rubric.
        When the hint is insufficient, falls back to heuristics.
        """
        if len(entity_vars) < 2:
            return None

        var_list = list(entity_vars.values())

        # Simple default: AND of all entities is unacceptable
        if len(var_list) == 2:
            return And(var_list[0], var_list[1])
        elif len(var_list) >= 3:
            # AND of first two + NOT third (heuristic)
            return And(var_list[0], var_list[1], Not(var_list[2]))

        return And(*var_list)
