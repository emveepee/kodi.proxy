"""Citytv+ live channels, Home rows and shows via a TV provider (Adobe Pass) sign-in."""
import os
import re
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import routing

from resources.lib import catalog, config
from resources.lib.city import City, CityError, LoginRequired

plugin = routing.Plugin()

_ICON = os.path.join(xbmcaddon.Addon().getAddonInfo('path'), 'icon.png')
ADDON_ART = {'thumb': _ICON, 'icon': _ICON}


def notify_error(msg):
    xbmc.log('[plugin.video.citytv] {}'.format(msg), xbmc.LOGERROR)
    xbmcgui.Dialog().ok('Citytv+', msg)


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
        notify_error('Citytv+ catalog error: {}'.format(e))
    return None


def _art(item, poster=False):
    art = {'thumb': catalog.image(item, 'tile'), 'fanart': catalog.image(item, 'wallpaper', 1280, 720)}
    if poster and catalog.image(item, 'poster'):
        art['poster'] = catalog.image(item, 'poster', 342, 513)
    return {k: v for k, v in art.items() if v}


@plugin.route('/')
def index():
    city = City()
    if city.signed_in():
        _folder('Home', plugin.url_for(home))
        _folder('Live TV', plugin.url_for(live))
        # NextPVR hides top-level folders named "Bookmarks", so use the site's own "My List"
        _folder('My List', plugin.url_for(my_list))
        item = xbmcgui.ListItem('Signed in ({} days left) - sign out'.format(city.days_left()))
        item.setArt(ADDON_ART)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(logout), item, False)
    else:
        item = xbmcgui.ListItem('Sign in with TV provider')
        item.setArt(ADDON_ART)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(login), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/login')
def login():
    city = City()
    try:
        url = city.login_url()
    except CityError as e:
        return notify_error(str(e))

    msg = 'Open {} in a browser and sign in with {}'.format(url, config.MVPD)
    xbmc.log('[plugin.video.citytv] {}'.format(msg), xbmc.LOGINFO)
    prog = xbmcgui.DialogProgress()
    prog.create('Citytv+ - TV provider sign in', msg)
    monitor = xbmc.Monitor()
    start, timeout = time.time(), 30 * 60
    ok = False
    while time.time() - start < timeout and not prog.iscanceled():
        if city.poll_token():
            ok = True
            break
        prog.update(int(100 * (time.time() - start) / timeout), msg)
        if monitor.waitForAbort(5):
            break
    prog.close()
    if ok:
        xbmcgui.Dialog().ok('Citytv+', 'Signed in. Valid for {} days.'.format(city.days_left()))
    else:
        notify_error('Sign in not completed (timed out or cancelled)')


@plugin.route('/logout')
def logout():
    City().logout()
    xbmcgui.Dialog().ok('Citytv+', 'Signed out')


@plugin.route('/home')
def home():
    """Home page rows that have something entitled, previewed with their first item's art."""
    from concurrent.futures import ThreadPoolExecutor
    packages = City().entitlements()
    rows = _list(catalog.home_rows) or []

    def first(index):
        try:
            items = catalog.row(index, packages)
            return items[0] if items else None
        except Exception:  # one bad row must not hide the others
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        firsts = list(pool.map(first, range(len(rows))))
    for index, ((title, _list_id, _param), sample) in enumerate(zip(rows, firsts)):
        if sample:
            _folder(title, plugin.url_for(row, index=index), _art(sample))
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/mylist')
def my_list():
    """One "Bookmarks" row. NextPVR shows each sub-folder of a top-level folder as a row and only opens
    its series view (episode list box) for a show tile inside a row; listing the shows directly here
    would turn each show into a row of identical episode tiles."""
    _folder('Bookmarks', plugin.url_for(bookmarks), ADDON_ART)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/mylist/bookmarks')
def bookmarks():
    """Shows bookmarked on citytvplus.ca (same account)."""
    city = City()
    packages = city.entitlements()
    for it in _list(city.bookmarks) or []:
        if catalog.entitled(it, packages):
            _add_item(it)
    xbmcplugin.setContent(plugin.handle, 'tvshows')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/row')
def row():
    index = int(plugin.args.get('index', ['0'])[0])
    packages = City().entitlements()
    for it in _list(lambda: catalog.row(index, packages)) or []:
        _add_item(it)
    xbmcplugin.setContent(plugin.handle, 'tvshows')
    xbmcplugin.endOfDirectory(plugin.handle)


def _add_item(it):
    kind = it.get('type')
    if kind == 'show':
        item = xbmcgui.ListItem(it.get('title', ''))
        item.setArt(_art(it, poster=True))
        item.setInfo('video', {'title': it.get('title', ''), 'plot': it.get('shortDescription') or '',
                               'mediatype': 'tvshow'})
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(show, id=it['id']), item, True)
    elif kind == 'season':
        # a season's title is the show name; label it by number (+ episode count)
        label = 'Season {}'.format(it['seasonNumber']) if it.get('seasonNumber') else it.get('title', '')
        if it.get('availableEpisodeCount'):
            label = '{} ({})'.format(label, it['availableEpisodeCount'])
        item = xbmcgui.ListItem(label)
        item.setArt(_art(it, poster=True))
        item.setInfo('video', {'title': label, 'mediatype': 'season', 'season': int(it.get('seasonNumber') or 0)})
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(season, id=it['id']), item, True)
    elif kind in ('episode', 'movie', 'program') and catalog.video_id(it):
        _add_playable(it)


