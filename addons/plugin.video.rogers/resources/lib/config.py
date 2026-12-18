"""Endpoints and the client identity the xtvapi expects."""

ADDON_ID = 'plugin.video.rogers'
PARTNER = 'rogers'

BASE = 'https://xtvapi.cloudtv.comcast.net/'

# The API is HAL and answers 406 Not Acceptable to a plain application/json Accept - the media
# type is the gate, not the token.
ACCEPT = 'application/comcast+hal+json, application/json, */*; q=0.01'

# The feature list the web client announces. It is not a free-form string: it selects which
# capabilities the catalogue exposes (local-tve, est, livod, record-tve ...), so trimming it
# changes what comes back.
CLIENT_PLATFORM = ('web;linear-tve;local-tve;est;i18n-ratings;beta-channels;'
                   'standard-sports-images;session;livod;local-tve-nbc-v3;record-tve')

HYPERGARD = '6.0.0'
LANGUAGE = 'en-CA'

# Device provisioning. provisionWeb needs only the identity token: the server mints the device
# token (a "WebXACT", good for about 14 days) rather than requiring one from Comcast's SecClient
# native library, which is what the ten-foot clients use and what we cannot reproduce.
PROVISION_WEB = 'partner/device/provisionWeb/'

CHANNEL_MAP = 'channelmap/{?freetome}'

# The app's Home screen. A tree of categories (TV, Movies, Sports, Kids, News,
# Networks), each leading with an "On Now" row - which is why Home is the quickest
# way to what is actually airing. Every query parameter in the template must be
# present even when empty: omitting `sort` or `filters` is a 500, the same kind of
# gate as the Accept header above.
BROWSE_ROOT = 'browse/root/?depth=2&maxPrograms=%d'
BROWSE_ROW = ('browse/node/%s/%s/?page=1&perPage=%d&sort=&filters=&embedPlayNowDetail=false&freetome=false')

# Listings for a set of channels: startTime is epoch MILLISECONDS, and the channel
# ids are the channel map's own `channelId`. Batched, but the url is the limit - 100
# ids is fine, 412 is HTTP 414, so ask per screenful rather than for everything.
TV_GRID = 'tvgrid/chunks/?startTime=%d&hours=%d&channelIds=%s'

# The grid itself carries only a title and times. The detail endpoint adds the
# episode title, season/episode and synopsis, and takes a repeated listingId, so a
# whole screenful costs one more request rather than one per programme.
LISTING_DETAIL = 'tvgrid/listings/detail/?%s'

# A playback session for the licence call. The form advertises an identityToken field, but the
# device token alone is accepted, which is what lets playback outlive the pasted token.
CREATE_SESSION = 'partner/drm/create-session/'

# Widevine. The body is JSON rather than a raw challenge, and the reply wraps the licence in
# JSON too - see Rogers.license_key.
LICENSE = 'https://mds-rogers.ccp.xcal.tv/license'

# Comcast's own ContentProtection scheme in the DASH manifest. The same uuid appears as
# drm.metadataUuid in the partner player config, and the pssh it wraps is the licence
# server's contentMetadata.
METADATA_UUID = 'afbcb50e-bf74-3d13-be8f-13930c783962'
