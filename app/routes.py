"""Storefront, checkout, payment verification, and download delivery."""
import io
import os

import stripe
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from itsdangerous import BadSignature, SignatureExpired

from . import db, downloads, payments, products
from .config import FILES_DIR

bp = Blueprint("store", __name__)


def _dynamic_books(active_only=True):
    """Dynamic books, or [] if permanent storage is not available.

    The built-in book must keep selling before DATABASE_URL is configured and
    during a temporary database outage.
    """
    if not db.database_configured(current_app.config):
        return []
    try:
        return db.list_dynamic_books(
            current_app.config, active_only=active_only
        )
    except db.DatabaseUnavailable as exc:
        current_app.logger.warning("Dynamic book catalog unavailable: %s", exc)
        return []


def _get_product(slug, active_only=True, include_pdf=False, include_file=False):
    static_product = products.get_static_product(slug)
    if static_product is not None:
        return static_product
    if not db.database_configured(current_app.config):
        return None
    try:
        return db.get_dynamic_book(
            current_app.config,
            slug,
            active_only=active_only,
            include_pdf=include_pdf,
            include_file=include_file,
        )
    except db.DatabaseUnavailable as exc:
        current_app.logger.warning("Dynamic book lookup unavailable: %s", exc)
        return None


def _cover_url(slug, product):
    if product.get("source") == "dynamic":
        return url_for("store.cover", slug=slug)
    return url_for("static", filename=product["cover"])


def _with_format_labels(product):
    product = dict(product)
    product_format = products.product_format(product)
    info = products.PRODUCT_FORMATS[product_format]
    product["format"] = product_format
    product["product_format"] = product_format
    product["format_label"] = info["label"]
    product["format_short_label"] = info["short_label"]
    product["download_label"] = info["download_label"]
    return product


def _catalog():
    """Storefront view of the static book plus active dynamic books."""
    items = []
    for slug, product in products.PRODUCTS.items():
        product = _with_format_labels(product)
        items.append(
            {
                "slug": slug,
                "product": product,
                "price": products.price_display(product),
                "cover_url": _cover_url(slug, product),
            }
        )
    for product in _dynamic_books(active_only=True):
        product = _with_format_labels(product)
        slug = product["slug"]
        items.append(
            {
                "slug": slug,
                "product": product,
                "price": products.price_display(product),
                "cover_url": _cover_url(slug, product),
            }
        )
    return items


@bp.route("/sw.js")
def service_worker():
    """Serve the PWA worker from the root so it can cover store and admin."""
    response = send_from_directory(
        current_app.static_folder,
        "sw.js",
        mimetype="application/javascript",
    )
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


