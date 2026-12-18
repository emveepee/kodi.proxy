"""WBD Bolt playback client (v2_token -> bootstrap -> tokenExchange -> playbackInfo), as used by cnn.com.

Auth is an anonymous `st` cookie from /v2_token. Every response may also return `x-wbd-session-state`
fragments (`name:value;name:value`) which are merged and sent back on later requests. tokenExchange
adds the TV-provider entitlement to that state.
"""
import uuid

import requests
import xbmc

from resources.lib import config


class BoltError(Exception):
    pass


def log(msg):
    xbmc.log('[plugin.video.cnn] bolt: {}'.format(msg), xbmc.LOGDEBUG)


def _decoder(codec, profiles, max_level):
    return {
        'codec': codec, 'profiles': profiles, 'maxLevel': max_level,
        'levelConstraints': {
            'width': {'min': 0, 'max': 1920},
            'height': {'min': 0, 'max': 1080},
            'framerate': {'min': 0, 'max': 60},
        },
    }


CAPABILITIES = {
    'manifests': {'formats': {'dash': {}}},
    'codecs': {
        'audio': {'decoders': [{'codec': 'aac', 'profiles': ['lc', 'hev', 'hev2']}]},
        'video': {
            'decoders': [_decoder('h264', ['high', 'main', 'baseline'], '5.2')],
            'hdrFormats': [],
        },
    },
    'contentProtection': {'contentDecryptionModules': [{'drmKeySystem': 'widevine', 'maxSecurityLevel': 'l3'}]},
    'devicePlatform': {
        'network': {
            'capabilities': {'protocols': {'http': {'byteRangeRequests': True}}},
            'lastKnownStatus': {'networkTransportType': 'unknown'},
        },
        'videoSink': {
            'capabilities': {'colorGamuts': ['standard'], 'hdrFormats': []},
            'lastKnownStatus': {'height': 1080, 'width': 1920},
        },
    },
}


class Bolt(object):
    def __init__(self, device_id):
        self.device_id = device_id
        self.state = {}
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': config.USER_AGENT,
            'Origin': 'https://www.cnn.com',
            'Referer': 'https://www.cnn.com/',
            'x-device-info': 'cnn/{} (desktop/desktop; Windows/10; {})'.format(config.BOLT_APP_VERSION, device_id),
            'x-disco-client': 'WEB:10:cnn:{}'.format(config.BOLT_APP_VERSION),
            'x-disco-params': 'realm=bolt,bid=cnn,features=ar',
            'x-wbd-preferred-language': 'en-US,en',
        })

    def _post(self, path, body):
        headers = {}
        if self.state:
            headers['x-wbd-session-state'] = ';'.join('{}:{}'.format(k, v) for k, v in self.state.items())
        r = self.session.post(config.BOLT_HOST + path, json=body, headers=headers)
        for part in (r.headers.get('x-wbd-session-state') or '').split(';'):
            if ':' in part:
                k, v = part.split(':', 1)
                self.state[k.strip()] = v
        if r.status_code >= 400:
            raise BoltError('{} failed: {} {}'.format(path, r.status_code, r.text[:300]))
        return r

    def play(self, media_id, edit_id, adobe_token):
        """Returns dict(url, license_url, format) for a channel."""
        # anonymous Bolt token; returned as the `st` cookie the session sends on later calls
        r = self.session.get(config.BOLT_HOST + '/v2_token', params={'realm': 'bolt'})
        if r.status_code != 200 or 'st' not in self.session.cookies:
            raise BoltError('/v2_token failed: {} {}'.format(r.status_code, r.text[:300]))
        self._post('/session-context/headwaiter/v1/bootstrap', {})
        self._post('/proxy-api/v1/tokenExchange', {
            'accessTokenType': 'adobe',
            'accessToken': adobe_token,
            'appId': config.BOLT_APP_ID,
            'mediaId': media_id,
            'params': {'realm': 'bolt', 'deviceId': self.device_id},
        })
        data = self._post('/any/playback/v1/playbackInfo', {
            'appBundle': 'cnn',
            'consumptionType': 'streaming',
            'deviceInfo': {
                'deviceId': self.device_id,
                'browser': {'name': 'Chrome', 'version': '130.0.0.0'},
                'make': 'desktop', 'model': 'desktop',
                'os': {'name': 'Windows', 'version': '10'},
                'platform': 'WEB', 'deviceType': 'web',
                'player': {
                    'sdk': {'name': 'Beam Player Desktop', 'version': config.BOLT_APP_VERSION},
                    'mediaEngine': {'name': 'GLUON_BROWSER', 'version': '11.0.0'},
                    'playerView': {'height': 1080, 'width': 1920},
                },
            },
            'editId': edit_id,
            'capabilities': CAPABILITIES,
            'gdpr': False,
            'firstPlay': False,
            'playbackSessionId': str(uuid.uuid4()),
            'applicationSessionId': str(uuid.uuid4()),
            'userPreferences': {'videoQuality': 'best', 'uiLanguage': 'en-US'},
            'features': ['mlp'],
        }).json()

        manifest = data.get('manifest') or {}
        if not manifest.get('url'):
            raise BoltError('playbackInfo returned no manifest: {}'.format(str(data)[:300]))
        widevine = ((data.get('drm') or {}).get('schemes') or {}).get('widevine') or {}
        log('playbackInfo ok: format={} drm expires {}'.format(manifest.get('format'),
                                                              (data.get('drm') or {}).get('expirationDate')))
        return {
            'url': manifest['url'],
            'format': manifest.get('format', 'dash'),
            'license_url': widevine.get('licenseUrl'),
        }
