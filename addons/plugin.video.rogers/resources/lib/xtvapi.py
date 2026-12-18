"""The Comcast X1 catalogue API, as Rogers Xfinity Stream uses it.

Authentication is two steps and only the first needs a human:

  1. the identity token, pasted from a signed-in browser session. It lives one hour, which is
     plenty - it is used once.
  2. POST provisionWeb with it, and the server returns a device token ("WebXACT") good for about
     two weeks. That token is then the credential for everything else:
     `Authorization: CCP <xact>`.

Live stream urls need no resolver call: every channel in the channel map carries its own, under
_embedded.stream[0]._links.contentUrl.
"""
import base64
import json
import random
import re
import time

from urllib.parse import quote

import requests
import xbmc

from resources.lib import config, store

_LOG = '[%s] ' % config.ADDON_ID

# (connect, read). The connect half is what matters: Rogers' CDN publishes twenty
# addresses per host and two of them are dead - the same node under v4 and v6 -
# so a request that happens to try one waits out the OS connect timeout, a flat
# ~21s, before moving to the next address and succeeding. Capping the connect at a
# few seconds turns that stall into a blink; the read half stays generous because
# the channel map is 2.7MB.
TIMEOUT = (4, 40)


class RogersError(Exception):
    pass


class LoginRequired(RogersError):
    pass


def log(msg, level=xbmc.LOGINFO):
    xbmc.log(_LOG + msg, level)


def _fingerprint():
    # the web client sends a per-request id of this shape; the API rejects nothing for it, but it
    # is echoed back in server error pages, which makes a failure traceable
    return 'cloudtv_web_polymer_7.14.0_prod_%d_%d' % (time.time() * 1000,
                                                      random.randint(10000, 99999))


