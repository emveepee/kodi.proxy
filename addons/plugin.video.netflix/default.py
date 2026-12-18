#!/usr/bin/env python3
"""
Netflix plugin for kodi.proxy.
Entry point: plugin://plugin.video.netflix/

Delivers catalog metadata using the Playwright-based netflix_catalog.py scraper.
Results are cached in the proxy's addon_data/plugin.video.netflix/catalog_cache/ (1 hour TTL).
"""
import sys
import os
import re
import json
import subprocess
import time
from urllib.parse import parse_qsl, urlencode

import xbmcplugin
import xbmcgui

ADDON_ID = 'plugin.video.netflix'
HANDLE = int(sys.argv[1])
PLUGIN_URL = 'plugin://{}'.format(ADDON_ID)

_ADDON_DIR  = os.path.dirname(os.path.abspath(__file__))   # addons/plugin.video.netflix

# Account data belongs in the proxy's addon_data, never inside the addon. Anything
# written in here is lost the moment the addon is reinstalled or updated, and in a
# checkout it is one `git add` away from being published. getAddonInfo('profile')
# is addon_data/<id> under the proxy and the real thing under Kodi, and it honours
# a userdata directory moved elsewhere (config.ini userdata=/config, as in docker).
# The fallback only matters if this file is run with no xbmc at all.
def _addon_data_dir():
    try:
        import xbmcaddon
        profile = xbmcaddon.Addon(ADDON_ID).getAddonInfo('profile')
        if profile:
            import xbmcvfs
            return xbmcvfs.translatePath(profile)
    except Exception:
        pass
    return os.path.join(os.path.dirname(os.path.dirname(_ADDON_DIR)), 'addon_data', ADDON_ID)

ADDON_DATA = _addon_data_dir()
os.makedirs(ADDON_DATA, exist_ok=True)
CATALOG_SCRIPT = os.path.join(_ADDON_DIR, 'netflix_catalog.py')
CACHE_DIR   = os.path.join(ADDON_DATA, 'catalog_cache')
CACHE_TTL   = 3600  # seconds

CATALOG_PORT = 8089
_CATALOG_SERVER_INFO = os.path.join(ADDON_DATA, 'catalog_server.json')

