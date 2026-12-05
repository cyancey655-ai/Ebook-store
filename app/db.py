"""Permanent storage for books added through the admin page.

Production uses Postgres through DATABASE_URL (for example Neon).  The PDF and
cover bytes live in the database because Render's free-tier filesystem is
ephemeral.  SQLite URLs are supported for local development and tests.

The existing built-in book does not depend on this module: if DATABASE_URL is
unset or temporarily unavailable, callers can fall back to the static catalog.
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import unquote, urlparse


class DatabaseNotConfigured(RuntimeError):
    pass


class DatabaseUnavailable(RuntimeError):
    pass


_METADATA_COLUMNS = """
    id, slug, title, author, ages, blurb, details, price_cents, active,
    pdf_filename, pdf_mimetype, cover_filename, cover_mimetype,
    created_at, updated_at
"""


def normalize_database_url(url):
    """Normalize common provider URLs without changing SQLite URLs."""
    url = (url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def database_url(config):
    return normalize_database_url(config.get("DATABASE_URL", ""))


def database_configured(config):
    return bool(database_url(config))


def _is_sqlite(url):
    return url.startswith("sqlite:")


def _sqlite_path(url):
    parsed = urlparse(url)
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        raise DatabaseUnavailable("Unsupported SQLite DATABASE_URL host.")
    path = unquote(parsed.path or "")
    if path in ("", "/:memory:"):
        return ":memory:"
    # sqlite:///relative.db -> relative.db
    # sqlite:////absolute/path.db -> /absolute/path.db
    if url.startswith("sqlite:////"):
        return path
    return path.lstrip("/")


@contextmanager
def _connect(config):
    url = database_url(config)
    if not url:
        raise DatabaseNotConfigured("DATABASE_URL is not set.")
    conn = None
    try:
        if _is_sqlite(url):
            path = _sqlite_path(url)
            if path != ":memory:":
                directory = os.path.dirname(os.path.abspath(path))
                os.makedirs(directory, exist_ok=True)
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
        elif url.startswith(("postgresql://", "postgres://")):
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:  # pragma: no cover - deployment guard
                raise DatabaseUnavailable(
                    "Postgres support is not installed (psycopg is missing)."
                ) from exc
            conn = psycopg.connect(url, row_factory=dict_row)
        else:
            raise DatabaseUnavailable(
                "DATABASE_URL must be a Postgres or SQLite URL."
            )
        yield conn
        conn.commit()
    except (DatabaseNotConfigured, DatabaseUnavailable):
        if conn is not None:
            conn.rollback()
        raise
    except Exception as exc:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        raise DatabaseUnavailable(str(exc)) from exc
    finally:
        if conn is not None:
            conn.close()


def _placeholder(config):
    return "?" if _is_sqlite(database_url(config)) else "%s"


def _schema_sql(config):
    if _is_sqlite(database_url(config)):
        return """
        CREATE TABLE IF NOT EXISTS dynamic_books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            ages TEXT NOT NULL,
            blurb TEXT NOT NULL,
            details TEXT NOT NULL,
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            active INTEGER NOT NULL DEFAULT 1,
            pdf_data BLOB NOT NULL,
            pdf_filename TEXT NOT NULL,
            pdf_mimetype TEXT NOT NULL DEFAULT 'application/pdf',
            cover_data BLOB NOT NULL,
            cover_filename TEXT NOT NULL,
            cover_mimetype TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    return """
    CREATE TABLE IF NOT EXISTS dynamic_books (
        id BIGSERIAL PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        author TEXT NOT NULL,
        ages TEXT NOT NULL,
        blurb TEXT NOT NULL,
        details TEXT NOT NULL,
        price_cents INTEGER NOT NULL CHECK (price_cents > 0),
        active BOOLEAN NOT NULL DEFAULT TRUE,
        pdf_data BYTEA NOT NULL,
        pdf_filename TEXT NOT NULL,
        pdf_mimetype TEXT NOT NULL DEFAULT 'application/pdf',
        cover_data BYTEA NOT NULL,
        cover_filename TEXT NOT NULL,
        cover_mimetype TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """


def init_db(config):
    """Create the dynamic-books table if a database is configured."""
    if not database_configured(config):
        return False
    with _connect(config) as conn:
        conn.execute(_schema_sql(config))
    return True


def _ensure_schema(conn, config):
    conn.execute(_schema_sql(config))


