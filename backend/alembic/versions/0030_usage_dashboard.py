"""从实际部署本次迁移时开始记录工作台使用情况。"""
from alembic import op
import sqlalchemy as sa

revision = "0030_usage_dashboard"
down_revision = "0029_product_remix"
branch_labels = None
depends_on = None


def user_key(primary: bool = False) -> sa.Column:
    return sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), primary_key=primary, nullable=False)


def day_key(primary: bool = False) -> sa.Column:
    return sa.Column("day", sa.Date, primary_key=primary, nullable=False)


def upgrade() -> None:
    op.create_table("usage_coverage", sa.Column("id", sa.Integer, primary_key=True),
                    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False))
    op.execute("INSERT INTO usage_coverage (id, started_at) VALUES (1, CURRENT_TIMESTAMP)")
    op.create_table("usage_activity", day_key(primary=True), user_key(primary=True))
    op.create_table("usage_uploads", sa.Column("file_key", sa.String(64), primary_key=True),
                    sa.Column("fingerprint", sa.String(64), primary_key=True), user_key(), day_key(),
                    sa.Column("category", sa.String, nullable=False), sa.Column("size", sa.Integer, nullable=False))
    op.create_table("usage_searches", user_key(primary=True), sa.Column("intent_id", sa.String, primary_key=True),
                    day_key(), sa.Column("mode", sa.String, nullable=False), sa.Column("outcome", sa.String, nullable=False))
    op.create_table("usage_projects", sa.Column("project_id", sa.Integer, primary_key=True), day_key(), user_key())
    for name in ("usage_searches", "usage_uploads", "usage_projects"):
        op.create_index(f"ix_{name}_day", name, ["day"])


def downgrade() -> None:
    for table in ("usage_projects", "usage_searches", "usage_uploads", "usage_activity", "usage_coverage"):
        op.drop_table(table)
