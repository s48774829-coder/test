import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from jarvis.config import Settings
from jarvis.memory import MemoryStore


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings(
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secrets_dir=tmp_path / "secrets",
        google_enabled=False,
        user_name="테스터",
        timezone="Asia/Seoul",
    )
    s.ensure_dirs()
    return s


@pytest.fixture
def memory(settings) -> MemoryStore:
    m = MemoryStore(settings.db_path)
    yield m
    m.close()
