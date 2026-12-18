"""Default plugin module."""
import os
import json
import base64
from urllib.parse import urlencode, parse_qsl, urlparse, parse_qs, quote, unquote

import xbmc
import xbmcplugin
import xbmcgui
import xbmcaddon
from xbmcvfs import translatePath
import inputstreamhelper
import routing

from resources.lib.cbc import CBC
from resources.lib.utils import log, getAuthorizationFile, get_cookie_file, get_iptv_channels_file, save_credentials, load_credentials
from resources.lib.livechannels import LiveChannels
from resources.lib.gemv2 import GemV2
from resources.lib.iptvmanager import IPTVManager
from resources.lib.listutils import should_sort, sort_key, make_buckets, BUCKET_THRESHOLD

getString = xbmcaddon.Addon().getLocalizedString
LIVE_CHANNELS = getString(30004)
SEARCH = getString(30026)


plugin = routing.Plugin()


def authorize():
    """Authorize the client."""
    prog = xbmcgui.DialogProgress()
    prog.create(getString(30001))
    cbc = CBC()

    creds = load_credentials()
    if creds:
        username = creds.get('username') or None
        password = creds.get('password') or None
    else:
        username = xbmcaddon.Addon().getSetting("username") or None
        password = xbmcaddon.Addon().getSetting("password") or None
        if not username or not password:
            username = password = None

    if not cbc.azure_authorize(username, password, prog.update):
        log('(authorize) unable to authorize', True)
        prog.close()
        xbmcgui.Dialog().ok(getString(30002), getString(30002))
        return False

    prog.close()
    return True


@plugin.route('/login')
def login():
    """Save CBC credentials to settings for headless use."""
    creds = load_credentials() or {}
    username = xbmcgui.Dialog().input('CBC Email', defaultt=creds.get('username', ''))
    if not username:
        return
    password = xbmcgui.Dialog().input('CBC Password')
    if not password:
        return
    save_credentials(username, password)
    log('Credentials saved.', True)


def play(labels, image, data):
    """Play the stream using the configured player."""
    if not data or not 'url' in data:
        log('Stream URL not available — signaling failure to proxy.', True)
        xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())
        return

    is_helper = None
    mime = None
    drm = None
    lic = None
    tok = None
    if data['type'] == 'hls':
        is_helper = inputstreamhelper.Helper('hls')
    elif data['type'] == 'dash':
        drm = 'com.widevine.alpha'
        is_helper = inputstreamhelper.Helper('mpd', drm=drm)
        mime = 'application/dash+xml'
        (lic, tok) = GemV2.get_stream_drm(data)

    if is_helper is None:
        log(f'No inputstream helper for type {data["type"]} — signaling failure.', True)
        xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())
        return
    
    if is_helper.check_inputstream():
        url = data['url']
        if data['type'] == 'hls':
            # ffmpeg's HLS demuxer strips query params when resolving relative variant URLs.
            # Akamai requires the hdnea token on every request (variants, segments).
            # Pass it as a Cookie header via Kodi's pipe URL format so mpv forwards it to all sub-requests.
            qs = parse_qs(urlparse(url).query, keep_blank_values=True)
            if 'hdnea' in qs:
                cookie = 'hdnea=' + qs['hdnea'][0]
                url = url + '|Cookie=' + quote(cookie, safe='')
        label = labels.get('title', '') if labels else ''
        play_item = xbmcgui.ListItem(label, path=url)
        play_item.setInfo(type="Video", infoLabels=labels)
        if mime:
            play_item.setMimeType(mime)
            play_item.setContentLookup(False)

        if int(xbmc.getInfoLabel('System.BuildVersion').split('.')[0]) >= 19:
            play_item.setProperty('inputstream', is_helper.inputstream_addon)
        else:
            play_item.setProperty('inputstreamaddon', is_helper.inputstream_addon)

        manifest_type = 'hls' if data['type'] == 'hls' else 'mpd'
        play_item.setProperty('inputstream.adaptive.manifest_type', manifest_type)

        if drm:
            play_item.setProperty('inputstream.adaptive.license_type', drm)
            license_headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/109.0',
                'Content-Type': 'application/octet-stream',
                'Origin': 'https://gem.cbc.ca',
                'x-dt-auth-token': tok, # string containing "Bearer eyJ...."
            }
            license_config = [ lic, urlencode(license_headers), 'R{SSM}', 'R']
            license_key = '|'.join(license_config)
            play_item.setProperty('inputstream.adaptive.license_key', license_key)
        xbmcplugin.setResolvedUrl(plugin.handle, True, play_item)
    
