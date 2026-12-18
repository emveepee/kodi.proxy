"""Bell Media account login and CTV live playback (crave.ca web player flow).

Login is the password grant (the web page also sends a reCAPTCHA token, the API does not require it).
Only the refresh token (valid ~1 year) is kept; it is exchanged for a 4h profile-scoped access token,
which authorises the playback API, GraphQL and the Widevine licence (inside the licence request body).
TV provider entitlement lives on the Bell Media account itself (linked once on crave.ca).
"""
import base64
import json
import time

import requests
import xbmc

from resources.lib import config, store


class BellError(Exception):
    pass


class LoginRequired(BellError):
    pass


def _log(msg):
    xbmc.log('[plugin.video.ctv] {}'.format(msg), xbmc.LOGINFO)


class Bell(object):
    def __init__(self):
        self.state = store.load()
        self.session = requests.Session()
        self.session.headers['User-Agent'] = config.USER_AGENT

    # ---- account ---------------------------------------------------------------------------

    def _token(self, data):
        r = self.session.post(config.ACCOUNT + '/api/login/v2.2', data=data,
                              headers={'Authorization': config.CLIENT_AUTH}, timeout=30)
        if r.status_code in (400, 401, 403):
            raise LoginRequired('Bell Media sign in failed ({}): {}'.format(r.status_code, r.text[:200]))
        r.raise_for_status()
        return r.json()

    def _account_get(self, path, token):
        r = self.session.get(config.ACCOUNT + path, headers={'Authorization': 'Bearer ' + token}, timeout=30)
        r.raise_for_status()
        return r.json()

    def login(self, username, password):
        t = self._token({'username': username, 'password': password, 'grant_type': 'password'})
        account = self._account_get('/api/account/v1.1', t['access_token'])
        profiles = self._account_get('/api/profile/v2/account/' + account['id'], t['access_token'])
        profile = next((p for p in profiles if p.get('master')), profiles[0] if profiles else {})
        self.state = {'username': username, 'account_id': account['id'], 'profile_id': profile.get('id', ''),
                      'refresh_token': t['refresh_token']}
        self._refresh()
        return self.state

    def logout(self):
        self.state = {}
        store.delete()

    def _refresh(self):
        if not self.state.get('refresh_token'):
            raise LoginRequired('Not signed in')
        t = self._token({'grant_type': 'refresh_token', 'refresh_token': self.state['refresh_token'],
                         'profile_id': self.state.get('profile_id', ''), 'profile_pin': ''})
        self.state.update(access_token=t['access_token'], refresh_token=t.get('refresh_token') or self.state['refresh_token'],
                          expires=time.time() + int(t.get('expires_in', 14399)) - 300)
        store.save(self.state)

    def access_token(self):
        if not self.state.get('access_token') or self.state.get('expires', 0) < time.time():
            self._refresh()
        return self.state['access_token']

    def signed_in(self):
        return bool(self.state.get('refresh_token'))

    def entitlements(self):
        """Display names of the TV provider (bdu) experiences on the account, eg CTV, CTV Comedy."""
        subs = self._account_get('/api/subscription/v4/account/' + self.state['account_id'], self.access_token())
        return [(s.get('experience') or {}).get('displayName', '') for s in subs]

    # ---- catalog ---------------------------------------------------------------------------

    def graphql(self, query, variables):
        auth = base64.b64encode(json.dumps({'platform': 'platform_web', 'accessToken': self.access_token()},
                                           separators=(',', ':')).encode('utf-8')).decode('ascii')
        r = self.session.post(config.GRAPHQL, data=json.dumps({'query': query, 'variables': variables}),
                              headers={'Authorization': 'Bearer ' + auth, 'Content-Type': 'text/plain;charset=UTF-8',
                                       'x-client-platform': 'platform_web', 'Origin': config.ORIGIN}, timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get('errors') and not data.get('data'):
            raise BellError('GraphQL: {}'.format(data['errors'][0].get('message')))
        return data['data']

    # ---- playback --------------------------------------------------------------------------

    def play(self, content_id):
        """Return {'url', 'license_url', 'license_body'} for a live channel / content id."""
        token = self.access_token()
        r = self.session.get('{}/contents/{}'.format(config.PLAYBACK, content_id), timeout=30, headers={
            'Authorization': 'Bearer ' + token, 'x-client-platform': 'platform_jasper_web',
            'x-playback-language': 'EN', 'Origin': config.ORIGIN})
        if r.status_code in (401, 403):
            raise BellError('Not entitled to this channel ({})'.format(r.status_code))
        r.raise_for_status()
        content = r.json()
        pkg = content.get('contentPackage') or {}
        if not pkg.get('id'):
            # event feeds (e.g. "Crave Event Feed 3") only carry a stream while their event is on
            raise BellError('Nothing is streaming on this channel right now ({})'.format(content_id))
        dest = content.get('destinationId') or pkg.get('destinationId')

        url = '{}/meta/content/{}/contentpackage/{}/destination/{}/platform/{}'.format(
            config.STREAM, content_id, pkg['id'], dest, config.PLATFORM_ID)
        r = self.session.get(url, params=config.STREAM_PARAMS, timeout=30,
                             headers={'Authorization': 'Bearer ' + token, 'Origin': config.ORIGIN})
        if r.status_code in (401, 403):
            raise BellError('Stream refused ({}): {}'.format(r.status_code, r.text[:200]))
        r.raise_for_status()
        manifest = r.json().get('playback')
        if not manifest:
            raise BellError('No manifest returned for {}'.format(content_id))
        _log('stream {} pkg {} dest {}'.format(content_id, pkg['id'], dest))

        context = {'contentId': int(content_id), 'contentpackageId': pkg['id'], 'platformId': config.PLATFORM_ID,
                   'destinationId': dest, 'gl': '0', 'jwt': token}
        return {'url': manifest, 'license_url': config.LICENSE,
                'license_body': json.dumps({'payload': '{CHALLENGE}', 'playbackContext': context},
                                           separators=(',', ':'))}
