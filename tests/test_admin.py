import io
import os
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app
from app.downloads import make_download_token


PDF_BYTES = b"%PDF-1.4\n% test pdf\n%%EOF\n"
# Minimal PNG signature + IHDR-ish bytes; the app validates magic bytes.
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def csrf_from(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found")
    return match.group(1)


class AdminStoreTests(unittest.TestCase):
    def make_app(self, **overrides):
        config = {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "APP_BASE_URL": "https://ebook-store-vj3g.onrender.com",
            "STRIPE_SECRET_KEY": "",
            "ADMIN_USERNAME": "",
            "ADMIN_PASSWORD": "",
            "DATABASE_URL": "",
            "SESSION_COOKIE_SECURE": False,
        }
        config.update(overrides)
        return create_app(config_overrides=config)

    def make_admin_app(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "books.db")
        app = self.make_app(
            DATABASE_URL=f"sqlite:///{db_path}",
            ADMIN_USERNAME="charity",
            ADMIN_PASSWORD="test-password",
            STRIPE_SECRET_KEY="sk_test_mocked",
        )
        return app

    def login(self, client):
        response = client.get("/admin/login")
        self.assertEqual(response.status_code, 200)
        token = csrf_from(response.get_data(as_text=True))
        response = client.post(
            "/admin/login",
            data={
                "csrf_token": token,
                "username": "charity",
                "password": "test-password",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/", response.headers["Location"])
        return response

    def test_storefront_and_admin_disabled_without_setup(self):
        app = self.make_app()
        client = app.test_client()

        storefront = client.get("/")
        self.assertEqual(storefront.status_code, 200)
        self.assertIn(
            "The Princess, the Fairy, and the Baby Dragon",
            storefront.get_data(as_text=True),
        )

        admin = client.get("/admin/")
        self.assertEqual(admin.status_code, 503)
        body = admin.get_data(as_text=True)
        self.assertIn("Admin setup needed", body)
        self.assertIn("ADMIN_PASSWORD is not set", body)
        self.assertIn("DATABASE_URL is not set", body)

    def test_admin_disabled_without_database_even_with_password(self):
        app = self.make_app(
            ADMIN_USERNAME="charity",
            ADMIN_PASSWORD="test-password",
            DATABASE_URL="",
        )
        response = app.test_client().get("/admin/")
        self.assertEqual(response.status_code, 503)
        self.assertIn(
            "DATABASE_URL is not set", response.get_data(as_text=True)
        )

    def test_admin_add_book_storefront_cover_checkout_download_edit_delete(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)

        dashboard = client.get("/admin/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Add a new book", dashboard.get_data(as_text=True))

        new_page = client.get("/admin/books/new")
        self.assertEqual(new_page.status_code, 200)
        token = csrf_from(new_page.get_data(as_text=True))

        response = client.post(
            "/admin/books/new",
            data={
                "csrf_token": token,
                "title": "Moonlight Test Book",
                "author": "Charity Lynn Yancey",
                "ages": "Ages 3-6",
                "price": "6.50",
                "blurb": "A small test story about moonlight.",
                "details": "PDF ebook",
                "active": "1",
                "pdf": (io.BytesIO(PDF_BYTES), "moonlight.pdf"),
                "cover": (io.BytesIO(PNG_BYTES), "moonlight.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)

        storefront = client.get("/")
        body = storefront.get_data(as_text=True)
        self.assertIn("Moonlight Test Book", body)
        self.assertIn("$6.50", body)
        self.assertIn("/covers/moonlight-test-book", body)

        cover = client.get("/covers/moonlight-test-book")
        self.assertEqual(cover.status_code, 200)
        self.assertEqual(cover.mimetype, "image/png")
        self.assertEqual(cover.data, PNG_BYTES)

        fake_session = SimpleNamespace(
            url="https://checkout.stripe.com/test-session"
        )
        with patch(
            "app.routes.payments.create_checkout_session",
            return_value=fake_session,
        ) as create_session:
            checkout = client.post("/buy/moonlight-test-book")
        self.assertEqual(checkout.status_code, 303)
        self.assertEqual(
            checkout.headers["Location"],
            "https://checkout.stripe.com/test-session",
        )
        args = create_session.call_args.args
        self.assertEqual(args[1]["title"], "Moonlight Test Book")
        self.assertEqual(args[2], "moonlight-test-book")
        self.assertEqual(args[3], 650)

        token_value = make_download_token(
            app.config["SECRET_KEY"], "moonlight-test-book", "cs_test_123"
        )
        paid_session = SimpleNamespace(
            id="cs_test_123",
            payment_status="paid",
            metadata={"product_slug": "moonlight-test-book"},
        )
        with patch(
            "app.routes.payments.retrieve_checkout_session",
            return_value=paid_session,
        ):
            success = client.get("/success?session_id=cs_test_123")
        self.assertEqual(success.status_code, 200)
        self.assertIn(
            "Moonlight Test Book", success.get_data(as_text=True)
        )
        self.assertIn("/download/", success.get_data(as_text=True))

        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertEqual(download.data, PDF_BYTES)

        # Edit metadata/price without replacing files.
        edit_page = client.get("/admin/books/moonlight-test-book/edit")
        self.assertEqual(edit_page.status_code, 200)
        token = csrf_from(edit_page.get_data(as_text=True))
        response = client.post(
            "/admin/books/moonlight-test-book/edit",
            data={
                "csrf_token": token,
                "title": "Moonlight Test Book Revised",
                "author": "Charity Lynn Yancey",
                "ages": "Ages 4-7",
                "price": "7.25",
                "blurb": "A revised test story.",
                "details": "PDF ebook, revised",
                "active": "1",
            },
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        body = client.get("/").get_data(as_text=True)
        self.assertIn("Moonlight Test Book Revised", body)
        self.assertIn("$7.25", body)

        # Hide it: storefront/checkout stop offering it, but a signed download
        # token still works for a verified buyer.
        dashboard = client.get("/admin/")
        token = csrf_from(dashboard.get_data(as_text=True))
        response = client.post(
            "/admin/books/moonlight-test-book/toggle",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        storefront_body = client.get("/").get_data(as_text=True)
        self.assertNotIn("<h2>Moonlight Test Book Revised</h2>", storefront_body)
        self.assertNotIn("/covers/moonlight-test-book", storefront_body)
        self.assertEqual(client.post("/buy/moonlight-test-book").status_code, 404)
        download = client.get(f"/download/{token_value}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, PDF_BYTES)

        # Delete it.
        dashboard = client.get("/admin/")
        token = csrf_from(dashboard.get_data(as_text=True))
        response = client.post(
            "/admin/books/moonlight-test-book/delete",
            data={"csrf_token": token, "confirm_delete": "1"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get("/covers/moonlight-test-book").status_code, 404)
        self.assertEqual(client.get(f"/download/{token_value}").status_code, 404)

    def test_admin_rejects_bad_uploads_and_csrf(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)

        # Missing CSRF is rejected.
        response = client.post(
            "/admin/books/new",
            data={"title": "No CSRF"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)

        new_page = client.get("/admin/books/new")
        token = csrf_from(new_page.get_data(as_text=True))
        response = client.post(
            "/admin/books/new",
            data={
                "csrf_token": token,
                "title": "Bad Files",
                "author": "Charity Lynn Yancey",
                "ages": "Ages 2-5",
                "price": "4.99",
                "blurb": "Bad upload test.",
                "details": "PDF ebook",
                "active": "1",
                "pdf": (io.BytesIO(b"not a pdf"), "bad.pdf"),
                "cover": (io.BytesIO(b"not an image"), "bad.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("must be a real PDF", body)
        self.assertIn("cover must be a JPG, PNG, GIF, or WebP", body)
        self.assertNotIn("Bad Files", client.get("/").get_data(as_text=True))

    def test_logout_requires_post_and_csrf(self):
        app = self.make_admin_app()
        client = app.test_client()
        self.login(client)
        dashboard = client.get("/admin/")
        token = csrf_from(dashboard.get_data(as_text=True))
        response = client.post(
            "/admin/logout", data={"csrf_token": token}, follow_redirects=False
        )
        self.assertEqual(response.status_code, 302)
        response = client.get("/admin/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login", response.headers["Location"])


if __name__ == "__main__":
    unittest.main()
