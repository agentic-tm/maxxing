"""Weekly Post schema, item decisions, ballots, runs, and audit."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

POST_STATUSES = (
    "collecting",
    "review",
    "selected",
    "ready",
    "published",
    "cancelled",
)
POST_DECISIONS = (
    "pending",
    "shortlisted",
    "selected",
    "not_chosen",
    "filtered_out",
    "duplicate",
)
POST_EVENTS = (
    "created",
    "shortlisted",
    "review_posted",
    "ballot_submitted",
    "ballot_withdrawn",
    "extended",
    "reminder_sent",
    "deadline_action",
    "closed",
    "body_generated",
    "published",
    "cancelled",
    "failed",
)


def _in_clause(column: str, values: Sequence[str]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def upgrade() -> None:
    op.create_table(
        "posts",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'collecting'"),
        ),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("shortlist_message_id", sa.Text(), nullable=True),
        sa.Column("review_channel_id", sa.Text(), nullable=True),
        sa.Column("shortlist_run_id", sa.BigInteger(), nullable=True),
        sa.Column("shortlist_mode", sa.Text(), nullable=True),
        sa.Column("shortlist_model", sa.Text(), nullable=True),
        sa.Column(
            "shortlist_prompt_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "shortlist_completion_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("shortlisted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ballot_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "ballot_extensions",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline_action_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("selected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("body_intro", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("body_mode", sa.Text(), nullable=True),
        sa.Column("body_generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("body_run_id", sa.BigInteger(), nullable=True),
        sa.Column("body_model", sa.Text(), nullable=True),
        sa.Column(
            "body_prompt_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "body_completion_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("published_message_id", sa.Text(), nullable=True),
        sa.Column("published_channel_id", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            _in_clause("status", POST_STATUSES),
            name="ck_posts_status",
        ),
        sa.CheckConstraint(
            "period_end >= period_start",
            name="ck_posts_period",
        ),
        sa.CheckConstraint(
            "shortlist_mode IS NULL OR shortlist_mode IN ('ai', 'fallback')",
            name="ck_posts_shortlist_mode",
        ),
        sa.CheckConstraint(
            "body_mode IS NULL OR body_mode IN ('ai', 'fallback')",
            name="ck_posts_body_mode",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "posts_one_collecting",
        "posts",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'collecting'"),
    )
    op.create_index("idx_posts_status", "posts", ["status"])
    op.create_index("idx_posts_period_start", "posts", ["period_start"])

    op.create_table(
        "post_items",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("news_item_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "decision",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("duplicate_of_id", sa.BigInteger(), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("title_snapshot", sa.Text(), nullable=True),
        sa.Column("summary_snapshot", sa.Text(), nullable=True),
        sa.Column("url_snapshot", sa.Text(), nullable=True),
        sa.Column("canonical_url_snapshot", sa.Text(), nullable=True),
        sa.Column("tags_snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("source_snapshot", sa.Text(), nullable=True),
        sa.Column(
            "item_date_snapshot",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("blurb", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            _in_clause("decision", POST_DECISIONS),
            name="ck_post_items_decision",
        ),
        sa.CheckConstraint(
            "rank IS NULL OR rank >= 1",
            name="ck_post_items_rank",
        ),
        sa.CheckConstraint(
            "position IS NULL OR position >= 1",
            name="ck_post_items_position",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["news_item_id"],
            ["news_items.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_of_id"],
            ["post_items.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("news_item_id"),
    )
    op.create_index(
        "post_items_one_rank",
        "post_items",
        ["post_id", "rank"],
        unique=True,
        postgresql_where=sa.text("rank IS NOT NULL"),
    )
    op.create_index(
        "post_items_one_position",
        "post_items",
        ["post_id", "position"],
        unique=True,
        postgresql_where=sa.text("position IS NOT NULL"),
    )
    op.create_index(
        "idx_post_items_post_decision",
        "post_items",
        ["post_id", "decision"],
    )
    op.create_index("idx_post_items_duplicate_of", "post_items", ["duplicate_of_id"])

    op.create_table(
        "post_ballots",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("post_id", "user_id"),
    )

    op.create_table(
        "post_ballot_items",
        sa.Column("ballot_id", sa.BigInteger(), nullable=False),
        sa.Column("post_item_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ballot_id"],
            ["post_ballots.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["post_item_id"],
            ["post_items.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("ballot_id", "post_item_id"),
    )
    op.create_index(
        "idx_post_ballot_items_post_item",
        "post_ballot_items",
        ["post_item_id"],
    )

    op.create_table(
        "post_ballot_events",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("picks", postgresql.JSONB(), nullable=False),
        sa.Column("interaction_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('submit', 'withdraw')",
            name="ck_post_ballot_events_action",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_post_ballot_events_post_created",
        "post_ballot_events",
        ["post_id", "created_at"],
    )

    op.create_table(
        "post_shortlist_runs",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column(
            "batch_size",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "batch_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "item_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "prompt_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "completion_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "mode IN ('ai', 'fallback')",
            name="ck_post_shortlist_runs_mode",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_post_shortlist_runs_post_created",
        "post_shortlist_runs",
        ["post_id", "created_at"],
    )

    op.create_table(
        "post_body_runs",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("intro", sa.Text(), nullable=True),
        sa.Column(
            "prompt_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "completion_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "mode IN ('ai', 'fallback')",
            name="ck_post_body_runs_mode",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_post_body_runs_post_created",
        "post_body_runs",
        ["post_id", "created_at"],
    )

    op.create_foreign_key(
        "fk_posts_shortlist_run",
        "posts",
        "post_shortlist_runs",
        ["shortlist_run_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_posts_body_run",
        "posts",
        "post_body_runs",
        ["body_run_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "post_events",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            _in_clause("event", POST_EVENTS),
            name="ck_post_events_event",
        ),
        sa.CheckConstraint(
            "actor_type IN ('bot', 'admin', 'scheduler', 'system')",
            name="ck_post_events_actor_type",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_post_events_post_created",
        "post_events",
        ["post_id", "created_at"],
    )

    op.create_table(
        "idempotency_keys",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope", "key"),
    )
    op.create_index("idx_idempotency_keys_expires", "idempotency_keys", ["expires_at"])


def downgrade() -> None:
    op.drop_index("idx_idempotency_keys_expires", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")

    op.drop_index("idx_post_events_post_created", table_name="post_events")
    op.drop_table("post_events")

    op.drop_constraint("fk_posts_body_run", "posts", type_="foreignkey")
    op.drop_constraint("fk_posts_shortlist_run", "posts", type_="foreignkey")

    op.drop_index(
        "idx_post_body_runs_post_created",
        table_name="post_body_runs",
    )
    op.drop_table("post_body_runs")
    op.drop_index(
        "idx_post_shortlist_runs_post_created",
        table_name="post_shortlist_runs",
    )
    op.drop_table("post_shortlist_runs")

    op.drop_index(
        "idx_post_ballot_events_post_created",
        table_name="post_ballot_events",
    )
    op.drop_table("post_ballot_events")
    op.drop_index(
        "idx_post_ballot_items_post_item",
        table_name="post_ballot_items",
    )
    op.drop_table("post_ballot_items")
    op.drop_table("post_ballots")

    op.drop_index("idx_post_items_duplicate_of", table_name="post_items")
    op.drop_index("idx_post_items_post_decision", table_name="post_items")
    op.drop_index("post_items_one_position", table_name="post_items")
    op.drop_index("post_items_one_rank", table_name="post_items")
    op.drop_table("post_items")

    op.drop_index("idx_posts_period_start", table_name="posts")
    op.drop_index("idx_posts_status", table_name="posts")
    op.drop_index("posts_one_collecting", table_name="posts")
    op.drop_table("posts")
