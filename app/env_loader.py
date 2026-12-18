from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE_PATH = PROJECT_ROOT / ".env"


def load_project_env() -> bool:
    return load_dotenv(dotenv_path=ENV_FILE_PATH, override=False)
