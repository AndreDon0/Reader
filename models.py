import enum
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Table,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class TruncatedString(TypeDecorator):
    impl = String
    cache_ok = True

    def __init__(self, length):
        self.max_length = length
        super().__init__(length=length)

    def process_bind_param(self, value, dialect):
        return value[:self.max_length] if value is not None else None


class Base(DeclarativeBase):
    pass


class SiteCheck(Base):
    __tablename__ = "site_check"

    id_site: Mapped[int] = mapped_column(
        ForeignKey("site.id_site", ondelete="CASCADE"),
        primary_key=True
    )
    site: Mapped["Site"] = relationship()

    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        primary_key=True
    )
    is_up: Mapped[bool] = mapped_column()


class Site(Base):
    __tablename__ = "site"

    id_site: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(20), unique=True)
    url: Mapped[str] = mapped_column(String(100), unique=True)

    books: Mapped[list["Book"]] = relationship(
        back_populates="site",
        cascade="all, delete-orphan",
    )


class Author(Base):
    __tablename__ = "author"

    id_author: Mapped[int] = mapped_column(primary_key=True)
    nickname: Mapped[str] = mapped_column(TruncatedString(50), unique=True)

    books: Mapped[list["Book"]] = relationship(back_populates="author")


class BookStatus(enum.Enum):
    ONGOING = "ongoing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class BookType(enum.Enum):
    NOVEL = "novel"
    MANGA = "manga"
    MANHUA = "manhua"
    MANHWA = "manhwa"
    WESTERN = "western"
    UNKNOWN = "unknown"

book_type_enum = Enum(
    BookType,
    name="book_type",
    values_callable=lambda cls: [e.value for e in cls],
)


class Language(enum.Enum):
    ENGLISH = "en"
    RUSSIAN = "ru"
    CHINESE = "zh"
    JAPANESE = "ja"
    KOREAN = "ko"
    FRENCH = "fr"
    GERMAN = "de"
    SPANISH = "es"

language_enum = Enum(
    Language,
    name="language",
    values_callable=lambda cls: [e.value for e in cls],
)


book_tag = Table(
    "book_tag",
    Base.metadata,
    Column("id_book", ForeignKey("book.id_book", ondelete="CASCADE"), primary_key=True),
    Column("id_tag", ForeignKey("tag.id_tag", ondelete="CASCADE"), primary_key=True),
)


class Tag(Base):
    __tablename__ = "tag"

    id_tag: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(TruncatedString(20), unique=True)

    books: Mapped[list["Book"]] = relationship(
        secondary=book_tag,
        back_populates="tags",
    )

class BookAltTitle(Base):
    __tablename__ = "book_alt_title"

    id_alt_title: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column()

    id_book: Mapped[int] = mapped_column(ForeignKey("book.id_book", ondelete="CASCADE"))
    book: Mapped["Book"] = relationship(back_populates="alt_titles")


class Book(Base):
    __tablename__ = "book"

    id_book: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column()
    description: Mapped[str] = mapped_column()
    rating: Mapped[float | None] = mapped_column()
    rated: Mapped[int | None] = mapped_column()
    rank: Mapped[int | None] = mapped_column()
    views: Mapped[int | None] = mapped_column()
    likes: Mapped[int | None] = mapped_column()
    bookmarked: Mapped[int | None] = mapped_column()
    chapters_count: Mapped[int] = mapped_column()
    published_on: Mapped[date | None] = mapped_column(Date)
    last_changed: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    download_new: Mapped[bool] = mapped_column(default=False, server_default=false()) # Newd to download new chapters if then are present

    status: Mapped[BookStatus] = mapped_column(
        Enum(BookStatus, name="book_status"),
        default=BookStatus.UNKNOWN,
    )
    language: Mapped[Language] = mapped_column(language_enum)
    type: Mapped[BookType] = mapped_column(
        book_type_enum,
        default=BookType.UNKNOWN,
    )

    url: Mapped[str] = mapped_column(unique=True)
    cover_url: Mapped[str] = mapped_column()
    cover_path: Mapped[str | None] = mapped_column(String(100), unique=True)

    id_site: Mapped[int] = mapped_column(ForeignKey("site.id_site", ondelete="CASCADE"))
    site: Mapped["Site"] = relationship(back_populates="books")

    id_author: Mapped[int | None] = mapped_column(
        ForeignKey("author.id_author", ondelete="SET NULL"),
    )
    author: Mapped["Author | None"] = relationship(
        back_populates="books",
    )

    tags: Mapped[list["Tag"]] = relationship(
        secondary=book_tag,
        back_populates="books",
    )

    alt_titles: Mapped[list["BookAltTitle"]] = relationship(
        back_populates="book",
        cascade="all, delete-orphan",
    )

    chapters: Mapped[list["Chapter"]] = relationship(
        back_populates="book",
        cascade="all, delete-orphan",
        order_by="Chapter.number",
    )


