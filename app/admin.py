"""Admin login and book management.

Admin is intentionally disabled until ADMIN_USERNAME, ADMIN_PASSWORD, and
DATABASE_URL are configured in the environment.  Uploaded book files
(PDF ebooks or MP3 audiobooks) and covers are stored in the database, not on
Render's ephemeral filesystem.
"""
from __future__ import annotations

import hmac
import os
import secrets
from decimal import Decimal, InvalidOperation
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from . import db, products

bp = Blueprint("admin", __name__, url_prefix="/admin")

_IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _setup_problems():
    problems = []
    if not current_app.config.get("ADMIN_USERNAME"):
        problems.append("ADMIN_USERNAME is not set.")
    if not current_app.config.get("ADMIN_PASSWORD"):
        problems.append("ADMIN_PASSWORD is not set.")
    if not db.database_configured(current_app.config):
        problems.append(
            "DATABASE_URL is not set, so uploaded books would not be stored permanently."
        )
    return problems


def _admin_ready():
    return not _setup_problems()


def _csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _validate_csrf():
    expected = session.get("csrf_token", "")
    supplied = request.form.get("csrf_token", "")
    if not expected or not hmac.compare_digest(expected, supplied):
        abort(400, description="Invalid or missing CSRF token.")


def _is_logged_in():
    return bool(session.get("admin_authenticated"))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not _admin_ready():
            return _setup_response()
        if not _is_logged_in():
            return redirect(url_for("admin.login"))
        return view(*args, **kwargs)

    return wrapped


def _setup_response():
    return (
        render_template(
            "admin_setup.html",
            problems=_setup_problems(),
        ),
        503,
    )


@bp.route("/")
def dashboard():
    if not _admin_ready():
        return _setup_response()
    if not _is_logged_in():
        return redirect(url_for("admin.login"))
    try:
        books = db.list_dynamic_books(current_app.config, active_only=False)
        db_error = None
    except db.DatabaseUnavailable as exc:
        books = []
        db_error = str(exc)
    return render_template(
        "admin_dashboard.html",
        books=books,
        static_books=list(products.PRODUCTS.items()),
        csrf_token=_csrf_token(),
        db_error=db_error,
        price_display=products.price_display,
    )


@bp.route("/login", methods=["GET", "POST"])
def login():
    if not _admin_ready():
        return _setup_response()
    if _is_logged_in():
        return redirect(url_for("admin.dashboard"))

    error = None
    if request.method == "POST":
        _validate_csrf()
        supplied_username = request.form.get("username", "")
        supplied_password = request.form.get("password", "")
        expected_username = current_app.config.get("ADMIN_USERNAME", "")
        expected_password = current_app.config.get("ADMIN_PASSWORD", "")
        username_ok = hmac.compare_digest(
            supplied_username.encode("utf-8"), expected_username.encode("utf-8")
        )
        password_ok = hmac.compare_digest(
            supplied_password.encode("utf-8"), expected_password.encode("utf-8")
        )
        if username_ok and password_ok:
            # Rotate the session contents/token after authentication.
            session.clear()
            session["admin_authenticated"] = True
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash("Welcome back. You can add and manage books here.", "success")
            return redirect(url_for("admin.dashboard"))
        error = "That username or password was not correct."

    return render_template(
        "admin_login.html", csrf_token=_csrf_token(), error=error
    )


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    _validate_csrf()
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("store.index"))


def _clean_text(name, max_length):
    return request.form.get(name, "").strip()[:max_length]


def _parse_price(raw):
    try:
        price = Decimal((raw or "").strip())
    except (InvalidOperation, AttributeError):
        return None, "Enter a valid price, such as 4.99."
    if not price.is_finite():
        return None, "Enter a valid price, such as 4.99."
    if price <= 0:
        return None, "Price must be greater than $0."
    if price > Decimal("10000"):
        return None, "Price must be $10,000 or less."
    cents = price * 100
    if cents != cents.to_integral_value():
        return None, "Price can have at most two decimal places."
    return int(cents), None


