"""Flask app factory."""
from flask import Flask, render_template

from .config import Config


def create_app(config_class=Config, config_overrides=None):
    app = Flask(__name__)
    app.config.from_object(config_class)
    if config_overrides:
        app.config.update(config_overrides)

    from . import db
    from .admin import bp as admin_bp
    from .routes import bp

    # Create the dynamic-books table when permanent storage is configured.
    # A missing/unavailable database must not take the static storefront down.
    if db.database_configured(app.config):
        try:
            db.init_db(app.config)
        except db.DatabaseUnavailable as exc:
            app.logger.warning("Dynamic book database unavailable: %s", exc)

    app.register_blueprint(bp)
    app.register_blueprint(admin_bp)

    @app.errorhandler(404)
    def not_found(_error):
        return render_template(
            "message.html",
            title="Page not found",
            message="That page doesn't exist — let's get you back to the books.",
        ), 404

    @app.errorhandler(413)
    def too_large(_error):
        return render_template(
            "message.html",
            title="That file is too large",
            message=(
                "The upload was larger than this store accepts. Please use a "
                "smaller book file or cover image and try again."
            ),
        ), 413

    return app