def _row_to_book(row, include_pdf=False, include_cover=False):
    if row is None:
        return None
    data = dict(row)
    price_cents = int(data["price_cents"])
    book = {
        "id": data["id"],
        "slug": data["slug"],
        "title": data["title"],
        "author": data["author"],
        "ages": data["ages"],
        "blurb": data["blurb"],
        "details": data["details"],
        "price_cents": price_cents,
        "price_usd": (Decimal(price_cents) / Decimal(100)).quantize(Decimal("0.01")),
        "active": bool(data["active"]),
        "source": "dynamic",
        "cover": None,
        "pdf_filename": data.get("pdf_filename"),
        "pdf_mimetype": data.get("pdf_mimetype") or "application/pdf",
        "cover_filename": data.get("cover_filename"),
        "cover_mimetype": data.get("cover_mimetype"),
        "download_name": data.get("pdf_filename") or f"{data['slug']}.pdf",
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    if include_pdf:
        pdf_data = data.get("pdf_data")
        book["pdf_data"] = bytes(pdf_data) if pdf_data is not None else None
    if include_cover:
        cover_data = data.get("cover_data")
        book["cover_data"] = bytes(cover_data) if cover_data is not None else None
    return book


def list_dynamic_books(config, active_only=True):
    if not database_configured(config):
        return []
    ph = _placeholder(config)
    sql = f"SELECT {_METADATA_COLUMNS} FROM dynamic_books"
    params = []
    if active_only:
        sql += f" WHERE active = {ph}"
        params.append(True if not _is_sqlite(database_url(config)) else 1)
    sql += " ORDER BY created_at DESC, id DESC"
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_book(row) for row in rows]


def get_dynamic_book(
    config, slug, active_only=False, include_pdf=False, include_cover=False
):
    if not database_configured(config) or not slug:
        return None
    ph = _placeholder(config)
    columns = _METADATA_COLUMNS
    if include_pdf:
        columns += ", pdf_data"
    if include_cover:
        columns += ", cover_data"
    sql = f"SELECT {columns} FROM dynamic_books WHERE slug = {ph}"
    params = [slug]
    if active_only:
        sql += f" AND active = {ph}"
        params.append(True if not _is_sqlite(database_url(config)) else 1)
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        row = conn.execute(sql, params).fetchone()
    return _row_to_book(row, include_pdf=include_pdf, include_cover=include_cover)


def slug_exists(config, slug):
    if not database_configured(config):
        return False
    ph = _placeholder(config)
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        row = conn.execute(
            f"SELECT 1 FROM dynamic_books WHERE slug = {ph}", (slug,)
        ).fetchone()
    return row is not None


def slugify(title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug or "book")[:80].strip("-") or "book"


def unique_slug(config, title, reserved_slugs=()):
    base = slugify(title)
    reserved = set(reserved_slugs or ())
    candidate = base
    suffix = 2
    while candidate in reserved or slug_exists(config, candidate):
        tail = f"-{suffix}"
        candidate = f"{base[: 80 - len(tail)].rstrip('-')}{tail}"
        suffix += 1
    return candidate


def create_dynamic_book(config, book):
    ph = _placeholder(config)
    columns = [
        "slug",
        "title",
        "author",
        "ages",
        "blurb",
        "details",
        "price_cents",
        "active",
        "pdf_data",
        "pdf_filename",
        "pdf_mimetype",
        "cover_data",
        "cover_filename",
        "cover_mimetype",
    ]
    values = [
        book["slug"],
        book["title"],
        book["author"],
        book["ages"],
        book["blurb"],
        book["details"],
        int(book["price_cents"]),
        True if not _is_sqlite(database_url(config)) else 1,
        book["pdf_data"],
        book["pdf_filename"],
        book.get("pdf_mimetype") or "application/pdf",
        book["cover_data"],
        book["cover_filename"],
        book["cover_mimetype"],
    ]
    placeholders = ", ".join([ph] * len(columns))
    sql = (
        f"INSERT INTO dynamic_books ({', '.join(columns)}) "
        f"VALUES ({placeholders})"
    )
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        conn.execute(sql, values)
    return get_dynamic_book(config, book["slug"])


def update_dynamic_book(config, slug, fields):
    """Update metadata and optionally replace PDF/cover bytes."""
    allowed = {
        "title",
        "author",
        "ages",
        "blurb",
        "details",
        "price_cents",
        "active",
        "pdf_data",
        "pdf_filename",
        "pdf_mimetype",
        "cover_data",
        "cover_filename",
        "cover_mimetype",
    }
    updates = {key: value for key, value in fields.items() if key in allowed}
    if not updates:
        return get_dynamic_book(config, slug)
    if "active" in updates and _is_sqlite(database_url(config)):
        updates["active"] = 1 if updates["active"] else 0
    ph = _placeholder(config)
    assignments = ", ".join(f"{key} = {ph}" for key in updates)
    sql = (
        f"UPDATE dynamic_books SET {assignments}, "
        f"updated_at = CURRENT_TIMESTAMP WHERE slug = {ph}"
    )
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        cursor = conn.execute(sql, [*updates.values(), slug])
        if cursor.rowcount == 0:
            return None
    return get_dynamic_book(config, slug)


def set_dynamic_book_active(config, slug, active):
    return update_dynamic_book(config, slug, {"active": bool(active)})


def delete_dynamic_book(config, slug):
    ph = _placeholder(config)
    with _connect(config) as conn:
        _ensure_schema(conn, config)
        cursor = conn.execute(
            f"DELETE FROM dynamic_books WHERE slug = {ph}", (slug,)
        )
        return cursor.rowcount > 0
