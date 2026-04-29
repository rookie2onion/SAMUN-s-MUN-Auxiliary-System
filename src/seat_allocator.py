"""Seat Allocator v3.0 — Priority-based MUN seat allocation.

Priority rules (in order):
  1. 双代优先 (Binding partner priority)
  2. 分数优先 (Score priority)
  3. 随机分配 (Random allocation with grade/gender grouping)
  4. 人在回路超控 (Human-in-the-loop override + LLM special rules)

All rules can be toggled on/off by the teacher.
"""

import collections
import difflib
import json
import math
import os
import random
from typing import Any, Optional

from schemas import (
    AllocationRequest,
    AllocationResult,
    AllocationRules,
    BindingIssue,
    StudentProfile,
)
from logger import sys_logger


def _get_grade_rank(grade: str) -> int:
    """Convert grade string to numeric rank for comparison (reads config)."""
    from config_loader import get_config
    cfg = get_config()
    if not grade:
        return cfg.default_grade_rank
    for key, rank in cfg.grade_rank.items():
        if key in grade:
            return rank
    return cfg.default_grade_rank


def _allows_mixed_gender(grade: str) -> bool:
    """Whether a student at this grade level accepts mixed-gender grouping."""
    from config_loader import get_config
    return _get_grade_rank(grade) >= get_config().mixed_gender_grade_threshold


def _same_gender_preferred(grade: str) -> bool:
    """Whether same-gender grouping is preferred (lower grades)."""
    return not _allows_mixed_gender(grade)


def resolve_seat_name(
    choice: str,
    available_seats: dict[str, int],
    aliases: dict[str, str] | None = None,
    threshold: float | None = None,
) -> str | None:
    """Resolve a preference string to an actual seat name."""
    if threshold is None:
        from config_loader import get_config
        threshold = get_config().resolve_seat_name_threshold
    if not choice:
        return None
    choice = choice.strip()
    aliases = aliases or {}
    if choice in aliases:
        return aliases[choice]
    if choice in available_seats:
        return choice
    matches = difflib.get_close_matches(choice, available_seats.keys(), n=1, cutoff=threshold)
    return matches[0] if matches else None


def _detect_binding_issues(
    students: list[StudentProfile],
) -> tuple[list[dict], list[BindingIssue]]:
    """Detect binding chains and divergent preferences.

    Returns (valid_pairs, issues).
    """
    # Build binding graph: A → B
    bind_graph: dict[str, str] = {}
    student_map: dict[str, StudentProfile] = {}
    for s in students:
        student_map[s.name] = s
        if s.bind_partner and s.bind_partner.strip():
            bind_graph[s.name] = s.bind_partner.strip()

    issues: list[BindingIssue] = []
    valid_pairs: list[dict] = []
    processed: set[str] = set()

    for a_name, b_name in list(bind_graph.items()):
        if a_name in processed:
            continue

        # Case: A binds B, but B is not in the student list
        if b_name not in student_map:
            issues.append(BindingIssue(
                issue_type="PARTNER_NOT_FOUND",
                delegates=[a_name],
                description=f"{a_name} 绑定了 {b_name}，但 {b_name} 不在学生列表中",
            ))
            processed.add(a_name)
            continue

        # Case: A binds B, but B does NOT bind A (one-way)
        b_binds = bind_graph.get(b_name, "")
        if b_binds and b_binds != a_name:
            # B binds someone else → potential chain
            c_name = b_binds
            if c_name in bind_graph and bind_graph.get(c_name) == b_name:
                # B and C are mutual
                pass
            # Check for chain: A→B→C
            chain = [a_name, b_name]
            current = b_name
            visited_chain = {a_name, b_name}
            while current in bind_graph:
                nxt = bind_graph[current]
                if nxt in visited_chain:
                    break
                visited_chain.add(nxt)
                chain.append(nxt)
                current = nxt
            if len(chain) > 2:
                issues.append(BindingIssue(
                    issue_type="CHAIN",
                    delegates=chain,
                    description=f"检测到绑定链: {' → '.join(chain)}，需人工裁决",
                ))
                processed.update(chain)
                continue

        # Valid pair: A binds B (mutual or one-way)
        partner = student_map[b_name]
        a_student = student_map[a_name]

        # Check divergent preferences
        a_choices = tuple(filter(None, [a_student.first_choice, a_student.second_choice, a_student.third_choice]))
        b_choices = tuple(filter(None, [partner.first_choice, partner.second_choice, partner.third_choice]))
        choices_match = (a_choices == b_choices)

        if not choices_match:
            issues.append(BindingIssue(
                issue_type="DIVERGENT_PREFERENCES",
                delegates=[a_name, b_name],
                description=(
                    f"{a_name} 与 {b_name} 志愿不一致:\n"
                    f"  {a_name}: {' > '.join(a_choices) if a_choices else '（未填）'}\n"
                    f"  {b_name}: {' > '.join(b_choices) if b_choices else '（未填）'}"
                ),
            ))

        avg_score = (a_student.score + partner.score) / 2.0
        valid_pairs.append({
            "type": "双代绑定",
            "delegates": [a_name, b_name],
            "size": 2,
            "score": avg_score,
            "individual_scores": [a_student.score, partner.score],
            "choices": list(a_choices),
            "genders": [a_student.gender, partner.gender],
            "grades": [a_student.grade, partner.grade],
            "choices_match": choices_match,
        })
        processed.add(a_name)
        processed.add(b_name)

    # Collect singles (not in any binding)
    for s in students:
        if s.name not in processed:
            choices = list(filter(None, [s.first_choice, s.second_choice, s.third_choice]))
            valid_pairs.append({
                "type": "单代",
                "delegates": [s.name],
                "size": 1,
                "score": s.score,
                "individual_scores": [s.score],
                "choices": choices,
                "genders": [s.gender],
                "grades": [s.grade],
                "choices_match": True,
            })
            processed.add(s.name)

    return valid_pairs, issues


