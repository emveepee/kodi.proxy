"""Citytv+ (Rogers Sports & Media) identifiers, as used by the citytvplus.ca web player."""

# catalog (public, CDN) and account (x-authorization) API hosts
CATALOG = 'https://production-cdn.citytvplus.ca/api'
ACCOUNT = 'https://production.citytvplus.ca/api'
API_PARAMS = {'device': 'web_browser', 'ff': 'idp,ldp,rpt,sv2,dpl,cd,es', 'lang': 'en-US'}

# Adobe Pass: Citytv+ starts the v1 registration-code flow itself (requestor cityvideolive)
MVPD = 'Rogers'
SIGNIN_RETURN = 'https://citytvplus.ca/signin/tve'
# what the web player sends as deviceInfo (base64 JSON)
DEVICE_INFO = {'model': 'Chrome', 'osName': 'Windows'}

# DIVA video data -> entitlement -> castLabs DRMtoday
FEED = 'https://feedpublisher-rogent.akamaized.net/divamulti/rogent/fe/video/videodata/v2/'
ENTITLEMENT = 'https://entitlement-cdn-prd.d3-rogent.com/api/v2/main/videos'
SOURCE_NAME = 'Desktop-DASH'   # Widevine DASH; the HLS sources are FairPlay only

ORIGIN = 'https://citytvplus.ca'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/141.0.0.0 Safari/537.36')

HOME_PATH = '/'
CHANNELS_PATH = '/channels'
CATALOG_TTL = 3600