def add_items(handle, items):
    for item in items:
        list_item = xbmcgui.ListItem(item['title'])
        list_item.setInfo(type="Video", infoLabels=CBC.get_labels(item))
        image = item['image']['url'].replace('(Size)', '224')
        list_item.setArt({'thumb': image, 'poster': image})
        item_type = item['type']
        is_folder = True
        if item_type.lower() == 'show' or item_type.lower() == 'media':
            p = GemV2.normalized_format_path(item)
            url = plugin.url_for(layout_menu, p)
        else:
            log(f'Unable to handle shelf item type "{item_type}".', True)
            url = None
        xbmcplugin.addDirectoryItem(handle, url, list_item, is_folder)


@plugin.route('/logout')
def logout():
    """Remove authorization stuff."""
    log('Logging out...', True)
    os.remove(getAuthorizationFile())
    os.remove(get_cookie_file())


@plugin.route('/iptv/channels')
def iptv_channels():
    """Send a list of IPTV channels."""
    port = int(plugin.args.get('port')[0])
    IPTVManager(port).send_channels()


@plugin.route('/iptv/epg')
def iptv_epg():
    """Get EPG information for IPTV manager."""
    port = int(plugin.args.get('port')[0])
    IPTVManager(port).send_epg()


@plugin.route('/iptv/addall')
def live_channels_add_all():
    """Add all channels back to the PVR listing."""
    os.remove(get_iptv_channels_file())


@plugin.route('/iptv/add/<station>')
def live_channels_add(station):
    """Add a single station."""
    LiveChannels.add_iptv_channel(station)


@plugin.route('/iptv/remove/<station>')
def live_channels_remove(station):
    """Remove a station."""
    LiveChannels.remove_iptv_channel(station)


@plugin.route('/iptv/addonly/<station>')
def live_channels_add_only(station):
    """Remove all but the specified station from the IPTV station list."""
    LiveChannels.add_only_iptv_channel(station)


@plugin.route('/channels/play')
def play_live_channel():
    if 'labels' in plugin.args:
        raw = plugin.args['labels'][0]
        try:
            labels = json.loads(base64.urlsafe_b64decode(raw + '==').decode())
        except Exception:
            labels = dict(parse_qsl(raw))
    else:
        labels = None
    app_code = plugin.args['app_code'][0] if 'app_code' in plugin.args else 'gem'
    data = GemV2.get_stream(plugin.args['id'][0], app_code)
    if not data or 'url' not in data or not data.get('url'):
        auth_file = getAuthorizationFile()
        if os.path.exists(auth_file):
            log('Stream failed with existing auth — token may be expired, re-authorizing.', True)
            os.remove(auth_file)
        log('Attempting authorization.', True)
        if authorize():
            data = GemV2.get_stream(plugin.args['id'][0], app_code)
    return play(labels, plugin.args['image'][0] if 'image' in plugin.args else None, data)

