import json
import unittest

from app import create_app


class PwaTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(
            config_overrides={
                "TESTING": True,
                "SECRET_KEY": "test-secret",
                "STRIPE_SECRET_KEY": "",
                "DATABASE_URL": "",
                "ADMIN_USERNAME": "",
                "ADMIN_PASSWORD": "",
            }
        )
        self.client = self.app.test_client()

    def test_storefront_links_store_manifest_and_install_script(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"/static/manifest.webmanifest", response.data)
        self.assertIn(b"/static/js/install.js", response.data)
        self.assertIn(b'id="install-app"', response.data)

    def test_admin_links_admin_manifest(self):
        response = self.client.get("/admin/login")
        # Without test admin settings this is the setup page; either way it
        # must advertise the admin manifest so the admin app is installable.
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"/static/admin-manifest.webmanifest", response.data)

    def test_manifests_have_installable_icons_and_start_urls(self):
        store = json.loads(self.client.get("/static/manifest.webmanifest").data)
        admin = json.loads(
            self.client.get("/static/admin-manifest.webmanifest").data
        )
        self.assertEqual(store["start_url"], "/")
        self.assertEqual(admin["start_url"], "/admin")
        for manifest in (store, admin):
            sizes = {icon["sizes"] for icon in manifest["icons"]}
            self.assertIn("192x192", sizes)
            self.assertIn("512x512", sizes)

    def test_icons_are_pngs_at_manifest_sizes(self):
        for path in (
            "/icons/icon-192.png",
            "/icons/icon-512.png",
            "/icons/icon-maskable-192.png",
            "/icons/icon-maskable-512.png",
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/png")
            self.assertTrue(response.data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_service_worker_is_served_from_root_scope(self):
        response = self.client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.mimetype)
        self.assertIn(b"charity-books-v1", response.data)


if __name__ == "__main__":
    unittest.main()
