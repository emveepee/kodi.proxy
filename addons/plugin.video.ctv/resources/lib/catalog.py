"""Home, Shows and Movies from the crave.ca GraphQL catalog (the CTV-with-provider tier).

Screen -> rows (containers) -> series / movies (plus episodes and live events on Home);
series -> seasons -> episodes. Lock state is per
episode (a series can be open with only some episodes playable), so locked items are dropped.
Results are cached for an hour. Container ids contain '/', which kodi.proxy re-quotes badly in
plugin URLs, so rows are addressed by screen key + position instead.
"""
import hashlib
import time

from resources.lib import channels, store

_TTL = 3600
_SC = {'userMaturity': 'ADULT', 'userLanguage': 'EN'}

SCREENS = {'home': 'contentid/crave-only-home-screen',
           'shows': 'contentid/crave-only-shows-screen', 'movies': 'contentid/crave-only-movies-screen'}

_IMAGES = 'metadataImages { poster { url } thumbnail { url } }'

# Home rows also hold single episodes (ContentMetadata: Latest Episodes, Etalk) and live channels with
# their scheduled events (LiveChannel: Live & Upcoming Sports, CTV News); field names from the crave.ca
# web bundle (introspection is disabled)
_ITEM_FRAGMENTS = '''
      ... on MediaMetadata { id title path locked mediaType %s }
      ... on ContentMetadata { id title locked contentType episodeNumber seasonNumber broadcastDate
                               shortDescription duration { timeInSecs } media { title }
                               metadataImages { thumbnail { url } } }
      ... on LiveChannel { streamContent { id title locked }
                           events { eventTitle eventDescription startTimeUtc endTimeUtc eventImage { url } } }
''' % _IMAGES

_SCREEN = '''query($sessionContext: SessionContext!, $id: String!, $limit: Int, $cursor: String) {
  screen(sessionContext: $sessionContext, id: $id) {
    screenContentsPage(limit: $limit, cursor: $cursor) {
      cursor screenContents { __typename ... on Container { id displayTitle style } }
    }
  }
}'''

_CONTAINER = '''query($sessionContext: SessionContext!, $id: String!, $cursor: String, $limit: Int) {
  container(sessionContext: $sessionContext, id: $id) {
    containerItemsPage(cursor: $cursor, limit: $limit) {
      cursor items { __typename %s }
    }
  }
}''' % _ITEM_FRAGMENTS

_MEDIA = '''query($sessionContext: SessionContext!, $ids: [String!]!) {
  medias(sessionContext: $sessionContext, ids: $ids) {
    id title mediaType description seasons { id title seasonNumber } %s
  }
}''' % _IMAGES

_SEASON = '''query($sessionContext: SessionContext!, $id: String!, $cursor: String, $limit: Int) {
  contentsBySeasonIdItemsPage(sessionContext: $sessionContext, id: $id, cursor: $cursor, limit: $limit) {
    cursor items { id title episodeNumber locked shortDescription broadcastDate duration { timeInSecs }
                   metadataImages { thumbnail { url } } }
  }
}'''

_CONTENTS = '''query($sessionContext: SessionContext!, $id: String!, $cursor: String, $limit: Int) {
  contentsByMediaIdItemsPage(sessionContext: $sessionContext, id: $id, cursor: $cursor, limit: $limit) {
    cursor items { id title locked contentType duration { timeInSecs } }
  }
}'''

# rows that are personal, promotional or not series/movies
_SKIP_STYLES = ('TEASER', 'CONTINUEWATCHING', 'MYLIST')
_KINDS = ('SERIES', 'MOVIE')


def _cached(bell, query, variables, key):
    name = 'gql_{}.json'.format(hashlib.md5(key.encode('utf-8')).hexdigest()[:12])
    cache = store.load(name)
    if cache.get('time', 0) + _TTL > time.time() and 'data' in cache:
        return cache['data']
    data = bell.graphql(query, dict(variables, sessionContext=_SC))
    store.save({'time': time.time(), 'data': data}, name)
    return data


def _pages(bell, query, variables, root, key, limit=50, max_pages=10):
    """All items of a cursor-paged list."""
    items, cursor = [], None
    for _ in range(max_pages):
        page = _cached(bell, query, dict(variables, limit=limit, cursor=cursor),
                       '{}|{}'.format(key, cursor))[root]
        if root == 'screen':
            page = page['screenContentsPage']
            items += page['screenContents']
        elif root == 'container':
            page = page['containerItemsPage']
            items += page['items']
        else:
            items += page['items']
        cursor = page.get('cursor')
        if not cursor:
            break
    return items


