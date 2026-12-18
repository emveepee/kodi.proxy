"""CTV live channels via a Bell Media account (TV provider linked on crave.ca)."""
import base64
import json
import os
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import routing

from resources.lib import catalog, channels
from resources.lib.bell import Bell, BellError, LoginRequired

plugin = routing.Plugin()

_PATH = xbmcaddon.Addon().getAddonInfo('path')
ADDON_ART = {'thumb': os.path.join(_PATH, 'icon.png'), 'icon': os.path.join(_PATH, 'icon.png'),
             'fanart': os.path.join(_PATH, 'fanart.jpg')}


def _menu(label):
    item = xbmcgui.ListItem(label)
    item.setArt(ADDON_ART)
    return item


def notify_error(msg):
    xbmc.log('[plugin.video.ctv] {}'.format(msg), xbmc.LOGERROR)
    xbmcgui.Dialog().ok('CTV', msg)


@plugin.route('/')
def index():
    bell = Bell()
    if bell.signed_in():
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(screen, id='home'), _menu('Home'), True)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(live), _menu('Live TV'), True)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(screen, id='shows'), _menu('Shows'), True)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(screen, id='movies'), _menu('Movies'), True)
        label = 'Signed in ({}) - sign out'.format(bell.state.get('username', ''))
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(logout), _menu(label), False)
    else:
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(login), _menu('Sign in with Bell Media account'), False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/login')
def login():
    bell = Bell()
    username = xbmcgui.Dialog().input('Bell Media email', defaultt=bell.state.get('username', ''))
    if not username:
        return
    password = xbmcgui.Dialog().input('Bell Media password', option=xbmcgui.ALPHANUM_HIDE_INPUT)
    if not password:
        return
    try:
        bell.login(username, password)
        names = [n for n in bell.entitlements() if n]
    except BellError as e:
        return notify_error(str(e))
    xbmcgui.Dialog().ok('CTV', 'Signed in as {}. TV provider channels: {}'.format(
        username, ', '.join(names) or 'none linked - link your TV provider on crave.ca'))


@plugin.route('/logout')
def logout():
    Bell().logout()
    xbmcgui.Dialog().ok('CTV', 'Signed out')


def _sized(url, width, height):
    # both Bell image hosts resize on ?width=&height= (JPEG only; images2 squashes if only width is
    # given); sources are 2000px-4K
    if url.startswith(('https://images.rte.bellmedia.ca/', 'https://images2.9c9media.com/')):
        return '{}?width={}&height={}'.format(url.split('?', 1)[0], width, height)
    return url


def _clock(value):
    t = channels._parse_time(value)
    return time.strftime('%H:%M', time.localtime(t)) if t else ''


@plugin.route('/live')
def live():
    try:
        chans = channels.get(Bell())
    except LoginRequired as e:
        return notify_error(str(e))
    for c in chans:
        if c['locked']:
            continue
        now = c['now']
        label = c['title']
        plot = c['plot']
        if now:
            label = '{} - {}'.format(c['title'], now.get('eventTitle', ''))
            plot = '{} - {}  {}\n{}'.format(_clock(now.get('startTimeUtc')), _clock(now.get('endTimeUtc')),
                                           now.get('eventTitle', ''), now.get('eventDescription') or '')
        # tile = the channel's own art (stable, so continue-watching shows the channel, not a past
        # show), icon = channel logo, fanart = what's on now
        image = channels._image(now.get('eventImage')) if now else ''
        item = xbmcgui.ListItem(label)
        # channels whose Bell art is generic ("WATCH LIVE", a crave placeholder) ship a logo tile
        tile = os.path.join(_PATH, 'resources', 'media', 'channels', c['id'] + '.jpg')
        thumb = tile if os.path.exists(tile) else _sized(c.get('image', ''), 480, 270)
        item.setArt({'thumb': thumb or c['logo'] or ADDON_ART['thumb'],
                     'icon': c['logo'] or ADDON_ART['icon'],
                     'fanart': _sized(image or c.get('image', ''), 960, 540) or ADDON_ART['fanart']})
        item.setInfo('video', {'title': label, 'plot': plot, 'mediatype': 'video'})
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=c['id'], _play=1), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


