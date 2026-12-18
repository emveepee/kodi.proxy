"""Live channel map from the live-stream assets on cnn.com/videos/live, cached with a TTL.

Falls back to config.CHANNELS if the page can't be fetched or parsed.
"""
import time

import xbmc

from resources.lib import catalog, config, store

_CACHE = 'channels_v2.json'


def _scrape():
    found = {}
    for a in catalog.assets(config.LIVE_PATH):
        if a['type'] != 'live-stream' or not (a['media_id'] and a['edit_id']):
            continue
        slug = a['url'].rsplit('/', 1)[-1] or a['media_id']
        if slug not in found:
            found[slug] = (a['title'] or slug, a['media_id'], a['edit_id'], a['image'])
    return found


def get():
    cache = store.load(_CACHE)
    if cache.get('channels') and cache.get('time', 0) + config.CHANNELS_TTL > time.time():
        return {k: tuple(v) for k, v in cache['channels'].items()}
    try:
        found = _scrape()
    except Exception as e:  # network or parse failure: keep last cache or built-in map
        xbmc.log('[plugin.video.cnn] channel refresh failed: {}'.format(e), xbmc.LOGWARNING)
        found = {}
    if not found:
        return {k: tuple(v) for k, v in (cache.get('channels') or config.CHANNELS).items()}
    store.save({'time': time.time(), 'channels': found}, _CACHE)
    return found