class Rogers(object):

    def __init__(self):
        self.session = requests.Session()
        # filled in by license_key(), for the caller to hand to the player
        self.certificate = ''

    # ---- auth -----------------------------------------------------------------------------

    def headers(self, auth=True):
        head = {
            'Accept': config.ACCEPT,
            'CLIENT-PLATFORM': config.CLIENT_PLATFORM,
            'X-Finity-Accept-Language': config.LANGUAGE,
            'X-HyperGard': config.HYPERGARD,
            'Fingerprint': _fingerprint(),
        }
        if auth:
            head['Authorization'] = 'CCP ' + self.xact()
        return head

    def xact(self):
        """The device token, provisioning one if the stored token is missing or stale."""
        data = store.load()
        token, expires = data.get('xact'), data.get('xact_expires', 0)
        # renew a little early rather than fail a listing at the boundary
        if token and time.time() < expires - 3600:
            return token
        return self.provision()

    def provision(self):
        """Trade the pasted identity token for a device token."""
        identity = self.setting('identity_token').strip()
        if not identity:
            raise LoginRequired('Paste the identity token from your browser into the addon '
                                'settings first (local storage key "tv-id-token").')

        resp = self.session.post(config.BASE + config.PROVISION_WEB,
                                 data={'identityToken': identity},
                                 headers=self.headers(auth=False), timeout=TIMEOUT)
        if resp.status_code != 200:
            # the identity token lives only an hour, so a stale paste is the usual cause
            raise LoginRequired('Could not provision this device (HTTP %s). The identity token '
                                'expires an hour after you sign in, so copy a fresh one.'
                                % resp.status_code)

        body = resp.json()
        token = body.get('xact')
        if not token:
            raise RogersError('provisionWeb returned no device token: %s' % sorted(body))
        expires = int(body.get('expires') or 0)
        store.update(xact=token, xact_expires=expires)
        log('provisioned a device token, good until %s'
            % time.strftime('%Y-%m-%d %H:%M', time.localtime(expires)))
        return token

    @staticmethod
    def setting(key):
        import xbmcaddon
        return xbmcaddon.Addon(config.ADDON_ID).getSetting(key) or ''

    def sign_out(self):
        store.clear()

    # ---- catalogue ------------------------------------------------------------------------

    def get(self, path):
        url = path if path.startswith('http') else config.BASE + path.lstrip('/')
        resp = self.session.get(url, headers=self.headers(), timeout=TIMEOUT)
        if resp.status_code == 401:
            # the device token was revoked or expired early; one retry with a fresh one
            self.provision()
            resp = self.session.get(url, headers=self.headers(), timeout=TIMEOUT)
        if resp.status_code != 200:
            raise RogersError('%s returned HTTP %s' % (url, resp.status_code))
        return resp.json()

    def post(self, path, data):
        url = path if path.startswith('http') else config.BASE + path.lstrip('/')
        resp = self.session.post(url, data=data, headers=self.headers(), timeout=TIMEOUT)
        if resp.status_code != 200:
            raise RogersError('%s returned HTTP %s' % (url, resp.status_code))
        return resp.json()

    def channels(self, kind='all', fresh=False):
        """Entitled channels, each with the stream url already attached.

        `isTve` is the Live TV / TV Go split, and the two are genuinely different services: a
        TV Go channel streams from the TVE CDN anywhere, while the rest come from the in-home
        CDN, which should refuse a request from outside the Rogers network. `kind` is
        "tve", "home" or "all".

        Cached, because the channel map is 2.7MB and every screen needs it - browsing cost
        a fresh download per keypress otherwise. `fresh=True` skips the cache, which is
        what playback does: the stream ids in those urls rotate, and a stale one is a
        failed tune rather than a slightly old channel name.
        """
        rows = _channel_cache_load() if not fresh else None
        if rows is None:
            rows = self._fetch_channels()
            _channel_cache_save(rows)
        if kind == 'tve':
            rows = [c for c in rows if c['isTve']]
        elif kind == 'home':
            rows = [c for c in rows if not c['isTve']]
        return rows

    def _fetch_channels(self):
        """The whole entitled line-up, unfiltered - channels() slices it and caches it."""
        data = self.get('channelmap/?freetome=false')
        out = []
        for chan in (data.get('_embedded') or {}).get('channels') or []:
            if not chan.get('entitled'):
                continue
            stream = self.stream_url(chan)
            if not stream:
                continue
            out.append({
                'callSign': chan.get('callSign') or '',
                'number': chan.get('number'),
                'channelId': chan.get('channelId'),
                # the tv grid answers by station, not channel, so keep both ids
                'stationId': chan.get('stationId'),
                'isTve': bool(chan.get('isTve')),
                'isHD': bool(chan.get('isHD')),
                'logo': ((chan.get('_links') or {}).get('logo') or {}).get('href', ''),
                'url': stream,
            })
        out.sort(key=lambda c: int(c['number']) if str(c['number']).isdigit() else 1 << 30)
        return out

    # ---- home / listings ------------------------------------------------------------------

    def home_rows(self):
        """The Home screen's "On Now" rows, in the app's own order.

        browse/root is a tree: six categories (TV, Movies, Sports, Kids, News, Networks),
        each holding rows. Only the "On Now" rows are offered here, because only those
        carry linearInfo - a channel this addon can actually tune. The rest of the tree is
        on-demand, which needs a resolver the addon does not have.
        """
        data = self.get(config.BROWSE_ROOT % 8)
        rows = []
        for cat in (data.get('_embedded') or {}).get('browseItems') or []:
            for row in (cat.get('_embedded') or {}).get('browseItems') or []:
                title = row.get('title') or ''
                if 'on now' not in title.lower():
                    continue
                # Take both ids from the row's own self link. The category's `slug` is
                # NOT the node id the browse url wants - using it is a 404 - and the
                # link already carries the pair the api expects.
                href = ((row.get('_links') or {}).get('self') or {}).get('href', '')
                pair = re.search(r'browse/node/(\d+)/(\d+)', href)
                if not pair:
                    continue
                rows.append({'title': title, 'node': pair.group(1), 'menu': pair.group(2),
                             'category': cat.get('title') or ''})
        return rows

    def row_items(self, node, menu, limit=40):
        """Programmes in a Home row, each resolved to the live channel showing it.

        An item without linearInfo, or on a channel this account cannot tune, is dropped
        rather than listed as something that would fail on play.
        """
        data = self.get(config.BROWSE_ROW % (node, menu, limit))
        tunable = {str(c['channelId']): c for c in self.channels()}
        out = []
        for item in (data.get('_embedded') or {}).get('browseItems') or []:
            info = (item.get('_embedded') or {}).get('linearInfo') or {}
            href = ((info.get('_links') or {}).get('tvListing') or {}).get('href', '')
            found = re.search(r'channelId=(\d+)', href)
            chan = tunable.get(found.group(1)) if found else None
            if not chan:
                continue
            # .../tvgrid/listing/<listingId>/?channelId=... - the same href carries the
            # listing, which is what buys the synopsis and episode numbering below
            listing_id = re.search(r'tvgrid/listing/(\d+)', href)
            out.append({
                'entityId': item.get('entityId'),
                'title': item.get('title') or '',
                'seriesTitle': item.get('seriesTitle') or '',
                'callSign': info.get('callsign') or chan['callSign'],
                'channelId': chan['channelId'],
                'number': chan['number'],
                'logo': chan['logo'],
                'startTime': _ms(info.get('startTime')),
                'endTime': _ms(info.get('endTime')),
                'programType': item.get('programType') or '',
                'releaseYear': item.get('releaseYear'),
                'isHD': bool(item.get('isHD')),
                'listingId': listing_id.group(1) if listing_id else None,
            })
        # one more request for the whole row: episode titles and synopses
        self._add_listing_detail(out)
        return out

    def now_playing(self, channel_ids):
        """What each of `channel_ids` is showing right now, keyed by STATION id.

        Note the asymmetry: the grid is asked by channelId and answers by stationId, so
        the caller passes channel ids and looks results up by station id. The channel map
        carries both.

        Two calls cover the whole batch however many channels are on screen: the grid for
        what is airing, then one detail call to flesh those listings out. A channel the
        grid has nothing for is simply absent from the result.
        """
        ids = [str(c) for c in channel_ids if c]
        if not ids:
            return {}
        now = int(time.time() * 1000)
        data = self.get(config.TV_GRID % (now, 1, ','.join(ids)))
        out = {}
        for chan in (data.get('_embedded') or {}).get('channels') or []:
            listings = (chan.get('_embedded') or {}).get('listings') or []
            current = None
            for listing in listings:
                start, end = _ms(listing.get('startTime')), _ms(listing.get('endTime'))
                if start and end and start <= now / 1000.0 < end:
                    current = listing
                    break
            if current is None and listings:
                current = listings[0]          # grid starts at `now`, so this is near enough
            if current is None:
                continue
            out[str(chan.get('stationId'))] = {
                'title': current.get('title') or '',
                'startTime': _ms(current.get('startTime')),
                'endTime': _ms(current.get('endTime')),
                'type': current.get('type') or '',
                'listingId': current.get('listingId'),
            }
        self._add_listing_detail(out)
        return out

    def _add_listing_detail(self, airings):
        """Fill in episode title, season/episode and synopsis, in one request.

        Takes anything carrying a `listingId` - the channel grid's airings, or a Home
        row's programmes - and updates them in place. Best-effort: a bare title and
        time is already usable, so a failure here leaves the entries as they were
        rather than losing the lot.
        """
        rows = list(airings.values()) if isinstance(airings, dict) else list(airings)
        wanted = {}
        for row in rows:
            if row.get('listingId'):
                wanted[str(row['listingId'])] = row
        if not wanted:
            return

        # The endpoint takes a batch but not an unlimited one: 50 ids answer, 55 are a
        # 400. Chunked well under that, so a channel row is one call and even a long
        # Home row is two.
        listings = []
        ids = list(wanted)
        for start in range(0, len(ids), 40):
            query = '&'.join('listingId=%s' % lid for lid in ids[start:start + 40])
            try:
                data = self.get(config.LISTING_DETAIL % query)
            except Exception as exc:
                log('listing detail unavailable: %s' % exc, xbmc.LOGWARNING)
                continue
            listings.extend((data.get('_embedded') or {}).get('listings') or [])

        for listing in listings:
            airing = wanted.get(str(listing.get('listingId')))
            if airing is None:
                continue
            work = (listing.get('_embedded') or {}).get('encodesCreativeWork') or {}
            series = (work.get('_embedded') or {}).get('partOfTvSeries') or {}
            season = (work.get('partOfSeason') or {}).get('seasonNumber')
            # derivedTitle is the episode's own name; for a one-off it just repeats the
            # programme title, which is why it is only used when it differs.
            episode = listing.get('derivedTitle') or work.get('name') or ''
            airing.update({
                'episode': episode if episode != (airing.get('title') or '') else '',
                'series': series.get('name') or '',
                'plot': work.get('description') or series.get('description') or '',
                'season': season,
                'episodeNumber': work.get('episodeNumber'),
                'isHD': bool(listing.get('isHD')),
                'hdLevel': listing.get('hdLevel') or '',
                'subtitled': bool(listing.get('isSubtitled') or listing.get('closedCaption')),
            })

    # ---- drm ------------------------------------------------------------------------------

    def drm_session(self):
        """A playback session for the licence call.

        Takes the device token alone - no identity token, despite the form advertising one, so
        this keeps working long after the pasted token has expired.
        """
        # hardAcquisition true is what the web player sends. Both values create a session, but
        # a soft one appears not to be good for an actual key request - a real challenge came
        # back 403 while the service certificate request on the same session succeeded.
        fields = {'xact': self.xact(), 'partnerId': config.PARTNER, 'hardAcquisition': 'true'}

        # The identity token is optional for *creating* a session - it succeeds without one -
        # but the web player always sends it, and a session made without it gets 401 from the
        # licence server for protected content. Send it while it is still valid; it lives an
        # hour, against the device token's fortnight.
        identity = self.setting('identity_token').strip()
        if identity and _token_alive(identity):
            fields['identityToken'] = identity
        elif identity:
            log('the stored identity token has expired, creating the session without it')

        body = self.post(config.CREATE_SESSION, fields)
        token = body.get('accessToken')
        if not token:
            raise RogersError('create-session returned no accessToken: %s' % sorted(body))
        return token

    def content_metadata(self, stream_url):
        """The DRM blob the licence server wants, read from the manifest.

        DASH carries it in Comcast's own ContentProtection element - the uuid is the
        `metadataUuid` from the partner player config - as a pssh box whose payload, base64'd,
        is exactly the DRMAGNOSTIC string the HLS variant publishes. Both forms are handled
        because the channel map offers HLS urls and the DASH ones are derived from them.
        """
        resp = self.session.get(stream_url, timeout=TIMEOUT)
        if resp.status_code != 200:
            raise RogersError('could not read the manifest (HTTP %s)' % resp.status_code)

        found = re.search(r'DRMAGNOSTIC="([^"]+)"', resp.text)
        if found:
            return found.group(1)

        found = re.search(r'<ContentProtection schemeIdUri="urn:uuid:%s.*?<cenc:pssh>(.*?)'
                          r'</cenc:pssh>' % config.METADATA_UUID, resp.text, re.DOTALL)
        if not found:
            return ''
        # strip the pssh box header: 4 size, 4 "pssh", 4 version/flags, 16 system id, 4 length
        payload = base64.b64decode(found.group(1).strip())[32:]
        return base64.b64encode(payload).decode('ascii')

    def service_certificate(self, access_token, metadata):
        """The Widevine service certificate, which this server requires.

        "CAQ=" is the CDM's certificate request, and the reply is the certificate rather than a
        licence. With it the CDM encrypts its client id - privacy mode - and without it the
        server refuses the real challenge with a bare 403. The web player fetches this before
        every playback for exactly this reason.
        """
        body = json.dumps({
            'accessAttributes': {'content:xcal:streamType': 'Geofenced'},
            'accessToken': access_token,
            'contentMetadata': metadata,
            'keySystem': 'widevine',
            'licenseRequest': 'CAQ=',
            'mediaUsage': 'stream',
        })
        resp = self.session.post(config.LICENSE, data=body, timeout=TIMEOUT, headers={
            'Content-Type': 'application/vnd.xcal.mds.licenseRequest+json; version=1',
            'Accept': 'application/vnd.xcal.mds.licenseResponse+json; version=1',
        })
        if resp.status_code != 200:
            raise RogersError('service certificate refused (HTTP %s)' % resp.status_code)
        return _unwrap_signed_message(resp.json().get('license', ''))

    def license_key(self, stream_url):
        """An inputstream.adaptive license_key for this stream, or '' if it is in the clear."""
        metadata = self.content_metadata(stream_url)
        if not metadata:
            return ''
        token = self.drm_session()
        payload = json.dumps({
            'accessAttributes': {'content:xcal:streamType': 'Geofenced'},
            'accessToken': token,
            'contentMetadata': metadata,
            'keySystem': 'widevine',
            'licenseRequest': 'b{SSM}',   # inputstream.adaptive substitutes the base64 challenge
            'mediaUsage': 'stream',
        })
        # Both media types matter. The server answers 406 Not Acceptable to a client that does
        # not ask for its own response type - the same gate the catalogue applies - and the
        # "; version=1" suffix is part of what the player sends. Values are percent-encoded
        # because the header section of a license_key is unescaped by the player.
        headers = '&'.join('%s=%s' % (name, quote(value, safe='/')) for name, value in (
            ('Content-Type', 'application/vnd.xcal.mds.licenseRequest+json; version=1'),
            ('Accept', 'application/vnd.xcal.mds.licenseResponse+json; version=1'),
        ))
        # url | headers | post body | response handling. JBlicense = parse the JSON reply and
        # base64-decode its "license" field, which is what this server returns alongside an
        # accessAttributesStatus.
        self.certificate = self.service_certificate(token, metadata)
        return '|'.join((config.LICENSE, headers, payload, 'JBlicense'))

    @staticmethod
    def stream_url(chan):
        """The channel's own manifest, as DASH, preferring the HD variant.

        The channel map publishes HLS urls - encodingFormat says so - but the same stem answers
        to .mpd, and only the DASH manifest is playable by an ordinary player: Comcast's HLS
        declares no #EXT-X-KEY at all, hiding the encryption in a private tag, so ExoPlayer and
        inputstream.adaptive see clear segments that are not. The DASH manifest carries proper
        cenc ContentProtection and a Widevine pssh.
        """
        streams = (chan.get('_embedded') or {}).get('stream') or []
        if not streams:
            return ''
        links = (streams[0].get('_links') or {})
        # contentUrl before hdContentUrl, deliberately. The -hd host serves a different DRM
        # policy - ROGERS-CENC-TVILHD-OTKR against TVIL - and the licence server answers 401
        # to the HD one for a web-provisioned (pcWin, software CDM) session. The browser plays
        # the plain variant for the same reason. HD presumably needs a hardware CDM.
        for rel in ('contentUrl', 'hdContentUrl'):
            href = (links.get(rel) or {}).get('href')
            if href:
                href = re.sub(r'\.m3u8(\?|$)', r'.mpd\1', href)
                # the channel map hands out http urls, and the CDN serves the identical
                # manifest over https. Android blocks cleartext by default, so ask for https
                # rather than rely on the app carrying a network security exception.
                return re.sub(r'^http://', 'https://', href)
        return ''


