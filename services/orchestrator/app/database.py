from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker
from app.config import settings

if settings.RALLY_DATABASE_URL.startswith("sqlite:///"):
    db_file = settings.RALLY_DATABASE_URL.replace("sqlite:///", "")
    Path(db_file).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    settings.RALLY_DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in settings.RALLY_DATABASE_URL else {},
)


def _ensure_column(cursor, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cursor.fetchall()}
    if cols and column not in cols:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if "sqlite" in settings.RALLY_DATABASE_URL:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        try:
            _ensure_column(cursor, "ledger_events", "previous_hash", "previous_hash VARCHAR(64) DEFAULT 'GENESIS'")
            _ensure_column(cursor, "ledger_events", "entry_hash", "entry_hash VARCHAR(64)")
            _ensure_column(cursor, "approval_requests", "action_payload_json", "action_payload_json TEXT NOT NULL DEFAULT '{}'")
            _ensure_column(cursor, "approval_requests", "channel", "channel VARCHAR(64) NOT NULL DEFAULT 'out_of_band_dialog'")
            _ensure_column(cursor, "approval_requests", "expires_at", "expires_at DATETIME")
            dbapi_connection.commit()
        except Exception:
            pass
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