def allocate_seats_v3(
    students: list[StudentProfile],
    available_seats: dict[str, int],
    rules: AllocationRules | None = None,
    manual_overrides: dict[str, str] | None = None,
    aliases: dict[str, str] | None = None,
    fuzzy_threshold: float | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """v3.0 seat allocation with full priority rules.

    Args:
        students: List of student profiles with scores, preferences, grade, gender.
        available_seats: {seat_name: capacity}
        rules: Toggleable allocation rules.
        manual_overrides: {student_name: forced_seat}
        aliases: {alias: canonical_seat_name} for fuzzy matching.
        fuzzy_threshold: Similarity threshold for alias matching (None = use config default).
        seed: Random seed for reproducibility.

    Returns:
        dict with delegate_results, seats_overview, binding_issues, allocation_log, etc.
    """
    if fuzzy_threshold is None:
        from config_loader import get_config
        fuzzy_threshold = get_config().resolve_seat_name_threshold
    if not students:
        return {
            "delegate_results": [],
            "seats_overview": {},
            "binding_issues": [],
            "human_review_required": [],
            "unallocated": [],
            "allocation_log": ["无学生数据"],
        }

    rules = rules or AllocationRules()
    aliases = aliases or {}
    if seed is not None:
        random.seed(seed)

    allocation_log: list[str] = []
    human_review: list[dict] = []

    def log(msg: str):
        allocation_log.append(msg)
        sys_logger.info(f"[席位分配] {msg}")

    log(f"开始席位分配: {len(students)} 名学生, {len(available_seats)} 个席位, "
        f"规则: 双代={'ON' if rules.rule1_binding_priority else 'OFF'} "
        f"分数={'ON' if rules.rule2_score_priority else 'OFF'} "
        f"随机分组={'ON' if rules.rule3_random_grouping else 'OFF'}")

    # ---- Step 0: Resolve preferences ----
    fuzzy_logs: list[str] = []
    for s in students:
        for attr in ("first_choice", "second_choice", "third_choice"):
            raw = getattr(s, attr, "")
            if not raw:
                continue
            matched = resolve_seat_name(raw, available_seats, aliases, fuzzy_threshold)
            if matched and matched != raw:
                fuzzy_logs.append(f"[{s.name}] 志愿 '{raw}' → '{matched}'")
            setattr(s, attr, matched or raw)
    for fl in fuzzy_logs:
        log(fl)

    # ---- Step 1: 双代优先 - Detect binding pairs and issues ----
    entities, binding_issues = _detect_binding_issues(students)

    for issue in binding_issues:
        log(f"[人在回路] {issue.issue_type}: {issue.description}")
        human_review.append({
            "type": "BINDING_ISSUE",
            "issue_type": issue.issue_type,
            "delegates": issue.delegates,
            "description": issue.description,
            "resolution": "PENDING",
        })

    # If there are chain issues, the affected delegates go to random pool directly
    chain_delegates: set[str] = set()
    for issue in binding_issues:
        if issue.issue_type == "CHAIN":
            chain_delegates.update(issue.delegates)

    # Remove chain entities from normal allocation
    if rules.rule1_binding_priority:
        entities = [e for e in entities if not any(d in chain_delegates for d in e["delegates"])]
        # Add chain delegates as individual singles for random allocation
        for d in chain_delegates:
            s = next((s for s in students if s.name == d), None)
            if s:
                entities.append({
                    "type": "单代(链冲突)",
                    "delegates": [s.name],
                    "size": 1,
                    "score": s.score,
                    "individual_scores": [s.score],
                    "choices": [],
                    "genders": [s.gender],
                    "grades": [s.grade],
                    "choices_match": True,
                    "chain_conflict": True,
                })

    # ---- Step 2: Score-priority allocation (Rule 2) ----
    seat_status: dict[str, dict] = {
        seat: {"remaining_capacity": cap, "occupants": [], "occupant_genders": []}
        for seat, cap in available_seats.items()
    }

    allocated_entities: list[dict] = []
    unallocated_entities: list[dict] = []

    if rules.rule2_score_priority:
        # Sort by score descending
        sorted_entities = sorted(entities, key=lambda e: e["score"], reverse=True)
    else:
        random.shuffle(entities)
        sorted_entities = entities

    for ent in sorted_entities:
        if ent.get("chain_conflict"):
            unallocated_entities.append(ent)
            continue

        choices = ent.get("choices", [])
        allocated = False

        # For pairs with divergent preferences (DIVERGENT_PREFERENCES), skip normal allocation
        ent_names = set(ent["delegates"])
        has_divergent = any(
            issue.issue_type == "DIVERGENT_PREFERENCES" and
            ent_names & set(issue.delegates)
            for issue in binding_issues
        )
        if has_divergent and rules.rule1_binding_priority:
            unallocated_entities.append(ent)
            log(f"[人在回路] {ent['delegates']} 志愿不一致，推送人工审核")
            human_review.append({
                "type": "DIVERGENT_PREFERENCES",
                "delegates": ent["delegates"],
                "description": f"{' & '.join(ent['delegates'])} 绑定但志愿不一致",
                "resolution": "PENDING",
            })
            continue

        for choice in choices:
            if not choice or choice not in seat_status:
                continue

            if seat_status[choice]["remaining_capacity"] < ent["size"]:
                continue

            # Check: is there a higher-score competitor for this seat?
            # The competitor check: within same preference rank, higher score wins
            # Since we iterate in score-descending order, first-come-first-served = higher score wins
            # But we need to check if someone ELSE (not this entity) with a higher score
            # also wants this seat as the same preference level

            # Actually with score-sorted iteration, first to try = highest score = wins
            # No additional check needed since we iterate in descending score order

            # Allocate
            seat_status[choice]["remaining_capacity"] -= ent["size"]
            seat_status[choice]["occupants"].extend(ent["delegates"])
            seat_status[choice]["occupant_genders"].extend(ent.get("genders", []))

            for d_name in ent["delegates"]:
                log(f"分配: {d_name} → {choice} (分: {ent['score']:.1f}, 类型: {ent['type']})")

            ent["allocated_seat"] = choice
            allocated_entities.append(ent)
            allocated = True
            break

        if not allocated:
            unallocated_entities.append(ent)
            for d_name in ent["delegates"]:
                log(f"掉档: {d_name} (志愿: {choices}, 分: {ent['score']:.1f})")

    # ---- Step 3: Random allocation with grade/gender logic (Rule 3) ----
    if rules.rule3_random_grouping and unallocated_entities:
        log(f"开始随机分配: {sum(e['size'] for e in unallocated_entities)} 人未分配")

        # Collect remaining seats with capacity
        remaining_seats = [
            (seat, info["remaining_capacity"])
            for seat, info in seat_status.items()
            if info["remaining_capacity"] > 0
        ]
        remaining_seats.sort(key=lambda x: x[1], reverse=True)

        # Separate pairs and singles in unallocated
        unalloc_pairs = [e for e in unallocated_entities if e["size"] > 1]
        unalloc_singles = [e for e in unallocated_entities if e["size"] == 1]

        # Shuffle for randomness
        random.shuffle(unalloc_pairs)
        random.shuffle(unalloc_singles)

        # Allocate pairs first (they need 2 seats together)
        for pair in unalloc_pairs:
            # Find any seat with capacity >= 2
            eligible = [(s, c) for s, c in remaining_seats if c >= 2]
            if eligible:
                seat_name, _ = eligible[0]
                seat_status[seat_name]["remaining_capacity"] -= pair["size"]
                seat_status[seat_name]["occupants"].extend(pair["delegates"])
                seat_status[seat_name]["occupant_genders"].extend(pair.get("genders", []))
                pair["allocated_seat"] = seat_name
                allocated_entities.append(pair)
                log(f"随机(双代): {' & '.join(pair['delegates'])} → {seat_name}")
                # Update remaining_seats
                for i, (s, c) in enumerate(remaining_seats):
                    if s == seat_name:
                        remaining_seats[i] = (s, c - pair["size"])
                        break
            else:
                log(f"随机失败(双代,无容量): {' & '.join(pair['delegates'])}")

        # Allocate singles with grade/gender grouping logic
        unalloc_singles.sort(key=lambda e: _get_grade_rank(e.get("grades", [""])[0]), reverse=True)

        for single in unalloc_singles:
            if not remaining_seats:
                break

            student_gender = single.get("genders", [""])[0]
            student_grade = single.get("grades", [""])[0]
            student_name = single["delegates"][0]

            # Score remaining seats by grouping compatibility
            def seat_score(seat_entry: tuple[str, int]) -> float:
                seat_name, cap = seat_entry
                if cap <= 0:
                    return -999.0
                info = seat_status[seat_name]
                occupants = info.get("occupants", [])
                occupant_genders = info.get("occupant_genders", [])

                if not occupants:
                    return 1.0  # Empty seat — fine

                # Gender compatibility
                score = 0.0
                if _same_gender_preferred(student_grade):
                    # Lower grade: prefer same gender
                    same_count = sum(1 for g in occupant_genders if g == student_gender)
                    other_count = len(occupant_genders) - same_count
                    if other_count > 0:
                        score -= 2.0 * other_count  # Penalty for opposite gender
                    score += 0.5 * same_count  # Bonus for same gender
                else:
                    # Higher grade: mixed gender OK
                    score += 0.3 * len(occupants)  # Slight bonus for populated seats

                # Prefer seats with fewer occupants (less crowded)
                score -= 0.1 * len(occupants)

                return score

            remaining_seats.sort(key=seat_score, reverse=True)
            best_seat, best_cap = remaining_seats[0]

            if best_cap > 0:
                seat_status[best_seat]["remaining_capacity"] -= 1
                seat_status[best_seat]["occupants"].append(student_name)
                seat_status[best_seat]["occupant_genders"].append(student_gender)
                single["allocated_seat"] = best_seat
                allocated_entities.append(single)
                log(f"随机: {student_name} → {best_seat} (性别: {student_gender}, 年级: {student_grade})")
                remaining_seats[0] = (best_seat, best_cap - 1)
            else:
                log(f"随机失败: {student_name} 无可用席位")

    # ---- Step 4: Apply special rules (LLM-processed) ----
    if rules.special_rules:
        log(f"应用 {len(rules.special_rules)} 条特殊规则")
        for rule in rules.special_rules:
            try:
                _apply_special_rule(rule, allocated_entities, seat_status, log)
            except Exception as e:
                log(f"特殊规则执行失败: {rule.get('description', '?')} — {e}")

    # ---- Step 5: Apply manual overrides ----
    if manual_overrides:
        log(f"应用 {len(manual_overrides)} 条手动调整")
        for name, target_seat in manual_overrides.items():
            target_seat = target_seat.strip() if target_seat else "未分配/掉档"
            _apply_override(name, target_seat, allocated_entities, seat_status, available_seats, log)

    # ---- Build results ----
    allocated_map: dict[str, str] = {}
    for ent in allocated_entities:
        seat = ent.get("allocated_seat", "未分配/掉档")
        for d in ent["delegates"]:
            allocated_map[d] = seat

    delegate_results = []
    for s in students:
        entry = {
            "姓名": s.name,
            "年级": s.grade,
            "性别": s.gender,
            "学测分数": s.score,
            "第一志愿": s.first_choice,
            "第二志愿": s.second_choice,
            "第三志愿": s.third_choice,
            "绑定双代": s.bind_partner,
            "实际分配席位": allocated_map.get(s.name, "未分配/掉档"),
        }
        # Preserve per-question scores if available
        if hasattr(s, "per_question_scores") and s.per_question_scores:
            entry["分题得分"] = s.per_question_scores
        elif hasattr(s, "score_source") and s.score_source:
            entry["score_source"] = s.score_source
        delegate_results.append(entry)

    seats_overview = {
        seat: {
            "总容量": available_seats[seat],
            "剩余容量": info["remaining_capacity"],
            "已分配代表": info["occupants"],
        }
        for seat, info in seat_status.items()
    }

    # Unallocated delegates
    unallocated_list = []
    for ent in unallocated_entities:
        if not ent.get("allocated_seat"):
            for d in ent["delegates"]:
                unallocated_list.append({
                    "name": d,
                    "reason": "所有志愿掉档且随机分配无可用席位",
                    "score": ent["score"],
                    "type": ent["type"],
                })

    log(f"分配完成: 成功 {sum(1 for d in delegate_results if d['实际分配席位'] != '未分配/掉档')}/{len(delegate_results)} 人")

    return {
        "delegate_results": delegate_results,
        "seats_overview": seats_overview,
        "binding_issues": [bi.model_dump() if hasattr(bi, 'model_dump') else bi for bi in binding_issues],
        "human_review_required": human_review,
        "unallocated": unallocated_list,
        "allocation_log": allocation_log,
    }


def _apply_special_rule(
    rule: dict,
    allocated_entities: list[dict],
    seat_status: dict[str, dict],
    log_func,
):
    """Apply a single LLM-compiled special rule to the allocation state."""
    action = rule.get("action", "")
    target = rule.get("target", "")
    params = rule.get("params", {})

    if action == "swap":
        # Swap two delegates' seats
        a, b = target if isinstance(target, list) else [target, params.get("with", "")]
        _swap_delegates(a, b, allocated_entities, seat_status, log_func)

    elif action == "force_assign":
        # Force assign a delegate to a seat
        seat = params.get("seat", "")
        delegate = target
        _force_assign(delegate, seat, allocated_entities, seat_status, log_func)

    elif action == "unassign":
        # Remove delegate from current seat
        delegate = target
        _force_assign(delegate, "未分配/掉档", allocated_entities, seat_status, log_func)

    elif action == "reorder_preference":
        # Change a delegate's preference order
        new_order = params.get("preferences", [])
        delegate = target
        log_func(f"特殊规则: {delegate} 志愿顺序调整为 {new_order}")
        # Tag the entity for manual re-processing
        for ent in allocated_entities:
            if delegate in ent["delegates"]:
                ent["_special_rule_applied"] = True
                ent["_new_choices"] = new_order
                break
    else:
        log_func(f"特殊规则: 未知动作类型 '{action}'，跳过")


def _swap_delegates(a: str, b: str, entities: list[dict], seat_status: dict, log_func):
    """Swap seats between two delegates."""
    seat_a = seat_b = None
    ent_a = ent_b = None
    for ent in entities:
        if a in ent["delegates"]:
            seat_a = ent.get("allocated_seat", "")
            ent_a = ent
        if b in ent["delegates"]:
            seat_b = ent.get("allocated_seat", "")
            ent_b = ent
    if ent_a and ent_b:
        ent_a["allocated_seat"] = seat_b
        ent_b["allocated_seat"] = seat_a
        log_func(f"特殊规则(SWAP): {a} ↔ {b}")


def _force_assign(delegate: str, seat: str, entities: list[dict], seat_status: dict, log_func):
    """Force-assign a delegate to a specific seat."""
    for ent in entities:
        if delegate in ent["delegates"]:
            old_seat = ent.get("allocated_seat", "")
            if old_seat and old_seat in seat_status and old_seat != "未分配/掉档":
                seat_status[old_seat]["remaining_capacity"] += 1
                if delegate in seat_status[old_seat]["occupants"]:
                    seat_status[old_seat]["occupants"].remove(delegate)
            ent["allocated_seat"] = seat
            if seat and seat in seat_status and seat != "未分配/掉档":
                seat_status[seat]["remaining_capacity"] -= 1
                seat_status[seat]["occupants"].append(delegate)
            log_func(f"特殊规则(FORCE): {delegate} → {seat}")
            break


def _apply_override(
    name: str,
    target_seat: str,
    entities: list[dict],
    seat_status: dict,
    available_seats: dict,
    log_func,
):
    """Apply a manual seat override for a delegate."""
    for ent in entities:
        if name in ent["delegates"]:
            old_seat = ent.get("allocated_seat", "")
            if old_seat == target_seat:
                return
            # Release old seat
            if old_seat and old_seat in seat_status and old_seat != "未分配/掉档":
                seat_status[old_seat]["remaining_capacity"] += 1
                if name in seat_status[old_seat]["occupants"]:
                    seat_status[old_seat]["occupants"].remove(name)
            # Assign new seat
            if target_seat != "未分配/掉档":
                if target_seat not in available_seats:
                    log_func(f"手动调整失败: 席位 '{target_seat}' 不存在")
                    return
                seat_status[target_seat]["remaining_capacity"] -= 1
                seat_status[target_seat]["occupants"].append(name)
            ent["allocated_seat"] = target_seat
            log_func(f"手动调整: {name} {old_seat} → {target_seat}")
            break


# ---- LLM-based special rule compiler ----

SPECIAL_RULES_COMPILER_PROMPT = (
    "你是一位 MUN 会议主席，负责将自然语言表达的席位分配特殊规则编译为结构化 JSON。\n\n"
    "## 可用操作类型\n"
    "- swap: 交换两个代表的席位 (target: [nameA, nameB])\n"
    "- force_assign: 强制分配代表到某席位 (target: name, params.seat: seat_name)\n"
    "- unassign: 取消代表的席位分配 (target: name)\n"
    "- reorder_preference: 重新排序代表的志愿 (target: name, params.preferences: [choice1, choice2, choice3])\n\n"
    "## 输出格式\n"
    '严格输出合法 JSON 数组，每条规则格式：\n'
    '{"action": "swap", "target": ["张三", "李四"], "description": "交换张三和李四的席位", "params": {}}\n'
    '{"action": "force_assign", "target": "王五", "description": "将王五强制分配到美国", "params": {"seat": "美国"}}\n\n'
    "如果输入中没有可执行的规则，返回空数组 []。"
)


def compile_special_rules(
    natural_language_input: str,
    api_key: str,
    api_base_url: str,
    model: str,
) -> list[dict]:
    """Use LLM to compile natural language special rules → structured rule dicts."""
    from openai import OpenAI

    if not natural_language_input.strip():
        return []

    client = OpenAI(api_key=api_key, base_url=api_base_url)
    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SPECIAL_RULES_COMPILER_PROMPT},
                {"role": "user", "content": f"<主席特殊规则>\n{natural_language_input}\n</主席特殊规则>"},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
            seed=42,
        )
        raw = completion.choices[0].message.content or ""
        # Parse JSON
        data = json.loads(raw)
        if isinstance(data, dict):
            rules = data.get("rules", data.get("special_rules", []))
        elif isinstance(data, list):
            rules = data
        else:
            rules = []
        if not isinstance(rules, list):
            return []
        return rules
    except Exception as e:
        sys_logger.error(f"特殊规则编译失败: {e}")
        return []


