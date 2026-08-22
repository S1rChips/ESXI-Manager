"""SQLite-backed models: saved hosts, activity log."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import DateTime, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class SavedHost(Base):
    """An ESXi host the user asked us to remember on the connect screen."""

    __tablename__ = "saved_hosts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(255), index=True)
    port: Mapped[int] = mapped_column(Integer, default=443)
    username: Mapped[str] = mapped_column(String(120))
    password_enc: Mapped[str] = mapped_column(Text, default="")
    save_password: Mapped[int] = mapped_column(Integer, default=0)
    last_used: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)

    @property
    def display_name(self) -> str:
        return self.label or f"{self.username}@{self.address}"


class ActivityLog(Base):
    """Everything this app changed on a host, so actions stay auditable."""

    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, index=True)
    host: Mapped[str] = mapped_column(String(255), default="")
    actor: Mapped[str] = mapped_column(String(120), default="")
    action: Mapped[str] = mapped_column(String(120), default="")
    target: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="ok")
    detail: Mapped[str] = mapped_column(Text, default="")


engine = create_engine(
    settings.db_url, connect_args={"check_same_thread": False}, future=True
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)


def log_activity(
    host: str, actor: str, action: str, target: str = "", status: str = "ok", detail: str = ""
) -> None:
    with SessionLocal() as db:
        db.add(
            ActivityLog(
                host=host,
                actor=actor,
                action=action,
                target=target,
                status=status,
                detail=detail[:2000],
            )
        )
        db.commit()