def image(images, kind='thumbnail'):
    return ((images or {}).get(kind) or {}).get('url', '')


def rows(bell, screen):
    """[(title, container id)] of a screen's series/movie rows, in page order."""
    out = []
    for c in _pages(bell, _SCREEN, {'id': SCREENS[screen]}, 'screen', 'screen|' + screen, limit=10):
        if c.get('__typename') == 'Container' and c.get('id') and c.get('style') not in _SKIP_STYLES:
            # some Home rows are untitled (displayTitle null)
            out.append(((c.get('displayTitle') or '').strip() or 'Featured', c['id']))
    return out


def row_previews(bell, screen):
    """[(index, title, first item's image)] of the screen rows that have something playable.
    Rows are fetched in parallel (cached), so the first visit costs ~one round trip."""
    from concurrent.futures import ThreadPoolExecutor
    listed = rows(bell, screen)
    bell.access_token()  # refresh once up front, not in every thread
    with ThreadPoolExecutor(max_workers=8) as pool:
        contents = list(pool.map(lambda i: _safe_row(bell, screen, i), range(len(listed))))
    return [(i, listed[i][0], image(items[0].get('metadataImages')))
            for i, items in enumerate(contents) if items]


def _safe_row(bell, screen, index):
    try:
        return row(bell, screen, index)
    except Exception:  # one bad row must not hide the others
        return []


def row(bell, screen, index):
    """Playable items of the index-th row of a screen: unlocked series/movies (MediaMetadata), episodes
    (ContentMetadata) and events on now on unlocked live channels (as kind 'event', sorted by start)."""
    container_id = rows(bell, screen)[index][1]
    items = _pages(bell, _CONTAINER, {'id': container_id}, 'container', 'row|' + container_id)
    out, events, now = [], [], time.time()
    for i in items:
        kind = i.get('__typename')
        if kind == 'MediaMetadata':
            if i.get('id') and not i.get('locked') and i.get('mediaType') in _KINDS:
                out.append(i)
        elif kind == 'ContentMetadata':
            if i.get('id') and not i.get('locked'):
                out.append(i)
        elif kind == 'LiveChannel':
            stream = i.get('streamContent') or {}
            if not stream.get('id') or stream.get('locked'):
                continue
            for ev in i.get('events') or []:
                start = channels._parse_time(ev.get('startTimeUtc'))
                end = channels._parse_time(ev.get('endTimeUtc'))
                if not (start and start <= now < end):
                    continue  # only events on now; upcoming ones would just tune the channel to something else
                events.append({'__typename': 'event', 'id': stream['id'], 'channel': stream.get('title', ''),
                               'title': ev.get('eventTitle', ''), 'description': ev.get('eventDescription') or '',
                               'start': start, 'end': end, 'on_now': bool(start and start <= now < end),
                               'metadataImages': {'thumbnail': {'url': (ev.get('eventImage') or {}).get('url', '')}}})
    events.sort(key=lambda e: e['start'])
    return out + events


def media(bell, media_id):
    return _cached(bell, _MEDIA, {'ids': [media_id]}, 'media|' + media_id)['medias'][0]


def episodes(bell, season_id):
    items = _pages(bell, _SEASON, {'id': season_id}, 'contentsBySeasonIdItemsPage', 'season|' + season_id)
    return [e for e in items if not e.get('locked')]


def season_counts(bell, seasons):
    """{season id: number of playable episodes}, fetched in parallel (cached)."""
    from concurrent.futures import ThreadPoolExecutor
    bell.access_token()
    with ThreadPoolExecutor(max_workers=8) as pool:
        counts = list(pool.map(lambda s: len(episodes(bell, s['id'])), seasons))
    return dict(zip([s['id'] for s in seasons], counts))


def feature(bell, media_id):
    """Content id of a movie's playable feature (not a trailer or extra)."""
    items = _pages(bell, _CONTENTS, {'id': media_id}, 'contentsByMediaIdItemsPage', 'contents|' + media_id)
    playable = [c for c in items if not c.get('locked')]
    for c in playable:
        if c.get('contentType') == 'FEATURE':
            return c['id']
    return playable[0]['id'] if playable else None