_CHANNEL_CACHE = 'channels.json'
_CHANNEL_TTL = 600          # 10 minutes; a line-up does not change faster than that


def _channel_cache_load():
    """The cached line-up, or None when there is none or it has aged out."""
    blob = store.load(_CHANNEL_CACHE)
    rows = blob.get('channels')
    if not rows:
        return None
    if time.time() - blob.get('fetched', 0) > _CHANNEL_TTL:
        return None
    return rows


def _channel_cache_save(rows):
    try:
        store.save({'fetched': time.time(), 'channels': rows}, _CHANNEL_CACHE)
    except OSError as exc:
        log('could not cache the channel map: %s' % exc, xbmc.LOGWARNING)


def _ms(value):
    """Epoch milliseconds (as the api gives them, often as a string) -> seconds."""
    try:
        return int(value) / 1000.0
    except (TypeError, ValueError):
        return 0.0


def _token_alive(token, slack=30):
    """True if a JWT has not expired. Identity tokens live one hour, and a dead one is
    silently ignored by create-session, which makes a failed test look like a failed
    hypothesis."""
    try:
        body = json.loads(base64.urlsafe_b64decode(token.split('.')[1] + '=='))
        return time.time() + slack < body['exp']
    except Exception:
        return False


def _unwrap_signed_message(cert):
    """Return the SignedDrmCertificate inside a Widevine SignedMessage.

    The licence server answers a certificate request with a SignedMessage - protobuf field 1 is
    the type (5, SERVICE_CERTIFICATE) and field 2 is the certificate itself. Android's MediaDrm
    wants the inner SignedDrmCertificate for its "serviceCertificate" property, and rejects the
    wrapper with "Signed message is empty / Failed to verify service certificate signature",
    because it reads our type varint where it expects a length-delimited certificate.

    Anything that is not such a wrapper is handed back untouched.
    """
    if not cert:
        return ''
    try:
        raw = base64.b64decode(cert + '=' * (-len(cert) % 4))
    except Exception:
        return cert

    def varint(data, pos):
        value = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            value |= (byte & 0x7f) << shift
            if not byte & 0x80:
                return value, pos
            shift += 7

    try:
        pos = 0
        kind = None
        while pos < len(raw):
            key, pos = varint(raw, pos)
            field, wire = key >> 3, key & 7
            if wire == 0:                      # the message type
                kind, pos = varint(raw, pos)
            elif wire == 2:
                length, pos = varint(raw, pos)
                if field == 2 and kind == 5:   # SERVICE_CERTIFICATE
                    return base64.b64encode(raw[pos:pos + length]).decode('ascii')
                pos += length
            else:
                break
    except Exception as e:
        log('could not unwrap the service certificate, sending it as-is: %r' % e)
    return cert


