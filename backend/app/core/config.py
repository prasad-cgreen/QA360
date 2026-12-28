"""Application settings, loaded from environment variables / .env (never from code)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR.parent / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- application -------------------------------------------------------
    app_env: Literal["development", "production", "test"] = "development"
    app_secret_key: SecretStr = Field(..., min_length=32)  # HMAC key for refs, audit hashes
    enable_docs: bool = True
    log_level: str = "INFO"
    log_json: bool = False
    allowed_origins: list[str] = []  # SPA is served same-origin behind nginx; keep empty in prod
    trusted_proxy_count: int = 0  # number of reverse proxies in front (for X-Forwarded-For)

    # --- data source ---------------------------------------------------------
    data_source: Literal["mock", "mysql"] = "mock"
    schema_mapping_path: Path = BACKEND_DIR / "config" / "schema_mapping.yaml"

    # --- business database (read-only) ---------------------------------------
    db_host: str = "192.168.60.53"  # as seen from the SSH bastion
    db_port: int = 46898
    db_name: str = "cgreeninternalworkdb"
    db_user: str = "cgreeninternalworkdbuser"
    db_password: SecretStr | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout_s: int = 10
    db_connect_timeout_s: int = 10
    db_read_timeout_s: int = 30
    db_statement_timeout_ms: int = 15000  # MySQL max_execution_time for SELECTs
    db_ssl_ca: Path | None = None

    # --- SSH tunnel ------------------------------------------------------------
    ssh_enabled: bool = True
    ssh_host: str = "115.84.171.60"
    ssh_port: int = 10210
    ssh_user: str = "cgreenclientworkuser"
    ssh_private_key_path: Path | None = None
    ssh_private_key_passphrase: SecretStr | None = None
    ssh_password: SecretStr | None = None
    ssh_known_hosts_path: Path | None = None  # REQUIRED when ssh_enabled; host key is verified
    ssh_keepalive_s: int = 30
    ssh_connect_timeout_s: int = 15

    # --- app (audit/users/sessions) database — never the business DB ---------
    app_db_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'app.db').as_posix()}"
    # When set, the app's own tables (c360_users, c360_sessions, c360_audit_log) live in this database
    # on the SAME MySQL server as the business DB (same host/port/account, own SSH tunnel), and
    # APP_DB_URL is ignored. The business DB stays read-only; this one is written to.
    app_db_mysql_database: str | None = None
    # Optional: put the app tables on a DIFFERENT MySQL server/account than the business DB (e.g. when the
    # business host is a read-only replica). Each unset value falls back to the matching DB_* setting.
    app_db_mysql_host: str | None = None
    app_db_mysql_port: int | None = None
    app_db_mysql_user: str | None = None
    app_db_mysql_password: SecretStr | None = None

    # --- call details --------------------------------------------------------
    # True: only calls with cdr_outcomes.call_status = "Answered" give recordings to review / audit.
    # False (current default): every call status is included.
    calls_answered_only: bool = False

    # --- sessions ------------------------------------------------------------
    session_cookie_name: str = "c360_session"
    # Super Admin portal session: its own cookie, sent only to /api/superadmin/*
    superadmin_cookie_name: str = "c360_admin_session"
    session_cookie_secure: bool = True
    # Inactivity does NOT end a session (0 = off). Set > 0 to re-enable an idle timeout (recorded as idle_timeout).
    session_idle_minutes: int = Field(default=0, ge=0)
    session_sweep_seconds: int = 120  # how often expired sessions are closed and recorded in the background
    session_absolute_hours: int = Field(default=8, ge=1)  # every session ends this long after its sign-in, whatever the activity
    ref_ttl_minutes: int = 120

    # --- external authentication (Customer360 users table) ---------------------
    # When true, the MAIN app login authenticates auditors against the Customer360 users table
    # (the read-only business DB, e.g. appcgreennewdb.users) by employee code + bcrypt password, instead of
    # local c360_users passwords. On first successful sign-in a local c360_users mirror row is created
    # to own the auditor's sessions and audits. The Super Admin portal ALWAYS uses local accounts.
    # Requires the read-only business connection (DATA_SOURCE=mysql); with DATA_SOURCE=mock it is
    # ignored and local login is used (so tests and offline dev are unaffected).
    external_auth_enabled: bool = True
    external_auth_user_types: list[str] = ["quality_analyst"]  # which users.user_type may sign in
    external_auth_role: str = "qa_auditor"  # QA360 role granted to externally-authenticated auditors
    # Employee codes (comma-separated, e.g. "EMP0001") of the QA head(s). They sign in with the same login and
    # get the `qa_admin` role: everything a QA auditor can do, plus the QA Admin panel (/admin) with every
    # auditor's audits. Empty = nobody has the panel. Checked again on every admin request.
    qa_admin_employee_codes: str = ""

    # --- abuse protection ------------------------------------------------------
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    rate_search_per_minute: int = 20
    rate_view_per_minute: int = 120
    quota_search_per_day: int = 300
    quota_views_per_day: int = 3000
    max_search_results: int = 25
    max_page_size: int = 50

    # --- phone normalization -----------------------------------------------------
    phone_country_code: str = "91"
    phone_national_length: int = 10
    loan_number_pattern: str = r"^[A-Za-z0-9][A-Za-z0-9\-/]{4,39}$"

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        # A relative SSH_KNOWN_HOSTS_PATH (e.g. secrets/known_hosts) is relative to the project folder, so it keeps
        # working wherever the project lives (the folder was renamed customer360 -> QA360 on 2026-12-05).
        if self.ssh_known_hosts_path and not self.ssh_known_hosts_path.is_absolute():
            self.ssh_known_hosts_path = (BACKEND_DIR.parent / self.ssh_known_hosts_path).resolve()
        # Same for SSH_PRIVATE_KEY_PATH (e.g. secrets/ssh_key), so the project folder can be moved or copied to
        # another machine with its key and still work.
        if self.ssh_private_key_path and not self.ssh_private_key_path.is_absolute():
            self.ssh_private_key_path = (BACKEND_DIR.parent / self.ssh_private_key_path).resolve()
        if self.data_source == "mysql":
            if self.db_password is None:
                raise ValueError("DB_PASSWORD is required when DATA_SOURCE=mysql")
            if self.ssh_enabled:
                if not (self.ssh_private_key_path or self.ssh_password):
                    raise ValueError("Set SSH_PRIVATE_KEY_PATH or SSH_PASSWORD when SSH_ENABLED=true")
                if not self.ssh_known_hosts_path:
                    raise ValueError(
                        "SSH_KNOWN_HOSTS_PATH is required: the SSH host key must be verified "
                        "(see docs/SETUP.md, 'Pin the SSH host key')"
                    )
        if self.app_env == "production":
            if not self.session_cookie_secure:
                raise ValueError("SESSION_COOKIE_SECURE must be true in production")
            if self.enable_docs:
                # Allowed, but warn loudly at startup (see main.py)
                pass
        return self

    @property
    def qa_admin_codes(self) -> frozenset[str]:
        """The QA admins' employee codes, lower-cased (the form usernames take in c360_users)."""
        return frozenset(c.strip().lower() for c in self.qa_admin_employee_codes.split(",") if c.strip())

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
