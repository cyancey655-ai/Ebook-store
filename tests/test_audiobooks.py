import io
import os
import re
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app, db, payments
from app.downloads import make_download_token


PDF_BYTES = b"%PDF-1.4\n% test pdf\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
# ID3v2 header (10 bytes) followed by an MPEG-1 Layer III frame header.
MP3_BYTES = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 64
# Raw MPEG frame without an ID3 tag.
MP3_FRAME_BYTES = b"\xff\xfb\x90\x00" + b"\x00" * 64


def csrf_from(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found")
    return match.group(1)


class AudiobookStoreTests(unittest.TestCase):
    def make_admin_app(self, db_path=None):
        if db_path is None:
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            db_path = os.path.join(tmp.name, "books.db")
        return create_app(
            config_overrides={
                "TESTING": True,
                "SECRET_KEY": "test-secret",
                "APP_BASE_URL": "https://ebook-store-vj3g.onrender.com",
                "STRIPE_SECRET_KEY": "sk_test_mocked",
                "ADMIN_USERNAME": "charity",
                "ADMIN_PASSWORD": "test-password",
                "DATABASE_URL": f"sqlite:///{db_path}",
                "SESSION_COOKIE_SECURE": False,
            }
        )

    def login(self, client):
        response = client.get("/admin/login")
        token = csrf_from(response.get_data(as_text=True))
        response = client.post(
            "/admin/login",
            data={
                "csrf_token": token,
                "username": "charity",
                "password": "test-password",
            },
        )
        self.assertEqual(response.status_code, 302)

    def add_book(self, client, *, title, fmt, file_bytes, filename, price="9.99"):
        page = client.get("/admin/books/new")
        token = csrf_from(page.get_data(as_text=True))
        return client.post(
            "/admin/books/new",
            data={
                "csrf_token": token,
                "title": title,
                "author": "Charity Lynn Yancey",
                "ages": "Adults",
                "price": price,
                "blurb": "A test thriller.",
                "details": "MP3 audiobook" if fmt == "mp3" else "PDF ebook",
                "format": fmt,
                "active": "1",
                "book_file": (io.BytesIO(file_bytes), filename),
                "cover": (io.BytesIO(PNG_BYTES), "cover.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=False,
        )

    def test_mp3_audiobook_storefront_checkout_success_download_and_hide(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)

        response = self.add_book(
            client,
            title="Velvet Test Audiobook",
            fmt="mp3",
            file_bytes=MP3_BYTES,
            filename="velvet-test.mp3",
        )
        self.assertEqual(response.status_code, 302)

        body = client.get("/").get_data(as_text=True)
        self.assertIn("Velvet Test Audiobook", body)
        self.assertIn("Audiobook (MP3)", body)
        self.assertIn("$9.99", body)
        # Existing static PDF remains listed/labeled as a PDF.
        self.assertIn("The Princess, the Fairy, and the Baby Dragon", body)
        self.assertIn("Ebook (PDF)", body)

        fake_session = SimpleNamespace(url="https://checkout.stripe.com/test")
        with patch(
            "app.routes.payments.create_checkout_session",
            return_value=fake_session,
        ) as create_session:
            checkout = client.post("/buy/velvet-test-audiobook")
        self.assertEqual(checkout.status_code, 303)
        product = create_session.call_args.args[1]
        self.assertEqual(product["format"], "mp3")
        self.assertEqual(product["format_label"], "Audiobook (MP3)")

        token_value = make_download_token(
            app.config["SECRET_KEY"], "velvet-test-audiobook", "cs_test_mp3"
        )
        paid_session = SimpleNamespace(
            id="cs_test_mp3",
            payment_status="paid",
            metadata={"product_slug": "velvet-test-audiobook"},
        )
        with patch(
            "app.routes.payments.retrieve_checkout_session",
            return_value=paid_session,
        ):
            success = client.get("/success?session_id=cs_test_mp3")
        self.assertEqual(success.status_code, 200)
        self.assertIn(
            "Download your audiobook (MP3)", success.get_data(as_text=True)
        )

        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "audio/mpeg")
        self.assertEqual(download.data, MP3_BYTES)
        self.assertIn(
            "velvet-test.mp3", download.headers["Content-Disposition"]
        )

        # Hidden: no storefront/checkout, but verified-buyer download remains.
        dashboard = client.get("/admin/")
        self.assertIn("Audiobook (MP3)", dashboard.get_data(as_text=True))
        token = csrf_from(dashboard.get_data(as_text=True))
        client.post(
            "/admin/books/velvet-test-audiobook/toggle",
            data={"csrf_token": token},
        )
        body = client.get("/").get_data(as_text=True)
        self.assertNotIn("<h2>Velvet Test Audiobook</h2>", body)
        self.assertEqual(
            client.post("/buy/velvet-test-audiobook").status_code, 404
        )
        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "audio/mpeg")
        self.assertEqual(download.data, MP3_BYTES)

    def test_raw_mp3_frame_accepted_and_fake_mp3_rejected(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)

        response = self.add_book(
            client,
            title="Raw Frame Audiobook",
            fmt="mp3",
            file_bytes=MP3_FRAME_BYTES,
            filename="raw-frame.mp3",
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(
            "Raw Frame Audiobook", client.get("/").get_data(as_text=True)
        )

        for title, data, filename in [
            ("Fake Audiobook", b"not an mp3 at all", "fake.mp3"),
            ("Wrong Extension", MP3_BYTES, "wrong.pdf"),
            ("Pdf As Audio", PDF_BYTES, "book.mp3"),
        ]:
            response = self.add_book(
                client,
                title=title,
                fmt="mp3",
                file_bytes=data,
                filename=filename,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(
                "must be a real MP3", response.get_data(as_text=True)
            )
            self.assertNotIn(
                f"<h2>{title}</h2>", client.get("/").get_data(as_text=True)
            )

    def test_audio_size_limit(self):
        app = self.make_admin_app()
        app.config["MAX_AUDIO_UPLOAD_BYTES"] = 16
        client = app.test_client()
        self.login(client)
        response = self.add_book(
            client,
            title="Too Big Audiobook",
            fmt="mp3",
            file_bytes=MP3_BYTES,
            filename="too-big.mp3",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "MP3 audiobook must be 16 bytes or smaller",
            response.get_data(as_text=True),
        )

    def test_edit_pdf_to_mp3_requires_and_accepts_replacement(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)
        response = self.add_book(
            client,
            title="Convertible Book",
            fmt="pdf",
            file_bytes=PDF_BYTES,
            filename="convertible.pdf",
            price="4.99",
        )
        self.assertEqual(response.status_code, 302)

        def edit(fmt, file_tuple=None):
            page = client.get("/admin/books/convertible-book/edit")
            token = csrf_from(page.get_data(as_text=True))
            data = {
                "csrf_token": token,
                "title": "Convertible Book",
                "author": "Charity Lynn Yancey",
                "ages": "Adults",
                "price": "9.99",
                "blurb": "A test thriller.",
                "details": "MP3 audiobook" if fmt == "mp3" else "PDF ebook",
                "format": fmt,
                "active": "1",
            }
            if file_tuple is not None:
                data["book_file"] = file_tuple
            return client.post(
                "/admin/books/convertible-book/edit",
                data=data,
                content_type="multipart/form-data",
                follow_redirects=False,
            )

        # Format change without a file is rejected and PDF remains intact.
        response = edit("mp3")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Choose the Audiobook (MP3) file when changing the book format",
            response.get_data(as_text=True),
        )
        book = db.get_dynamic_book(app.config, "convertible-book")
        self.assertEqual(book["format"], "pdf")

        # With a real MP3 it converts; download MIME/name follow.
        response = edit(
            "mp3", (io.BytesIO(MP3_BYTES), "convertible.mp3")
        )
        self.assertEqual(response.status_code, 302)
        book = db.get_dynamic_book(app.config, "convertible-book")
        self.assertEqual(book["format"], "mp3")
        self.assertEqual(book["file_mimetype"], "audio/mpeg")
        self.assertEqual(book["download_name"], "convertible.mp3")
        token_value = make_download_token(
            app.config["SECRET_KEY"], "convertible-book", "cs_test_convert"
        )
        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.mimetype, "audio/mpeg")
        self.assertEqual(download.data, MP3_BYTES)

        # Metadata-only edit keeps the MP3.
        response = edit("mp3")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            db.get_dynamic_book(app.config, "convertible-book")["format"],
            "mp3",
        )

    def test_legacy_database_without_format_column_migrates_as_pdf(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "legacy.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            CREATE TABLE dynamic_books (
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
        )
        conn.execute(
            """
            INSERT INTO dynamic_books (
                slug, title, author, ages, blurb, details, price_cents,
                active, pdf_data, pdf_filename, pdf_mimetype,
                cover_data, cover_filename, cover_mimetype
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-book",
                "Legacy Book",
                "Charity Lynn Yancey",
                "Adults",
                "Uploaded before audiobooks existed.",
                "PDF ebook",
                999,
                1,
                PDF_BYTES,
                "legacy.pdf",
                "application/pdf",
                PNG_BYTES,
                "legacy.png",
                "image/png",
            ),
        )
        conn.commit()
        conn.close()

        app = self.make_admin_app(db_path=db_path)
        client = app.test_client()
        body = client.get("/").get_data(as_text=True)
        self.assertIn("Legacy Book", body)
        self.assertIn("Ebook (PDF)", body)
        book = db.get_dynamic_book(app.config, "legacy-book")
        self.assertEqual(book["format"], "pdf")
        self.assertEqual(book["download_name"], "legacy.pdf")

        token_value = make_download_token(
            app.config["SECRET_KEY"], "legacy-book", "cs_test_legacy"
        )
        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertEqual(download.data, PDF_BYTES)
        self.assertIn("legacy.pdf", download.headers["Content-Disposition"])

        conn = sqlite3.connect(db_path)
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(dynamic_books)")
        }
        conn.close()
        self.assertIn("product_format", columns)

    def test_checkout_description_adapts_to_format(self):
        config = {
            "STRIPE_SECRET_KEY": "sk_test_mocked",
            "APP_BASE_URL": "https://ebook-store-vj3g.onrender.com",
            "STRIPE_TAX_CODE": "txcd_10000000",
        }
        for fmt, expected in [
            ("pdf", "Ebook (PDF) by Charity Lynn Yancey · Adults"),
            ("mp3", "Audiobook (MP3) by Charity Lynn Yancey · Adults"),
            (None, "Ebook (PDF) by Charity Lynn Yancey · Adults"),
        ]:
            product = {
                "title": "Test Book",
                "author": "Charity Lynn Yancey",
                "ages": "Adults",
            }
            if fmt is not None:
                product["format"] = fmt
            with patch.object(
                payments.stripe.checkout.Session, "create"
            ) as create:
                payments.create_checkout_session(
                    config, product, "test-book", 999
                )
            description = create.call_args.kwargs["line_items"][0][
                "price_data"
            ]["product_data"]["description"]
            self.assertEqual(description, expected)


if __name__ == "__main__":
    unittest.main()
