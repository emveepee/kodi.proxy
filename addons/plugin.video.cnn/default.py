"""CNN live channels, shows and films via TV provider (Adobe Pass) login and WBD Bolt playback."""
import os
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import routing

from resources.lib import art, catalog, channels, config
from resources.lib.adobe import Adobe, AdobeError, LoginRequired
from resources.lib.bolt import Bolt, BoltError

plugin = routing.Plugin()

_PATH = xbmcaddon.Addon().getAddonInfo('path')
ADDON_ART = {'thumb': os.path.join(_PATH, 'icon.png'), 'icon': os.path.join(_PATH, 'icon.png'),
             'fanart': os.path.join(_PATH, 'fanart.jpg')}


FANART = (960, 540)


def _menu(label, image=None):
    item = xbmcgui.ListItem(label)
    if image:
        item.setArt(dict(ADDON_ART, thumb=art.path(image), icon=art.path(image), fanart=art.path(image, *FANART)))
    else:
        item.setArt(ADDON_ART)
    return item


def notify_error(msg):
    xbmc.log('[plugin.video.cnn] {}'.format(msg), xbmc.LOGERROR)
    xbmcgui.Dialog().ok('CNN', msg)


@plugin.route('/')
def index():
    adobe = Adobe()
    try:
        prof = adobe.profile()
        label = 'Signed in ({}, {} days left) - sign out'.format(
            prof['mvpd'], int((prof['notAfter'] - time.time()) / 86400))
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(live), _menu('Live TV'), True)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(shows), _menu('Shows & Films'), True)
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(logout), _menu(label), False)
    except LoginRequired:
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(login),
                                    _menu('Sign in with TV provider'), False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/login')
def login():
    adobe = Adobe()
    try:
        url, code, expires = adobe.create_code()
        if not url:
            prof = adobe.refresh_profile()
            if prof:
                return xbmcgui.Dialog().ok('CNN', 'Already signed in with {}. Valid for {} days.'.format(
                    prof['mvpd'], int((prof['notAfter'] - time.time()) / 86400)))
            return notify_error('Adobe reports a sign-in but returned no profile; run /logout then /login')
    except AdobeError as e:
        return notify_error(str(e))

    msg = 'Open {} in a browser and sign in with {}'.format(url, config.ADOBE_MVPD)
    xbmc.log('[plugin.video.cnn] {}'.format(msg), xbmc.LOGINFO)
    prog = xbmcgui.DialogProgress()
    prog.create('CNN - TV provider sign in', msg)
    monitor = xbmc.Monitor()
    start = time.time()
    prof = None
    while time.time() < expires and not prog.iscanceled():
        prof = adobe.poll_code(code)
        if prof:
            break
        prog.update(int(100 * (time.time() - start) / max(1, expires - start)), msg)
        if monitor.waitForAbort(5):
            break
    prog.close()

    if prof:
        xbmcgui.Dialog().ok('CNN', 'Signed in with {}. Valid for {} days.'.format(
            prof['mvpd'], int((prof['notAfter'] - time.time()) / 86400)))
    else:
        notify_error('Sign in not completed (code expired or cancelled)')


@plugin.route('/logout')
def logout():
    Adobe().logout()
    xbmcgui.Dialog().ok('CNN', 'Signed out')


@plugin.route('/live')
def live():
    for slug, (title, _media_id, _edit_id, image) in channels.get().items():
        item = _menu(title, image)
        item.setInfo('video', {'title': title, 'mediatype': 'video'})
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(play, channel=slug, _play=1), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


def _item(a, label=None):
    item = _menu(label or a['title'], a['image'])
    info = {'title': label or a['title'], 'plot': a['plot']}
    if a['runtime']:
        info['duration'] = int(float(a['runtime']))
    if a['type'] == 'episode':
        info.update(mediatype='episode', tvshowtitle=a['title'])
    elif a['type'] == 'film':
        info['mediatype'] = 'movie'
    item.setInfo('video', info)
    return item


def _add_playable(a, label=None):
    item = _item(a, label)
    item.setProperty('IsPlayable', 'true')
    url = plugin.url_for(play, media=a['media_id'], edit=a['edit_id'], _play=1)
    xbmcplugin.addDirectoryItem(plugin.handle, url, item, False)


@plugin.route('/shows')
def shows():
    for cat_slug, title, image in catalog.categories():
        xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(category, id=cat_slug), _menu(title, image), True)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/category')
def category():
    for a in catalog.category(plugin.args.get('id', [''])[0]):
        if a['type'] == 'series':
            xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(series, id=a['content_id']), _item(a), True)
        elif a['edit_id']:
            _add_playable(a)
    xbmcplugin.setContent(plugin.handle, 'videos')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/series')
def series():
    content_id = plugin.args.get('id', [''])[0]
    season = plugin.args.get('season', [None])[0]
    groups = catalog.seasons(content_id)
    if season is None and len(groups) > 1:
        for idx, (title, eps) in enumerate(groups):
            xbmcplugin.addDirectoryItem(plugin.handle, plugin.url_for(series, id=content_id, season=idx),
                                        _item(eps[0], title or 'Extras'), True)
    else:
        groups = [g for idx, g in enumerate(groups) if season is None or str(idx) == season]
        for _title, eps in groups:
            for a in eps:
                _add_playable(a, a['subtitle'] or a['title'])
        xbmcplugin.setContent(plugin.handle, 'episodes')
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/play')
def play():
    if plugin.args.get('media'):
        media_id, edit_id, title = plugin.args['media'][0], plugin.args['edit'][0], ''
    else:
        slug = plugin.args.get('channel', ['cnn'])[0]
        chans = channels.get()
        if slug not in chans:
            return notify_error('Unknown channel {}'.format(slug))
        title, media_id, edit_id = chans[slug][:3]

    adobe = Adobe()
    try:
        token = adobe.media_token()
        stream = Bolt(adobe.device_id).play(media_id, edit_id, token)
    except (AdobeError, BoltError) as e:
        notify_error(str(e))
        return xbmcplugin.setResolvedUrl(plugin.handle, False, xbmcgui.ListItem())

    item = xbmcgui.ListItem(title, path=stream['url'])
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.manifest_type', 'hls' if stream['format'] == 'hls' else 'mpd')
    item.setMimeType('application/dash+xml')
    item.setContentLookup(False)
    if stream['license_url']:
        item.setProperty('inputstream.adaptive.license_type', 'com.widevine.alpha')
        item.setProperty('inputstream.adaptive.license_key',
                         '{}|Content-Type=application/octet-stream|R{{SSM}}|'.format(stream['license_url']))
    xbmcplugin.setResolvedUrl(plugin.handle, True, item)


plugin.run()
