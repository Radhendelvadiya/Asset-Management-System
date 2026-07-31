from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Role(str, enum.Enum):
    admin = "admin"  # Developer / super-admin across companies
    company = "company"  # company-level admin (creates owners/managers/users)
    owner = "owner"
    manager = "manager"
    user = "user"


class TicketType(str, enum.Enum):
    software_issue = "software_issue"
    hardware_issue = "hardware_issue"
    repair_request = "repair_request"


class TicketPriority(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class TicketStatus(str, enum.Enum):
    open = "open"
    in_progress = "in_progress"
    resolved = "resolved"
    closed = "closed"


class AssetRequestStatus(str, enum.Enum):
    pending_manager = "pending_manager"
    pending_owner = "pending_owner"
    pending_company_admin = "pending_company_admin"
    assigned = "assigned"
    approved = "approved"
    rejected = "rejected"


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    users: Mapped[list["User"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    assets: Mapped[list["Asset"]] = relationship(back_populates="company", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("company_id", "email", name="uq_user_company_email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), nullable=True)

    email: Mapped[str] = mapped_column(String(320), index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[Role] = mapped_column(Enum(Role), index=True)
    password_hash: Mapped[str] = mapped_column(String(255))

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    company: Mapped[Company | None] = relationship(back_populates="users")


class AssetStatus(str, enum.Enum):
    active = "active"
    retired = "retired"
    lost = "lost"


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("company_id", "asset_tag", name="uq_asset_company_tag"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    assigned_to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    asset_tag: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    category: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    serial_number: Mapped[str] = mapped_column(String(120), default="")
    location: Mapped[str] = mapped_column(String(200), default="")

    status: Mapped[AssetStatus] = mapped_column(Enum(AssetStatus), default=AssetStatus.active)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    company: Mapped[Company] = relationship(back_populates="assets")
    movements: Mapped[list["Movement"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    repairs: Mapped[list["AssetRepairLog"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    assigned_to: Mapped["User | None"] = relationship("User", foreign_keys=[assigned_to_user_id])


class MovementType(str, enum.Enum):
    incoming = "incoming"
    outgoing = "outgoing"


class Movement(Base):
    __tablename__ = "movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)

    movement_type: Mapped[MovementType] = mapped_column(Enum(MovementType), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    reference: Mapped[str] = mapped_column(String(120), default="")  # PO, ticket id, etc.
    note: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    asset: Mapped[Asset] = relationship(back_populates="movements")


class RepairStatus(str, enum.Enum):
    reported = "reported"
    in_repair = "in_repair"
    repaired = "repaired"
    scrapped = "scrapped"


class AssetRepairLog(Base):
    __tablename__ = "asset_repair_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)

    status: Mapped[RepairStatus] = mapped_column(Enum(RepairStatus), default=RepairStatus.reported, index=True)
    vendor: Mapped[str] = mapped_column(String(200), default="")
    issue: Mapped[str] = mapped_column(Text, default="")
    resolution: Mapped[str] = mapped_column(Text, default="")
    cost: Mapped[str] = mapped_column(String(40), default="")  # keep string for currency flexibility

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    asset: Mapped[Asset] = relationship(back_populates="repairs")


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    assigned_to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    ticket_type: Mapped[TicketType] = mapped_column(Enum(TicketType), default=TicketType.software_issue, index=True)
    priority: Mapped[TicketPriority] = mapped_column(Enum(TicketPriority), default=TicketPriority.medium, index=True)
    status: Mapped[TicketStatus] = mapped_column(Enum(TicketStatus), default=TicketStatus.open, index=True)
    
    title: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    resolution_notes: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    asset: Mapped[Asset | None] = relationship("Asset")
    created_by: Mapped[User] = relationship("User", foreign_keys=[created_by_user_id])
    assigned_to: Mapped[User | None] = relationship("User", foreign_keys=[assigned_to_user_id])


class AssetRequest(Base):
    __tablename__ = "asset_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), nullable=True)

    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[AssetRequestStatus] = mapped_column(Enum(AssetRequestStatus), default=AssetRequestStatus.pending_manager, index=True)

    manager_approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    manager_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    manager_notes: Mapped[str] = mapped_column(Text, default="")

    owner_approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    owner_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    owner_notes: Mapped[str] = mapped_column(Text, default="")

    company_admin_approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    company_admin_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    company_admin_notes: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    asset: Mapped[Asset | None] = relationship("Asset", foreign_keys=[asset_id])
    manager_approved_by: Mapped[User | None] = relationship("User", foreign_keys=[manager_approved_by_id])
    owner_approved_by: Mapped[User | None] = relationship("User", foreign_keys=[owner_approved_by_id])
    company_admin_approved_by: Mapped[User | None] = relationship("User", foreign_keys=[company_admin_approved_by_id])

