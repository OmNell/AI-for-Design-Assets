"""管理端运营简报、预警和逐个接收人的投递回执。"""
from alembic import op
import sqlalchemy as sa

revision = "0034_briefings"
down_revision = "0033_project_categories"
branch_labels = None
depends_on = None


def record():
    return (sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))


def upgrade() -> None:
    op.create_index("ix_access_ts", "access_logs", ["ts"])
    op.create_table("briefings", *record(),
        sa.Column("slot", sa.String, unique=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("start", sa.Date, nullable=False),
        sa.Column("end", sa.Date, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("source", sa.String, nullable=False),
        sa.Column("requested_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("mode", sa.String),
        sa.Column("error", sa.String),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("options", sa.JSON, nullable=False),
        sa.Column("data", sa.JSON))
    op.create_index("ix_briefings_kind", "briefings", ["kind"])
    op.create_table("briefing_deliveries", *record(),
        sa.Column("report_id", sa.Integer, sa.ForeignKey("briefings.id"), nullable=False),
        sa.Column("target_key", sa.String, nullable=False),
        sa.Column("label", sa.String, nullable=False),
        sa.Column("actor_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("automatic", sa.Boolean, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("message", sa.String, nullable=False),
        sa.UniqueConstraint("report_id", "target_key"))


def downgrade() -> None:
    raise RuntimeError("请从升级前的备份恢复旧版数据库，以保留简报和投递记录")
