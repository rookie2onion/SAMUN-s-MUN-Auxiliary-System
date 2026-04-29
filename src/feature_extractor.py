"""Phase 2: Universal Feature Extraction (v3.1).

Single prompt handles all question types:
  Task A — Scoring point matching: for each rubric point, judge hit/miss
           with reasoning and verbatim evidence quote.
  Task B — Discourse scoring: evaluate overall argumentation quality (0-100).

Every evidence_quote is physically verified against the student's answer
(substring match). Verification failures -> Evidence_Hallucination -> Phase 5.
"""

import asyncio
import json
import re
from typing import Callable

import httpx

from config_loader import get_config
from logger import sys_logger
from schemas import (
    CompiledRubric,
    DiscourseScore,
    ExtractionResult,
    PointEvaluation,
    StudentPaper,
)
from http_client import get_client, get_semaphore

# ============ Unified Extraction Prompt ============

EVALUATOR_SYSTEM_PROMPT = (
    "你是一位资深的模拟联合国（MUN）学术总监与阅卷专家。你的任务是客观、严谨地评估代表提交的学术测试答卷。\n"
    "你需要完成两个维度的评估：\n"
    "1. 【得分点核对】：对照教师设定的「得分点（Scoring Points）」，判断代表的答卷是否在语义上实质性地覆盖了这些点。\n"
    "2. 【语篇综合评价】：抛开具体知识点，对代表的论述水平、逻辑连贯性以及外交辞令（Diplomatic Language）的专业度进行综合打分。\n\n"
    "### 核心纪律（致命错误防范）：\n"
    "- 证据溯源：如果判定某个得分点被命中（is_hit=true），你必须在 exact_quote 字段提供答卷中的原话。"
    "该原话必须是原文的连续子串，绝对不允许任何修改、缩写或总结！如果找不到原话支持，必须判定为未命中（is_hit=false）。\n"
    "注意：exact_quote 提取的片段必须足够完整（通常是一个完整的长句或意群），"
    "且必须是原文的绝对连续子串，不得包含任何省略号（...）或拼接。\n"
    "- 语义包容：代表可能不会使用与标准答案完全相同的词汇，请通过「语义等价」来判断。"
    "例如「维护国家主权」与「不干涉内政原则」在某些语境下可视为命中同一概念。\n"
    "- 论述水平评分范围：\n"
    "  90-100：论证严密，逻辑闭环，表达专业流畅。\n"
    "  70-89：论证基本完整，逻辑有小瑕疵，表达通顺。\n"
    "  50-69：论证有碎片化倾向，逻辑跳跃，表达一般。\n"
    "  0-49：论证混乱，缺乏逻辑链条，表达不通顺。\n"
)

EVALUATOR_USER_PROMPT_TEMPLATE = (
    "### 教师设定的得分点 (Scoring Points)：\n"
    "{scoring_points_json}\n\n"
    "### 代表答卷原文 (Student Answer)：\n"
    "<student_answer>\n"
    "{student_text}\n"
    "</student_answer>\n\n"
    "### 任务指令：\n"
    "请严格按照以下 JSON 格式输出你的评估结果。"
    "**在给出最终的 true/false 或分数之前，必须先在 reasoning 字段写下你的推导逻辑。**\n\n"
    "要求输出的 JSON 结构如下：\n"
    "{{\n"
    '  "point_evaluations": [\n'
    '    {{\n'
    '      "point_id": "得分点的唯一ID（如 P1, P2）",\n'
    '      "reasoning": "逐步思考：代表的文本中哪句话与该得分点对应？是否满足了该得分点的核心要求？",\n'
    '      "exact_quote": "代表答卷中的逐字原话（必须是连续子串）。如果未命中，填 null",\n'
    '      "is_hit": true 或 false\n'
    '    }}\n'
    '  ],\n'
    '  "discourse_evaluation": {{\n'
    '    "reasoning": "综合评价代表的论证严密性、行文结构和 MUN 语境下的专业表达水平。",\n'
    '    "comments": "写给代表的自然语言评语（中文，2-3句话，既有肯定也有建议）",\n'
    '    "score": 0到100之间的整数（仅代表论述水平，不包含得分点的分数）\n'
    '  }}\n'
    "}}\n"
)

EXTRACTION_JSON_SCHEMA = {"type": "json_object"}

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 504})


