"""Add optional target PR and branch columns for PR CI-repair runs.

Revision ID: 20261202_0002
Revises: 20260718_0001
Create Date: 2026-12-02 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261202_0002"
down_revision = "20260718_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "work_items",
        sa.Column("target_branch", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "work_items",
        sa.Column("target_pr_number", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("work_items", "target_pr_number")
    op.drop_column("work_items", "target_branch")
