"""STACKTV (Corus) live channels and shows with a STACKTV account linked to a TV provider."""
import base64
import json
import os
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import routing

from resources.lib import catalog, config
from resources.lib.corus import Corus, CorusError, LoginRequired

plugin = routing.Plugin()

_ICON = os.path.join(xbmcaddon.Addon().getAddonInfo('path'), 'icon.png')
ADDON_ART = {'thumb': _ICON, 'icon': _ICON}


def notify_error(msg):
    xbmc.log('[plugin.video.stacktv] {}'.format(msg), xbmc.LOGERROR)
    xbmcgui.Dialog().ok('STACKTV', msg)


def _folder(label, url, art=None):
    item = xbmcgui.ListItem(label)
    item.setArt(art or ADDON_ART)
    xbmcplugin.addDirectoryItem(plugin.handle, url, item, True)


def _list(func):
    """Run a catalog call, showing errors instead of an empty folder."""
    try:
        return func()
    except LoginRequired as e:
        notify_error(str(e))
    except Exception as e:  # network / unexpected API shape
        notify_error('STACKTV catalog error: {}'.format(e))
    return None


def _origins():
    return set((Corus().state.get('session') or {}).get('origins') or [])


def _art(it):
    # episode_key is 16:9 (1920x1080); show_hero is a 2048x550 web banner with empty space on the left.
    # NextPVR draws a show's Continue Watching tile from its fanart, so the banner must come last.
    art = {'thumb': catalog.image(it, 'episode_key', 'show_horizontal', 'show_vertical', 'show_hero'),
           'poster': catalog.image(it, 'show_vertical'),
           'fanart': catalog.image(it, 'episode_key', 'show_horizontal', 'show_hero'),
           'icon': catalog.image(it, 'logo_origin_4colour')}
    return {k: v for k, v in art.items() if v} or ADDON_ART


@plugin.route('/')
def index():
    corus = Corus()
    if corus.signed_in():
        _folder('Home', plugin.url_for(view, key='home'))
        _folder('Live TV', plugin.url_for(live))
        _folder('Shows', plugin.url_for(view, key='shows'))
        label = 'Signed in ({}, {} days left) - sign out'.format(corus.state['session'].get('provider') or 'STACKTV',
                                                                   corus.days_left())
        item = xbmcgui.ListItem(label)
        item.setArt(ADDON_ART)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(logout), item, False)
    else:
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(login), xbmcgui.ListItem('Sign in with TV provider'), False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/login')
def login():
    """TV-provider sign-in for this addon's own device: print the provider login URL, then poll."""
    corus = Corus()
    try:
        url = corus.provider_login_url()
    except CorusError as e:
        return notify_error(str(e))

    msg = 'Open {} in a browser and sign in with {}'.format(url, config.PROVIDER)
    xbmc.log('[plugin.video.stacktv] {}'.format(msg), xbmc.LOGINFO)
    prog = xbmcgui.DialogProgress()
    prog.create('STACKTV - TV provider sign in', msg)
    monitor = xbmc.Monitor()
    start, timeout = time.time(), 30 * 60
    ok = False
    while time.time() - start < timeout and not prog.iscanceled():
        if corus.poll_login():
            ok = True
            break
        prog.update(int(100 * (time.time() - start) / timeout), msg)
        if monitor.waitForAbort(10):  # Corus rejects overlapping attempts ("too many authentication attempts")
            break
    prog.close()
    if ok:
        xbmcgui.Dialog().ok('STACKTV', 'Signed in with {}. Valid for {} days.'.format(
            corus.state['session'].get('provider'), corus.days_left()))
    else:
        notify_error('Sign in not completed (timed out or cancelled)')


@plugin.route('/logout')
def logout():
    Corus().logout()
    xbmcgui.Dialog().ok('STACKTV', 'Signed out')


@plugin.route('/view')
def view():
    """Home (Feature Page) / Shows rows that have something entitled, previewed with their first item's art."""
    from concurrent.futures import ThreadPoolExecutor
    key = plugin.args.get('key', ['home'])[0]
    origins = _origins()
    rows = _list(lambda: catalog.collections(key)) or []

    def first(row):
        try:
            items = catalog.children(row[1], origins)
            return next((i for i in items if i.get('type') != 'collection'), None)
        except Exception:  # one bad row must not hide the others
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        firsts = list(pool.map(first, rows))
    for (title, guid), sample in zip(rows, firsts):
        if sample:
            _folder(title, plugin.url_for(collection, id=guid), _art(sample))
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/collection')
def collection():
    guid = plugin.args.get('id', [''])[0]
    for it in _list(lambda: catalog.children(guid, _origins())) or []:
        _add_item(it)
    xbmcplugin.setContent(plugin.handle, 'tvshows')
    xbmcplugin.endOfDirectory(plugin.handle)


def _add_item(it):
    kind, title = it.get('type'), it.get('label', '')
    data = it.get('data') or {}
    if kind in ('series', 'collection'):
        item = xbmcgui.ListItem(data.get('display_title') or title)
        item.setArt(_art(it))
        item.setInfo('video', {'title': title, 'plot': data.get('description') or '',
                               'mediatype': 'tvshow' if kind == 'series' else 'video'})
        route = series if kind == 'series' else collection
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(route, id=it['guid']), item, True)
    elif kind in catalog.PLAYABLE:
        _add_playable(it)


