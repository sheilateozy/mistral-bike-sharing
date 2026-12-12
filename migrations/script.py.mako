<%
    import re

    # Alembic writes `from sqlalchemy.dialects import postgresql` for database-specific
    # types. The commit gate wants qualified imports, so write the module import instead.
    qualified = re.sub(
        r"^from (sqlalchemy\.dialects) import (\w+)$",
        r"import \1.\2 as \2",
        imports or "",
        flags=re.MULTILINE,
    )
    uses_sqlmodel = "sqlmodel." in (upgrades or "") + (downgrades or "")
%>"""${message}

Revision ID: ${up_revision}
% if down_revision:
Revises: ${down_revision | comma,n}
% else:
Revises: nothing, this is the first revision
% endif
Create Date: ${create_date}
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa
% if qualified.strip():
${qualified.strip()}
% endif
% if uses_sqlmodel:
import sqlmodel
% endif

# Revision identifiers, used by Alembic.
revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    """Apply this revision's schema change."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Undo this revision's schema change."""
    ${downgrades if downgrades else "pass"}
