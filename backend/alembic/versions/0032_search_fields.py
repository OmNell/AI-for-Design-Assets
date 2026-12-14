"""字段索引及可复用的脱敏向量。升级时不生成向量、不切换索引。"""
from alembic import op
import sqlalchemy as sa

revision = "0032_search_fields"
down_revision = "0031_usage_upload_details"
branch_labels = None
depends_on = None

_TABLES = ("projects", "products", "product_relations", "files", "product_tags",
           "product_embeddings", "product_field_embeddings", "field_vectors", "field_indexes")
_EVENTS = ("INSERT", "UPDATE", "DELETE")


def _condition(table: str, event: str) -> str:
    # 候选构建不触发搜索翻页失效。未登记代次的首个综合索引按正式索引处理。
    scopes = {
        "product_embeddings": "NOT EXISTS (SELECT 1 FROM embedding_indexes i WHERE "
                              "i.generation = {row}.index_generation AND i.status <> 'formal')",
        "product_field_embeddings": "EXISTS (SELECT 1 FROM field_indexes i WHERE "
                                    "i.id = {row}.generation AND i.status = 'formal')",
        "field_vectors": "EXISTS (SELECT 1 FROM product_field_embeddings p JOIN field_indexes i "
                         "ON i.id = p.generation WHERE p.vector_id = {row}.id AND i.status = 'formal')",
        "field_indexes": "{row}.status = 'formal'",
    }
    if table not in scopes:
        return ""
    if table == "field_indexes" and event == "UPDATE":
        return "WHEN OLD.status <> NEW.status AND (OLD.status = 'formal' OR NEW.status = 'formal') "
    refs = {"INSERT": ("NEW",), "DELETE": ("OLD",), "UPDATE": ("NEW", "OLD")}[event]
    return "WHEN " + " OR ".join(scopes[table].format(row=row) for row in refs) + " "


def _common():
    return (sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("model_id", sa.String, nullable=False),
            sa.Column("model_version", sa.String(64), nullable=False),
            sa.Column("dimension", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))


def upgrade() -> None:
    op.create_table("field_indexes", *_common(),
        sa.Column("model_generation", sa.Integer, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("paused", sa.Boolean, nullable=False),
        sa.Column("requests_per_second", sa.Integer, nullable=False),
        sa.Column("calls", sa.Integer, nullable=False),
        sa.Column("input_tokens", sa.Integer, nullable=False))
    op.create_index("uq_field_index_live", "field_indexes", ["model_generation", "status"], unique=True,
                    sqlite_where=sa.text("status IN ('formal', 'candidate')"))
    op.create_table("field_vectors", *_common(),
        sa.Column("text_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("embedding", sa.LargeBinary),
        sa.Column("checksum", sa.String(64)),
        sa.Column("error", sa.String),
        sa.UniqueConstraint("model_id", "model_version", "dimension", "text_hash", name="uq_field_vector_content"))
    op.create_table("product_field_embeddings",
        sa.Column("generation", sa.Integer, sa.ForeignKey("field_indexes.id"), primary_key=True),
        sa.Column("product_id", sa.Integer, sa.ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("field_key", sa.String, primary_key=True),
        sa.Column("vector_id", sa.Integer, sa.ForeignKey("field_vectors.id"), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("text_hash", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))

    op.create_index("ix_product_field_embeddings_vector_id", "product_field_embeddings", ["vector_id"])
    op.create_table("search_revision", sa.Column("id", sa.Integer, primary_key=True),
                    sa.Column("revision", sa.Integer, nullable=False),
                    sa.CheckConstraint("id = 1", name="ck_single_search_revision"))
    op.execute("INSERT INTO search_revision(id, revision) VALUES (1, 0)")
    for table in _TABLES:
        for event in _EVENTS:
            op.execute(f"CREATE TRIGGER trg_search_{table}_{event} AFTER {event} ON {table} "
                       f"{_condition(table, event)}BEGIN UPDATE search_revision SET revision = revision + 1 WHERE id = 1; END")


def downgrade() -> None:
    for table in _TABLES:
        for event in _EVENTS:
            op.execute(f"DROP TRIGGER trg_search_{table}_{event}")
    op.drop_table("search_revision")
    op.drop_table("product_field_embeddings")
    op.drop_table("field_vectors")
    op.drop_table("field_indexes")
