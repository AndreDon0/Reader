"""cache latest releases and add private reading state

Revision ID: 9b16c27e38f0
Revises: 594cc8c29e63
Create Date: 2026-12-21 12:58:11.085260

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '9b16c27e38f0'
down_revision: Union[str, Sequence[str], None] = '594cc8c29e63'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET LOCAL lock_timeout = '4s'")
    op.create_table(
        'personal_book',
        sa.Column('id_book', sa.Uuid(), nullable=False),
        sa.Column('id_user', sa.Uuid(), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('language', postgresql.ENUM(name='language', create_type=False), nullable=False),
        sa.Column('chapters_count', sa.Integer(), nullable=False),
        sa.Column('current_chapter', sa.Integer(), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['id_user'], ['user.id_user'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_book'),
        sa.UniqueConstraint('id_user', 'fingerprint')
    )
    op.create_table(
        'book_release',
        sa.Column('id_book', sa.Integer(), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['id_book'], ['book.id_book'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_book')
    )
    op.create_index('ix_book_release_feed', 'book_release', [sa.literal_column('released_at DESC'), 'id_book'], unique=False)
    op.create_table(
        'personal_chapter',
        sa.Column('id_book', sa.Uuid(), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('content', sa.String(), nullable=False),
        sa.Column('stopped_at', sa.Double(), nullable=False),
        sa.Column('positions', postgresql.JSONB(), nullable=True),
        sa.ForeignKeyConstraint(['id_book'], ['personal_book.id_book'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_book', 'number')
    )
    op.create_table(
        'study_cache',
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('result', postgresql.JSONB(), nullable=False),
        sa.Column('id_user', sa.Uuid(), nullable=True),
        sa.Column('personal_book', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['id_user'], ['user.id_user'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['personal_book'], ['personal_book.id_book'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('key')
    )
    op.create_index(op.f('ix_study_cache_id_user'), 'study_cache', ['id_user'], unique=False)
    op.create_index(op.f('ix_study_cache_personal_book'), 'study_cache', ['personal_book'], unique=False)
    # Transition tables let bulk catalog imports update each affected title once.
    # Cache writes (file_path and name) leave the feed alone. Serialize changes
    # per book so two concurrent updater jobs cannot publish a stale winner.
    op.execute("""
        CREATE FUNCTION reader_refresh_releases() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            affected integer[];
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT array_agg(DISTINCT id_book) INTO affected FROM new_rows;
            ELSIF TG_OP = 'DELETE' THEN
                SELECT array_agg(DISTINCT id_book) INTO affected FROM old_rows;
            ELSE
                SELECT array_agg(DISTINCT id_book) INTO affected FROM (
                    SELECT unnest(ARRAY[o.id_book, n.id_book]) AS id_book
                    FROM old_rows o FULL JOIN new_rows n USING (id_chapter)
                    WHERE (o.id_book, o.number, o.published_on, o.discovered_at)
                       IS DISTINCT FROM (n.id_book, n.number, n.published_on, n.discovered_at)
                ) AS changed WHERE id_book IS NOT NULL;
            END IF;
            IF affected IS NULL THEN RETURN NULL; END IF;
            PERFORM id_book FROM book WHERE id_book = ANY(affected)
                ORDER BY id_book FOR NO KEY UPDATE;
            DELETE FROM book_release WHERE id_book = ANY(affected);
            INSERT INTO book_release (id_book, number, released_at)
                SELECT b.id_book, c.number, c.at
                FROM unnest(affected) AS b(id_book)
                CROSS JOIN LATERAL (
                    SELECT number, coalesce(published_on, discovered_at) AS at
                    FROM chapter WHERE id_book = b.id_book
                    ORDER BY at DESC, number DESC LIMIT 1
                ) c;
            RETURN NULL;
        END $$;
    """)
    for event, rows in (
        ("insert", "NEW TABLE AS new_rows"),
        ("delete", "OLD TABLE AS old_rows"),
        ("update", "OLD TABLE AS old_rows NEW TABLE AS new_rows"),
    ):
        op.execute(f"""
            CREATE TRIGGER reader_release_{event} AFTER {event} ON chapter
            REFERENCING {rows} FOR EACH STATEMENT
            EXECUTE FUNCTION reader_refresh_releases()
        """)
    # The trigger installation holds the write lock until commit. One index
    # seek per book suffices to populate the initial feed, even on large sites.
    op.execute("""
        INSERT INTO book_release (id_book, number, released_at)
        SELECT b.id_book, c.number, c.at FROM book b CROSS JOIN LATERAL (
            SELECT number, coalesce(published_on, discovered_at) AS at
            FROM chapter WHERE id_book = b.id_book
            ORDER BY at DESC, number DESC LIMIT 1
        ) c
    """)
    op.add_column('readed', sa.Column('positions', postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    for event in ("insert", "delete", "update"):
        op.execute(f"DROP TRIGGER reader_release_{event} ON chapter")
    op.execute("DROP FUNCTION reader_refresh_releases()")
    op.drop_column('readed', 'positions')
    op.drop_index(op.f('ix_study_cache_personal_book'), table_name='study_cache')
    op.drop_index(op.f('ix_study_cache_id_user'), table_name='study_cache')
    op.drop_table('study_cache')
    op.drop_table('personal_chapter')
    op.drop_index('ix_book_release_feed', table_name='book_release')
    op.drop_table('book_release')
    op.drop_table('personal_book')