class Chapter(Base):
    __tablename__ = "chapter"

    id_chapter: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column()
    number: Mapped[int] = mapped_column()
    published_on: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    url: Mapped[str] = mapped_column(unique=True)
    file_path: Mapped[str | None] = mapped_column(String(100), unique=True)

    id_book: Mapped[int] = mapped_column(ForeignKey("book.id_book", ondelete="CASCADE"))
    book: Mapped["Book"] = relationship(back_populates="chapters")

    __table_args__ = (
        UniqueConstraint(
            "id_book",
            "number",
            name="uq_chapter_book_number",
        ),
    )


class BookRelease(Base):
    """One current release per title, maintained by PostgreSQL on chapter writes."""
    __tablename__ = "book_release"

    id_book: Mapped[int] = mapped_column(ForeignKey("book.id_book", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int]
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


Index("ix_book_release_feed", BookRelease.released_at.desc(), BookRelease.id_book)


user_primary_language = Table(
    "user_primary_language",
    Base.metadata,
    Column(
        "id_user",
        ForeignKey("user.id_user", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("language", language_enum, primary_key=True),
)


user_secondary_language = Table(
    "user_secondary_language",
    Base.metadata,
    Column(
        "id_user",
        ForeignKey("user.id_user", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("language", language_enum, primary_key=True),
)


user_book_type = Table(
    "user_book_type",
    Base.metadata,
    Column(
        "id_user",
        ForeignKey("user.id_user", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("book_type", book_type_enum, primary_key=True),
)


class User(Base):
    __tablename__ = "user"

    id_user: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )
    username: Mapped[str] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str] = mapped_column(String())
    is_admin: Mapped[bool] = mapped_column(default=False, server_default=false())
    reading_preferences: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

    followed: Mapped[list["Followed"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    read_chapters: Mapped[list["ReadChapter"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ReaderSession(Base):
    __tablename__ = "reader_session"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    id_user: Mapped[UUID] = mapped_column(ForeignKey("user.id_user", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FollowedStatus(enum.Enum):
    READING = "reading"
    COMPLETED = "completed"
    DROPPED = "dropped"
    PLANNING = "planning"


class Followed(Base):
    __tablename__ = "followed"

    id_user: Mapped[UUID] = mapped_column(
        ForeignKey("user.id_user", ondelete="CASCADE"),
        primary_key=True,
    )
    user: Mapped["User"] = relationship(back_populates="followed")
    id_book: Mapped[int] = mapped_column(
        ForeignKey("book.id_book", ondelete="CASCADE"),
        primary_key=True,
    )
    book: Mapped["Book"] = relationship()
    status: Mapped[FollowedStatus] = mapped_column(
        Enum(FollowedStatus, name="followed_status"),
        default=FollowedStatus.READING,
    )


class ReadChapter(Base):
    __tablename__ = "readed"

    id_user: Mapped[UUID] = mapped_column(
        ForeignKey("user.id_user", ondelete="CASCADE"),
        primary_key=True,
    )
    user: Mapped["User"] = relationship(back_populates="read_chapters")
    id_chapter: Mapped[int] = mapped_column(
        ForeignKey("chapter.id_chapter", ondelete="CASCADE"),
        primary_key=True,
    )
    chapter: Mapped["Chapter"] = relationship()
    read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )
    stopped_at: Mapped[float] = mapped_column(
        default=0.0,
        server_default="0",
    )
    positions: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class PersonalBook(Base):
    """Imports have their own namespace so a private book cannot appear in the catalog."""
    __tablename__ = "personal_book"
    __table_args__ = (UniqueConstraint("id_user", "fingerprint"),)

    id_book: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    id_user: Mapped[UUID] = mapped_column(ForeignKey("user.id_user", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    title: Mapped[str]
    language: Mapped[Language] = mapped_column(language_enum)
    chapters_count: Mapped[int]
    current_chapter: Mapped[int] = mapped_column(default=1)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonalChapter(Base):
    __tablename__ = "personal_chapter"

    id_book: Mapped[UUID] = mapped_column(
        ForeignKey("personal_book.id_book", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    content: Mapped[str]
    stopped_at: Mapped[float] = mapped_column(default=0.0)
    positions: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class StudyCache(Base):
    __tablename__ = "study_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    result: Mapped[dict] = mapped_column(JSONB)
    id_user: Mapped[UUID | None] = mapped_column(ForeignKey("user.id_user", ondelete="CASCADE"), index=True)
    personal_book: Mapped[UUID | None] = mapped_column(
        ForeignKey("personal_book.id_book", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Index("ix_book_site", Book.id_site)
Index("ix_book_author", Book.id_author)

Index("ix_book_alt_title_book", BookAltTitle.id_book)

Index("ix_book_tag_tag_book", book_tag.c.id_tag, book_tag.c.id_book)

Index("ix_followed_book", Followed.id_book)
Index("ix_read_chapter_chapter", ReadChapter.id_chapter)
Index("ix_read_user_time", ReadChapter.id_user, ReadChapter.read_at)

Index(
    "ix_chapter_book_latest_release",
    Chapter.id_book,
    func.coalesce(Chapter.published_on, Chapter.discovered_at).desc(),
    Chapter.number.desc(),
)