def _art(images, poster=False):
    thumb = catalog.image(images)
    art = {'thumb': _sized(thumb, 480, 270) or ADDON_ART['thumb'], 'icon': ADDON_ART['icon'],
           'fanart': _sized(thumb, 960, 540) or ADDON_ART['fanart']}
    if poster and catalog.image(images, 'poster'):
        art['poster'] = _sized(catalog.image(images, 'poster'), 342, 513)
    return art


def _list(func):
    """Run a catalog call, showing sign-in / API errors instead of an empty folder."""
    try:
        return func()
    except BellError as e:
        notify_error(str(e))
    except Exception as e:  # network / unexpected API shape
        notify_error('CTV catalog error: {}'.format(e))
    return None


@plugin.route('/screen')
def screen():
    key = plugin.args.get('id', ['shows'])[0]
    bell = Bell()
    for index, title, image in _list(lambda: catalog.row_previews(bell, key)) or []:
        item = _menu(title)
        if image:
            item.setArt({'thumb': _sized(image, 480, 270), 'icon': ADDON_ART['icon'], 'fanart': _sized(image, 960, 540)})
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(row, screen=key, index=index), item, True)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/row')
def row():
    key = plugin.args.get('screen', ['shows'])[0]
    index = int(plugin.args.get('index', ['0'])[0])
    bell = Bell()
    kinds = set()
    for m in _list(lambda: catalog.row(bell, key, index)) or []:
        kinds.add(m['__typename'])
        if m['__typename'] == 'ContentMetadata':
            _add_episode(m)
            continue
        if m['__typename'] == 'event':
            _add_event(m)
            continue
        item = xbmcgui.ListItem(m['title'])
        item.setArt(_art(m.get('metadataImages'), poster=True))
        if m['mediaType'] == 'SERIES':
            item.setInfo('video', {'title': m['title'], 'mediatype': 'tvshow'})
            xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(series, id=m['id']), item, True)
        else:
            item.setInfo('video', {'title': m['title'], 'mediatype': 'movie'})
            item.setProperty('IsPlayable', 'true')
            xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, movie=m['id'], _play=1), item, False)
    if kinds == {'ContentMetadata'}:
        xbmcplugin.setContent(plugin.handle, 'episodes')
    elif 'event' in kinds or 'ContentMetadata' in kinds:
        xbmcplugin.setContent(plugin.handle, 'videos')
    else:
        xbmcplugin.setContent(plugin.handle, 'movies' if key == 'movies' else 'tvshows')
    xbmcplugin.endOfDirectory(plugin.handle)


def _add_episode(e):
    """A single episode from a Home row (Latest Episodes): 'Show - Title'.

    The show name goes in the title too: NextPVR captions a tile with info title only, and daily shows
    title their episodes with just the air date ("Tuesday, November 3, 2026")."""
    show = (e.get('media') or {}).get('title') or ''
    label = ' - '.join(p for p in (show, e['title']) if p)
    item = xbmcgui.ListItem(label)
    item.setArt(_art(e.get('metadataImages')))
    info = {'title': label, 'tvshowtitle': show, 'plot': e.get('shortDescription') or '',
            'mediatype': 'episode', 'aired': (e.get('broadcastDate') or '')[:10]}
    if e.get('seasonNumber'):
        info['season'] = int(e['seasonNumber'])
    if e.get('episodeNumber'):
        info['episode'] = int(e['episodeNumber'])
    secs = (e.get('duration') or {}).get('timeInSecs')
    if secs:
        info['duration'] = int(secs)
    item.setInfo('video', info)
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=e['id'], _play=1), item, False)


