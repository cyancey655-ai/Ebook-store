import unittest
from unittest.mock import patch

from app import payments


class PaymentTests(unittest.TestCase):
    def test_checkout_allows_promotion_codes_for_free_test(self):
        config = {
            "STRIPE_SECRET_KEY": "sk_test_mocked",
            "APP_BASE_URL": "https://ebook-store-vj3g.onrender.com",
            "STRIPE_TAX_CODE": "txcd_10000000",
        }
        product = {
            "title": "Test Book",
            "author": "Charity Lynn Yancey",
            "ages": "Adults",
        }
        with patch.object(
            payments.stripe.checkout.Session, "create"
        ) as create:
            payments.create_checkout_session(config, product, "test-book", 499)
        self.assertTrue(create.call_args.kwargs["allow_promotion_codes"])


if __name__ == "__main__":
    unittest.main()
