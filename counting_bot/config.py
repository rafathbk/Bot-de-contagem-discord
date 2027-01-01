import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    guild_id: int
    database: Path
    health_file: Path
    channel_id: int | None = None
    log_level: str = "INFO"

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env")
        token = os.getenv("DISCORD_TOKEN")
        if not token:
            raise ValueError("Falta DISCORD_TOKEN no ambiente")
        def snowflake(name, required=False):
            value = os.getenv(name)
            if not value and not required:
                return None
            if not value or not value.isdecimal() or int(value) <= 0:
                raise ValueError(f"{name} deve ser um ID Discord positivo")
            return int(value)
        level = os.getenv("LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL inválido")
        return cls(
            token=token,
            guild_id=snowflake("GUILD_ID", True),
            database=Path(os.getenv("DATABASE_PATH", str(ROOT / "contagem.db"))),
            health_file=Path(os.getenv("HEALTH_FILE", str(ROOT / "health.json"))),
            channel_id=snowflake("COUNTING_CHANNEL_ID"),
            log_level=level,
        )
