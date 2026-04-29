"""Phase 0: Rubric Compiler.

Translates a teacher's natural-language rubric into structured scoring points
for the downstream pipeline.

v3.1 refactor: universal scoring-point model — no question_type, Toulmin, or Z3.
"""

import asyncio
import json
import re
from typing import Optional

import httpx

from config_loader import get_config
from logger import sys_logger
from schemas import CompiledRubric, ScoringPoint
from http_client import get_client, get_semaphore

COMPILER_SYSTEM_PROMPT = (
    "你是一位专门服务于模拟联合国（MUN）学术委员会的 AI 架构师。你的任务是将学术指导（教师）输入的自然语言评分要求，"
    "解析并「编译」为结构化的「得分点（Scoring Points）」集合。\n\n"
    "### 编译纪律：\n"
    "1. **细粒度拆解**：如果教师的一句话包含多个采分逻辑"
    "（例如：「提到经济制裁给10分，如果进一步指出了制裁对平民的影响再给10分」），"
    "必须将其拆分为两个独立的 ScoringPoint。\n"
    "2. **证据要求明确化**：针对每个得分点，提炼出 evidence_requirement（证据要求）。"
    "告诉下游的阅卷 AI，在学生的试卷中看到什么样的表述才能给分。\n"
    "3. **绝对忠实设定（防止时代误植）**：必须严格保留教师输入中的所有专有名词、历史称谓和政治实体名称，"
    "绝不允许使用大模型自身的知识去「纠正」或「现代化」。"
    "例如，在处理1954年的历史背景试题时，若教师输入「北越」或「南越」，"
    "你的输出必须严格照原样保留，绝不可将其替换为当代的「越南」或其他称谓。\n"
    "4. **分数校验**：如果教师没有明确分配分数，请根据总分（默认100分）合理分配各得分点以及论述分（discourse_score）的权重。\n"
)

COMPILER_USER_PROMPT_TEMPLATE = (
    "### 教师输入的评分标准要求：\n"
    "<teacher_input>\n"
    "{raw_teacher_input}\n"
    "</teacher_input>\n\n"
    "### 设定总分：\n"
    "{max_total_score} (默认 100)\n\n"
    "### 任务指令：\n"
    "请仔细阅读上述要求，并输出以下 JSON 结构。"
    "确保所有得分点的 max_score 与 discourse_weight（整体论述水平权重）之和等于设定总分。\n\n"
    "输出 JSON 格式要求：\n"
    "{{\n"
    '  "scoring_points": [\n'
    '    {{\n'
    '      "id": "P1",\n'
    '      "point_description": "得分点的核心主旨（精炼的一句话）",\n'
    '      "max_score": 15,\n'
    '      "evidence_requirement": "具体的采分标准。例如：必须明确提到XXX，或者表达了与XXX相似的立场"\n'
    '    }}\n'
    '  ],\n'
    '  "discourse_weight": 20,\n'
    '  "compiler_notes": "编译日志：简要说明分数是如何分配的，或者对教师输入的隐含条件做了何种解析。"\n'
    "}}\n"
)

RUBRIC_JSON_SCHEMA = {"type": "json_object"}

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 504})


