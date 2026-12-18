"""cnn.com TVE catalog: tve-asset blocks parsed from the live page (channels, show/film carousels) and
from each series page (episodes grouped by season carousel). Parsed pages are cached with a TTL.

Asset attributes carry everything needed to play: data-asset-id is the Adobe/Bolt mediaId and
data-bolt-id the Bolt editId. Series assets have no bolt id and link to their series page.
"""
import hashlib
import re
import time
from html.parser import HTMLParser

import requests
import xbmc

from resources.lib import config, store

_TTL = 3600
_PLAYABLE = ('live-stream', 'film', 'episode')


class _Parser(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.assets = []
        self.carousel = ''
        self.cur = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get('class') or '').split()
        if 'tve-carousel' in classes:
            self.carousel = attrs.get('data-title') or ''
        if tag == 'div' and 'tve-asset' in classes:
            self.cur = {
                'type': attrs.get('data-content-type', ''),
                'title': attrs.get('data-asset-title', ''),
                'subtitle': attrs.get('data-asset-sub-title', ''),
                'plot': attrs.get('data-asset-description', ''),
                'url': attrs.get('data-asset-url', ''),
                'media_id': attrs.get('data-asset-id', ''),
                'edit_id': attrs.get('data-bolt-id', ''),
                'content_id': attrs.get('data-content-id', ''),
                'runtime': attrs.get('data-total-runtime', ''),
                'carousel': self.carousel,
                'image': '',
            }
            self.assets.append(self.cur)
            self.depth = 0
        if self.cur is None:
            return
        if tag == 'div':
            self.depth += 1
        elif tag in ('img', 'source') and not self.cur['image']:
            src = attrs.get('src') or attrs.get('data-src') or (attrs.get('srcset') or '').split(' ')[0]
            if src and not src.endswith('.svg'):
                self.cur['image'] = src

    def handle_endtag(self, tag):
        if self.cur is not None and tag == 'div':
            self.depth -= 1
            if self.depth <= 0:
                self.cur = None


def _fetch(path):
    r = requests.get(config.SITE + path, headers={'User-Agent': config.USER_AGENT}, timeout=30)
    r.raise_for_status()
    p = _Parser()
    p.feed(r.text)
    return p.assets


def assets(path):
    """All tve-asset dicts on a cnn.com page, in page order (served from cache within the TTL)."""
    name = 'page_{}.json'.format(hashlib.md5(path.encode('utf-8')).hexdigest()[:12])
    cache = store.load(name)
    if cache.get('assets') and cache.get('time', 0) + _TTL > time.time():
        return cache['assets']
    try:
        found = _fetch(path)
    except Exception as e:  # network or parse failure: fall back to a stale cache if there is one
        xbmc.log('[plugin.video.cnn] fetch {} failed: {}'.format(path, e), xbmc.LOGWARNING)
        return cache.get('assets') or []
    if found:
        store.save({'time': time.time(), 'assets': found}, name)
    return found


def _unique(items):
    seen, out = set(), []
    for a in items:
        key = a['content_id'] or a['url']
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


def slug(text):
    """URL-safe id. kodi.proxy re-quotes plugin query strings, so params must need no escaping."""
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


def categories():
    """(slug, title, image of its first item) of the live-page carousels holding shows or films, in page order."""
    out = []
    for a in assets(config.LIVE_PATH):
        if a['carousel'] and a['type'] in ('series', 'film') and a['carousel'] not in [c[1] for c in out]:
            out.append((slug(a['carousel']), a['carousel'], a['image']))
    return out


def category(cat_slug):
    return _unique(a for a in assets(config.LIVE_PATH)
                   if a['carousel'] and slug(a['carousel']) == cat_slug and a['type'] in ('series', 'film'))


def seasons(content_id):
    """List of (season title, [episodes]) for a series (content id like title-2573374), in page order."""
    out = []
    path = '/videos/' + content_id
    for a in _unique(a for a in assets(path) if a['type'] in _PLAYABLE and a['edit_id']):
        if not out or out[-1][0] != a['carousel']:
            out.append((a['carousel'], []))
        out[-1][1].append(a)
    return out