class FeatureExtractor:
    """Phase 2: Universal feature extraction with exact-quote verification.

    Uses the shared httpx.AsyncClient and asyncio.Semaphore for all LLM calls.
    """

    def __init__(self, max_retries: int | None = None):
        cfg = get_config()
        self.model = cfg.llm_model
        self.max_retries = max_retries if max_retries is not None else cfg.api_max_retries
        self._http = get_client()
        self._sem = get_semaphore()
        self._temperature = cfg.extraction_temperature
        self._seed = cfg.extraction_seed

    async def extract(
        self,
        paper: StudentPaper,
        rubric: CompiledRubric,
        stream_callback: Callable | None = None,
    ) -> ExtractionResult:
        """Run the unified extraction prompt and verify evidence quotes."""
        user_msg = self._build_user_message(paper, rubric)
        raw_json = await self._call_llm(EVALUATOR_SYSTEM_PROMPT, user_msg, stream_callback)

        if raw_json is None:
            sys_logger.warning(f"特征提取失败，返回空结果: {paper.name}")
            return ExtractionResult()

        # Parse point evaluations (supports both exact_quote and evidence_quote keys)
        point_evals: list[PointEvaluation] = []
        for pe_raw in raw_json.get("point_evaluations", []):
            quote = pe_raw.get("exact_quote") or pe_raw.get("evidence_quote") or ""
            if quote is None:
                quote = ""
            pe = PointEvaluation(
                point_id=pe_raw.get("point_id", ""),
                is_hit=bool(pe_raw.get("is_hit", False)),
                reasoning=pe_raw.get("reasoning", ""),
                evidence_quote=quote,
            )
            self._verify_point_evidence(pe, paper.exam_full_text)
            point_evals.append(pe)

        # Parse discourse score (supports both discourse_evaluation and discourse_score keys)
        ds_raw = raw_json.get("discourse_evaluation") or raw_json.get("discourse_score") or {}
        discourse = DiscourseScore(
            score=float(ds_raw.get("score", 0)),
            comments=ds_raw.get("comments", ""),
        )

        # Check for hallucinations (any unverified evidence quote)
        hallucination_failures: list[str] = []
        for pe in point_evals:
            if not pe.quote_verified and pe.verification_error:
                hallucination_failures.append(f"[{pe.point_id}] {pe.verification_error}")

        return ExtractionResult(
            point_evaluations=point_evals,
            discourse_score=discourse,
            has_evidence_hallucination=len(hallucination_failures) > 0,
            hallucination_details=hallucination_failures,
        )

    @staticmethod
    def _build_user_message(paper: StudentPaper, rubric: CompiledRubric) -> str:
        import json as _json
        scoring_points_json = _json.dumps(
            [
                {
                    "id": sp.id,
                    "point_description": sp.point_description,
                    "max_score": sp.max_score,
                    "evidence_requirement": sp.evidence_requirement or "无特殊要求",
                }
                for sp in rubric.scoring_points
            ],
            ensure_ascii=False,
            indent=2,
        )
        return EVALUATOR_USER_PROMPT_TEMPLATE.format(
            scoring_points_json=scoring_points_json,
            student_text=paper.exam_full_text,
        )

    # ---- LLM caller (async, semaphore-gated, with retry) ----

    async def _call_llm(
        self,
        system_prompt: str,
        user_message: str,
        stream_callback: Callable | None = None,
    ) -> dict | None:
        if stream_callback:
            return await self._call_llm_streaming(system_prompt, user_message, stream_callback)
        return await self._call_llm_simple(system_prompt, user_message)

    async def _call_llm_simple(self, system_prompt: str, user_message: str) -> dict | None:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "response_format": EXTRACTION_JSON_SCHEMA,
            "temperature": self._temperature,
            "seed": self._seed,
        }

        async with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await self._http.post("/chat/completions", json=payload)
                    if resp.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                        wait_s = min(2 ** attempt, 30)
                        sys_logger.warning(
                            f"LLM API {resp.status_code}，重试 ({attempt + 1}/{self.max_retries})，等待 {wait_s}s"
                        )
                        await asyncio.sleep(wait_s)
                        continue
                    resp.raise_for_status()
                    raw = resp.json()["choices"][0]["message"]["content"] or ""
                    data = self._parse_json(raw)
                    if data is not None:
                        return data
                    if attempt < self.max_retries:
                        sys_logger.warning(f"JSON 解析失败，重试 ({attempt + 1}/{self.max_retries})")
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise ValueError("模型未返回合法 JSON")
                except httpx.HTTPStatusError as e:
                    if e.response.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                        wait_s = min(2 ** attempt, 30)
                        sys_logger.warning(
                            f"LLM API {e.response.status_code}，重试 ({attempt + 1}/{self.max_retries})，等待 {wait_s}s"
                        )
                        await asyncio.sleep(wait_s)
                    else:
                        sys_logger.error(f"提取失败(已达重试上限): {e}")
                        return None
                except Exception as e:
                    if attempt == self.max_retries:
                        sys_logger.error(f"提取失败(已达重试上限): {e}")
                        return None
                    sys_logger.warning(f"提取重试 ({attempt + 1}/{self.max_retries}) | {e}")
                    await asyncio.sleep(2 ** attempt)
        return None

    async def _call_llm_streaming(
        self,
        system_prompt: str,
        user_message: str,
        on_token: Callable,
    ) -> dict | None:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "response_format": EXTRACTION_JSON_SCHEMA,
            "temperature": self._temperature,
            "seed": self._seed,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        async with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    async with self._http.stream("POST", "/chat/completions", json=payload) as resp:
                        if resp.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                            wait_s = min(2 ** attempt, 30)
                            sys_logger.warning(
                                f"LLM stream {resp.status_code}，重试 ({attempt + 1}/{self.max_retries})，等待 {wait_s}s"
                            )
                            await asyncio.sleep(wait_s)
                            continue
                        resp.raise_for_status()

                        chunks: list[str] = []
                        async for line in resp.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            payload_str = line[6:]
                            if payload_str == "[DONE]":
                                break
                            try:
                                chunk_data = json.loads(payload_str)
                            except json.JSONDecodeError:
                                continue
                            if not chunk_data.get("choices"):
                                continue
                            token = chunk_data["choices"][0].get("delta", {}).get("content", "")
                            if token:
                                chunks.append(token)
                                on_token(token)

                        raw = "".join(chunks)
                        data = self._parse_json(raw)
                        if data is not None:
                            return data
                        if attempt < self.max_retries:
                            sys_logger.warning(f"Stream JSON 解析失败，重试 ({attempt + 1}/{self.max_retries})")
                            await asyncio.sleep(2 ** attempt)
                            continue
                        raise ValueError("模型未返回合法 JSON")
                except httpx.HTTPStatusError as e:
                    if e.response.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                        wait_s = min(2 ** attempt, 30)
                        sys_logger.warning(
                            f"LLM stream {e.response.status_code}，重试 ({attempt + 1}/{self.max_retries})，等待 {wait_s}s"
                        )
                        await asyncio.sleep(wait_s)
                    else:
                        sys_logger.error(f"提取失败(已达重试上限): {e}")
                        return None
                except Exception as e:
                    if attempt == self.max_retries:
                        sys_logger.error(f"提取失败(已达重试上限): {e}")
                        return None
                    sys_logger.warning(f"提取重试 ({attempt + 1}/{self.max_retries}) | {e}")
                    await asyncio.sleep(2 ** attempt)
        return None

    # ---- JSON parsing ----

    @staticmethod
    def _parse_json(raw: str) -> dict | None:
        if not raw or not raw.strip():
            return None
        text = raw.strip()
        md_match = re.match(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
        if md_match:
            text = md_match.group(1).strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        brace_match = re.search(r"\{[\s\S]*\}", text)
        if brace_match:
            candidate = brace_match.group(0)
            cleaned = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError:
                pass
        sys_logger.warning(f"JSON 解析失败 (前200字): {raw[:200]}")
        return None

    # ---- EXACT QUOTE VERIFICATION ----

    @staticmethod
    def _verify_point_evidence(pe: PointEvaluation, student_text: str) -> None:
        """Verify that evidence_quote is a physical substring of the student's answer."""
        if not pe.is_hit and not pe.evidence_quote:
            pe.quote_verified = True
            return

        if pe.is_hit and not pe.evidence_quote:
            pe.quote_verified = False
            pe.verification_error = "is_hit=True 但未提供 evidence_quote"
            return

        if not pe.evidence_quote:
            pe.quote_verified = True
            return

        if pe.evidence_quote.strip() in student_text.strip():
            pe.quote_verified = True
        else:
            pe.quote_verified = False
            pe.verification_error = (
                f"evidence_quote 不在学生原文中: '{pe.evidence_quote.strip()[:80]}...'"
            )


# ============ Text Annotation (HTML Highlighting) ============


def generate_annotated_text(
    original_text: str,
    point_evaluations: list[PointEvaluation],
) -> str:
    """Build HTML-annotated text with <mark> tags for hit scoring points.

    Uses index-based interval merging to safely handle overlapping, contained,
    and adjacent quote ranges without producing malformed HTML.

    Algorithm (three phases):
      A) Locate — find start/end indices of every verified hit quote via str.find.
      B) Sort & Merge — sort by start, then merge overlapping or touching intervals
         into non-overlapping blocks, collecting all point_ids for each block.
      C) Reverse-insert — iterate merged intervals from right to left, splicing
         <mark> tags at preserved indices so earlier insertions don't invalidate
         later index offsets.

    Quotes that cannot be physically located (str.find returns -1) are logged
    as warnings and skipped — the pipeline is never aborted by a bad quote.

    Args:
        original_text: The student's full exam answer text.
        point_evaluations: PointEvaluation list from the LLM extraction result.

    Returns:
        HTML string with <mark> tags inserted at matched positions.
        If no intervals survive, returns the original text unchanged.
    """
    # ================================================================
    # Step A: Locate every verified hit quote in the original text.
    # ================================================================
    intervals: list[dict] = []  # each dict: start, end, point_ids, reasons

    for pe in point_evaluations:
        # Only highlight verified hit points with a non-empty quote
        if not pe.is_hit:
            continue
        if not pe.quote_verified:
            continue
        quote = (pe.evidence_quote or "").strip()
        if not quote:
            continue

        idx = original_text.find(quote)
        if idx == -1:
            # Model hallucination / invisible-char mismatch — log and skip.
            sys_logger.warning(
                f"generate_annotated_text: quote not found for {pe.point_id} "
                f"(前60字): '{quote[:60]}'"
            )
            continue

        intervals.append({
            "start": idx,
            "end": idx + len(quote),
            "point_ids": [pe.point_id],
            # Use reasoning snippet as tooltip context; truncate for readability.
            "reasons": [(pe.reasoning or "")[:120]],
        })

    if not intervals:
        return original_text

    # ================================================================
    # Step B: Sort by start index, then merge overlapping / touching
    #         intervals.  Touching means interval A ends exactly where
    #         interval B begins (start <= prev_end).
    # ================================================================
    intervals.sort(key=lambda iv: iv["start"])

    merged: list[dict] = []
    for iv in intervals:
        if merged and iv["start"] <= merged[-1]["end"]:
            # Overlap or adjacency detected → extend the previous block.
            prev = merged[-1]
            prev["end"] = max(prev["end"], iv["end"])
            prev["point_ids"].extend(iv["point_ids"])
            prev["reasons"].extend(iv["reasons"])
        else:
            # Disjoint — start a new block.
            merged.append(iv)

    # ================================================================
    # Step C: Insert <mark> tags from RIGHT to LEFT.
    #         Working backwards ensures that index offsets of
    #         intervals to the left stay valid after each splice.
    # ================================================================
    result = original_text
    for iv in reversed(merged):
        start, end = iv["start"], iv["end"]

        # Build the merged tooltip: one line per point_id.
        tooltip_parts: list[str] = []
        for pid, reason in zip(iv["point_ids"], iv["reasons"]):
            if reason:
                tooltip_parts.append(f"{pid}: {reason}")
            else:
                tooltip_parts.append(f"{pid}")

        title_str = _escape_html_attr(" | ".join(tooltip_parts))
        point_ids_str = ",".join(iv["point_ids"])

        # Extract the original text segment and HTML-escape it for safe
        # embedding inside the tag body.
        segment = result[start:end]
        safe_segment = _escape_html(segment)

        tag = (
            f'<mark class="hit-point" data-point-ids="{point_ids_str}" '
            f'title="得分点 {point_ids_str}\n{title_str}">{safe_segment}</mark>'
        )

        result = result[:start] + tag + result[end:]

    return result


def _escape_html(text: str) -> str:
    """Escape <, >, & for safe HTML text content."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_html_attr(text: str) -> str:
    """Escape &, \", <, > for safe HTML attribute values."""
    return (
        text.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
