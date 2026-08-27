"""Google OAuth (Gmail + Calendar).

최초 1회 `jarvis auth-google` 로 브라우저 인증을 하면 refresh token 이
secrets/google_token.json 에 저장되고, 이후로는 자동 갱신됩니다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar",
]


class GoogleNotConfigured(RuntimeError):
    pass


class GoogleClient:
    """Gmail / Calendar 서비스 핸들을 지연 생성해 들고 있는 래퍼."""

    def __init__(self, client_secret_file: Path, token_file: Path):
        self.client_secret_file = Path(client_secret_file)
        self.token_file = Path(token_file)
        self._creds: Any = None
        self._gmail: Any = None
        self._calendar: Any = None

    # ------------------------------------------------------------------ auth

    def credentials(self) -> Any:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if self._creds and self._creds.valid:
            return self._creds

        creds = None
        if self.token_file.exists():
            creds = Credentials.from_authorized_user_info(
                json.loads(self.token_file.read_text(encoding="utf-8")), SCOPES
            )
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self._save(creds)
        if not creds or not creds.valid:
            raise GoogleNotConfigured(
                "Google 인증이 안 되어 있습니다. 터미널에서 `jarvis auth-google` 을 먼저 실행하세요."
            )
        self._creds = creds
        return creds

    def authorize_interactive(self) -> None:
        """브라우저를 띄워 최초 인증을 수행합니다."""
        from google_auth_oauthlib.flow import InstalledAppFlow

        if not self.client_secret_file.exists():
            raise GoogleNotConfigured(
                f"OAuth 클라이언트 파일이 없습니다: {self.client_secret_file}\n"
                "Google Cloud Console → API 및 서비스 → 사용자 인증 정보에서 "
                "'데스크톱 앱' OAuth 클라이언트를 만들고 JSON 을 이 경로에 저장하세요."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(self.client_secret_file), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
        self._save(creds)
        self._creds = creds

    def _save(self, creds: Any) -> None:
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass

    @property
    def available(self) -> bool:
        return self.token_file.exists()

    # -------------------------------------------------------------- services

    def gmail(self) -> Any:
        if self._gmail is None:
            from googleapiclient.discovery import build

            self._gmail = build("gmail", "v1", credentials=self.credentials(), cache_discovery=False)
        return self._gmail

    def calendar(self) -> Any:
        if self._calendar is None:
            from googleapiclient.discovery import build

            self._calendar = build(
                "calendar", "v3", credentials=self.credentials(), cache_discovery=False
            )
        return self._calendar
