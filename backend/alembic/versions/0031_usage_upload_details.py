"""保留上传完成时的文件与项目信息，便于按人核对使用看板。"""
from hashlib import sha256

from alembic import op
import sqlalchemy as sa

revision = "0031_usage_upload_details"
down_revision = "0030_usage_dashboard"
branch_labels = None
depends_on = None


def _legacy_key(batch_no: str, rel_path: str) -> str:
    # 与 0030 上线时的逻辑文件键完全一致，不使用可能复用的文件行号。
    return sha256((batch_no + "\0" + rel_path.casefold()).encode("utf-8")).hexdigest()


def upgrade() -> None:
    op.add_column("usage_uploads", sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True))
    for column in ("batch_no", "folder_name", "rel_path"):
        op.add_column("usage_uploads", sa.Column(column, sa.String, nullable=True))
    op.create_index("ix_usage_uploads_user_day", "usage_uploads", ["user_id", "day"])
    op.create_index("ix_oplog_ts", "oplog", ["ts"])

    connection = op.get_bind()
    if not connection.exec_driver_sql("SELECT 1 FROM usage_uploads LIMIT 1").first():
        return
    # 只在升级时核对一次原清单。旧表没有上传时刻，文件修改时间和批次时间都不能代替。
    db = connection.connection.driver_connection
    db.create_function("legacy_usage_key", 2, _legacy_key, deterministic=True)
    try:
        # payload 包含整批文件的指纹信息，按批次一次性解析，避免每个文件都重复处理整张清单。
        connection.exec_driver_sql("""
            WITH batch_names AS MATERIALIZED (
                SELECT id, batch_no,
                       CASE WHEN json_valid(payload) THEN json_extract(payload, '$.folder_name') END AS folder_name
                  FROM batches
            )
            UPDATE usage_uploads AS u
               SET batch_no = b.batch_no, rel_path = f.rel_path, folder_name = b.folder_name
              FROM batch_files AS f JOIN batch_names AS b ON b.id = f.batch_id
             WHERE f.fingerprint IS NOT NULL
               AND u.file_key = legacy_usage_key(b.batch_no, f.rel_path)
               AND u.fingerprint = f.fingerprint AND u.size = f.size
        """)
    finally:
        db.create_function("legacy_usage_key", 2, None)


def downgrade() -> None:
    op.drop_index("ix_oplog_ts", table_name="oplog")
    op.drop_index("ix_usage_uploads_user_day", table_name="usage_uploads")
    for column in ("rel_path", "folder_name", "batch_no", "uploaded_at"):
        op.drop_column("usage_uploads", column)
