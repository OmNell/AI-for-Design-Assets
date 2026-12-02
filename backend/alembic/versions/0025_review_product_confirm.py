"""记录各审核阶段的主图确认。"""
from alembic import op
import sqlalchemy as sa

revision = "0025_review_product_confirm"
down_revision = "0024_project_company_fk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("review_rounds", sa.Column("confirmed_product_ids", sa.JSON, nullable=False, server_default="[]"))


def downgrade() -> None:
    raise RuntimeError("请使用升级前的备份恢复旧版数据库")