def _add_event(ev):
    """A live / upcoming event (Live & Upcoming Sports, CTV News). Playing tunes its channel live."""
    if ev['on_now']:
        when = 'LIVE'
    else:
        when = time.strftime('%a %b %d %H:%M', time.localtime(ev['start'])) if ev['start'] else ''
    label = '{}  {} ({})'.format(when, ev['title'], ev['channel']).strip()
    item = xbmcgui.ListItem(label)
    item.setArt(_art(ev.get('metadataImages')))
    plot = '{} - {} on {}\n{}'.format(_clock_epoch(ev['start']), _clock_epoch(ev['end']), ev['channel'],
                                     ev['description'])
    item.setInfo('video', {'title': label, 'plot': plot, 'mediatype': 'video'})
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=ev['id'], _play=1), item, False)


def _clock_epoch(t):
    return time.strftime('%H:%M', time.localtime(t)) if t else ''


def _add_episodes(bell, show, season_id):
    for e in _list(lambda: catalog.episodes(bell, season_id)) or []:
        label = e['title']
        if e.get('episodeNumber'):
            label = '{}. {}'.format(e['episodeNumber'], e['title'])
        item = xbmcgui.ListItem(label)
        item.setArt(_art(e.get('metadataImages')))
        info = {'title': label, 'plot': e.get('shortDescription') or '', 'tvshowtitle': show['title'],
                'mediatype': 'episode', 'aired': (e.get('broadcastDate') or '')[:10]}
        secs = (e.get('duration') or {}).get('timeInSecs')
        if secs:
            info['duration'] = int(secs)
        item.setInfo('video', info)
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=e['id'], _play=1), item, False)


@plugin.route('/series')
def series():
    media_id = plugin.args.get('id', [''])[0]
    season_id = plugin.args.get('season', [None])[0]
    bell = Bell()
    show = _list(lambda: catalog.media(bell, media_id))
    if show:
        seasons = show.get('seasons') or []
        if season_id is None and len(seasons) > 1:
            # episodes lock individually; hide seasons with nothing playable, show the playable count
            counts = _list(lambda: catalog.season_counts(bell, seasons)) or {}
            seasons = [s for s in seasons if counts.get(s['id'])]
        if season_id is None and len(seasons) > 1:
            for s in seasons:
                item = xbmcgui.ListItem('{} ({})'.format(s.get('title') or 'Season {}'.format(s.get('seasonNumber')),
                                                         counts[s['id']]))
                item.setArt(_art(show.get('metadataImages'), poster=True))
                item.setInfo('video', {'plot': show.get('description') or '', 'tvshowtitle': show['title'],
                                       'mediatype': 'season'})
                xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(series, id=media_id, season=s['id']),
                                            item, True)
            xbmcplugin.setContent(plugin.handle, 'seasons')
        else:
            for s in seasons:
                if season_id is None or s['id'] == season_id:
                    _add_episodes(bell, show, s['id'])
            xbmcplugin.setContent(plugin.handle, 'episodes')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/play')
def play():
    content_id = plugin.args.get('id', ['69569'])[0]
    try:
        bell = Bell()
        if plugin.args.get('movie'):
            content_id = catalog.feature(bell, plugin.args['movie'][0])
            if not content_id:
                raise BellError('This movie has no playable feature on your account')
        stream = bell.play(content_id)
    except BellError as e:
        notify_error(str(e))
        return xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())

    item = xbmcgui.ListItem(path=stream['url'])
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.manifest_type', 'mpd')
    item.setMimeType('application/dash+xml')
    item.setContentLookup(False)
    # licence POST is JSON {"payload": <base64 challenge>, "playbackContext": {..., jwt}}; response is raw
    template = stream['license_body'].replace('{CHALLENGE}', '{CHA-B64}')
    item.setProperty('inputstream.adaptive.drm', json.dumps({'com.widevine.alpha': {'license': {
        'server_url': stream['license_url'],
        'req_headers': 'Content-Type=application%2Fjson',
        'req_data': base64.b64encode(template.encode('utf-8')).decode('ascii'),
    }}}))
    xbmcplugin.setResolvedUrl(plugin.handle, True, item)


plugin.run()
