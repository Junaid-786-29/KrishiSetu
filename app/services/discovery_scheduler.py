from datetime import datetime, time, timedelta, timezone, tzinfo
import logging
import os
from threading import Event, Lock, Thread
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.database import SessionLocal, init_db
from app.services.scheme_discovery_agent import run_discovery_cycle

logger = logging.getLogger("krishisetu.discovery")


def get_scheduler_config() -> dict[str, str | bool]:
    return {
        "enabled": os.getenv("KRISHISETU_DISCOVERY_SCHEDULER_ENABLED", "false").lower() == "true",
        "daily_time": os.getenv("KRISHISETU_DISCOVERY_DAILY_TIME", "06:00"),
        "timezone": os.getenv("KRISHISETU_DISCOVERY_TIMEZONE", "Asia/Kolkata"),
    }


def parse_daily_time(time_str: str) -> time:
    parts = time_str.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid KRISHISETU_DISCOVERY_DAILY_TIME format: {time_str!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    return time(hour=hour, minute=minute)


def resolve_timezone(timezone_name: str) -> tzinfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        if timezone_name == "Asia/Kolkata":
            return timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
        raise


def compute_next_run_at(
    now: datetime | None = None,
    daily_time: str = "06:00",
    timezone_name: str = "Asia/Kolkata",
) -> datetime:
    tz = resolve_timezone(timezone_name)
    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    target_t = parse_daily_time(daily_time)
    candidate = datetime.combine(current.date(), target_t, tzinfo=tz)
    if candidate <= current:
        candidate = candidate + timedelta(days=1)
    return candidate


class DailyDiscoveryScheduler:
    def __init__(self) -> None:
        self._lock = Lock()
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._running = False
        self._next_run_at: datetime | None = None

    def is_running(self) -> bool:
        with self._lock:
            return self._running and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return False
            cfg = get_scheduler_config()
            self._stop_event.clear()
            self._next_run_at = compute_next_run_at(
                daily_time=str(cfg["daily_time"]),
                timezone_name=str(cfg["timezone"]),
            )
            self._thread = Thread(
                target=self._loop,
                name="krishisetu-discovery-scheduler",
                daemon=True,
            )
            self._running = True
            self._thread.start()
            logger.info(
                "discovery.scheduler_started timezone=%s daily_time=%s next_run=%s",
                cfg["timezone"],
                cfg["daily_time"],
                self._next_run_at.isoformat(),
            )
            return True

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            self._running = False
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def status(self) -> dict[str, str | bool | None]:
        cfg = get_scheduler_config()
        return {
            "scheduler_active": self.is_running(),
            "configured_enabled": bool(cfg["enabled"]),
            "timezone": str(cfg["timezone"]),
            "daily_time": str(cfg["daily_time"]),
            "next_run_at": self._next_run_at.isoformat() if self._next_run_at else None,
        }

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = get_scheduler_config()
            next_at = compute_next_run_at(
                daily_time=str(cfg["daily_time"]),
                timezone_name=str(cfg["timezone"]),
            )
            self._next_run_at = next_at
            wait_seconds = max(1.0, (next_at - datetime.now(next_at.tzinfo)).total_seconds())
            if self._stop_event.wait(timeout=wait_seconds):
                break
            try:
                init_db()
                with SessionLocal() as db:
                    run_discovery_cycle(db, trigger_type="scheduled")
            except Exception as exc:
                logger.exception("discovery.scheduler_failure error=%s", exc)


discovery_scheduler = DailyDiscoveryScheduler()
