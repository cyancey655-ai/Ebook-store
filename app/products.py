"""Static product catalog plus price helpers shared with dynamic books.

Books added through /admin live in the database (see app/db.py).  The original
book remains here so the storefront, checkout, and download keep working even
before DATABASE_URL is configured.
"""
import os
from decimal import Decimal, InvalidOperation

PRODUCTS = {
    "princess-fairy-baby-dragon": {
        "title": "The Princess, the Fairy, and the Baby Dragon",
        "author": "Charity Lynn Yancey",
        "ages": "Ages 2–5",
        "blurb": (
            "Princess Poppy loves twirling, singing, and strawberry cake. "
            "Pippa the tiny fairy sprinkles sparkles wherever she flutters. "
            "And Bramble the baby dragon has a problem — when he tries to "
            "breathe fire, only glitter comes out! Join the three friends on "
            "a gentle, giggly adventure through the Whispering Meadow, across "
            "the Giggling Brook, and up the Sleepy Mountain to help Bramble "
            "find his fire. A cozy bedtime story about friendship and helping "
            "each other shine."
        ),
        "details": "12-page full-color picture book · PDF ebook · yours to keep and re-read",
        "cover": "img/cover.webp",
        "file": "princess-fairy-baby-dragon.pdf",
        "download_name": "The-Princess-the-Fairy-and-the-Baby-Dragon.pdf",
        "source": "static",
        "active": True,
        # Price comes from this env var so it can be changed without a code edit.
        "price_env": "STORE_PRICE_USD",
        "default_price": "4.99",
    },
}


def get_static_product(slug):
    product = PRODUCTS.get(slug)
    return dict(product) if product is not None else None


# Backwards-compatible name used by older code/tests.
def get_product(slug):
    return get_static_product(slug)


def price_usd(product):
    """Current price for a static or dynamic product as a Decimal."""
    if product.get("price_cents") is not None:
        return (Decimal(int(product["price_cents"])) / Decimal(100)).quantize(
            Decimal("0.01")
        )
    if product.get("price_usd") is not None:
        return Decimal(str(product["price_usd"])).quantize(Decimal("0.01"))
    raw = os.environ.get(product["price_env"], product["default_price"])
    try:
        return Decimal(raw)
    except InvalidOperation:
        return Decimal(product["default_price"])


def price_cents(product):
    if product.get("price_cents") is not None:
        return int(product["price_cents"])
    return int((price_usd(product) * 100).to_integral_value())


def price_display(product):
    return f"${price_usd(product):.2f}"
