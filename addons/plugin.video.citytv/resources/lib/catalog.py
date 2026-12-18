"""Citytv+ catalog (public CDN API): Home rows, lists, show seasons/episodes, channels and schedules.

Pages and lists are cached for an hour. Home rows are addressed by their position on the page: list
parameters ("genre:home & renovation") contain characters kodi.proxy re-quotes badly in plugin URLs.
"""
import hashlib
import re
import time

import requests

from resources.lib import config, store

# Home row templates that are not catalogue rows: brand links, continue watching (account), live TV
# (has its own menu)
_SKIP_TEMPLATES = ('S1', 'U2', 'EPG1', 'EPG2', 'EPG3')
_PLAYABLE = ('episode', 'movie', 'program', 'channel')


def _get(endpoint, ttl=config.CATALOG_TTL, **params):
    key = '{}?{}'.format(endpoint, '&'.join('{}={}'.format(k, params[k]) for k in sorted(params)))
    name = 'cat_{}.json'.format(hashlib.md5(key.encode('utf-8')).hexdigest()[:12])
    cache = store.load(name)
    if ttl and cache.get('time', 0) + ttl > time.time() and 'data' in cache:
        return cache['data']
    r = requests.get(config.CATALOG + endpoint, params=dict(config.API_PARAMS, sub='tve', **params), timeout=30,
                     headers={'User-Agent': config.USER_AGENT, 'Origin': config.ORIGIN})
    r.raise_for_status()
    data = r.json()
    if ttl:
        store.save({'time': time.time(), 'data': data}, name)
    return data


def _all(endpoint, max_pages=10, **params):
    """All items of a paged list endpoint."""
    items = []
    for page in range(1, max_pages + 1):
        data = _get(endpoint, page=page, page_size=50, **params)
        items += data.get('items') or []
        if not (data.get('paging') or {}).get('next'):
            break
    return items


def image(item, kind='tile', width=480, height=270):
    """Item image resized server-side (the image service takes Width/Height in the query)."""
    url = (item.get('images') or {}).get(kind) or ''
    if url:
        url = re.sub(r'Width=\d+', 'Width={}'.format(width), url)
        url = re.sub(r'Height=\d+', 'Height={}'.format(height), url)
    return url


def entitled(item, packages):
    """Hide items whose entitlement packages the account doesn't have (untagged items stay)."""
    need = (item.get('customFields') or {}).get('entitlements')
    if not need or not packages:
        return True
    return bool(set(need.split(',')) & packages)


def video_id(item):
    return (item.get('customFields') or {}).get('videoId')


def home_rows():
    """[(title, list id, parameter)] of the Home page's catalogue rows, in page order."""
    out = []
    for entry in _get('/page', path=config.HOME_PATH, list_page_size=30, max_list_prefetch=0).get('entries') or []:
        lst = entry.get('list') or {}
        if entry.get('type') != 'ListEntry' or not lst.get('id') or entry.get('template') in _SKIP_TEMPLATES:
            continue
        title = (entry.get('title') or lst.get('title') or '').strip() or 'Featured'
        out.append((title, str(lst['id']), lst.get('parameter')))
    return out


def row(index, packages):
    _title, list_id, param = home_rows()[index]
    extra = {'param': param} if param else {}
    return [i for i in _all('/lists/' + list_id, **extra) if entitled(i, packages)]


def children(item_id, packages):
    """Seasons of a show, or episodes of a season."""
    return [i for i in _all('/items/{}/children'.format(item_id)) if entitled(i, packages)]


def item(item_id):
    return _get('/items/' + str(item_id))


def channels(packages):
    entries = _get('/page', path=config.CHANNELS_PATH, list_page_size=50).get('entries') or []
    items = next(((e.get('list') or {}).get('items') for e in entries if (e.get('list') or {}).get('items')), [])
    return [c for c in items if c.get('type') == 'channel' and video_id(c) and entitled(c, packages)]


def region():
    try:
        return _get('/location', ttl=24 * 3600).get('region') or 'on'
    except requests.RequestException:
        return 'on'


def on_now(channel_ids):
    """{channel id: schedule entry airing now} from the EPG (cached 5 min)."""
    if not channel_ids:
        return {}
    now = time.time()
    hour = int(time.strftime('%H', time.gmtime(now)))
    try:
        data = _get('/schedules', ttl=300, channels=','.join(channel_ids), date=time.strftime('%Y-%m-%d', time.gmtime(now)),
                    hour=hour, duration=2, intersect='true', region=region())
    except requests.RequestException:
        return {}
    out = {}
    for ch in data or []:
        for s in ch.get('schedules') or []:
            start, end = _ts(s.get('startDate')), _ts(s.get('endDate'))
            if start <= now < end:
                out[str(ch.get('channelId'))] = s
    return out


def _ts(value):
    try:
        return time.mktime(time.strptime(value[:19], '%Y-%m-%dT%H:%M:%S')) - time.timezone
    except (TypeError, ValueError):
        return 0
