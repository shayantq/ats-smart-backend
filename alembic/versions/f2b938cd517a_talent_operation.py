"""پیوند رخدادهای عضویت یک تراکنش، بدون تکرار رویدادهای تریگر ممیزی."""

from alembic import op

revision = "f2b938cd517a"
down_revision = "e4a719c85b32"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # تغییر پیش‌فرض پس از افزودن ستون، سوابق قبلی را بازنویسی نمی‌کند.
    op.execute("ALTER TABLE audit ADD COLUMN operation_id uuid, ADD COLUMN operation_kind varchar(20)")
    op.execute("""ALTER TABLE audit ALTER COLUMN operation_id SET DEFAULT
        nullif(current_setting('app.crm_operation_id', true), '')::uuid,
        ALTER COLUMN operation_kind SET DEFAULT nullif(current_setting('app.crm_operation_kind', true), '')""")
    op.execute("""ALTER TABLE audit ADD CONSTRAINT ck_crm_operation CHECK (
        (operation_id IS NULL AND operation_kind IS NULL) OR
        (tenant_id IS NOT NULL AND resource_id IS NOT NULL AND operation_id IS NOT NULL
         AND operation_kind IS NOT NULL AND operation_kind IN ('add','remove','bulk_add','bulk_remove','bulk_move')
         AND action IN ('crm.talent_pool_members.INSERT','crm.talent_pool_members.REMOVE'))
    ) NOT VALID""")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE audit DROP COLUMN operation_id, DROP COLUMN operation_kind")