def _readable_title(it):
    """Daily shows (Kimmel ...) title episodes with a "2026 1104" date code: use 'Nov 04, 2026 - guests'."""
    title = it.get('episodeName') or it.get('title', '')
    m = re.match(r'^(\d{4}) ?(\d{2})(\d{2})$', title.strip())
    if not m:
        return title
    try:
        date = time.strftime('%b %d, %Y', time.strptime(''.join(m.groups()), '%Y%m%d'))
    except ValueError:
        return title
    guests = (it.get('shortDescription') or '').split('. ')[0].strip()
    return '{} - {}'.format(date, guests) if guests else date


def _add_playable(it, show_title=''):
    title = _readable_title(it)
    label = title
    if it.get('type') == 'episode' and it.get('episodeNumber') and show_title:
        label = '{}. {}'.format(it['episodeNumber'], title)
    elif it.get('type') == 'episode':
        # outside a season listing NextPVR captions the tile with the title only, so name the show
        show = it.get('showTitle') or it.get('contextualTitle') or ''
        label = ' - '.join(p for p in (show, title) if p and p != title) or title
    item = xbmcgui.ListItem(label)
    item.setArt(_art(it, poster=it.get('type') == 'movie'))
    info = {'title': label, 'plot': it.get('shortDescription') or it.get('description') or '',
            'mediatype': 'movie' if it.get('type') == 'movie' else 'episode'}
    if show_title:
        info['tvshowtitle'] = show_title
    if it.get('episodeNumber'):
        info['episode'] = int(it['episodeNumber'])
    if it.get('duration'):
        info['duration'] = int(it['duration'])
    item.setInfo('video', info)
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, video=catalog.video_id(it), _play=1), item, False)


@plugin.route('/show')
def show():
    show_id = plugin.args.get('id', [''])[0]
    packages = City().entitlements()
    seasons = _list(lambda: catalog.children(show_id, packages)) or []
    if len(seasons) == 1:
        return _episodes(seasons[0]['id'])
    for s in seasons:
        _add_item(s)
    xbmcplugin.setContent(plugin.handle, 'seasons')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/season')
def season():
    _episodes(plugin.args.get('id', [''])[0])


def _episodes(season_id):
    packages = City().entitlements()
    season_item = _list(lambda: catalog.item(season_id)) or {}
    show_title = season_item.get('showTitle') or season_item.get('title') or ''
    for e in _list(lambda: catalog.children(season_id, packages)) or []:
        if catalog.video_id(e):
            _add_playable(e, show_title=show_title)
    xbmcplugin.setContent(plugin.handle, 'episodes')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/live')
def live():
    city = City()
    chans = _list(lambda: catalog.channels(city.entitlements())) or []
    now = catalog.on_now([c['id'] for c in chans])
    for c in chans:
        label, plot = c['title'], c.get('shortDescription') or ''
        sched = now.get(str(c['id']))
        art = {'thumb': catalog.image(c, 'logo', 480, 270), 'icon': catalog.image(c, 'logo', 256, 256)}
        if sched:
            prog = sched.get('item') or {}
            label = '{} - {}'.format(c['title'], prog.get('title', ''))
            plot = '{} - {}  {}\n{}'.format(_clock(sched.get('startDate')), _clock(sched.get('endDate')),
                                           prog.get('title', ''), prog.get('description') or '')
            fanart = catalog.image(prog, 'wallpaper', 1280, 720) or catalog.image(prog, 'tile', 1280, 720)
            if fanart:
                art['fanart'] = fanart
        item = xbmcgui.ListItem(label)
        item.setArt({k: v for k, v in art.items() if v})
        item.setInfo('video', {'title': label, 'plot': plot, 'mediatype': 'video'})
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, video=catalog.video_id(c), _play=1), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


def _clock(value):
    t = catalog._ts(value)
    return time.strftime('%H:%M', time.localtime(t)) if t else ''


@plugin.route('/play')
def play():
    video = plugin.args.get('video', [''])[0]
    try:
        stream = City().play(video)
    except CityError as e:
        notify_error(str(e))
        return xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())

    item = xbmcgui.ListItem(stream['title'], path=stream['url'])
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.manifest_type', 'mpd')
    item.setMimeType('application/dash+xml')
    item.setContentLookup(False)
    # DRMtoday (specConform): raw challenge in, raw licence out, auth token as a header
    item.setProperty('inputstream.adaptive.license_type', 'com.widevine.alpha')
    item.setProperty('inputstream.adaptive.license_key', '{}|x-dt-auth-token={}&Content-Type=application/octet-stream|R{{SSM}}|'
                     .format(stream['license_url'], stream['auth_token']))
    xbmcplugin.setResolvedUrl(plugin.handle, True, item)


plugin.run()
