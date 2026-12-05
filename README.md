# Charity's Ebook Store

A small, real online shop where Charity sells ebooks and audiobooks from her **own** website —
no Amazon, no eBay. Buyers pay through Stripe Checkout (using Charity's
existing Stripe account) and get their PDF or MP3 download right after payment is
verified.

**Built-in first book:** *The Princess, the Fairy, and the Baby Dragon* by
Charity Lynn Yancey.

**Live store:** https://ebook-store-vj3g.onrender.com

**Admin page after setup/deploy:** https://ebook-store-vj3g.onrender.com/admin

## What was built

| Piece | Where |
|---|---|
| Storefront (covers, blurbs, ages, prices, buy buttons) | `app/routes.py` → `/`, `app/templates/index.html` |
| Built-in product catalog | `app/products.py` |
| Admin login/dashboard/add/edit/hide/delete | `app/admin.py` → `/admin` |
| Permanent dynamic-book storage | `app/db.py` (`DATABASE_URL`) |
| Real Stripe Checkout session creation | `app/payments.py`, route `POST /buy/<slug>` |
| Payment verification before delivery | route `GET /success` |
| Signed, expiring download links | `app/downloads.py`, route `GET /download/<token>` |
| Dynamic cover delivery | route `GET /covers/<slug>` |
| Built-in ebook file | `files/princess-fairy-baby-dragon.pdf` |
| Settings/secrets from environment | `app/config.py`, `.env.example` |
| Render deploy config | `render.yaml`, `Procfile`, `wsgi.py` |

## How buying works

1. Buyer clicks **Buy now** → the app creates a real Stripe Checkout Session
   and sends them to Stripe's payment page.
2. **No Stripe product or price needs to be created in the dashboard** — the
   app sends the book's name, description, and amount inline (`price_data`)
   with each checkout, including the tax code her Managed Payments account
   requires.
3. Stripe sends the buyer back to `/success`. The app asks Stripe directly
   (server-side) whether that session's `payment_status` is really `paid`.
   No webhook is needed, and nobody can fake their way to a download by
   just visiting the success page.
4. Only after Stripe confirms payment does the buyer see a download button
   labeled for the product format (PDF ebook or MP3 audiobook).
   The link contains a signed token that expires (24 hours by default), so
   the book file is never sitting at a public, permanent, guessable URL.

This works for both the built-in book and active books added through admin.
Hiding an admin-added book after a purchase does not block a verified buyer's
download.

## Admin page

`/admin` lets Charity:

- log in with credentials from environment variables;
- add a book with title, author, ages, blurb, details, USD price, format
  (PDF ebook or MP3 audiobook), matching book-file upload,
  and cover upload;
- edit an admin-added book's metadata/price/format and optionally replace its
  book file (a replacement file is required when changing PDF ↔ MP3) or
  cover;
- show/hide an admin-added book; and
- delete an admin-added book after confirmation.

Admin-added PDF/MP3 book files and covers are stored as bytes in the database. This is
Existing databases migrate automatically: a `product_format` column is added
with default `pdf`, so previously uploaded ebooks keep working unchanged. The
original `pdf_*` storage columns now hold either format's bytes/filename/
mimetype; no large-file copy or manual migration is needed.
important on Render's free tier because its filesystem is ephemeral: files
saved only to local disk would disappear on restart/redeploy.

### Required admin environment variables

Set these in Render's ebook-store **Environment** tab. Do not paste real
secrets into chat or commit them to GitHub.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Permanent Postgres URL (for example Neon). `postgres://` is normalized to `postgresql://`. SQLite URLs work locally/for tests. |
| `ADMIN_USERNAME` | Username Charity will type at `/admin`. |
| `ADMIN_PASSWORD` | Password Charity will type at `/admin`. There is no default password in code. |
| `SECURE_COOKIES` | Set to `1` in production so the admin session cookie is HTTPS-only. |

If `ADMIN_USERNAME`, `ADMIN_PASSWORD`, or `DATABASE_URL` is missing, `/admin`
shows a setup-needed message and stays disabled. The public storefront and
built-in book checkout/download continue to work without the database.

Upload limits default to 25 MB for a PDF ebook, 100 MB for an MP3 audiobook,
5 MB for a cover, and 110 MB total. They can be changed with
`MAX_PDF_UPLOAD_MB`, `MAX_AUDIO_UPLOAD_MB`, `MAX_COVER_UPLOAD_MB`, and
`MAX_UPLOAD_MB`. Covers must be real JPG, PNG, GIF, or WebP images; PDF
uploads must have PDF magic bytes and MP3 uploads must have an ID3 header or
valid MPEG audio frame header, with matching extensions.

## Graceful "not configured" modes

- If `STRIPE_SECRET_KEY` is not set, pages render and books/prices show, but
  buy buttons are disabled and read **"Checkout not configured yet."**
- If `DATABASE_URL` is not set, the built-in book still renders and can be
  bought/downloaded; only admin-added books are unavailable.
- If admin credentials are not set, `/admin` is disabled with setup guidance.

## Run it locally

```bash
cd ~/workspace/ebook-store
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # optional; defaults work without it
python wsgi.py              # then open http://localhost:5000
```

For a local admin test, set for example:

```bash
DATABASE_URL=sqlite:///instance/ebook-store.db
ADMIN_USERNAME=charity
ADMIN_PASSWORD=choose-a-local-test-password
```

Environment variables (see `.env.example` for the full list):

- `SECRET_KEY` — signs sessions/download tokens; long random string in production.
- `APP_BASE_URL` — public URL of the deployed app (Stripe redirect target).
  For the live store this must be `https://ebook-store-vj3g.onrender.com`.
- `STRIPE_SECRET_KEY` — secret key from Charity's Stripe account. Empty = shop
  runs in "not configured" mode.
- `STORE_PRICE_USD` — built-in book price, currently `$4.99`.
- `STRIPE_TAX_CODE` — defaults to `txcd_10000000`.
- `DOWNLOAD_TOKEN_MAX_AGE` — download-link lifetime in seconds (default 86400).
- `DATABASE_URL`, `ADMIN_USERNAME`, `ADMIN_PASSWORD` — admin setup above.
- `SECURE_COOKIES=1` — production HTTPS session-cookie setting.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests use a temporary SQLite database and mock Stripe Checkout creation;
they do not make a real purchase.

## Remaining deploy/setup steps

The admin code is built locally but **not pushed or deployed** by this change.
To make it live, Charity needs a one-step-at-a-time walkthrough to:

1. Create/choose a permanent Postgres database (for example a Neon project for
   the ebook store) and copy its connection string directly into Render as
   `DATABASE_URL` — not into chat.
2. In Render's ebook-store Environment tab, add `ADMIN_USERNAME` and
   `ADMIN_PASSWORD` with values Charity chooses, confirm `SECURE_COOKIES=1`,
   and confirm `APP_BASE_URL=https://ebook-store-vj3g.onrender.com`.
3. Upload/push the updated code to the `cyancey655-ai/Ebook-store` GitHub repo
   using a temporary token that is deleted afterward, or another approved
   upload method.
4. In Render, save environment changes and deploy the latest commit
   (Manual Deploy if auto-deploy does not run).
5. Open `https://ebook-store-vj3g.onrender.com/admin`, log in, and add a test
   book or the next real book.
6. Verify the new book appears on the storefront, its cover loads, Buy now
   reaches Stripe Checkout at the right price, and—when Charity is ready—the
   real $4.99 test purchase/download still works.
7. After the real test purchase works, expire/replace the duplicated Stripe
   key that was exposed in chat on 2026-11-26, update Render, redeploy, and
   verify checkout again.
