"""قواعد مشترک مدل‌های مدیریت استعدادها."""

import pytest
from sqlalchemy import DateTime

from app.models import CandidateNote, CandidateNoteMention, CandidateTag, CandidateTagLink, TalentPool, TalentPoolMember
from app.models.base import TenantMixin


@pytest.mark.parametrize(
    "model", [TalentPool, TalentPoolMember, CandidateNote, CandidateNoteMention, CandidateTag, CandidateTagLink]
)
def test_scope_and_times(model):
    table = model.__table__
    assert issubclass(model, TenantMixin)
    assert not table.c.tenant_id.nullable
    for column in table.columns:
        if isinstance(column.type, DateTime):
            assert column.type.timezone
    for fk in table.foreign_key_constraints:
        assert fk.column_keys[0] == "tenant_id"
    if "candidate_id" in table.c:
        assert any(
            fk.column_keys == ["tenant_id", "candidate_id", "application_id"]
            and fk.referred_table.name == "applications"
            for fk in table.foreign_key_constraints
        )


def test_reject_empty_before_encryption():
    with pytest.raises(ValueError, match="empty_note"):
        CandidateNote(content="  \n\t")
