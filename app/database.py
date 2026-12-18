from collections.abc import Generator
import os
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.env_loader import load_project_env

load_project_env()

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "krishisetu.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DEFAULT_DB_PATH}")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, echo=False)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass

def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _ensure_additive_columns() -> None:
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "schemes" in table_names:
        existing_cols = {col["name"] for col in inspector.get_columns("schemes")}
        with engine.begin() as conn:
            if "effective_from" not in existing_cols:
                conn.execute(text("ALTER TABLE schemes ADD COLUMN effective_from DATETIME"))
            if "effective_until" not in existing_cols:
                conn.execute(text("ALTER TABLE schemes ADD COLUMN effective_until DATETIME"))
    if "notification_events" in table_names:
        notif_cols = {col["name"] for col in inspector.get_columns("notification_events")}
        with engine.begin() as conn:
            if "retry_count" not in notif_cols:
                conn.execute(
                    text("ALTER TABLE notification_events ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
                )
            if "next_retry_at" not in notif_cols:
                conn.execute(text("ALTER TABLE notification_events ADD COLUMN next_retry_at DATETIME"))
            if "last_error" not in notif_cols:
                conn.execute(
                    text("ALTER TABLE notification_events ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
                )
            if "dispatched_at" not in notif_cols:
                conn.execute(text("ALTER TABLE notification_events ADD COLUMN dispatched_at DATETIME"))
    if "farmers" in table_names:
        farmer_cols = {col["name"] for col in inspector.get_columns("farmers")}
        with engine.begin() as conn:
            if "email" not in farmer_cols:
                conn.execute(text("ALTER TABLE farmers ADD COLUMN email VARCHAR(160)"))
            if "kdca_id" not in farmer_cols:
                conn.execute(text("ALTER TABLE farmers ADD COLUMN kdca_id VARCHAR(64)"))
            if "last_dataset_sync_at" not in farmer_cols:
                conn.execute(text("ALTER TABLE farmers ADD COLUMN last_dataset_sync_at DATETIME"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_farmers_email ON farmers (email)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_farmers_fruits_id_number "
                    "ON farmers (fruits_id_number)"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_farmers_kdca_id ON farmers (kdca_id)")
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_farmers_fruits_id_number "
                    "ON farmers (fruits_id_number) WHERE fruits_id_number IS NOT NULL"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_farmers_kdca_id "
                    "ON farmers (kdca_id) WHERE kdca_id IS NOT NULL"
                )
            )


def init_db() -> None:
    import app.models

    if DATABASE_URL.startswith("sqlite:///"):
        db_file = Path(DATABASE_URL.removeprefix("sqlite:///"))
        db_file.parent.mkdir(parents=True, exist_ok=True)

    Base.metadata.create_all(bind=engine)
    _ensure_additive_columns()
