"""Citytv+ sign-in (Adobe Pass registration code via Citytv's own API) and DIVA/DRMtoday playback.

Sign-in: GET authorization/adobe/mvpd with a device code returns an Adobe v1 authenticate URL that goes
straight to the provider's login page. Once the user has signed in there, POST tve/token with the same
device id returns the Citytv account tokens (about 90 days, not refreshable), so the device id is stored
once and never regenerated.

Playback: feedpublisher video data -> Desktop-DASH source -> entitlement POST (with the UserAccount
token) -> region-resolved MPD + DRMtoday auth token (sent as x-dt-auth-token on the licence request).
"""
import base64
import json
import time
import uuid
from urllib.parse import urlencode

import requests
import xbmc

from resources.lib import config, store


class CityError(Exception):
    pass


class LoginRequired(CityError):
    pass


def log(msg):
    xbmc.log('[plugin.video.citytv] {}'.format(msg), xbmc.LOGDEBUG)


def _parse_time(value):
    try:
        return time.mktime(time.strptime(value[:19], '%Y-%m-%dT%H:%M:%S')) - time.timezone
    except (TypeError, ValueError):
        return 0


class City(object):
    def __init__(self):
        self.state = store.load()
        if not self.state.get('device_id'):
            self.state['device_id'] = str(uuid.uuid4())
            store.save(self.state)
        self.device_id = self.state['device_id']
        self.device_info = base64.b64encode(json.dumps(config.DEVICE_INFO, separators=(',', ':'))
                                            .encode('utf-8')).decode('ascii')
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': config.USER_AGENT, 'Origin': config.ORIGIN,
                                     'Referer': config.ORIGIN + '/'})

    def _save(self):
        store.save(self.state)

    # ---- sign-in ---------------------------------------------------------------------------

    def login_url(self):
        """Adobe authenticate URL for the provider; open it in a browser and sign in."""
        redirect = '{}?{}'.format(config.SIGNIN_RETURN, urlencode({'deviceId': self.device_id,
                                                                    'deviceInfo': self.device_info}))
        params = dict(config.API_PARAMS, DeviceCode=self.device_id, MvpdId=config.MVPD, RedirectUrl=redirect)
        r = self.session.get(config.CATALOG + '/authorization/adobe/mvpd', params=params, timeout=30)
        if r.status_code != 200 or not r.json().get('mvpdLoginPageUrl'):
            raise CityError('Could not start sign-in: {} {}'.format(r.status_code, r.text[:200]))
        return r.json()['mvpdLoginPageUrl']

    def poll_token(self):
        """Exchange the signed-in device for Citytv tokens. Returns True once signed in."""
        try:
            r = self.session.post(config.ACCOUNT + '/tve/token', params=config.API_PARAMS, timeout=30,
                                  json={'deviceId': self.device_id, 'deviceInfo': self.device_info})
        except requests.RequestException as e:
            log('token poll error: {}'.format(e))
            return False
        try:
            data = r.json()
        except ValueError:
            data = None
        # before the provider sign-in completes this is 200 with a non-list body
        if r.status_code != 200 or not isinstance(data, list):
            log('token poll {} {}'.format(r.status_code, r.text[:200]))
            return False
        tokens = {t['type']: {'value': t['value'], 'expires': _parse_time(t.get('expirationDate'))}
                  for t in data if isinstance(t, dict) and t.get('value')}
        if 'UserAccount' not in tokens:
            return False
        self.state['tokens'] = tokens
        self._save()
        return True

    def token(self, kind='UserAccount'):
        tok = (self.state.get('tokens') or {}).get(kind)
        if not tok or tok['expires'] < time.time() + 60:
            raise LoginRequired('Citytv+ sign-in expired, run /login')
        return tok['value']

    def signed_in(self):
        try:
            self.token()
            return True
        except LoginRequired:
            return False

    def days_left(self):
        tok = (self.state.get('tokens') or {}).get('UserAccount') or {}
        return max(0, int((tok.get('expires', 0) - time.time()) / 86400))

    def entitlements(self):
        """Packages in the account token (eg cityvideolive, hgtv, bravotv ...)."""
        try:
            payload = self.token().split('.')[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
            return set((claims.get('entitlement') or '').split(','))
        except (LoginRequired, ValueError, IndexError):
            return set()

    def bookmarks(self):
        """The profile's My List (bookmarks), shared with the citytvplus.ca account."""
        items, page = [], 1
        while page <= 10:
            r = self.session.get(config.ACCOUNT + '/account/profile/bookmarks/list', timeout=30,
                                 params=dict(config.API_PARAMS, page=page, page_size=50),
                                 headers={'x-authorization': 'Bearer ' + self.token('UserProfile')})
            if r.status_code in (401, 403):
                raise LoginRequired('Citytv+ sign-in expired, run /login')
            r.raise_for_status()
            data = r.json()
            items += data.get('items') or []
            if not (data.get('paging') or {}).get('next'):
                break
            page += 1
        return items

    def logout(self):
        self.state.pop('tokens', None)
        self._save()

    # ---- playback --------------------------------------------------------------------------

    def play(self, video_id):
        """Return {'url', 'license_url', 'auth_token', 'title'} for a DIVA video id (live or VOD)."""
        user = self.token()
        r = self.session.get(config.FEED + video_id, timeout=30)
        if r.status_code != 200:
            raise CityError('Video data failed: {} {}'.format(r.status_code, r.text[:200]))
        feed = r.json()
        sources = [s for s in feed.get('sources') or []
                   if s.get('format') == 'DASH' and ((s.get('drm') or {}).get('widevine') or {}).get('enabled')]
        source = next((s for s in sources if s.get('name') == config.SOURCE_NAME), sources[0] if sources else None)
        if not source:
            raise CityError('No Widevine DASH source for this video')
        widevine = source['drm']['widevine']
        session_id = str(uuid.uuid4())
        live = feed.get('assetState') == 'live'
        body = {
            'Type': 1,
            'VideoId': video_id,
            'VideoSource': source['uri'],
            'VideoKind': (feed.get('customAttributes') or {}).get('diva_internal_kind') or feed.get('kind') or '',
            'AssetState': '2' if live else '3',   # as the DIVA SDK sends it
            'PlayerType': 'HTML5',
            'VideoSourceFormat': source['format'],
            'VideoSourceName': source['name'],
            'DRMType': 'widevine',
            'AuthType': 'Token',
            'ContentKeyData': widevine.get('contentKeyData'),
            'SessionId': session_id,
            'PlaybackSessionId': str(uuid.uuid4()).upper(),
            'Other': '{}|web_browser'.format(session_id),
            'User': user,
        }
        r = self.session.post(config.ENTITLEMENT, json=body, timeout=30)
        if r.status_code != 200:
            raise CityError('Entitlement failed: {} {}'.format(r.status_code, r.text[:200]))
        data = r.json()
        if data.get('ResponseCode') != 1 or not data.get('ContentUrl'):
            raise CityError('Not entitled: {}'.format(data.get('Message') or data.get('Response') or data))
        return {'url': data['ContentUrl'], 'license_url': data.get('LicenseUrl') or widevine.get('licenseUrl'),
                'auth_token': data.get('AuthToken'), 'title': feed.get('title', ''), 'live': live}
