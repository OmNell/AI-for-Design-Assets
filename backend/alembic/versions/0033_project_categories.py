"""项目和批次扩展为四类。沿用 SQLite 数值列，保留旧索引、外键、快照和原始值。"""
from alembic import op

revision = "0033_project_categories"
down_revision = "0032_search_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("projects", "batches"):
        for event in ("INSERT", "UPDATE OF won"):
            op.execute(f"""CREATE TRIGGER trg_{table}_category_{event.split()[0]}
                       BEFORE {event} ON {table}
                       WHEN NEW.won NOT IN (0,1,2,3)
                       BEGIN SELECT RAISE(ABORT, 'invalid project category'); END""")


def downgrade() -> None:
    # 已有审核意见、快照或归档中也可能使用新分类，不能只检查正式项目就允许旧版打开。
    raise RuntimeError("请从升级前的备份恢复旧版数据库")