class RubricCompiler:
    """Compiles natural-language rubric into structured scoring points via LLM."""

    def __init__(self, max_retries: int | None = None):
        cfg = get_config()
        self.model = cfg.llm_model
        self.max_retries = max_retries if max_retries is not None else cfg.api_max_retries
        self._http = get_client()
        self._sem = get_semaphore()

    async def compile(
        self,
        teacher_input: str,
        question_id: str = "Q1",
        max_total_score: int = 100,
    ) -> CompiledRubric | None:
        """Compile teacher's natural language input into a CompiledRubric."""
        user_message = COMPILER_USER_PROMPT_TEMPLATE.format(
            raw_teacher_input=teacher_input,
            max_total_score=max_total_score,
        )

        raw_json = await self._call_llm(user_message)
        if raw_json is None:
            return None

        return self._build_rubric(raw_json, teacher_input, question_id)

    async def compile_streaming(
        self,
        teacher_input: str,
        question_id: str = "Q1",
        max_total_score: int = 100,
        on_token: callable | None = None,
    ) -> CompiledRubric | None:
        """Streaming variant -- pushes tokens via on_token callback."""
        user_message = COMPILER_USER_PROMPT_TEMPLATE.format(
            raw_teacher_input=teacher_input,
            max_total_score=max_total_score,
        )

        raw_json = await self._call_llm_streaming(user_message, on_token)
        if raw_json is None:
            return None

        return self._build_rubric(raw_json, teacher_input, question_id)

    async def _call_llm(self, user_message: str) -> dict | None:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": COMPILER_SYSTEM_PROMPT},
                {"role": "user", "content": user_message},
            ],
            "response_format": RUBRIC_JSON_SCHEMA,
            "temperature": 0.1,
            "seed": 42,
        }

        async with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await self._http.post("/chat/completions", json=payload)
                    if resp.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                        await asyncio.sleep(min(2 ** attempt, 30))
                        continue
                    resp.raise_for_status()
                    raw = resp.json()["choices"][0]["message"]["content"] or ""
                    data = self._parse_json(raw)
                    if data is not None:
                        return data
                    if attempt < self.max_retries:
                        sys_logger.warning(f"Rubric JSON 解析失败，重试 ({attempt + 1}/{self.max_retries})")
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise ValueError("模型未返回合法 JSON")
                except httpx.HTTPStatusError as e:
                    if e.response.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                        await asyncio.sleep(min(2 ** attempt, 30))
                    else:
                        sys_logger.error(f"Rubric 编译失败(已达重试上限): {e}")
                        return None
                except Exception as e:
                    if attempt == self.max_retries:
                        sys_logger.error(f"Rubric 编译失败(已达重试上限): {e}")
                        return None
                    sys_logger.warning(f"Rubric 编译重试 ({attempt + 1}/{self.max_retries}) | 错误: {e}")
                    await asyncio.sleep(2 ** attempt)
        return None

    async def _call_llm_streaming(
        self,
        user_message: str,
        on_token: callable | None = None,
    ) -> dict | None:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": COMPILER_SYSTEM_PROMPT},
                {"role": "user", "content": user_message},
            ],
            "response_format": RUBRIC_JSON_SCHEMA,
            "temperature": 0.1,
            "seed": 42,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        async with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    async with self._http.stream("POST", "/chat/completions", json=payload) as resp:
                        if resp.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                            await asyncio.sleep(min(2 ** attempt, 30))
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
                                if on_token:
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
                        await asyncio.sleep(min(2 ** attempt, 30))
                    else:
                        sys_logger.error(f"Rubric 编译失败(已达重试上限): {e}")
                        return None
                except Exception as e:
                    if attempt == self.max_retries:
                        sys_logger.error(f"Rubric 编译失败(已达重试上限): {e}")
                        return None
                    sys_logger.warning(f"Rubric 编译重试 ({attempt + 1}/{self.max_retries}) | 错误: {e}")
                    await asyncio.sleep(2 ** attempt)
        return None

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
        sys_logger.warning(f"Rubric JSON 解析失败 (前200字): {raw[:200]}")
        return None

    @staticmethod
    def _build_rubric(
        data: dict,
        teacher_input: str,
        question_id: str,
    ) -> CompiledRubric:
        scoring_points = [
            ScoringPoint(
                id=p.get("id", f"P{i + 1}"),
                point_description=p.get("point_description", ""),
                max_score=float(p.get("max_score", 10.0)),
                evidence_requirement=p.get("evidence_requirement", ""),
            )
            for i, p in enumerate(data.get("scoring_points", []))
        ]

        return CompiledRubric(
            question_id=question_id,
            title=data.get("title", ""),
            raw_teacher_input=teacher_input,
            scoring_points=scoring_points,
            discourse_weight=float(data.get("discourse_weight", 20.0)),
            compiler_notes=data.get("compiler_notes", ""),
            propositions=data.get("propositions", []),
        )
