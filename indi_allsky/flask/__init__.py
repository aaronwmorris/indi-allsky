import os
import json
import mimetypes
from pathlib import Path
from logging.config import dictConfig

#from sqlalchemy.pool import NullPool
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect

from flask_login import LoginManager


try:
    from authlib.integrations.flask_client import OAuth
    oauth = OAuth()
except ModuleNotFoundError:
    oauth = None


db = SQLAlchemy()
migrate = Migrate()
csrf = CSRFProtect()

from .views import bp_allsky  # noqa: E402
from .auth_views import bp_auth_allsky  # noqa: E402
from .syncapi_views import bp_syncapi_allsky  # noqa: E402
from .actionapi_views import bp_actionapi_allsky  # noqa: E402


dictConfig({
    'version' : 1,
    'formatters' : {
        'default' : {
            'format' : '[%(asctime)s] [%(levelname)s] %(processName)s-%(process)d %(module)s.%(funcName)s() [%(lineno)d]: %(message)s',
        },
        'syslog' : {
            'format' : '[%(levelname)s] %(processName)s-%(process)d %(module)s.%(funcName)s() [%(lineno)d]: %(message)s',
        },

    },
    'handlers' : {
        'wsgi' : {
            'class'     : 'logging.StreamHandler',
            'stream'    : 'ext://flask.logging.wsgi_errors_stream',
            'formatter' : 'default',
        },
        #'syslog_local6' : {
        #    'class'     : 'logging.handlers.SysLogHandler',
        #    'formatter' : 'syslog',
        #    'address'   : '/dev/log',
        #    'facility'  : 'local6',
        #},
        'syslog_local7' : {
            'class'     : 'logging.handlers.SysLogHandler',
            'formatter' : 'syslog',
            'address'   : '/dev/log',
            'facility'  : 'local7',
        },
    },
    'loggers' : {
        'root' : {
            'level'      : 'INFO',
            'handlers'   : ['wsgi'],
            'propagate'  : False,
        },
        'gunicorn.error' : {
            'level'      : 'INFO',
            'handlers'   : [os.getenv('GUNICORN_ERROR_LOG_HANDLER', 'syslog_local7')],
            'propagate'  : False,
        },
        'indi_allsky' : {
            'level'      : 'INFO',
            'handlers'   : [],  # indi_allsky handles it own logging
            'propagate'  : False,
        },
    }
})


def _sqlite_pragma_on_connect(dbapi_con, con_record):
    dbapi_con.execute('PRAGMA journal_mode=WAL')
    dbapi_con.execute('PRAGMA synchronous=NORMAL')
    #dbapi_con.execute('PRAGMA synchronous=OFF')  # dangerous but fast
    dbapi_con.execute('PRAGMA busy_timeout=20000')
    #dbapi_con.execute('PRAGMA encoding="UTF-8"')  # utf-8 is the default
    #dbapi_con.execute('PRAGMA read_uncommitted=ON')
    #dbapi_con.execute('PRAGMA foreign_keys=ON')


