from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import settings
from app.accounting.services.journal_integrity import AccountingSession


if settings.WEB_MODE and not settings.DATABASE_URL.startswith("postgresql"):
    raise RuntimeError(
        "Hosted WealthOS must use PostgreSQL; local database backends are disabled in web mode."
    )


engine_options = {"echo": settings.DEBUG}
if settings.DATABASE_URL.startswith("sqlite"):
    engine_options["connect_args"] = {"check_same_thread": False}
else:
    # Hosted databases can close idle connections while the free web service
    # sleeps. Validate and recycle pooled connections before serving a request.
    engine_options["pool_pre_ping"] = True
    engine_options["pool_recycle"] = 300

engine = create_engine(settings.DATABASE_URL, **engine_options)


SessionLocal = sessionmaker(
    bind=engine,
    class_=AccountingSession,
    autoflush=False,
    autocommit=False,
)


def get_db():
    db: Session = SessionLocal()

    try:
        yield db
    finally:
        db.close()
