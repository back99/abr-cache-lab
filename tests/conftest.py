# pytest 공통 설정: src 폴더를 import 경로에 넣고, "integration" 표시를 등록한다.
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: needs Docker (docker compose)")
