"""在耗时业务操作开始时登记受理记录。"""
from alembic import op
import sqlalchemy as sa

revision = "0028_action_receipts"
down_revision = "0027_company_map_retirement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("active_actions",
        sa.Column("receipt_id", sa.Integer, sa.ForeignKey("oplog.id"), primary_key=True),
        sa.Column("scope", sa.String, unique=True, nullable=True))
    op.create_index("ix_oplog_object", "oplog", ["object_type", "object_id"])
    op.create_index("ix_jobs_kind", "jobs", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_jobs_kind", table_name="jobs")
    op.drop_index("ix_oplog_object", table_name="oplog")
    op.drop_table("active_actions")
