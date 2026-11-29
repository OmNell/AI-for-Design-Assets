"""为项目的本地企业引用加外键，保留旧档案中的原编号。"""
from alembic import op

revision = "0024_project_company_fk"
down_revision = "0023_nas_access_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite 可直接添加默认 NULL 的外键列，避免重建被其他表引用的 projects 表。
    op.drop_index("ix_projects_search_filters", table_name="projects")
    op.execute("ALTER TABLE projects RENAME COLUMN company_id TO archived_company_id")
    op.execute("ALTER TABLE projects ADD COLUMN company_id INTEGER REFERENCES company_industry_map(id)")
    op.execute("""
        UPDATE projects SET company_id = archived_company_id, archived_company_id = NULL
        WHERE archived_company_id IN (SELECT id FROM company_industry_map)
    """)
    op.create_index("ix_projects_search_filters", "projects", ["status", "industry_id", "company_id", "won"])


def downgrade() -> None:
    raise RuntimeError("请使用升级前的备份恢复旧版数据库")
