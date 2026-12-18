from pathlib import Path
import signal
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.env_loader import load_project_env

load_project_env()

from app.database import init_db
from app.services.discovery_scheduler import discovery_scheduler


def main() -> None:
    init_db()
    discovery_scheduler.start()
    print("KrishiSetu Scheme Discovery Scheduler started:", discovery_scheduler.status())

    def _shutdown(_signum, _frame) -> None:
        discovery_scheduler.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