def logo_url(template, width=320, height=180):
    """Resolve a myriad logo template.

    The template is RFC 6570, and the expansion block is in the *middle* of the query:

        .../select/logo?entityId=123{&width,height,gravity,rule,...}&extent=true

    so it has to be removed rather than truncated at - cutting the string at the first brace
    drops `extent=true`, and without that the logo is scaled to fill the box instead of being
    padded into it, which renders a channel mark at tile size. A 16:9 box matches the row
    artwork these sit in; the marks themselves are wide, not square.
    """
    if not template:
        return ''
    base = re.sub(r'\{[^}]*\}', '', template)
    joiner = '&' if '?' in base else '?'
    return '%s%swidth=%d&height=%d' % (base, joiner, width, height)

def image_url(entity_id, width=342, height=513, ratio="2x3"):
    """Artwork for a programme, by entity id.

    The browse collections advertise this as a programImageLink template, but it is the
    same myriad host for every entity, so building it directly saves carrying the
    template through every row. Unlike a channel logo this is real poster art, which is
    what makes a Home row look like one - the logo is only the fallback.
    """
    if not entity_id:
        return ''
    return ('https://edge.myriad-gn-xcr.xcr.comcast.net/select/image'
            '?entityId=%s&width=%d&height=%d&rule=tight&ratio=%s'
            % (entity_id, width, height, ratio))
