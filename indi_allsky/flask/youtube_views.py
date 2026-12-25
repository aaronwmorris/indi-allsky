#from datetime import datetime
#from datetime import timezone
import json
import requests

from flask import redirect
from flask import request
from flask import session
from flask import abort
from flask import url_for
from flask import current_app as app

from flask_login import login_required

from sqlalchemy.orm.exc import NoResultFound

from .base_views import BaseView
from .misc import admin_required


SCOPES = ['https://www.googleapis.com/auth/youtube.upload']
API_SERVICE_NAME = 'youtube'
API_VERSION = 'v3'


class YoutubeAuthorizeView(BaseView):
    decorators = [login_required, admin_required]


    def dispatch_request(self):
        import google_auth_oauthlib.flow

        if not self.indi_allsky_config.get('YOUTUBE', {}).get('SECRETS_FILE'):
            abort(400, 'Client secrets not configured')

        client_secrets_file = self.indi_allsky_config.get('YOUTUBE', {}).get('SECRETS_FILE')

        flow = google_auth_oauthlib.flow.Flow.from_client_secrets_file(
            client_secrets_file,
            scopes=SCOPES,
            autogenerate_code_verifier=True,
        )

        redirect_uri = url_for('indi_allsky.youtube_oauth2callback_view', _external=True)
        app.logger.info('Redirect URI: %s', redirect_uri)

        flow.redirect_uri = redirect_uri


        authorization_url, youtube_state = flow.authorization_url(
            access_type='offline',
            include_granted_scopes='true',
        )

        session['youtube_state'] = youtube_state
        session['youtube_code_verifier'] = flow.code_verifier


        return redirect(authorization_url)


class YoutubeCallbackView(BaseView):
    decorators = [login_required, admin_required]


    def dispatch_request(self):
        import google_auth_oauthlib.flow
        from oauthlib.oauth2.rfc6749.errors import InvalidGrantError

        client_secrets_file = self.indi_allsky_config.get('YOUTUBE', {}).get('SECRETS_FILE')

        youtube_state = session['youtube_state']
        youtube_code_verifier = session['youtube_code_verifier']

        flow = google_auth_oauthlib.flow.Flow.from_client_secrets_file(
            client_secrets_file,
            scopes=SCOPES,
            state=youtube_state,
            code_verifier=youtube_code_verifier,
        )

        flow.redirect_uri = url_for('indi_allsky.youtube_oauth2callback_view', _external=True)

        authorization_response = request.url


        try:
            flow.fetch_token(authorization_response=authorization_response)
        except InvalidGrantError as e:
            app.logger.error('InvalidGrantError: %s', str(e))
            abort(400, 'InvalidGrantError: {0:s}'.format(str(e)))


        ### Not sure if the token expiration is the same as the refresh_token expiration
        #now_utc = datetime.now(tz=timezone.utc)
        #expire_delta = flow.credentials.expiry - now_utc.replace(tzinfo=None)
        #expire_days = int(expire_delta.total_seconds() / 86400)
        #expire_hours = int((expire_delta.total_seconds() % 86400) / 3600)
        #expire_minutes = int(((expire_delta.total_seconds() % 86400) % 3600) / 60)
        #app.logger.info('Token expires at %s UTC in %d days, %d hours, %d minutes', str(flow.credentials.expiry), expire_days, expire_hours, expire_minutes)


        credentials_dict = self.credentials_to_dict(flow.credentials)

        credentials_json = json.dumps(credentials_dict)

        self._miscDb.setEncryptedState('YOUTUBE_CREDENTIALS', credentials_json)


        return redirect(url_for('indi_allsky.config_view'))


    def credentials_to_dict(self, credentials):
        credentials = {
            'token'         : credentials.token,
            'refresh_token' : credentials.refresh_token,
            'token_uri'     : credentials.token_uri,
            'client_id'     : credentials.client_id,
            'client_secret' : credentials.client_secret,
            'scopes'        : credentials.scopes,
        }

        return credentials


class YoutubeRefreshAuthView(BaseView):
    decorators = [login_required, admin_required]


    def dispatch_request(self):
        import google.oauth2.credentials
        import google.auth.transport.requests

        try:
            credentials_json = self._miscDb.getState('YOUTUBE_CREDENTIALS')
        except NoResultFound:
            abort(400, 'Youtube credentials not configured')


        credentials_dict = json.loads(credentials_json)

        credentials = google.oauth2.credentials.Credentials(**credentials_dict)

        app.logger.info('Credentials expired: %s', str(credentials.expired))
        if credentials.expired and credentials.refresh_token:
            # refresh the credentials
            request = google.auth.transport.requests.Request()
            credentials.refresh(request)

            credentials_dict = self.credentials_to_dict(credentials)
            credentials_json = json.dumps(credentials_dict)

            # resave credentials
            self._miscDb.setEncryptedState('YOUTUBE_CREDENTIALS', credentials_json)
        else:
            abort(400, 'Youtube credentials not expired')


        return redirect(url_for('indi_allsky.config_view'))


    def credentials_to_dict(self, credentials):
        credentials = {
            'token'         : credentials.token,
            'refresh_token' : credentials.refresh_token,
            'token_uri'     : credentials.token_uri,
            'client_id'     : credentials.client_id,
            'client_secret' : credentials.client_secret,
            'scopes'        : credentials.scopes,
        }

        return credentials


class YoutubeRevokeAuthView(BaseView):
    decorators = [login_required, admin_required]


    def dispatch_request(self):
        import google.oauth2.credentials

        try:
            credentials_json = self._miscDb.getState('YOUTUBE_CREDENTIALS')
        except NoResultFound:
            abort(400, 'Youtube credentials not configured')


        credentials_dict = json.loads(credentials_json)

        credentials = google.oauth2.credentials.Credentials(**credentials_dict)

        revoke = requests.post(
            'https://oauth2.googleapis.com/revoke',
            params={'token': credentials.token},
            headers={'content-type': 'application/x-www-form-urlencoded'},
        )

        status_code = getattr(revoke, 'status_code')
        if status_code != 200:
            abort(400, 'Something went wrong')


        self._miscDb.removeState('YOUTUBE_CREDENTIALS')


        return redirect(url_for('indi_allsky.config_view'))