def _icon_png(size, maskable=False):
    from PIL import Image, ImageOps

    cover_path = os.path.join(
        current_app.static_folder, "img", "cover.webp"
    )
    with Image.open(cover_path) as cover:
        cover = cover.convert("RGB")
        if maskable:
            inner = int(size * 0.78)
            artwork = ImageOps.fit(
                cover, (inner, inner), method=Image.Resampling.LANCZOS
            )
            icon = Image.new("RGB", (size, size), (142, 36, 170))
            icon.paste(artwork, ((size - inner) // 2, (size - inner) // 2))
        else:
            icon = ImageOps.fit(
                cover, (size, size), method=Image.Resampling.LANCZOS
            )
    output = io.BytesIO()
    icon.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


@bp.route("/icons/icon-<int:size>.png")
def icon(size):
    if size not in (192, 512):
        abort(404)
    response = send_file(
        _icon_png(size), mimetype="image/png", max_age=86400
    )
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@bp.route("/icons/icon-maskable-<int:size>.png")
def maskable_icon(size):
    if size not in (192, 512):
        abort(404)
    response = send_file(
        _icon_png(size, maskable=True),
        mimetype="image/png",
        max_age=86400,
    )
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@bp.route("/")
def index():
    return render_template(
        "index.html",
        catalog=_catalog(),
        checkout_ready=current_app.config["STRIPE_SECRET_KEY"] != "",
    )


@bp.route("/covers/<slug>")
def cover(slug):
    if not db.database_configured(current_app.config):
        abort(404)
    try:
        product = db.get_dynamic_book(
            current_app.config,
            slug,
            active_only=False,
            include_cover=True,
        )
    except db.DatabaseUnavailable:
        abort(404)
    if product is None or not product.get("cover_data"):
        abort(404)
    if not product.get("active") and not session.get("admin_authenticated"):
        abort(404)
    response = send_file(
        io.BytesIO(product["cover_data"]),
        mimetype=product.get("cover_mimetype") or "application/octet-stream",
        as_attachment=False,
        download_name=product.get("cover_filename") or f"{slug}-cover",
    )
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@bp.route("/buy/<slug>", methods=["POST"])
def buy(slug):
    product = _get_product(slug, active_only=True)
    if product is None:
        abort(404)
    product = _with_format_labels(product)
    if not current_app.config["STRIPE_SECRET_KEY"]:
        flash("Checkout isn't set up yet — please check back soon!", "info")
        return redirect(url_for("store.index"))
    try:
        session = payments.create_checkout_session(
            current_app.config,
            product,
            slug,
            products.price_cents(product),
        )
    except stripe.error.StripeError:
        flash(
            "Sorry — checkout hit a snag. Please try again in a little while.",
            "error",
        )
        return redirect(url_for("store.index"))
    return redirect(session.url, code=303)


@bp.route("/success")
def success():
    session_id = request.args.get("session_id", "")
    if not session_id:
        return render_template(
            "message.html",
            title="Hmm, no order found",
            message=(
                "We couldn't find a payment to check. If you just bought the "
                "book, please use the download link from your checkout — or "
                "head back to the shop and try again."
            ),
        )
    if not current_app.config["STRIPE_SECRET_KEY"]:
        return render_template(
            "message.html",
            title="Checkout isn't set up yet",
            message="This shop isn't taking payments yet — please check back soon!",
        )
    try:
        session = payments.retrieve_checkout_session(current_app.config, session_id)
    except stripe.error.StripeError:
        return render_template(
            "message.html",
            title="We couldn't verify that payment",
            message=(
                "Something went wrong while checking your payment with Stripe. "
                "If your card was charged, please don't buy again — reach out "
                "and we'll sort it out."
            ),
        )
    slug = (session.metadata or {}).get("product_slug", "")
    # Include inactive dynamic books here: hiding a book after purchase should
    # not prevent a verified buyer from receiving their download.
    product = _get_product(slug, active_only=False)
    if product is not None:
        product = _with_format_labels(product)
    if product is None or session.payment_status != "paid":
        return render_template(
            "message.html",
            title="Payment not completed",
            message=(
                "It doesn't look like that payment went through, so there's "
                "nothing to download yet. Your card has not been charged for "
                "an unfinished checkout."
            ),
        )
    token = downloads.make_download_token(
        current_app.config["SECRET_KEY"], slug, session.id
    )
    hours = max(1, current_app.config["DOWNLOAD_TOKEN_MAX_AGE"] // 3600)
    return render_template(
        "success.html",
        product=product,
        download_url=url_for("store.download", token=token),
        valid_hours=hours,
    )


@bp.route("/cancel")
def cancel():
    return render_template("cancel.html")


@bp.route("/download/<token>")
def download(token):
    try:
        payload = downloads.read_download_token(
            current_app.config["SECRET_KEY"],
            token,
            current_app.config["DOWNLOAD_TOKEN_MAX_AGE"],
        )
    except SignatureExpired:
        return render_template(
            "message.html",
            title="That download link has expired",
            message=(
                "Download links are only good for a little while to keep the "
                "book safe. If you're the buyer, please check your email "
                "receipt or get in touch and we'll send a fresh link."
            ),
        ), 403
    except BadSignature:
        abort(404)

    slug = payload.get("slug", "")
    # Hidden books still download for a verified buyer (active_only=False).
    product = _get_product(slug, active_only=False, include_file=True)
    if product is None:
        abort(404)
    product = _with_format_labels(product)
    format_info = products.PRODUCT_FORMATS[product["format"]]
    download_name = product.get("download_name") or (
        f"{slug}{format_info['extension']}"
    )
    if not download_name.lower().endswith(format_info["extension"]):
        download_name = (
            os.path.splitext(download_name)[0] + format_info["extension"]
        )

    if product.get("source") == "dynamic":
        file_data = product.get("file_data") or product.get("pdf_data")
        if not file_data:
            abort(404)
        return send_file(
            io.BytesIO(file_data),
            mimetype=product.get("file_mimetype")
            or product.get("pdf_mimetype")
            or format_info["mimetype"],
            as_attachment=True,
            download_name=download_name,
        )

    path = os.path.join(FILES_DIR, product["file"])
    if not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype=format_info["mimetype"],
        as_attachment=True,
        download_name=download_name,
    )


@bp.route("/healthz")
def healthz():
    return "ok", 200
