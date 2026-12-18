from datetime import datetime
import logging
import os
from threading import Event, Lock, Thread

from app.database import SessionLocal, init_db
from app.services.discovery_scheduler import compute_next_run_at
from app.services.notification_dispatcher import run_notification_dispatch

logger = logging.getLogger("krishisetu.notifications")


def get_notification_scheduler_config() -> dict[str, str | bool]:
    return {
        "enabled": os.getenv("KRISHISETU_NOTIF_SCHEDULER_ENABLED", "false").lower() == "true",
        "daily_time": os.getenv("KRISHISETU_NOTIF_DAILY_TIME", "09:00"),
        "timezone": os.getenv("KRISHISETU_NOTIF_TIMEZONE", "Asia/Kolkata"),
    }


class DailyNotificationScheduler:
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
            cfg = get_notification_scheduler_config()
            self._stop_event.clear()
            self._next_run_at = compute_next_run_at(
                daily_time=str(cfg["daily_time"]),
                timezone_name=str(cfg["timezone"]),
            )
            self._thread = Thread(
                target=self._loop,
                name="krishisetu-notification-scheduler",
                daemon=True,
            )
            self._running = True
            self._thread.start()
            logger.info(
                "notifications.scheduler_started timezone=%s daily_time=%s next_run=%s",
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
        cfg = get_notification_scheduler_config()
        return {
            "scheduler_active": self.is_running(),
            "configured_enabled": bool(cfg["enabled"]),
            "timezone": str(cfg["timezone"]),
            "daily_time": str(cfg["daily_time"]),
            "next_run_at": self._next_run_at.isoformat() if self._next_run_at else None,
        }

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = get_notification_scheduler_config()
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
                    run_notification_dispatch(db, trigger_type="scheduled")
            except Exception as exc:
                logger.exception("notifications.scheduler_run_failed error=%s", exc)


notification_scheduler = DailyNotificationScheduler()
