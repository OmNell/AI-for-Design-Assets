"""二创记录独立于原始库内资产。"""
from alembic import op
import sqlalchemy as sa

revision = "0029_product_remix"
down_revision = "0028_action_receipts"
branch_labels = None
depends_on = None


def column(name, data_type, nullable=False):
    return sa.Column(name, data_type, nullable=nullable)


def reference(name, table):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(table + ".id"), nullable=False)


def table(name, *fields):
    op.create_table(name, sa.Column("id", sa.Integer(), primary_key=True),
                    column("created_at", sa.DateTime(timezone=True)),
                    column("updated_at", sa.DateTime(timezone=True)), *fields)


def upgrade():
    table("remix_sessions", reference("owner_id", "users"), reference("product_id", "products"),
          reference("file_id", "files"), column("fingerprint", sa.String), column("source", sa.JSON),
          column("observation", sa.Text), column("plan", sa.JSON), column("sources", sa.JSON),
          column("revision", sa.Integer), column("confirmed_revision", sa.Integer, True))
    table("remix_actions", reference("owner_id", "users"), reference("session_id", "remix_sessions"),
          column("request_key", sa.String), column("operation", sa.String), column("digest", sa.String),
          column("state", sa.String), column("error", sa.String, True), column("result", sa.JSON, True),
          sa.UniqueConstraint("owner_id", "request_key"))
    table("remix_messages", reference("session_id", "remix_sessions"), reference("action_id", "remix_actions"),
          column("role", sa.String), column("content", sa.Text), column("changes", sa.JSON),
          column("options", sa.JSON), column("questions", sa.JSON))
    table("remix_confirmations", reference("session_id", "remix_sessions"), reference("actor_id", "users"),
          column("revision", sa.Integer), column("snapshot", sa.JSON), sa.UniqueConstraint("session_id", "revision"))
    table("remix_runs", reference("session_id", "remix_sessions"), reference("confirmation_id", "remix_confirmations"),
          column("revision", sa.Integer), column("status", sa.String), column("prompt", sa.Text),
          column("issues", sa.JSON), column("calls", sa.Integer), column("revisions", sa.Integer),
          column("provenance", sa.JSON), column("error", sa.String, True))
    for name, key in (("sessions", "owner_id"), ("actions", "session_id"),
                      ("messages", "session_id"), ("runs", "session_id")):
        op.create_index(f"ix_remix_{name}_{key}", "remix_" + name, [key])


def downgrade():
    for name in ("runs", "confirmations", "messages", "actions", "sessions"):
        op.drop_table("remix_" + name)
