"""按账号记录已确认的待办提醒版本。"""
from alembic import op
import sqlalchemy as sa

revision = "0026_todo_acknowledgements"
down_revision = "0025_review_product_confirm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("todo_acknowledgements",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("event_token", sa.String(100), primary_key=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=False))


def downgrade() -> None:
    raise RuntimeError("请使用升级前的备份恢复旧版数据库")
