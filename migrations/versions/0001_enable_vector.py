"""Enable the shared vector extension without creating domain tables."""

from alembic import op

revision = "0001_enable_vector"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    # Keep shared infrastructure: existing Node tables may depend on vector.
    pass