def _read_upload(file_storage, max_bytes, label):
    if file_storage is None or not file_storage.filename:
        return None, None, f"Choose a {label} file."
    data = file_storage.read(max_bytes + 1)
    if len(data) > max_bytes:
        if max_bytes >= 1024 * 1024:
            limit = f"{max_bytes // (1024 * 1024)} MB"
        else:
            limit = f"{max_bytes} bytes"
        return None, None, f"The {label} must be {limit} or smaller."
    if not data:
        return None, None, f"The {label} file was empty."
    return data, secure_filename(file_storage.filename), None


def _is_mp3_data(data):
    """Recognize an ID3-tagged MP3 or a raw MPEG audio frame.

    Extension alone is not enough: an ID3v2 header must have a valid
    syncsafe size, and a raw frame must have a plausible MPEG audio header
    (frame sync, non-reserved version/layer, valid bitrate/sample-rate bits).
    """
    if len(data) >= 10 and data.startswith(b"ID3"):
        # ID3v2: version (2 bytes), flags (1), syncsafe size (4 bytes whose
        # high bits must all be clear).
        return data[3] != 0xFF and data[4] != 0xFF and all(
            byte < 0x80 for byte in data[6:10]
        )
    if len(data) < 4:
        return False
    header = int.from_bytes(data[:4], "big")
    frame_sync = (header >> 21) & 0x7FF
    version = (header >> 19) & 0x3
    layer = (header >> 17) & 0x3
    bitrate_index = (header >> 12) & 0xF
    sample_rate_index = (header >> 10) & 0x3
    return (
        frame_sync == 0x7FF
        and version != 0x1  # reserved
        and layer != 0x0  # reserved
        and bitrate_index not in (0x0, 0xF)
        and sample_rate_index != 0x3  # reserved
    )


def _validate_book_file(file_storage, product_format):
    product_format = products.normalize_product_format(product_format)
    if product_format == "mp3":
        data, filename, error = _read_upload(
            file_storage,
            int(current_app.config["MAX_AUDIO_UPLOAD_BYTES"]),
            "MP3 audiobook",
        )
        if error:
            return None, None, error
        if os.path.splitext(filename)[1].lower() != ".mp3" or not _is_mp3_data(
            data
        ):
            return (
                None,
                None,
                "The book file must be a real MP3 ending in .mp3.",
            )
        return data, filename, None

    data, filename, error = _read_upload(
        file_storage,
        int(current_app.config["MAX_PDF_UPLOAD_BYTES"]),
        "PDF",
    )
    if error:
        return None, None, error
    if os.path.splitext(filename)[1].lower() != ".pdf" or not data.startswith(
        b"%PDF-"
    ):
        return None, None, "The book file must be a real PDF ending in .pdf."
    return data, filename, None


def _validate_pdf(file_storage):
    """Backward-compatible wrapper for the original PDF-only validator."""
    return _validate_book_file(file_storage, "pdf")


def _uploaded_book_file():
    # New forms use book_file; accept the original pdf field name too.
    return request.files.get("book_file") or request.files.get("pdf")


