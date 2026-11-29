"""Allow immutable parser revisions of the same source PDF."""
import sqlalchemy as sa
from alembic import op

revision = "0013_document_parser_revision"
down_revision = "0012_citation_match_identity"
branch_labels = None
depends_on = None


def _change_unique(old_name: str, new_name: str, columns: list[str]) -> None:
    connection = op.get_bind()
    # SQLite validates other-table trigger bodies during the temporary table rename.
    triggers = connection.execute(sa.text(
        "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND sql LIKE '%document_versions%'"
    )).all()
    with connection.begin_nested():
        for name, _ in triggers:
            connection.exec_driver_sql('DROP TRIGGER "' + name.replace('"', '""') + '"')
        with op.batch_alter_table("document_versions") as batch:
            batch.drop_constraint(old_name, type_="unique")
            batch.create_unique_constraint(new_name, columns)
        for _, sql in triggers:
            connection.exec_driver_sql(sql)


def upgrade():
    _change_unique("uq_document_versions_paper_sha", "uq_document_versions_paper_sha_parser",
                   ["paper_id", "sha256", "parser_version"])


def downgrade():
    duplicate = op.get_bind().execute(sa.text(
        "SELECT 1 FROM document_versions GROUP BY paper_id, sha256 HAVING COUNT(*) > 1 LIMIT 1"
    )).first()
    if duplicate:
        raise RuntimeError("Parser revisions exist; export and explicitly reconcile them before downgrade")
    _change_unique("uq_document_versions_paper_sha_parser", "uq_document_versions_paper_sha",
                   ["paper_id", "sha256"])
