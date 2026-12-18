"""STACKTV catalog (public Corus content API): views -> collections -> series / movies / channels,
series -> episodes, and live schedules. Cached for an hour (schedules 5 minutes).

Items are filtered by the session's authenticated origins (the Corus brands the linked TV provider
includes), so eg Adult Swim / YTV channels disappear when the provider doesn't carry them.
"""
import hashlib
import time

import requests

from resources.lib import config, store

CONTAINER = config.CONTENT + '/container/v1/'
SEGMENT = config.CONTENT + '/segment/v1/'
VIEWS = {'home': 'Feature Page', 'shows': 'Shows Page', 'live': 'Schedule View'}
PLAYABLE = ('episode', 'movie', 'channel', 'media')


def _get(url, ttl=config.CATALOG_TTL, **params):
    key = '{}?{}'.format(url, '&'.join('{}={}'.format(k, params[k]) for k in sorted(params)))
    name = 'cat_{}.json'.format(hashlib.md5(key.encode('utf-8')).hexdigest()[:12])
    cache = store.load(name)
    if ttl and cache.get('time', 0) + ttl > time.time() and 'data' in cache:
        return cache['data']
    r = requests.get(url, params=params, timeout=30, headers={'User-Agent': config.USER_AGENT, 'Origin': config.ORIGIN})
    r.raise_for_status()
    data = r.json()
    store.save({'time': time.time(), 'data': data}, name)
    return data


def _results(data):
    return data.get('results') or [] if isinstance(data, dict) else data or []


def containers(max_pages=10, **params):
    """All containers matching params (the API pages with limit/offset)."""
    items, offset = [], 0
    for _ in range(max_pages):
        data = _get(CONTAINER, limit=100, offset=offset, **params)
        page = _results(data)
        items += page
        if not (isinstance(data, dict) and data.get('next')) or not page:
            break
        offset += len(page)
    return items


def view_id(key):
    for v in containers(type='view', parent=config.APP['distribution_id']):
        if v.get('label') == VIEWS[key]:
            return v['guid']
    raise KeyError('STACKTV view not found: {}'.format(VIEWS[key]))


def entitled(item, origins):
    return not origins or item.get('origin') in origins


def collections(key):
    """[(title, guid)] of a view's collections (rows), in page order; rotators are skipped."""
    return [(c.get('label', ''), c['guid']) for c in containers(parent=view_id(key)) if c.get('type') == 'collection']


def children(guid, origins):
    """Entitled series / movies / channels / episodes / sub-collections of a container."""
    return [c for c in containers(parent=guid) if c.get('type') in ('series', 'collection') + PLAYABLE
            and c.get('status', 'published') == 'published' and (c.get('type') == 'collection' or entitled(c, origins))]


def item(guid):
    found = _results(_get(CONTAINER, guid=guid))
    return found[0] if found else {}


def episodes(series_guid):
    eps = [e for e in containers(parent=series_guid, type='episode') if e.get('status', 'published') == 'published']

    def key(e):
        d = e.get('data') or {}
        return (_int(d.get('season_number')), _int(d.get('episode_number')), d.get('pub_date') or '')
    return sorted(eps, key=key)


def channels(origins):
    return [c for c in containers(parent=view_id('live')) if c.get('type') == 'channel' and entitled(c, origins)]


def on_now(channel_guid):
    """The schedule entry airing now on a channel, or None (cached 5 min)."""
    now = int(time.time())
    try:
        data = _get(SEGMENT, ttl=300, parent=channel_guid, ordering='start_time_code', end_time_code__gt=now - now % 300,
                    status='published', limit=2, type='schedule')
    except requests.RequestException:
        return None
    for s in _results(data):
        if _int(s.get('start_time_code')) <= now < _int(s.get('end_time_code'), 1 << 40):
            return s
    return None


def image(item, *tags):
    """First image resource with one of tags (in order of preference)."""
    images = {r.get('tag'): r.get('uri') for r in item.get('resources') or [] if r.get('type') == 'image'}
    for tag in tags:
        if images.get(tag):
            return images[tag]
    return ''


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default
