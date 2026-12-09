"""Central configuration, read from environment variables (or a .env file)."""

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Minimal .env loader so we don't need python-dotenv."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


@dataclass
class Settings:
    api_key: str = os.getenv("NVIDIA_API_KEY", "")
    base_url: str = os.getenv("LLM_BASE_URL", "https://integrate.api.nvidia.com/v1")
    model: str = os.getenv("LLM_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
    reasoning: bool = os.getenv("LLM_REASONING", "off").lower() == "on"
    db_path: Path = Path(os.getenv("DB_PATH", str(ROOT / "data" / "store.db")))
    kb_dir: Path = ROOT / "knowledge_base"
    # Refunds at or below this amount are auto-approved; above it a human must approve.
    auto_refund_limit: float = float(os.getenv("AUTO_REFUND_LIMIT", "50"))
    refund_window_days: int = int(os.getenv("REFUND_WINDOW_DAYS", "30"))
    max_agent_steps: int = int(os.getenv("MAX_AGENT_STEPS", "8"))
    admin_token: str = os.getenv("ADMIN_TOKEN", "admin-demo-token")
    # Public demo mode: shows the admin token on the admin sign-in page so visitors can explore it.
    public_demo: bool = os.getenv("PUBLIC_DEMO", "false").lower() == "true"
    # Cap on chat messages per day across all users (protects your API credits). 0 = unlimited.
    daily_message_limit: int = int(os.getenv("DAILY_MESSAGE_LIMIT", "0"))


settings = Settings()
