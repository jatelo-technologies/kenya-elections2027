"""Core data model (section 7 of the architecture)."""
from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    LargeBinary,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Status(str, enum.Enum):
    """Record lifecycle (section 6)."""

    RECEIVED = "RECEIVED"
    PROCESSED = "PROCESSED"
    IN_ENTRY = "IN_ENTRY"
    MATCHED = "MATCHED"
    DISPUTED = "DISPUTED"
    ADJUDICATED = "ADJUDICATED"
    VERIFIED = "VERIFIED"


class FlagType(str, enum.Enum):
    FAILED_VALIDATION = "FAILED_VALIDATION"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    ILLEGIBLE = "ILLEGIBLE"
    DUPLICATE = "DUPLICATE"
    SUPERSEDED = "SUPERSEDED"


class Role(str, enum.Enum):
    CLERK = "clerk"
    ADJUDICATOR = "adjudicator"
    QA_LEAD = "qa_lead"
    ADMIN = "admin"
    AUDITOR = "auditor"


class PollingStation(Base):
    __tablename__ = "polling_station"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    ward: Mapped[str] = mapped_column(String(120), index=True)
    constituency: Mapped[str] = mapped_column(String(120), index=True)
    county: Mapped[str] = mapped_column(String(120), index=True)
    registered_voters: Mapped[int] = mapped_column(Integer)


class Candidate(Base):
    __tablename__ = "candidate"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    race: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(200))
    party: Mapped[str] = mapped_column(String(120), default="")
    ballot_order: Mapped[int] = mapped_column(Integer)
    # the deputy who appears with the candidate on the ballot paper, and the coalition if any
    running_mate: Mapped[str | None] = mapped_column(String(200), nullable=True, default="")
    coalition: Mapped[str | None] = mapped_column(String(200), nullable=True, default="")
    __table_args__ = (UniqueConstraint("race", "ballot_order"),)


class CandidateAsset(Base):
    """Other ballot images, keyed by ballot slot and kind: 'symbol' (party symbol) or 'deputy' (running
    mate portrait). The candidate's own portrait stays in CandidatePhoto. Like portraits, these are
    cleared when the candidate list is replaced."""

    __tablename__ = "candidate_asset"
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(40), default="image/png")
    data: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CandidatePhoto(Base):
    """Portrait for a ballot slot (1 = first name on the ballot). Keyed by slot so a photo can be
    added before the gazetted candidate list is loaded. Cleared whenever the candidate list is replaced."""

    __tablename__ = "candidate_photo"
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    content_type: Mapped[str] = mapped_column(String(40), default="image/jpeg")
    data: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "user_account"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20))
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class EvidenceItem(Base):
    __tablename__ = "evidence_item"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    station_code: Mapped[str] = mapped_column(ForeignKey("polling_station.code"), index=True)
    source: Mapped[str] = mapped_column(String(40))  # portal | agent | bulk
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    phash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    storage_key: Mapped[str] = mapped_column(String(300))
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # timestamp, coarse location, etc
    quality_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    ocr_values: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ocr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    duplicate_of: Mapped[int | None] = mapped_column(Integer, nullable=True)
    __table_args__ = (UniqueConstraint("station_code", "sha256"),)


class Entry(Base):
    """One clerk's transcription of one evidence item. Never overwritten."""

    __tablename__ = "entry"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence_item.id"), index=True)
    station_code: Mapped[str] = mapped_column(ForeignKey("polling_station.code"), index=True)
    clerk_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    values: Mapped[dict] = mapped_column(JSON)
    checklist: Mapped[dict] = mapped_column(JSON, default=dict)  # signature, stamp
    kind: Mapped[str] = mapped_column(String(20), default="clerk")  # clerk | adjudication
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("evidence_id", "clerk_id", "kind"),)


class StationResult(Base):
    __tablename__ = "station_result"
    station_code: Mapped[str] = mapped_column(
        ForeignKey("polling_station.code"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(20), default=Status.RECEIVED.value, index=True)
    evidence_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verified_values: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    internally_consistent: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    station = relationship("PollingStation")


class StationResultVersion(Base):
    """Append-only history of verified values (corrections create new versions)."""

    __tablename__ = "station_result_version"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    station_code: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer)
    values: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Flag(Base):
    __tablename__ = "flag"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    station_code: Mapped[str] = mapped_column(ForeignKey("polling_station.code"), index=True)
    type: Mapped[str] = mapped_column(String(30), index=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)


class Reconciliation(Base):
    __tablename__ = "reconciliation"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    station_code: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    level: Mapped[str | None] = mapped_column(String(20), nullable=True)
    compared_with: Mapped[str] = mapped_column(String(40))
    difference: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(60))
    subject: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    at: Mapped[str] = mapped_column(String(40))  # ISO string, kept verbatim for hashing


class Snapshot(Base):
    __tablename__ = "snapshot"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    stations_included: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))


class Meta(Base):
    """Small key/value store (e.g. where the polling-station register came from)."""

    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