def _add_playable(it, label=None, show_title='', parent=None, numbered=True):
    data = it.get('data') or {}
    title = data.get('title') or it.get('label', '')
    label = label or title
    if it.get('type') == 'episode' and not show_title and data.get('show_title'):
        # outside a show's episode list NextPVR captions the tile with the title only, so name the show
        label = '{} - {}'.format(data['show_title'], title)
    item = xbmcgui.ListItem(label)
    # episodes carry no images of their own: use the show's (16:9) art
    item.setArt(_art(it) if catalog.image(it, 'episode_key', 'show_horizontal') or not parent else _art(parent))
    info = {'title': label, 'plot': data.get('description') or '',
            'mediatype': {'movie': 'movie', 'episode': 'episode'}.get(it.get('type'), 'video')}
    if show_title:
        info['tvshowtitle'] = show_title
    # NextPVR treats an item with season AND episode as part of a show: its Continue Watching tile
    # reopens the episode list instead of resuming. Daily shows (date titles) leave them out so they
    # resume directly, like Kimmel / Fallon / Seth Meyers from the other addons.
    if numbered and catalog._int(data.get('season_number')):
        info['season'] = catalog._int(data['season_number'])
    if numbered and catalog._int(data.get('episode_number')):
        info['episode'] = catalog._int(data['episode_number'])
    if data.get('duration'):
        info['duration'] = catalog._int(data['duration'])
    item.setInfo('video', info)
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=it['guid'], _play=1), item, False)


@plugin.route('/series')
def series():
    """A show's episodes; split into seasons when there is more than one."""
    guid = plugin.args.get('id', [''])[0]
    season = plugin.args.get('season', [None])[0]
    show = _list(lambda: catalog.item(guid)) or {}
    show_title = (show.get('data') or {}).get('title') or show.get('label', '')
    eps = _list(lambda: catalog.episodes(guid)) or []
    seasons = sorted({catalog._int((e.get('data') or {}).get('season_number')) for e in eps})
    if season is None and len(seasons) > 1:
        for n in seasons:
            count = sum(1 for e in eps if catalog._int((e.get('data') or {}).get('season_number')) == n)
            label = '{} ({})'.format('Season {}'.format(n) if n else 'Other', count)
            item = xbmcgui.ListItem(label)
            item.setArt(_art(show))
            item.setInfo('video', {'title': label, 'tvshowtitle': show_title, 'mediatype': 'season', 'season': n})
            xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(series, id=guid, season=n), item, True)
        xbmcplugin.setContent(plugin.handle, 'seasons')
    else:
        for e in eps:
            d = e.get('data') or {}
            if season is not None and catalog._int(d.get('season_number')) != int(season):
                continue
            label = d.get('title') or e.get('label', '')
            date = _date_title(label)
            if date:
                # daily shows title episodes with just the air date; NextPVR's Continue Watching tile
                # shows only this title, so name the show (the episode number means nothing here)
                show_name = d.get('show_title') or show_title
                label = '{} - {}'.format(show_name, date) if show_name else date
            elif catalog._int(d.get('episode_number')):
                label = '{}. {}'.format(catalog._int(d['episode_number']), label)
            _add_playable(e, label=label, show_title=show_title, parent=show, numbered=not date)
        xbmcplugin.setContent(plugin.handle, 'episodes')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/live')
def live():
    from concurrent.futures import ThreadPoolExecutor
    chans = _list(lambda: catalog.channels(_origins())) or []
    with ThreadPoolExecutor(max_workers=8) as pool:
        nows = list(pool.map(lambda c: catalog.on_now(c['guid']), chans))
    for c, now in zip(chans, nows):
        name = (c.get('data') or {}).get('title') or c.get('label', '')
        name = name.replace(' Live Stream', '').replace('Live Stream', '').strip()
        label, plot = name, (c.get('data') or {}).get('description') or ''
        if now:
            nd = now.get('data') or {}
            label = '{} - {}'.format(name, now.get('label', ''))
            plot = '{} - {}  {}\n{}'.format(_clock(now.get('start_time_code')), _clock(now.get('end_time_code')),
                                           now.get('label', ''), nd.get('episode_title') or '')
        item = xbmcgui.ListItem(label)
        art = _art(c)
        art['thumb'] = catalog.image(c, 'episode_key', 'show_vertical', 'logo_origin_4colour') or art.get('thumb')
        item.setArt(art)
        item.setInfo('video', {'title': label, 'plot': plot, 'mediatype': 'video'})
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, id=c['guid'], _play=1), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


def _date_title(title):
    """'11/04/2026' (a daily show's episode title) -> 'Nov 04, 2026', else None."""
    try:
        return time.strftime('%b %d, %Y', time.strptime(title.strip(), '%m/%d/%Y'))
    except ValueError:
        return None


def _clock(value):
    t = catalog._int(value)
    return time.strftime('%H:%M', time.localtime(t)) if t else ''


@plugin.route('/play')
def play():
    resource = plugin.args.get('id', [''])[0]
    try:
        stream = Corus().play(resource)
    except CorusError as e:
        notify_error(str(e))
        return xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())

    item = xbmcgui.ListItem(stream['title'], path=stream['url'])
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.manifest_type', 'mpd')
    item.setMimeType('application/dash+xml')
    item.setContentLookup(False)
    # licence POST is JSON {"authorization_token", "license_request_data": <base64 challenge>}, response raw.
    # (the web player sends the challenge as a byte array, but standard base64 is accepted too)
    template = json.dumps({'authorization_token': stream['authorization_token'], 'license_request_data': '{CHA-B64}'})
    item.setProperty('inputstream.adaptive.drm', json.dumps({'com.widevine.alpha': {'license': {
        'server_url': stream['license_url'],
        'req_headers': 'Content-Type=application%2Fjson',
        'req_data': base64.b64encode(template.encode('utf-8')).decode('ascii'),
    }}}))
    xbmcplugin.setResolvedUrl(plugin.handle, True, item)


plugin.run()
