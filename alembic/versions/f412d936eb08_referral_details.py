"""Protect direct referral details with the resume retention policy."""

from alembic import op

revision = "f412d936eb08"
down_revision = "c85410e89b7a"


def upgrade():
    op.execute(
        """ALTER TABLE referral_requests ADD COLUMN direct_details text,
        ADD CONSTRAINT ck_direct_details CHECK (direct_details IS NULL OR
        (kind='direct' AND state IN ('pending','accepted'))) NOT VALID"""
    )
    op.execute("ALTER TABLE referral_requests VALIDATE CONSTRAINT ck_direct_details")


def downgrade():
    op.execute("LOCK TABLE referral_requests IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN
        IF EXISTS(SELECT FROM referral_requests WHERE direct_details IS NOT NULL)
        THEN RAISE EXCEPTION 'Direct referral details are still retained'; END IF;
        END $$"""
    )
    op.execute("ALTER TABLE referral_requests DROP COLUMN direct_details")
