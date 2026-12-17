import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    skill_id: str
    state_hmac_key: bytes
    state_db_path: Path
    picnic_session_path: Path
    home_assistant_url: str
    home_assistant_token: str
    picnic_config_entry_id: str
    favorites_refresh_days: int = 7

    def __post_init__(self):
        if self.favorites_refresh_days < 1:
            raise ValueError("PICNIC_FAVORITES_REFRESH_DAYS must be positive")

    @classmethod
    def from_env(cls):
        skill_id = os.environ.get("ALEXA_SKILL_ID", "").strip()
        key = os.environ.get("ALEXA_SESSION_HMAC_KEY", "").encode("utf-8")
        if not skill_id:
            raise ValueError("ALEXA_SKILL_ID is required")
        if len(key) < 32:
            raise ValueError("ALEXA_SESSION_HMAC_KEY must contain at least 32 bytes")
        home_assistant_url = os.environ.get("HOME_ASSISTANT_URL", "").strip()
        home_assistant_token = os.environ.get("HOME_ASSISTANT_TOKEN", "").strip()
        picnic_config_entry_id = os.environ.get("PICNIC_CONFIG_ENTRY_ID", "").strip()
        if not home_assistant_url or not home_assistant_token:
            raise ValueError(
                "HOME_ASSISTANT_URL and HOME_ASSISTANT_TOKEN are required"
            )
        if not picnic_config_entry_id:
            raise ValueError("PICNIC_CONFIG_ENTRY_ID is required")
        return cls(
            skill_id=skill_id,
            state_hmac_key=key,
            state_db_path=Path(os.environ.get("STATE_DB_PATH", "/data/state.sqlite3")),
            picnic_session_path=Path(
                os.environ.get("PICNIC_SESSION_FILE", "/data/picnic-session.json")
            ),
            home_assistant_url=home_assistant_url,
            home_assistant_token=home_assistant_token,
            picnic_config_entry_id=picnic_config_entry_id,
            favorites_refresh_days=int(
                os.environ.get("PICNIC_FAVORITES_REFRESH_DAYS", "7")
            ),
        )
