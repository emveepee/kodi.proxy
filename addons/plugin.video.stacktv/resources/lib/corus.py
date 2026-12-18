"""STACKTV (Corus) account sign-in and Widevine playback.

Every Corus call goes through the open signing service first: POST authorization/untrusted/sign
{path, data} returns an opaque session_data, which is then POSTed to that path; responses are JWTs
whose payload is the result.

Sign-in is the TV-provider link stacktv.ca's "Link Provider" page uses (authenticator adobepassv2):
Corus starts an Adobe Pass session for requestor globaltv and returns its authenticate URL; once the
user has signed in with the provider there, authenticate with this addon's own device id (duid) gives
a session (suid/puid, ~4 months). The provider link is per device, so changing provider = run /login
again. No STACKTV password is needed.
"""
import base64
import json
import time

import requests
import xbmc

from resources.lib import config, store


class CorusError(Exception):
    pass


class LoginRequired(CorusError):
    pass


def log(msg):
    xbmc.log('[plugin.video.stacktv] {}'.format(msg), xbmc.LOGDEBUG)


def _jwt(token):
    try:
        payload = token.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    except (AttributeError, IndexError, ValueError):
        return {}


def _parse_time(value):
    try:
        return time.mktime(time.strptime(str(value)[:19].replace(' ', 'T'), '%Y-%m-%dT%H:%M:%S')) - time.timezone
    except (TypeError, ValueError):
        return 0


class Corus(object):
    def __init__(self):
        self.state = store.load()
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': config.USER_AGENT, 'Origin': config.ORIGIN,
                                     'Referer': config.ORIGIN + '/', 'Content-Type': 'application/json'})
        if not self.state.get('anon_duid_issued'):
            # the device id must be issued by Corus (anonymous user, as the web app's anonDuid); a
            # client-made uuid authenticates the provider with "e0020012 Internal error"
            anon = self.call('/authentication/authenticate', {'transaction_type': 'authenticate',
                                                              'authenticator_id': 'anonymous',
                                                              'application_id': config.APP['application_id'],
                                                              'platform_id': config.APP['platform_id']})
            self.state = {'duid': anon['duid'], 'anon_duid_issued': True}
            store.save(self.state)
        self.duid = self.state['duid']

    def _save(self):
        store.save(self.state)

    def call(self, path, data):
        """Sign data for path, call it, and return the decoded response payload."""
        r = self.session.post(config.API + '/authorization/untrusted/sign', json={'path': path, 'data': data}, timeout=30)
        if r.status_code != 200:
            raise CorusError('Signing {} failed: {} {}'.format(path, r.status_code, r.text[:200]))
        session_data = ((r.json() or {}).get('data') or {}).get('session_data')
        r = self.session.post(config.API + path, json={'session_data': session_data}, timeout=30)
        if r.status_code != 200:
            raise CorusError('{} failed: {} {}'.format(path, r.status_code, r.text[:200]))
        result = _jwt((r.json() or {}).get('session_data', ''))
        if str(result.get('status', '200')) != '200':
            raise CorusError('{} error {}: {}'.format(path, result.get('status'), result.get('message') or result.get('data') or ''))
        return result

    def _app(self, **extra):
        return dict(config.APP, authenticator_id='loginradius', **extra)

    # ---- sign-in ---------------------------------------------------------------------------

    def provider_login_url(self, provider=config.PROVIDER):
        """Start a TV-provider sign-in: Corus creates the Adobe Pass (globaltv) session server-side and
        returns the authenticate URL that goes straight to the provider's login page."""
        result = self.call('/user/account', dict(config.APP, platform_id='web_widevine', transaction_type='login',
                                                 authenticator_id='adobepassv2',
                                                 data={'provider': provider, 'redirect_url': config.LINK_REDIRECT,
                                                       'domain_name': config.LINK_DOMAIN,
                                                       'adobe_resource_ids': config.ADOBE_RESOURCES}))
        if not result.get('auth_url'):
            raise CorusError('Could not start provider sign-in: {}'.format(result))
        self.state['pending'] = {'auth_url': result['auth_url'], 'guid': result['auth_session_guid']}
        self._save()
        return result['auth_url']

    def poll_login(self):
        """Once the provider sign-in is done, authenticate this addon's own device id. True when signed in."""
        pending = self.state.get('pending')
        if not pending:
            return False
        try:
            result = self.call('/authentication/authenticate', dict(
                config.APP, platform_id='web_widevine', transaction_type='authenticate', authenticator_id='adobepassv2',
                data={'auth_session_guid': pending['guid'], 'auth_url': pending['auth_url'], 'duid': self.duid}))
        except (CorusError, requests.RequestException) as e:
            log('login poll: {}'.format(e))
            return False
        if not result.get('suid'):
            return False
        data = result.get('data') or {}
        adobe = (data.get('entitlements') or {}).get('adobepassv2') or (data.get('entitlements') or {}).get('adobepass') or {}
        self.state['session'] = {'suid': result['suid'], 'puid': result.get('puid'),
                                 'expires': _parse_time(data.get('expiry_date')),
                                 'origins': data.get('authenticated_origins') or [],
                                 'provider': adobe.get('provider_name') or config.PROVIDER}
        self.state.pop('pending', None)
        self._save()
        return True

    def session_ids(self):
        sess = self.state.get('session')
        if not sess or sess.get('expires', 0) < time.time() + 60:
            raise LoginRequired('STACKTV TV-provider sign-in expired, run /login')
        return sess

    def signed_in(self):
        sess = self.state.get('session')
        return bool(sess and sess.get('expires', 0) > time.time())

    def days_left(self):
        return max(0, int(((self.state.get('session') or {}).get('expires', 0) - time.time()) / 86400))

    def logout(self):
        for k in ('access_token', 'refresh_token', 'session', 'pending'):
            self.state.pop(k, None)
        self._save()

    # ---- playback --------------------------------------------------------------------------

    def play(self, resource_id):
        """Return {'url', 'license_url', 'authorization_token', 'title'} for a resource id."""
        sess = self.session_ids()
        auth = self.call('/authorization/authorizeresource', {'duid': self.duid, 'resource_id': resource_id,
                                                              'suid': sess['suid'], 'puid': sess['puid']})
        token = (auth.get('data') or {}).get('authorization_token')
        if not token:
            raise CorusError('Not authorized for {}'.format(resource_id))
        r = self.session.post(config.API + '/media/getstream', timeout=30,
                              json={'authorization_token': token, 'platform': 'web_widevine'})
        if r.status_code != 200:
            raise CorusError('getstream failed: {} {}'.format(r.status_code, r.text[:200]))
        stream = _jwt((r.json() or {}).get('session_data', ''))
        url = (stream.get('resources') or {}).get('streaming_url')
        if not url:
            raise CorusError('No stream for {}: {}'.format(resource_id, str(stream)[:200]))
        return {'url': url, 'authorization_token': token, 'license_url': config.API + '/authorization/widevine/getresourcekey',
                'title': stream.get('title') or '', 'protection': stream.get('protection_scheme')}