# ---- Backward-compatible wrapper ----

def allocate_seats(
    students_data: list[dict[str, Any]],
    available_seats: dict[str, int],
    aliases: dict[str, str] | None = None,
    fuzzy_threshold: float | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Backward-compatible wrapper that delegates to allocate_seats_v3.

    Converts flat dict students to StudentProfile, then calls v3 allocator.
    """
    if fuzzy_threshold is None:
        from config_loader import get_config
        fuzzy_threshold = get_config().resolve_seat_name_threshold
    profiles: list[StudentProfile] = []
    for s in students_data:
        profiles.append(StudentProfile(
            name=s.get("姓名", s.get("representative", "未知")),
            grade=s.get("年级", ""),
            gender=s.get("性别", ""),
            first_choice=str(s.get("第一志愿", "")).strip(),
            second_choice=str(s.get("第二志愿", "")).strip(),
            third_choice=str(s.get("第三志愿", "")).strip(),
            bind_partner=str(s.get("绑定双代", s.get("bind_partner", ""))).strip(),
            score=float(
                s.get("final_score")
                or s.get("total_score")
                or s.get("学测分数")
                or s.get("raw_score", 0)
            ),
            per_question_scores=s.get("分题得分", s.get("per_question_scores", {})),
        ))

    result = allocate_seats_v3(
        students=profiles,
        available_seats=available_seats,
        rules=AllocationRules(),
        aliases=aliases,
        fuzzy_threshold=fuzzy_threshold,
        seed=seed,
    )
    return result


# ---- Manual override (backward compat) ----

def apply_manual_overrides(
    result: dict[str, Any],
    manual_config: dict[str, str],
    available_seats: dict[str, int],
) -> dict[str, Any]:
    """Apply manual seat overrides to an allocation result."""
    if not manual_config:
        return result

    seat_status = {
        s: {
            "remaining": info["剩余容量"],
            "occupants": list(info["已分配代表"]),
        }
        for s, info in result["seats_overview"].items()
    }

    for name, target_seat in manual_config.items():
        target_seat = target_seat.strip() if target_seat else "未分配/掉档"
        current_seat = next(
            (d["实际分配席位"] for d in result["delegate_results"] if d["姓名"] == name),
            None,
        )
        if not current_seat:
            continue
        if current_seat == target_seat:
            continue

        if current_seat in seat_status and current_seat != "未分配/掉档":
            seat_status[current_seat]["remaining"] += 1
            if name in seat_status[current_seat]["occupants"]:
                seat_status[current_seat]["occupants"].remove(name)

        if target_seat != "未分配/掉档":
            if target_seat not in seat_status:
                continue
            seat_status[target_seat]["remaining"] -= 1
            seat_status[target_seat]["occupants"].append(name)

        for d in result["delegate_results"]:
            if d["姓名"] == name:
                d["实际分配席位"] = target_seat
                break

    for seat, status in seat_status.items():
        result["seats_overview"][seat]["剩余容量"] = status["remaining"]
        result["seats_overview"][seat]["已分配代表"] = status["occupants"]

    return result


def export_csv(delegate_results: list[dict[str, Any]], output_path: str):
    """Export delegate allocation results to CSV."""
    if not delegate_results:
        return
    fieldnames = ["姓名", "年级", "性别", "学测分数", "第一志愿", "第二志愿", "第三志愿", "绑定双代", "实际分配席位"]
    import csv
    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(delegate_results)
    print(f"CSV 名单已导出至: {output_path}")


# ---- CLI entrypoint ----

def main():
    import argparse
    parser = argparse.ArgumentParser(description="模联席位分配引擎 v3.0 (独立运行)")
    parser.add_argument("--students", default="outputs/batch_results/batch_results.json")
    parser.add_argument("--seats", default="config/seats.json")
    parser.add_argument("--aliases", default=None)
    parser.add_argument("--manual", default=None)
    parser.add_argument("--fuzzy-threshold", type=float, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--csv", default=None)
    parser.add_argument("--output", default="outputs/allocations/allocation_results.json")
    args = parser.parse_args()

    if not os.path.exists(args.students):
        print(f"错误: 找不到 {args.students}")
        return
    with open(args.students, "r", encoding="utf-8") as f:
        students_data = json.load(f).get("students", [])
    if not students_data:
        print("错误: 批阅结果中无学生数据")
        return

    if not os.path.exists(args.seats):
        print(f"错误: 找不到席位配置 {args.seats}")
        return
    with open(args.seats, "r", encoding="utf-8") as f:
        available_seats = json.load(f)

    aliases = {}
    if args.aliases and os.path.exists(args.aliases):
        with open(args.aliases, "r", encoding="utf-8") as f:
            aliases = json.load(f)

    print(f"--- 席位分配 v3.0 ---")
    print(f"学生: {len(students_data)} 人 | 席位: {len(available_seats)} 个")

    result = allocate_seats(students_data, available_seats, aliases, args.fuzzy_threshold, args.seed)

    if args.manual and os.path.exists(args.manual):
        with open(args.manual, "r", encoding="utf-8") as f:
            manual_config = json.load(f)
        result = apply_manual_overrides(result, manual_config, available_seats)

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    if args.csv:
        export_csv(result["delegate_results"], args.csv)

    allocated = sum(1 for d in result["delegate_results"] if d["实际分配席位"] != "未分配/掉档")
    print(f"\n分配完成！JSON: {args.output} | 成功: {allocated}/{len(students_data)} 人")


if __name__ == "__main__":
    main()