@plugin.route('/channels')
def live_channels_menu():
    """Populate the menu with live channels."""
    xbmcplugin.setContent(plugin.handle, 'videos')
    chans = LiveChannels()
    chan_list = chans.get_live_channels()
    cbc = CBC()
    for channel in chan_list:
        labels = CBC.get_labels(channel)
        callsign = cbc.get_callsign(channel)
        image = cbc.get_image(channel)
        item = xbmcgui.ListItem(labels['title'])
        item.setArt({'thumb': image, 'poster': image})
        item.setInfo(type="Video", infoLabels=labels)
        item.setProperty('IsPlayable', 'true')
        item.addContextMenuItems([
            (getString(30014), 'RunPlugin({})'.format(plugin.url_for(live_channels_add_all))),
            (getString(30015), 'RunPlugin({})'.format(plugin.url_for(live_channels_add, callsign))),
            (getString(30016), 'RunPlugin({})'.format(plugin.url_for(live_channels_remove, callsign))),
            (getString(30017), 'RunPlugin({})'.format(plugin.url_for(live_channels_add_only, callsign))),
        ])
        labels_b64 = base64.urlsafe_b64encode(json.dumps(labels).encode()).rstrip(b'=').decode()
        xbmcplugin.addDirectoryItem(plugin.handle,
                                    plugin.url_for(play_live_channel, id=channel['idMedia'], app_code='medianetlive',
                                                   labels=labels_b64, image=image, _play=1), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/gem/search')
def search():
    handle = plugin.handle
    term = xbmcgui.Dialog().input(SEARCH, type=xbmcgui.INPUT_ALPHANUM)
    results = GemV2.search_by_term(term)
    add_items(handle, results)
    xbmcplugin.endOfDirectory(handle)


BUCKET_SEG = '/__bucket__/'


def _add_normalized_pairs(handle, pairs, parent_path):
    """Add a list of (n, p) pairs as directory items."""
    for n, p in pairs:
        item = xbmcgui.ListItem(n['label'])
        if 'art' in n:
            item.setArt(n['art'])
        item.setInfo(type="Video", infoLabels=n['info_labels'])
        if n['playable']:
            item.setProperty('IsPlayable', 'true')
            labels_b64 = base64.urlsafe_b64encode(json.dumps(n['info_labels']).encode()).rstrip(b'=').decode()
            url = plugin.url_for(play_live_channel, id=p, app_code=n['app_code'], labels=labels_b64, _play=1)
        else:
            url = plugin.url_for(layout_menu, p)
        xbmcplugin.addDirectoryItem(handle, url, item, not n['playable'])


def _normalize_path(path, parent_path):
    """Normalize and sort format items for the given API path."""
    items = GemV2.get_format(path)
    pairs = [(GemV2.normalized_format_item(f), GemV2.normalized_format_path(f, parent_path)) for f in items]
    return pairs


@plugin.route('/gem/layout/<path:path>')
def layout_menu(path):
    """Populate the menu with featured items."""
    handle = plugin.handle
    xbmcplugin.setContent(handle, 'videos')

    if BUCKET_SEG in path:
        parent_path, bucket_label = path.split(BUCKET_SEG, 1)
        bucket_label = unquote(bucket_label)
        pairs = _normalize_path(parent_path, parent_path)
        pairs = sorted(pairs, key=lambda x: sort_key(x[0]))
        bucket_map = dict(make_buckets(pairs))
        _add_normalized_pairs(handle, bucket_map.get(bucket_label, []), parent_path)
        xbmcplugin.endOfDirectory(handle)
        return

    items = GemV2.get_format(path)
    pairs = [(GemV2.normalized_format_item(f), GemV2.normalized_format_path(f, path)) for f in items]

    if should_sort([n for n, _ in pairs], path):
        pairs = sorted(pairs, key=lambda x: sort_key(x[0]))
        if len(pairs) > BUCKET_THRESHOLD:
            for bucket_label, _ in make_buckets(pairs):
                folder_item = xbmcgui.ListItem(bucket_label)
                url = plugin.url_for(layout_menu, f'{path}{BUCKET_SEG}{bucket_label}')
                xbmcplugin.addDirectoryItem(handle, url, folder_item, True)
            xbmcplugin.endOfDirectory(handle)
            return

    _add_normalized_pairs(handle, pairs, path)
    xbmcplugin.endOfDirectory(handle)


@plugin.route('/')
def main_menu():
    """Populate the menu with the main menu items."""
    data_path = translatePath('special://userdata/addon_data/plugin.video.cbc')
    if not os.path.exists(data_path):
        os.makedirs(data_path)
    if not os.path.exists(getAuthorizationFile()):
        authorize()

    handle = plugin.handle
    xbmcplugin.setContent(handle, 'videos')
    for c in GemV2.get_browse():
        xbmcplugin.addDirectoryItem(handle, plugin.url_for(layout_menu, c['url']), xbmcgui.ListItem(c['title']), True)
    xbmcplugin.addDirectoryItem(handle, plugin.url_for(live_channels_menu), xbmcgui.ListItem(LIVE_CHANNELS), True)
    xbmcplugin.addDirectoryItem(handle, plugin.url_for(search), xbmcgui.ListItem(SEARCH), True)
    xbmcplugin.endOfDirectory(handle)


plugin.run()
