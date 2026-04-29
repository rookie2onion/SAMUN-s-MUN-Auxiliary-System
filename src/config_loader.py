"""Unified configuration loader for the MUN grading system.

All settings are centralized in config/settings.json.
Environment variables loaded from config/.env.

Usage:
    from config_loader import get_config
    cfg = get_config()
    model = cfg.llm_model       # "qwen3.5-plus"
    api_key = cfg.api_key       # loaded from config/.env
    score = cfg.scoring_base    # 75.0
"""

import json
import os

_CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config")


def _load_dotenv() -> None:
    """Load config/.env into os.environ."""
    env_path = os.path.join(_CONFIG_DIR, ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except (OSError, PermissionError):
        pass


def _resolve_path(path: str) -> str:
    """Resolve a path relative to config/ or project root."""
    if os.path.isabs(path):
        return path
    resolved = os.path.join(_CONFIG_DIR, os.path.basename(path))
    if os.path.isfile(resolved):
        return resolved
    alt = os.path.join(os.path.dirname(_CONFIG_DIR), path)
    if os.path.isfile(alt):
        return alt
    return resolved


def _load_json(path: str) -> dict:
    """Load a JSON file, returning {} if not found."""
    resolved = _resolve_path(path)
    try:
        with open(resolved, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


_load_dotenv()


class AppConfig:
    """Singleton config loaded from config/settings.json."""

    _instance: "AppConfig | None" = None

    def __init__(self):
        self._settings = _load_json("settings.json")

    @classmethod
    def get(cls) -> "AppConfig":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def reload(self) -> None:
        self._settings = _load_json("settings.json")

    def _s(self, *keys: str, default=None):
        """Walk nested dict by keys, returning default if missing."""
        node = self._settings
        for k in keys:
            if not isinstance(node, dict):
                return default
            node = node.get(k)
            if node is None:
                return default
        return node

    # -- API --
    @property
    def api_base_url(self) -> str:
        return self._s("api", "base_url", default="https://dashscope.aliyuncs.com/compatible-mode/v1")

    @property
    def api_key_env(self) -> str:
        return self._s("api", "api_key_env", default="DASHSCOPE_API_KEY")

    @property
    def api_key(self) -> str:
        return os.getenv(self.api_key_env, "")

    @property
    def api_concurrency_limit(self) -> int:
        return self._s("api", "concurrency_limit", default=5)

    @property
    def api_max_retries(self) -> int:
        return self._s("api", "max_retries", default=3)

    @property
    def api_request_timeout(self) -> int:
        return self._s("api", "request_timeout_sec", default=120)

    # -- Models --
    @property
    def llm_model(self) -> str:
        return self._s("models", "llm", default="qwen3.5-plus")

    @property
    def embedding_model(self) -> str:
        return self._s("models", "embedding", default="text-embedding-v4")

    # -- Server --
    @property
    def server_host(self) -> str:
        return self._s("server", "host", default="127.0.0.1")

    @property
    def server_port(self) -> int:
        return self._s("server", "port", default=8000)

    @property
    def server_title(self) -> str:
        return self._s("server", "title", default="MUN AI Grader & Allocator API")

    @property
    def server_version(self) -> str:
        return self._s("server", "version", default="3.1.0")

    @property
    def max_upload_size(self) -> int:
        return self._s("server", "max_upload_size_mb", default=100) * 1024 * 1024

    # -- Batch --
    @property
    def papers_dir(self) -> str:
        return self._s("batch", "default_papers_dir", default="data/inputs")

    @property
    def output_dir(self) -> str:
        return self._s("batch", "default_output_dir", default="outputs/batch_results")

    @property
    def output_file(self) -> str:
        return self._s("batch", "default_output_file", default="outputs/batch_results/batch_results.json")

    @property
    def batch_max_workers(self) -> int:
        return self._s("batch", "max_workers", default=8)

    @property
    def preference_keys(self) -> list[str]:
        return self._s("batch", "preference_keys", default=["第一志愿", "第二志愿", "第三志愿"])

    @property
    def fallback_country(self) -> str:
        return self._s("batch", "fallback_country", default="UNKNOWN")

    @property
    def default_seat_count(self) -> int:
        return self._s("batch", "default_seat_count", default=2)

    @property
    def default_question_id(self) -> str:
        return self._s("batch", "default_question_id", default="Q1")

    # -- Paths --
    @property
    def structured_answers_path(self) -> str:
        return _resolve_path(self._s("paths", "structured_answers", default="config/structured_answers.json"))

    @property
    def legacy_answers_md_path(self) -> str:
        return _resolve_path(self._s("paths", "legacy_answers_md", default="src/legacy/标准答案.md"))

    @property
    def seats_path(self) -> str:
        return _resolve_path(self._s("paths", "seats", default="config/seats.json"))

    @property
    def seat_aliases_path(self) -> str:
        return _resolve_path(self._s("paths", "seat_aliases", default="config/seat_aliases.json"))

    # -- Scoring --
    @property
    def scoring_floor(self) -> float:
        return self._s("scoring", "score_floor", default=45.0)

    @property
    def scoring_ceiling(self) -> float:
        return self._s("scoring", "score_ceiling", default=98.0)

    @property
    def discourse_weight(self) -> float:
        return self._s("scoring", "discourse_weight", default=0.15)

    # -- Extraction --
    @property
    def extraction_temperature(self) -> float:
        return self._s("scoring", "extraction", "temperature", default=0.1)

    @property
    def extraction_seed(self) -> int:
        return self._s("scoring", "extraction", "seed", default=42)

    @property
    def extraction_max_retries(self) -> int:
        return self._s("scoring", "extraction", "max_retries", default=2)

    # -- Feedback --
    @property
    def feedback_llm_temperature(self) -> float:
        return self._s("scoring", "feedback", "llm_temperature", default=0.3)

    @property
    def feedback_max_tokens(self) -> int:
        return self._s("scoring", "feedback", "max_tokens", default=150)

    @property
    def feedback_max_chars(self) -> int:
        return self._s("scoring", "feedback", "max_chars", default=80)

    # -- Allocation --
    @property
    def grade_rank(self) -> dict[str, int]:
        return self._s("allocation", "grade_rank", default={
            "初一": 1, "初二": 2, "初三": 3,
            "高一": 4, "高二": 5, "高三": 6,
            "大一": 7, "大二": 8, "大三": 9, "大四": 10,
        })

    @property
    def mixed_gender_grade_threshold(self) -> int:
        return self._s("allocation", "mixed_gender_grade_threshold", default=4)

    @property
    def default_grade_rank(self) -> int:
        return self._s("allocation", "default_grade_rank", default=3)

    @property
    def resolve_seat_name_threshold(self) -> float:
        return self._s("allocation", "resolve_seat_name_threshold", default=0.7)

    # -- Submission --
    @property
    def submission_max_bytes(self) -> int:
        return self._s("submission", "max_bytes", default=5 * 1024 * 1024)

    @property
    def reviewer_mapping(self) -> dict[str, str]:
        return self._s("submission", "reviewer_mapping", default={"Q1": "default_reviewer"})

    # -- Auth --
    @property
    def jwt_secret(self) -> str:
        return os.getenv("JWT_SECRET", "dev-secret-change-me")

    @property
    def jwt_algorithm(self) -> str:
        return self._s("auth", "jwt_algorithm", default="HS256")

    @property
    def jwt_expire_minutes(self) -> int:
        return self._s("auth", "jwt_expire_minutes", default=480)

    @property
    def default_admin_user(self) -> str:
        return self._s("auth", "default_admin_user", default="admin")

    @property
    def default_admin_password(self) -> str:
        return self._s("auth", "default_admin_password", default="admin123")

    # -- Cache --
    @property
    def cache_similarity_threshold(self) -> float:
        return self._s("cache", "similarity_threshold", default=0.96)

    @property
    def faiss_index_path(self) -> str:
        return self._s("cache", "faiss_index_path", default="data/cache/faiss.index")

    @property
    def cache_entries_path(self) -> str:
        return self._s("cache", "entries_path", default="data/cache/entries.json")

    # -- Convenience loaders --
    def load_structured_answers(self) -> list[dict]:
        return _load_json(self.structured_answers_path).get("answers", [])

    def load_seats(self) -> dict[str, int]:
        return _load_json(self.seats_path)

    def load_seat_aliases(self) -> dict[str, str]:
        return _load_json(self.seat_aliases_path)


def get_config() -> AppConfig:
    return AppConfig.get()
