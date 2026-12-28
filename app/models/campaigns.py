from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin


class TalentCampaign(TenantMixin, Base):
    __tablename__ = "talent_campaigns"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    created_by: Mapped[UUID]
    approved_by: Mapped[UUID | None]
    state: Mapped[str]
    version: Mapped[int]
    revision: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CampaignRecipient(TenantMixin, Base):
    __tablename__ = "campaign_recipients"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    campaign_id: Mapped[UUID]
    version: Mapped[int]
    permission_id: Mapped[UUID | None]
    address: Mapped[str | None]
    source: Mapped[str]
    kind: Mapped[str]
    state: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
