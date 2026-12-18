"""Live channel list with now/next, from the crave.ca GraphQL live guide (cached briefly)."""
import time

import xbmc

from resources.lib import config, store

_CACHE = 'channels_v2.json'

_QUERY = '''query GetChannelEventList($sessionContext: SessionContext!, $groupId: String!) {
  liveChannelGroup(sessionContext: $sessionContext, groupId: $groupId) {
    channels {
      channelId
      streamContent { id title shortDescription locked metadataImages { channelLogo { url } thumbnail { url } } }
      events { eventTitle eventSubTitle startTimeUtc endTimeUtc eventDescription eventImage { url } }
    }
  }
}'''


def _parse_time(value):
    try:
        return time.mktime(time.strptime(value[:19], '%Y-%m-%dT%H:%M:%S')) - time.timezone
    except (TypeError, ValueError):
        return 0


def _image(obj):
    if isinstance(obj, list):
        obj = obj[0] if obj else {}
    return (obj or {}).get('url', '')


def _now(events):
    now = time.time()
    for e in events or []:
        if _parse_time(e.get('startTimeUtc')) <= now < _parse_time(e.get('endTimeUtc')):
            return e
    return {}


def get(bell):
    """List of dicts: id, title, logo, image (channel art), locked, now (title, subtitle, plot, image, end)."""
    cache = store.load(_CACHE)
    if cache.get('channels') and cache.get('time', 0) + config.CHANNELS_TTL > time.time():
        channels = cache['channels']
    else:
        try:
            data = bell.graphql(_QUERY, {'groupId': 'AllChannels',
                                         'sessionContext': {'userMaturity': 'ADULT', 'userLanguage': 'EN'}})
            channels = []
            for c in data['liveChannelGroup']['channels']:
                sc = c.get('streamContent') or {}
                channels.append({'id': str(sc.get('id') or c['channelId']), 'title': sc.get('title', ''),
                                 'plot': sc.get('shortDescription') or '', 'locked': bool(sc.get('locked')),
                                 'logo': _image((sc.get('metadataImages') or {}).get('channelLogo')),
                                 'image': _image((sc.get('metadataImages') or {}).get('thumbnail')),
                                 'events': c.get('events') or []})
            store.save({'time': time.time(), 'channels': channels}, _CACHE)
        except Exception as e:  # network/API failure: fall back to a stale cache
            xbmc.log('[plugin.video.ctv] channel list failed: {}'.format(e), xbmc.LOGWARNING)
            channels = cache.get('channels') or []
    for c in channels:
        c['now'] = _now(c['events'])
    return channels
