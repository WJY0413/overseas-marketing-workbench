import json
import os
from dataclasses import dataclass, field, fields
from functools import lru_cache
from pathlib import Path


@dataclass(init=False, repr=False)
class Settings:
    database_url: str | None = None
    workbench_data_dir: str | None = None
    app_timezone: str = "Asia/Shanghai"
    public_base_url: str = "http://localhost:8000"
    app_environment: str = "local"
    app_instance_name: str = "本地版本"
    enable_open_tracking: bool = False
    bounce_scan_enabled: bool = False
    bounce_scan_interval_minutes: int = 15
    bounce_scan_lookback_days: int = 14
    default_imap_host: str = "imap.feishu.cn"
    default_imap_port: int = 993
    dry_run_email: bool = True
    workbench_inboxes: dict[str, dict] = field(default_factory=dict)
    workbench_books: dict[str, dict] = field(default_factory=dict)
    workbench_idle_account: str = ""
    workbench_agent_token: str = ""
    workbench_agent_write: bool = False
    default_sender_name: str = "Your Name"
    # The operational BDdb read model is SQLite. JSON remains an explicit
    # compatibility input for archived/legacy exports only.
    bd_database_sqlite_path: str | None = None
    bd_database_json_path: str | None = None
    linkedin_master_sqlite_path: str | None = None

    def __init__(self, _env_file=".env", **overrides):
        # Match constructor > environment > dotenv > defaults, case insensitive.
        # Reject ambiguous values instead of silently enabling a live transport.
        data = {}
        if _env_file and Path(_env_file).is_file():
            from dotenv import dotenv_values

            data = {
                k.lower(): v for k, v in dotenv_values(_env_file, encoding="utf-8").items() if v is not None
            }
        data.update({k.lower(): v for k, v in os.environ.items() if k.lower() in type(self).__annotations__})
        data.update(overrides)
        for spec in fields(self):
            name = spec.name
            if name in ("workbench_inboxes", "workbench_books"):
                value = data.get(name, {})
                if isinstance(value, str):
                    value = json.loads(value)
                if not isinstance(value, dict) or not all(isinstance(v, dict) for v in value.values()):
                    raise ValueError(f"Invalid mapping for {name}")
            else:
                value = data.get(name, spec.default)
                if spec.type is bool:
                    token = str(value).lower()
                    if token in {"true", "1", "t", "y", "yes", "on"}:
                        value = True
                    elif token in {"false", "0", "f", "n", "no", "off"}:
                        value = False
                    else:
                        raise ValueError(f"Invalid Boolean for {name}")
                elif spec.type is int:
                    value = int(value)
                elif value is not None and not isinstance(value, str):
                    raise ValueError(f"Expected string for {name}")
            setattr(self, name, value)

    @property
    def background_accounts(self):
        if self.workbench_idle_account:
            return (self.workbench_idle_account,)
        return getattr(self, "_native_background", ())

    @property
    def data_dir(self) -> Path:
        return Path(self.workbench_data_dir or "./data")

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        database_path = self.data_dir / "workbench.db"
        return f"sqlite:///{database_path.as_posix()}"

    @property
    def bd_database_path(self) -> Path | None:
        if self.bd_database_sqlite_path:
            return Path(self.bd_database_sqlite_path).expanduser()
        if self.bd_database_json_path:
            return Path(self.bd_database_json_path).expanduser()
        return None

    @property
    def linkedin_master_path(self) -> Path:
        if self.linkedin_master_sqlite_path:
            return Path(self.linkedin_master_sqlite_path).expanduser()
        # This is the packaged operator-owned LinkedIn master.  It is never
        # resolved to the builder's personal library.
        return self.data_dir / "linkedin_people_master.sqlite"

    @property
    def bundled_nogo_seed_library_path(self) -> Path:
        return self.data_dir / "nogo_seed_library.sqlite"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if os.environ.get("WORKBENCH_NATIVE_SETUP") == "1":
        from app.onboarding import read_state

        # Operator-managed names always win. Never rewrite .env from the assistant.
        state = read_state(settings.data_dir)
        selected = []
        for alias, account in state["accounts"].items():
            if alias not in settings.workbench_inboxes:
                settings.workbench_inboxes[alias] = account
                if alias in state.get("background", []):
                    selected.append(alias)
        settings._native_background = tuple(selected)
    return settings