def create_app():
    """Construct the core application."""
    mimetypes.add_type('application/javascript', '.js')
    app = Flask(
        __name__,
        instance_relative_config=False,
    )

    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    flask_config = os.environ.get('INDI_ALLSKY_FLASK_CONFIG', '/etc/indi-allsky/flask.json')
    app.config.from_file(flask_config, load=json.load)

    #app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    #    "poolclass" : NullPool,  # disable connection pooling
    #}

    csrf.init_app(app)

    app.register_blueprint(bp_allsky)
    app.register_blueprint(bp_auth_allsky)
    app.register_blueprint(bp_syncapi_allsky)
    app.register_blueprint(bp_actionapi_allsky)

    csrf.exempt(bp_syncapi_allsky)  # disable CSRF for syncapi views
    csrf.exempt(bp_actionapi_allsky)  # disable CSRF for actionapi views

    db.init_app(app)
    migrate.init_app(app, db, directory=app.config['MIGRATION_FOLDER'])


    login_manager = LoginManager()
    login_manager.login_view = 'auth_indi_allsky.login_view'
    login_manager.init_app(app)


    if not isinstance(oauth, type(None)):
        oauth.init_app(app)


        with app.app_context():
            if app.config.get('OIDC_CLIENT_ID'):
                client_kwargs = {
                    'scope': app.config.get('OIDC_SCOPES', 'openid email profile offline_access'),
                }

                if app.config.get('OIDC_PKCE', True):
                    client_kwargs['code_challenge_method'] = 'S256'


                oidc_register_kwargs = {
                    'name' : 'oidc',
                    'client_id' : app.config.get('OIDC_CLIENT_ID'),
                    'client_secret' : app.config.get('OIDC_CLIENT_SECRET', '') if app.config.get('OIDC_CLIENT_SECRET') else None,
                    'server_metadata_url' : app.config.get('OIDC_DISCOVERY_ENDPOINT', ''),
                    'client_kwargs' : client_kwargs,
                }

                if app.config.get('OIDC_USERINFO_ENDPOINT'):
                    oidc_register_kwargs['userinfo_endpoint'] = app.config['OIDC_USERINFO_ENDPOINT']


                oauth.register(**oidc_register_kwargs)


    from .models import IndiAllSkyDbUserTable

    @login_manager.user_loader
    def load_user(user_id):
        # since the user_id is just the primary key of our user table, use it in the query for the user
        return IndiAllSkyDbUserTable.query.get(int(user_id))


    @app.route('/indi-allsky/healthz', methods=['GET'])
    def web_health():
        # Only test that a Flask worker can dispatch HTTP. The camera, data
        # store and login providers have independent failure modes.
        return 'indi-allsky-web-ok\n', 200, {'Content-Type': 'text/plain; charset=utf-8'}


    @app.before_request
    def refresh_oidc_token():
        from flask_login import current_user, logout_user
        from flask import redirect, url_for, request, session
        import time


        if request.endpoint == 'web_health':
            return

        # Skip for static files and common public assets to save DB hits
        # Note: This should not be necessary since the web server serves static content and images directly, bypassing gunicorn
        #app.logger.info('Request path: %s', request.path)
        if '/static/' in request.path or request.path.endswith(('.png', '.jpg', '.jpeg', '.gif', '.ico', '.css', '.js', '.mp4')):
            return


        # Check session cache first to avoid DB hits
        if current_user.is_authenticated and session.get('oidc_expires_at'):
            if time.time() + 60 < session['oidc_expires_at']:
                return


        if current_user.is_authenticated:
            if current_user.data:
                current_user_data = dict(current_user.data)
            else:
                current_user_data = dict()
        else:
            current_user_data = dict()


        if current_user.is_authenticated and current_user_data.get('oidc_token'):
            from .misc import decrypt_json_secret, encrypt_json_secret
            password_key = app.config.get('PASSWORD_KEY', '')
            try:
                token = decrypt_json_secret(current_user_data['oidc_token'], password_key)
            except Exception:
                token = {}
            # check expiration (with 60s buffer)
            expires_at = token.get('expires_at')
            if expires_at and expires_at < (time.time() + 60):
                if 'refresh_token' in token and hasattr(oauth, 'oidc'):
                    try:
                        # Attempt refresh using the most compatible method
                        if hasattr(oauth.oidc, 'refresh_token'):
                            # Authlib 1.0+
                            new_token = oauth.oidc.refresh_token(
                                refresh_token=token['refresh_token']
                            )
                        else:
                            # Fallback for older Authlib or when method is missing
                            # We can use the internal session or fetch_access_token
                            new_token = oauth.oidc.fetch_access_token(
                                grant_type='refresh_token',
                                refresh_token=token['refresh_token']
                            )

                        # Merge new token data into existing token to preserve id_token
                        # as many IdPs do not return a new id_token on refresh
                        token.update(new_token)

                        # Use a copy to ensure SQLAlchemy detects the change
                        if password_key and password_key != 'CHANGEME':
                            current_user_data['oidc_token'] = encrypt_json_secret(dict(token), password_key)
                        else:
                            current_user_data['oidc_token'] = dict(token)
                        current_user.data = current_user_data
                        db.session.commit()

                        session['oidc_expires_at'] = token.get('expires_at')
                        app.logger.debug('OIDC token refreshed for user %s', current_user.username)
                    except Exception as e:
                        app.logger.error('OIDC token refresh failed for user %s: %s', current_user.username, str(e))
                        logout_user()
                        return redirect(url_for('auth_indi_allsky.login_view'))
                else:
                    # No refresh token, and token is expired. Force logout.
                    app.logger.warning('OIDC token expired and no refresh token available for user %s', current_user.username)
                    logout_user()
                    return redirect(url_for('auth_indi_allsky.login_view'))
            elif expires_at:
                # Cache it if it was missing from session but present in DB
                session['oidc_expires_at'] = expires_at


    @app.after_request
    def prevent_caching(response):
        response.cache_control.no_store = True
        response.cache_control.no_cache = True
        return response


    with app.app_context():
        from sqlalchemy import event

        if db.engine.dialect.name == 'sqlite':
            event.listen(db.engine, 'connect', _sqlite_pragma_on_connect)

        #from . import views  # noqa: F401

        #db.create_all()  # Create sql tables for our data models

        return app


@bp_allsky.app_template_filter()
def basename(p):
    return Path(p).name