def _detect_image_mimetype(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _validate_cover(file_storage):
    data, filename, error = _read_upload(
        file_storage,
        int(current_app.config["MAX_COVER_UPLOAD_BYTES"]),
        "cover image",
    )
    if error:
        return None, None, None, error
    extension = os.path.splitext(filename)[1].lower()
    detected = _detect_image_mimetype(data)
    if extension not in _IMAGE_TYPES or detected != _IMAGE_TYPES[extension]:
        return (
            None,
            None,
            None,
            "The cover must be a JPG, PNG, GIF, or WebP image.",
        )
    return data, filename, detected, None


def _book_form_values(existing=None):
    existing = existing or {}
    if request.method == "POST":
        return {
            "title": _clean_text("title", 200),
            "author": _clean_text("author", 200),
            "ages": _clean_text("ages", 80),
            "blurb": _clean_text("blurb", 5000),
            "details": _clean_text("details", 1000),
            "price": request.form.get("price", "").strip(),
            "format": request.form.get("format", "pdf").strip().lower() or "pdf",
            "active": request.form.get("active") == "1",
        }
    return {
        "title": existing.get("title", ""),
        "author": existing.get("author", ""),
        "ages": existing.get("ages", ""),
        "blurb": existing.get("blurb", ""),
        "details": existing.get("details", ""),
        "price": (
            f"{products.price_usd(existing):.2f}"
            if existing.get("price_cents") is not None
            else ""
        ),
        "format": products.product_format(existing) if existing else "pdf",
        "active": bool(existing.get("active", True)),
    }


def _validate_metadata(values):
    errors = []
    labels = {
        "title": "Title",
        "author": "Author",
        "ages": "Ages",
        "blurb": "Blurb",
        "details": "Details",
    }
    for field, label in labels.items():
        if not values[field]:
            errors.append(f"{label} is required.")
    if values.get("format") not in products.PRODUCT_FORMATS:
        errors.append("Choose either PDF ebook or MP3 audiobook format.")
    price_cents, price_error = _parse_price(values["price"])
    if price_error:
        errors.append(price_error)
    return price_cents, errors


@bp.route("/books/new", methods=["GET", "POST"])
@login_required
def new_book():
    values = _book_form_values()
    errors = []
    if request.method == "POST":
        _validate_csrf()
        values = _book_form_values()
        price_cents, errors = _validate_metadata(values)
        file_data, file_filename, file_error = _validate_book_file(
            _uploaded_book_file(), values["format"]
        )
        if file_error:
            errors.append(file_error)
        cover_data, cover_filename, cover_mimetype, cover_error = _validate_cover(
            request.files.get("cover")
        )
        if cover_error:
            errors.append(cover_error)

        if not errors:
            try:
                slug = db.unique_slug(
                    current_app.config,
                    values["title"],
                    reserved_slugs=products.PRODUCTS.keys(),
                )
                book = db.create_dynamic_book(
                    current_app.config,
                    {
                        "slug": slug,
                        "title": values["title"],
                        "author": values["author"],
                        "ages": values["ages"],
                        "blurb": values["blurb"],
                        "details": values["details"],
                        "price_cents": price_cents,
                        "format": values["format"],
                        "product_format": values["format"],
                        "file_data": file_data,
                        "file_filename": file_filename,
                        "file_mimetype": products.PRODUCT_FORMATS[
                            values["format"]
                        ]["mimetype"],
                        "pdf_data": file_data,
                        "pdf_filename": file_filename,
                        "pdf_mimetype": products.PRODUCT_FORMATS[
                            values["format"]
                        ]["mimetype"],
                        "cover_data": cover_data,
                        "cover_filename": cover_filename,
                        "cover_mimetype": cover_mimetype,
                    },
                )
            except db.DatabaseUnavailable as exc:
                errors.append(f"The book could not be saved: {exc}")
            else:
                if not values["active"]:
                    db.set_dynamic_book_active(current_app.config, slug, False)
                    book["active"] = False
                flash(f"“{book['title']}” was added to your store.", "success")
                return redirect(url_for("admin.dashboard"))

    return render_template(
        "admin_book_form.html",
        heading="Add a new book",
        submit_label="Add book",
        values=values,
        errors=errors,
        csrf_token=_csrf_token(),
        book=None,
        max_pdf_mb=int(current_app.config["MAX_PDF_UPLOAD_BYTES"])
        // (1024 * 1024),
        max_audio_mb=int(current_app.config["MAX_AUDIO_UPLOAD_BYTES"])
        // (1024 * 1024),
        max_cover_mb=int(current_app.config["MAX_COVER_UPLOAD_BYTES"])
        // (1024 * 1024),
    )


@bp.route("/books/<slug>/edit", methods=["GET", "POST"])
@login_required
def edit_book(slug):
    try:
        book = db.get_dynamic_book(current_app.config, slug)
    except db.DatabaseUnavailable as exc:
        flash(f"The book could not be loaded: {exc}", "error")
        return redirect(url_for("admin.dashboard"))
    if book is None:
        abort(404)

    values = _book_form_values(book)
    errors = []
    if request.method == "POST":
        _validate_csrf()
        values = _book_form_values(book)
        price_cents, errors = _validate_metadata(values)
        updates = {
            "title": values["title"],
            "author": values["author"],
            "ages": values["ages"],
            "blurb": values["blurb"],
            "details": values["details"],
            "price_cents": price_cents,
            "active": values["active"],
            "product_format": values["format"],
        }

        book_file = _uploaded_book_file()
        if book_file and book_file.filename:
            file_data, file_filename, file_error = _validate_book_file(
                book_file, values["format"]
            )
            if file_error:
                errors.append(file_error)
            else:
                mimetype = products.PRODUCT_FORMATS[values["format"]][
                    "mimetype"
                ]
                updates.update(
                    {
                        "file_data": file_data,
                        "file_filename": file_filename,
                        "file_mimetype": mimetype,
                        "pdf_data": file_data,
                        "pdf_filename": file_filename,
                        "pdf_mimetype": mimetype,
                    }
                )
        elif values["format"] != products.product_format(book):
            # Changing PDF<->MP3 without a replacement would mislabel the
            # existing bytes and serve them with the wrong type/name.
            wanted = products.PRODUCT_FORMATS[values["format"]]["label"]
            errors.append(
                f"Choose the {wanted} file when changing the book format."
            )

        cover_file = request.files.get("cover")
        if cover_file and cover_file.filename:
            cover_data, cover_filename, cover_mimetype, cover_error = (
                _validate_cover(cover_file)
            )
            if cover_error:
                errors.append(cover_error)
            else:
                updates.update(
                    {
                        "cover_data": cover_data,
                        "cover_filename": cover_filename,
                        "cover_mimetype": cover_mimetype,
                    }
                )

        if not errors:
            try:
                updated = db.update_dynamic_book(
                    current_app.config, slug, updates
                )
            except db.DatabaseUnavailable as exc:
                errors.append(f"The book could not be saved: {exc}")
            else:
                if updated is None:
                    abort(404)
                flash(f"“{updated['title']}” was updated.", "success")
                return redirect(url_for("admin.dashboard"))

    return render_template(
        "admin_book_form.html",
        heading=f"Edit {book['title']}",
        submit_label="Save changes",
        values=values,
        errors=errors,
        csrf_token=_csrf_token(),
        book=book,
        max_pdf_mb=int(current_app.config["MAX_PDF_UPLOAD_BYTES"])
        // (1024 * 1024),
        max_audio_mb=int(current_app.config["MAX_AUDIO_UPLOAD_BYTES"])
        // (1024 * 1024),
        max_cover_mb=int(current_app.config["MAX_COVER_UPLOAD_BYTES"])
        // (1024 * 1024),
    )


@bp.route("/books/<slug>/toggle", methods=["POST"])
@login_required
def toggle_book(slug):
    _validate_csrf()
    try:
        book = db.get_dynamic_book(current_app.config, slug)
        if book is None:
            abort(404)
        updated = db.set_dynamic_book_active(
            current_app.config, slug, not book["active"]
        )
    except db.DatabaseUnavailable as exc:
        flash(f"The book could not be updated: {exc}", "error")
    else:
        state = "shown in the store" if updated["active"] else "hidden from the store"
        flash(f"“{updated['title']}” is now {state}.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.route("/books/<slug>/delete", methods=["POST"])
@login_required
def delete_book(slug):
    _validate_csrf()
    if request.form.get("confirm_delete") != "1":
        flash("Deletion was not confirmed, so the book was kept.", "error")
        return redirect(url_for("admin.dashboard"))
    try:
        book = db.get_dynamic_book(current_app.config, slug)
        if book is None:
            abort(404)
        deleted = db.delete_dynamic_book(current_app.config, slug)
    except db.DatabaseUnavailable as exc:
        flash(f"The book could not be deleted: {exc}", "error")
    else:
        if deleted:
            flash(f"“{book['title']}” was deleted.", "success")
        else:
            flash("That book was already gone.", "info")
    return redirect(url_for("admin.dashboard"))
