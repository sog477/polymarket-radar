"""运行配置：零第三方依赖，读取环境变量与项目根目录 .env。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
DEMO_DB = DATA_DIR / "demo.db"
LIVE_DB = DATA_DIR / "finhot.db"


def load_dotenv(path: Path | None = None) -> None:
    """极简 .env 读取；不覆盖已经存在的环境变量。"""
    env_path = path or (ROOT / ".env")
    if not env_path.exists():
        return
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        return


@dataclass
class Settings:
    db_path: Path
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    request_timeout: int = 60
    live_limit: int = 80

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    @classmethod
    def from_env(cls, db_path: Path | str | None = None) -> "Settings":
        return cls(
            db_path=Path(db_path or os.getenv("FINHOT_DB") or LIVE_DB),
            llm_base_url=(os.getenv("FINHOT_LLM_BASE_URL") or "").rstrip("/"),
            llm_api_key=os.getenv("FINHOT_LLM_API_KEY") or "",
            llm_model=os.getenv("FINHOT_LLM_MODEL") or "",
            request_timeout=int(os.getenv("FINHOT_REQUEST_TIMEOUT") or "60"),
            live_limit=int(os.getenv("FINHOT_LIVE_LIMIT") or "80"),
        )

    def safe_summary(self) -> dict[str, object]:
        return {
            "db_path": str(self.db_path),
            "llm_enabled": self.llm_enabled,
            "llm_model": self.llm_model if self.llm_enabled else "",
        }
