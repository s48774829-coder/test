"""환경설정. 모든 값은 .env 또는 환경변수에서 읽습니다."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Claude ---
    # ANTHROPIC_API_KEY 는 SDK 가 환경변수에서 직접 읽으므로 여기서 다루지 않습니다.
    model: str = "claude-opus-5"
    effort: str = Field(default="high", description="low|medium|high|xhigh|max")
    max_tokens: int = 32000
    # 안전 분류기가 요청을 거절했을 때 서버측에서 자동 폴백시킬지 여부
    enable_server_fallback: bool = True
    # 대화가 이 토큰 수를 넘으면 오래된 절반을 요약해 압축합니다.
    compact_threshold_tokens: int = 120_000

    # --- 저장소 ---
    data_dir: Path = ROOT / "data"
    workspace_dir: Path = ROOT / "workspace"  # 비서가 읽고 쓸 수 있는 파일 루트
    secrets_dir: Path = ROOT / "secrets"

    # --- 사용자 프로필 ---
    user_name: str = "사용자"
    user_email: str = ""
    timezone: str = "Asia/Seoul"
    language: str = "한국어"

    # --- 웹 서버 ---
    host: str = "127.0.0.1"
    port: int = 8787
    # 폰에서 접속하려면 반드시 설정하세요. 비어 있으면 로컬 전용으로 동작합니다.
    access_token: str = ""

    # --- Google 연동 ---
    google_client_secret_file: Path = ROOT / "secrets" / "google_client_secret.json"
    google_token_file: Path = ROOT / "secrets" / "google_token.json"
    google_enabled: bool = True

    # --- 스케줄 ---
    scheduler_enabled: bool = True
    morning_brief_cron: str = "0 7 * * *"  # 매일 07:00
    inbox_triage_cron: str = "0 9,13,18 * * 1-5"  # 평일 09/13/18시

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jarvis.db"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.workspace_dir, self.secrets_dir):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s
