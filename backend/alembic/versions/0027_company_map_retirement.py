"""保留已删除的企业、行业及其历史编号，仅对可选名称施加唯一约束。"""
from alembic import op
import sqlalchemy as sa

revision = "0027_company_map_retirement"
down_revision = "0026_todo_acknowledgements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite 重建父表时必须先暂存子表的外键；整段操作处于同一迁移事务。
    op.execute("CREATE TEMP TABLE saved_project_company AS SELECT id, company_id FROM projects WHERE company_id IS NOT NULL")
    op.execute("UPDATE projects SET company_id = NULL WHERE company_id IS NOT NULL")
    for table, name, index in (("company_industry_map", "company_name", "uq_active_company_name"),
                               ("industries", "name", "uq_active_industry_name")):
        with op.batch_alter_table(table, naming_convention={"uq": "uq_%(table_name)s_%(column_0_name)s"}) as batch:
            batch.drop_constraint(f"uq_{table}_{name}", type_="unique")
            batch.add_column(sa.Column("retired", sa.Boolean, nullable=False, server_default=sa.false()))
        op.create_index(index, table, [name], unique=True, sqlite_where=sa.text("retired = 0"))
    op.execute("""UPDATE projects SET company_id = saved.company_id FROM saved_project_company AS saved
                  WHERE projects.id = saved.id""")
    op.execute("DROP TABLE saved_project_company")


def downgrade() -> None:
    raise RuntimeError("请使用升级前的备份恢复旧版数据库")
