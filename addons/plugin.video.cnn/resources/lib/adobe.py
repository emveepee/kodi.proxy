"""Adobe Pass REST v2 client (dynamic client registration + registration-code login)."""
import base64
import hashlib
import json
import time
from urllib.parse import quote

import requests
import xbmc

from resources.lib import config, store


class AdobeError(Exception):
    pass


class LoginRequired(AdobeError):
    pass


def log(msg):
    xbmc.log('[plugin.video.cnn] adobe: {}'.format(msg), xbmc.LOGDEBUG)


class Adobe(object):
    def __init__(self):
        self.state = store.load()
        self.device_id = store.device_id(self.state)
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'okhttp/4.12.0',
            'X-Device-Info': quote(base64.b64encode(json.dumps(config.ADOBE_DEVICE_INFO).encode()).decode()),
        })

    def _save(self):
        store.save(self.state)

    # -- client registration ------------------------------------------------------------------

    def _access_token(self):
        """Client access token; re-registers / refreshes automatically, no user interaction."""
        tok = self.state.get('client_token')
        if tok and tok['expires'] > time.time() + 300:
            return tok['access_token']

        if not self.state.get('client_id'):
            r = self.session.post(config.ADOBE_DCR + '/o/client/register', json={
                'software_statement': config.SOFTWARE_STATEMENT,
                'redirect_uri': config.ADOBE_REDIRECT,
            })
            if r.status_code not in (200, 201):
                raise AdobeError('Client registration failed: {} {}'.format(r.status_code, r.text[:200]))
            data = r.json()
            self.state['client_id'] = data['client_id']
            self.state['client_secret'] = data['client_secret']
            self._save()

        r = self.session.post(config.ADOBE_DCR + '/o/client/token', data={
            'grant_type': 'client_credentials',
            'client_id': self.state['client_id'],
            'client_secret': self.state['client_secret'],
        })
        if r.status_code in (400, 401):
            # registration revoked/unknown: drop it and register again once
            log('client token rejected ({}), re-registering'.format(r.status_code))
            for k in ('client_id', 'client_secret', 'client_token'):
                self.state.pop(k, None)
            self._save()
            return self._access_token()
        if r.status_code not in (200, 201):
            raise AdobeError('Client token failed: {} {}'.format(r.status_code, r.text[:200]))
        data = r.json()
        self.state['client_token'] = {
            'access_token': data['access_token'],
            'expires': time.time() + int(data.get('expires_in', 3600)),
        }
        self._save()
        return data['access_token']

    def _headers(self):
        return {
            'Authorization': 'Bearer ' + self._access_token(),
            'AP-Device-Identifier': 'fingerprint ' + hashlib.sha256(self.device_id.encode()).hexdigest(),
            'Accept': 'application/json',
        }

    def _url(self, path):
        return '{}/{}{}'.format(config.ADOBE_V2, config.ADOBE_REQUESTOR, path)

    # -- login --------------------------------------------------------------------------------

    def create_code(self):
        """Returns (sign-in URL to open in a browser, code, expiry epoch seconds).

        The session is resumed with the provider preselected, so the URL goes straight to the
        provider's login page. Reuses an unexpired pending code so a restarted login keeps the URL
        the user may already have open.
        """
        pending = self.state.get('pending_code')
        if not pending or pending['expires'] < time.time() + 60:
            r = self.session.post(self._url('/sessions'), headers=self._headers(), data={
                'domainName': config.ADOBE_DOMAIN,
                'redirectUrl': config.ADOBE_REDIRECT,
            })
            if r.status_code != 200 or not r.json().get('code'):
                raise AdobeError('Could not create registration code: {} {}'.format(r.status_code, r.text[:200]))
            data = r.json()
            pending = {'code': data['code'], 'expires': int(data['notAfter']) / 1000.0}

            r = self.session.post(self._url('/sessions/{}'.format(pending['code'])), headers=self._headers(), data={
                'mvpd': config.ADOBE_MVPD,
                'domainName': config.ADOBE_DOMAIN,
                'redirectUrl': config.ADOBE_LOGIN_RETURN,
            })
            if r.status_code == 200 and r.json().get('reasonType') == 'authenticated':
                # device already holds a valid provider profile; no browser sign-in needed
                return None, pending['code'], pending['expires']
            if r.status_code != 200 or r.json().get('actionName') != 'authenticate':
                raise AdobeError('Could not select provider {}: {} {}'.format(config.ADOBE_MVPD, r.status_code, r.text[:200]))
            pending['url'] = 'https://sp.auth.adobe.com' + r.json()['url']
            self.state['pending_code'] = pending
            self._save()
        return pending['url'], pending['code'], pending['expires']

    def poll_code(self, code):
        """Returns the profile once the user has signed in at the authenticate URL, else None."""
        try:
            r = self.session.get(self._url('/profiles/code/{}'.format(code)), headers=self._headers())
        except requests.RequestException as e:
            log('poll error: {}'.format(e))
            return None
        if r.status_code != 200:
            log('poll {} {}'.format(r.status_code, r.text[:200]))
            return None
        prof = self._store_profile(r.json())
        if prof:
            self.state.pop('pending_code', None)
            self._save()
        return prof

    def _store_profile(self, data):
        profiles = data.get('profiles') or {}
        for mvpd, profile in profiles.items():
            if int(profile.get('notAfter', 0)) / 1000.0 > time.time():
                self.state['profile'] = {'mvpd': mvpd, 'notAfter': int(profile['notAfter']) / 1000.0}
                self._save()
                return self.state['profile']
        return None

    def refresh_profile(self):
        """Re-reads the device's provider profile from Adobe."""
        r = self.session.get(self._url('/profiles'), headers=self._headers())
        if r.status_code != 200:
            raise AdobeError('Profile lookup failed: {} {}'.format(r.status_code, r.text[:200]))
        return self._store_profile(r.json())

    def profile(self):
        """Cached provider profile, raising LoginRequired if missing or expired."""
        prof = self.state.get('profile')
        if not prof or prof['notAfter'] < time.time():
            raise LoginRequired('Provider login expired, run /login')
        return prof

    def logout(self):
        prof = self.state.get('profile')
        if prof:
            try:
                self.session.delete(self._url('/logout/{}'.format(prof['mvpd'])), headers=self._headers(),
                                    params={'redirectUrl': config.ADOBE_REDIRECT})
            except requests.RequestException as e:
                log('logout request failed: {}'.format(e))
        self.state.pop('profile', None)
        self._save()

    # -- authorization ------------------------------------------------------------------------

    def media_token(self, resource=config.ADOBE_REQUESTOR):
        """Short media token (Adobe authToken XML) for one playback; never cached."""
        prof = self.profile()
        r = self.session.post(self._url('/decisions/authorize/{}'.format(prof['mvpd'])),
                              headers=dict(self._headers(), **{'Content-Type': 'application/json'}),
                              json={'resources': [resource]})
        if r.status_code in (401, 403):
            raise LoginRequired('Provider login expired, run /login')
        if r.status_code != 200:
            raise AdobeError('Authorize failed: {} {}'.format(r.status_code, r.text[:300]))
        for decision in r.json().get('decisions', []):
            if not decision.get('authorized'):
                err = decision.get('error') or {}
                raise AdobeError('Not authorized for {}: {}'.format(resource, err.get('details') or err))
            token = (decision.get('token') or {}).get('serializedToken', '')
            try:
                decoded = base64.b64decode(token + '=' * (-len(token) % 4)).decode('utf-8')
                if decoded.lstrip().startswith('<'):
                    return decoded
            except (ValueError, UnicodeDecodeError):
                pass
            return token
        raise AdobeError('Authorize returned no decision')
