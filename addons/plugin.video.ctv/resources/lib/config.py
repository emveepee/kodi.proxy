"""Bell Media identifiers, as used by the crave.ca web player (which now hosts CTV)."""

ACCOUNT = 'https://account.bellmedia.ca'
# crave.ca web client credentials (Authorization: Basic crave-web:default)
CLIENT_AUTH = 'Basic Y3JhdmUtd2ViOmRlZmF1bHQ='

GRAPHQL = 'https://rte-api.bellmedia.ca/graphql'
PLAYBACK = 'https://playback.rte-api.bellmedia.ca'
STREAM = 'https://stream.video.9c9media.com'
LICENSE = 'https://license.9c9media.com/widevine'

# platformId 1 = web; stream meta query mirrors the crave.ca player (HD, no UHD/HDR)
PLATFORM_ID = 1
STREAM_PARAMS = {'format': 'mpd', 'filter': 'fe', 'uhd': 'false', 'hd': 'true', 'mcv': 'false',
                 'mca': 'true', 'mta': 'true', 'stt': 'true'}

ORIGIN = 'https://www.crave.ca'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/141.0.0.0 Safari/537.36')

CHANNELS_TTL = 15 * 60