os.makedirs(CACHE_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _url(**kwargs):
    return '{}?{}'.format(PLUGIN_URL, urlencode(kwargs))

def _params():
    qs = sys.argv[2].lstrip('?') if len(sys.argv) > 2 else ''
    return dict(parse_qsl(qs))

def _cache_path(key):
    safe = re.sub(r'[^\w\-]', '_', str(key))
    return os.path.join(CACHE_DIR, safe + '.json')

def _read_cache(key):
    path = _cache_path(key)
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_TTL:
            with open(path, encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return None

def _write_cache(key, data):
    try:
        with open(_cache_path(key), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass

def _catalog_port_bound(port, timeout=0.5):
    """True as soon as the server has bound its TCP port (before serve_forever)."""
    import socket
    try:
        s = socket.create_connection(('localhost', port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def _catalog_server_up(port, timeout=1.0):
    """True if the server is actively serving HTTP (after serve_forever starts)."""
    import urllib.request
    try:
        urllib.request.urlopen('http://localhost:{}/ping'.format(port), timeout=timeout)
        return True
    except Exception:
        return False


def _start_catalog_server():
    """Start netflix_catalog.py --server if not already running."""
    # Fast check: already serving HTTP?
    if _catalog_server_up(CATALOG_PORT):
        return CATALOG_PORT

    try:
        with open(_CATALOG_SERVER_INFO, encoding='utf-8') as f:
            info = json.load(f)
        if _catalog_server_up(info['port']):
            return info['port']
    except Exception:
        pass

    env = dict(os.environ, PYTHONIOENCODING='utf-8', NETFLIX_ADDON_DATA=ADDON_DATA)
    _cat_log = os.path.join(ADDON_DATA, 'catalog_server.log')
    _cat_log_f = open(_cat_log, 'a', encoding='utf-8')
    subprocess.Popen(
        [sys.executable, CATALOG_SCRIPT, '--server', '--port', str(CATALOG_PORT)],
        cwd=_ADDON_DIR, env=env,
        stdout=_cat_log_f, stderr=_cat_log_f,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )

    # The server binds its port right after Chrome launches (~8-12s),
    # before the slower browse-page session validation.  Use a TCP-connect
    # check so we return as soon as the socket is open.  The first HTTP
    # request will then queue in the kernel backlog and be served once
    # serve_forever() starts (after browse validation completes).
    for _ in range(60):
        if _catalog_port_bound(CATALOG_PORT):
            return CATALOG_PORT
        time.sleep(0.5)

    return CATALOG_PORT  # return anyway; the request timeout will surface errors


def _run(*args, cache_key=None, cache_validate=None):
    if cache_key:
        cached = _read_cache(cache_key)
        if cached is not None and (cache_validate is None or cache_validate(cached)):
            return cached

    import urllib.request, urllib.parse, urllib.error

    port = _start_catalog_server()
    cmd = args[0]
    params = {'cmd': cmd}
    _param_names = {'genre': 'genre_id', 'search': 'query', 'episodes': 'show_id'}
    if len(args) > 1 and cmd in _param_names:
        params[_param_names[cmd]] = str(args[1])

    url = 'http://localhost:{}/catalog?{}'.format(port, urllib.parse.urlencode(params))
    try:
        resp = urllib.request.urlopen(url, timeout=120)
        data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get('error', str(e))
        except Exception:
            err = str(e)
        raise RuntimeError('Catalog server: {}'.format(err))
    except Exception as e:
        raise RuntimeError('Catalog server unreachable: {}'.format(e))

    if cache_key and (cache_validate is None or cache_validate(data)):
        _write_cache(cache_key, data)
    return data

def _dur_secs(text):
    """Parse '49m' or '1h 3m' to total seconds."""
    h = re.search(r'(\d+)h', text or '')
    m = re.search(r'(\d+)m', text or '')
    return (int(h.group(1)) * 3600 if h else 0) + (int(m.group(1)) * 60 if m else 0)

def _listitem(item):
    label = item.get('title') or str(item.get('video_id', ''))
    li = xbmcgui.ListItem(label=label)

    art = {}
    if item.get('thumb'):
        art['thumb'] = item['thumb']
        art['poster'] = item['thumb']
    if art:
        li.setArt(art)

    info = {}
    if item.get('synopsis'):  info['plot']    = item['synopsis']
    if item.get('year'):      info['year']    = int(item['year'])
    if item.get('rating'):    info['mpaa']    = item['rating']
    if item.get('episode'):   info['episode'] = item['episode']
    if item.get('season'):    info['season']  = item['season']
    secs = _dur_secs(item.get('duration_text', ''))
    if secs:                  info['duration'] = secs
    li.setInfo('video', info)

    return li


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

def view_root():
    xbmcplugin.setPluginCategory(HANDLE, 'Netflix')
    for label, url, is_folder in [
        ('Home',   _url(action='home'),   True),
        ('Genres', _url(action='genres'), True),
        ('Search', _url(action='search'), True),
    ]:
        li = xbmcgui.ListItem(label=label)
        xbmcplugin.addDirectoryItem(HANDLE, url, li, is_folder)
    xbmcplugin.endOfDirectory(HANDLE)


def view_home():
    xbmcplugin.setPluginCategory(HANDLE, 'Netflix – Home')
    data = _run('home', cache_key='home', cache_validate=lambda d: bool(d.get('rows')))
    for i, row in enumerate(data.get('rows', [])):
        name = row.get('label') or row.get('display_name') or 'Row {}'.format(i + 1)
        count = sum(1 for it in row.get('items', []) if it.get('type') in ('movie', 'show'))
        if count == 0:
            continue
        li = xbmcgui.ListItem(label='{} ({})'.format(name, count))
        xbmcplugin.addDirectoryItem(HANDLE, _url(action='home_row', idx=i), li, True)
    xbmcplugin.endOfDirectory(HANDLE)


def view_home_row(idx):
    data = _run('home', cache_key='home', cache_validate=lambda d: bool(d.get('rows')))
    rows = data.get('rows', [])
    try:
        row = rows[int(idx)]
    except (IndexError, ValueError):
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    xbmcplugin.setPluginCategory(HANDLE, row.get('label') or row.get('display_name') or '')
    seen = set()
    for item in row.get('items', []):
        _add_video_item(item, seen)
    xbmcplugin.endOfDirectory(HANDLE)


def view_genres():
    xbmcplugin.setPluginCategory(HANDLE, 'Netflix – Genres')
    data = _run('genres', cache_key='genres')
    for g in data.get('genres', []):
        li = xbmcgui.ListItem(label=g['label'])
        xbmcplugin.addDirectoryItem(HANDLE, _url(action='genre', id=g['genre_id']), li, True)
    xbmcplugin.endOfDirectory(HANDLE)


def view_genre(genre_id):
    xbmcplugin.setPluginCategory(HANDLE, 'Netflix – Genre')
    data = _run('genre', genre_id, cache_key='genre_{}'.format(genre_id))
    _add_catalog_items(data.get('rows', []))


def view_search(query):
    xbmcplugin.setPluginCategory(HANDLE, 'Netflix – Search: {}'.format(query))
    data = _run('search', query, cache_key='search_{}'.format(query))
    seen = set()
    for item in data.get('items', []):
        _add_video_item(item, seen)
    xbmcplugin.endOfDirectory(HANDLE)


def view_show(show_id):
    """Episode list for a TV show."""
    data = _run('episodes', show_id, cache_key='episodes_{}'.format(show_id),
                cache_validate=lambda d: bool(d.get('seasons')))
    show_title = data.get('title', 'Netflix')
    xbmcplugin.setPluginCategory(HANDLE, show_title)

    for season in data.get('seasons', []):
        s_num = season['season']
        for ep in season.get('episodes', []):
            vid_id = ep.get('video_id')
            if not vid_id:
                continue
            ep_item = dict(ep)
            ep_item['season'] = s_num
            li = _listitem(ep_item)
            li.setProperty('IsPlayable', 'true')
            url = _url(action='play', id=vid_id, _play=1)
            xbmcplugin.addDirectoryItem(HANDLE, url, li, False)

    xbmcplugin.endOfDirectory(HANDLE)


MSL_PORT = 8088
_MSL_SCRIPT = os.path.join(_ADDON_DIR, 'netflix_msl.py')
_MSL_SERVER_INFO = os.path.join(ADDON_DATA, 'msl_server.json')


def _msl_server_up(host, port, timeout=0.5):
    import urllib.request
    try:
        urllib.request.urlopen(f'http://{host}:{port}/ping', timeout=timeout)
        return True
    except Exception:
        return False


def _start_msl_server():
    """Start netflix_msl.py in the background if not already running."""
    # Try to read a previously written info file
    try:
        with open(_MSL_SERVER_INFO, encoding='utf-8') as f:
            info = json.load(f)
        if _msl_server_up(info['host'], info['port']):
            return info['host'], info['port']
    except Exception:
        pass

    # Start the server process; redirect output to a log file for diagnostics
    env = dict(os.environ, PYTHONIOENCODING='utf-8', NETFLIX_ADDON_DATA=ADDON_DATA)
    _msl_log = os.path.join(ADDON_DATA, 'msl_server.log')
    _log_f = open(_msl_log, 'a', encoding='utf-8')
    subprocess.Popen(
        [sys.executable, _MSL_SCRIPT, '--port', str(MSL_PORT)],
        cwd=_ADDON_DIR, env=env,
        stdout=_log_f, stderr=_log_f,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )

    # Wait up to 15 s for it to come up
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = '127.0.0.1'

    for _ in range(30):
        if _msl_server_up(local_ip, MSL_PORT, timeout=0.5):
            return local_ip, MSL_PORT
        time.sleep(0.5)

    return local_ip, MSL_PORT  # return anyway and let yauiclient surface errors


_BRIDGE_CONFIG_FILE = os.path.join(ADDON_DATA, 'bridge_config.json')


def _bridge_enabled():
    """
    Whether to advertise the MSL crypto-bridge (Android MediaDrm-backed
    WIDEVINE_KEYX, see yauiclient_msl_bridge_handoff.md) to the client.

    Off by default until yauiclient implements the bridge choreography.
    Toggle on by writing {"enabled": true} to bridge_config.json - this is
    the only thing that changes view_play()'s output, and it's additive
    (new, namespaced properties only), so it has no effect on uiclient.html
    or any client that doesn't look for those properties.
    """
    try:
        with open(_BRIDGE_CONFIG_FILE, encoding='utf-8') as f:
            return bool(json.load(f).get('enabled'))
    except Exception:
        return False


def view_play(video_id):
    """Resolve a Netflix video to its DASH manifest via the MSL proxy service."""
    host, port = _start_msl_server()

    manifest_url = 'http://{}:{}/manifest?vid={}'.format(host, port, video_id)
    # Plain URL — no inputstream.adaptive pipe format.
    # yauiclient passes license_key directly to ExoPlayer as the licenseUri;
    # the ||{SSM}| suffix makes it an invalid URL on Android.
    # ExoPlayer's default DRM behaviour POSTs raw challenge bytes, which our server handles.
    license_url = 'http://{}:{}/license?vid={}'.format(host, port, video_id)

    li = xbmcgui.ListItem(path=manifest_url)
    li.setContentLookup(False)
    li.setMimeType('application/dash+xml')
    li.setProperty('IsPlayable', 'true')
    li.setProperty('inputstream', 'inputstream.adaptive')
    li.setProperty('inputstream.adaptive.manifest_type', 'mpd')
    li.setProperty('inputstream.adaptive.license_type', 'com.widevine.alpha')
    li.setProperty('inputstream.adaptive.license_key', license_url)
    li.setProperty('inputstream.adaptive.stream_headers',
                   'user-agent=Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36')

    # Additive, namespaced signal for bridge-aware clients only (see
    # yauiclient_msl_bridge_handoff.md). When absent/false, every existing
    # client (yauiclient's direct-challenge path, uiclient.html's Shaka/EME
    # path) behaves exactly as before — both ignore properties they don't
    # recognize, so this can never change their behavior.
    if _bridge_enabled():
        li.setProperty('netflix.drm_mode', 'msl_bridge')
        li.setProperty('netflix.msl_bridge_base', 'http://{}:{}/msl'.format(host, port))

    xbmcplugin.setResolvedUrl(HANDLE, True, li)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _add_catalog_items(rows):
    seen = set()
    for row in rows:
        for item in row.get('items', []):
            _add_video_item(item, seen)
    xbmcplugin.endOfDirectory(HANDLE)


def _add_video_item(item, seen):
    vid_id = item.get('video_id')
    if not vid_id or vid_id in seen:
        return

    item_type = item.get('type', '')
    if item_type not in ('movie', 'show'):
        return  # skip games, episodes, unknown types

    seen.add(vid_id)

    is_show = item_type == 'show'
    if is_show:
        url       = _url(action='show', id=vid_id)
        is_folder = True
    else:
        url       = _url(action='play', id=vid_id, _play=1)
        is_folder = False

    li = _listitem(item)
    if not is_folder:
        li.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(HANDLE, url, li, is_folder)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

params = _params()
action = params.get('action', '')

if   not action:            view_root()
elif action == 'home':      view_home()
elif action == 'genres':    view_genres()
elif action == 'genre':     view_genre(params['id'])
elif action == 'search':
    query = params.get('query') or xbmcgui.Dialog().input('Search Netflix')
    if query:
        view_search(query)
    else:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
elif action == 'home_row':  view_home_row(params['idx'])
elif action == 'show':      view_show(params['id'])
elif action == 'play':      view_play(params['id'])
