from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.env_loader import load_project_env

load_project_env()

from app.database import SessionLocal, init_db
from app.services.scheme_discovery_agent import run_discovery_cycle


def main() -> None:
    init_db()
    with SessionLocal() as db:
        run = run_discovery_cycle(db, trigger_type="manual")
    print(
        f"Discovery run #{run.id} finished: status={run.status}, "
        f"sources_checked={run.sources_checked}, sources_failed={run.sources_failed}, "
        f"created={run.candidates_created}, updated={run.candidates_updated}, "
        f"duplicates={run.duplicates_skipped}"
    )


if __name__ == "__main__":
    main()
