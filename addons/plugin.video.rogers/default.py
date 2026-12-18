"""Rogers Xfinity Stream live channels for kodi.proxy / Kodi."""
import os
import time

import routing
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib import xtvapi
from resources.lib.xtvapi import LoginRequired, Rogers, RogersError

plugin = routing.Plugin()

_ICON = os.path.join(xbmcaddon.Addon().getAddonInfo('path'), 'icon.png')
ADDON_ART = {'thumb': _ICON, 'icon': _ICON}


def notify_error(msg):
    xbmc.log('[plugin.video.rogers] ' + msg, xbmc.LOGERROR)
    xbmcgui.Dialog().ok('Rogers Xfinity Stream', msg)


def _listing_info(title, series, start, end, callsign, year=None, airing=None):
    """Kodi info for one airing, shared by the Home rows and the channel lists.

    `plot` leads with the times because that is the field a client is sure to show:
    NextPVR has no EPG for a plugin item, so the synopsis and the times have nowhere
    else to go. Duration lets a client draw a progress bar.
    """
    airing = airing or {}
    info = {'title': title or callsign, 'mediatype': 'video'}
    series = series or airing.get('series')
    if series and series != title:
        info['tvshowtitle'] = series
    if year:
        info['year'] = year
    if airing.get('season'):
        info['season'] = int(airing['season'])
    if airing.get('episodeNumber'):
        info['episode'] = int(airing['episodeNumber'])

    when = ''
    if start and end and end > start:
        info['duration'] = int(end - start)
        info['aired'] = time.strftime('%Y-%m-%d', time.localtime(start))
        when = '%s - %s on %s' % (time.strftime('%H:%M', time.localtime(start)),
                                  time.strftime('%H:%M', time.localtime(end)), callsign)
    else:
        when = 'On %s' % callsign

    # episode name, then the synopsis - the heading a viewer scans for first
    parts = [when]
    if airing.get('episode'):
        parts.append(airing['episode'])
    if airing.get('plot'):
        parts.append(airing['plot'])
    info['plot'] = '\n'.join(parts)
    return info


def _folder(label, url, art=None):
    item = xbmcgui.ListItem(label)
    item.setArt(art or ADDON_ART)
    xbmcplugin.addDirectoryItem(plugin.handle, url, item, True)


# A folder is one row in NextPVR's Watch screen, and a row scrolls sideways however long it is.
# Hundreds of channels in a single row is a long scrub, so the streamable ones are split into
# rows of this many - about what fits on screen at poster size.
ROW_SIZE = 10


def _channels(kind):
    """Fetch a channel kind, reporting a failure rather than showing an empty folder."""
    try:
        return Rogers().channels(kind)
    except LoginRequired as e:
        notify_error(str(e))
    except (RogersError, Exception) as e:
        notify_error('Rogers catalogue error: %s' % e)
    return None


@plugin.route('/')
def index():
    """Home first, then the two services Rogers offers - see channels() for why they differ."""
    _folder('Home', plugin.url_for(home))
    _folder('TV Go', plugin.url_for(groups, kind='tve'))
    _folder('Live TV (in-home)', plugin.url_for(groups, kind='home'))
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/home')
def home():
    """The app's Home screen: one row per "On Now" collection.

    Every category in Rogers' tree leads with an On Now row, which is what makes Home the
    quickest way to something actually airing. Only those rows are listed: they are the
    ones whose items carry a channel, so every tile here plays.
    """
    try:
        rows = Rogers().home_rows()
    except LoginRequired as e:
        notify_error(str(e))
        return
    except Exception as e:
        notify_error('Rogers home error: %s' % e)
        return

    for row in rows:
        # titles already read "TV On Now", "Canadian News On Now" and so on, so the
        # category would only repeat itself
        _folder(row['title'], plugin.url_for(home_row, node=row['node'], menu=row['menu']))
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/home/<node>/<menu>')
def home_row(node, menu):
    """Programmes in one Home row, each tuned on the channel showing it now."""
    try:
        items = Rogers().row_items(node, menu)
    except LoginRequired as e:
        notify_error(str(e))
        return
    except Exception as e:
        notify_error('Rogers home error: %s' % e)
        return

    for prog in items:
        # what is on, and where - the channel matters as much as the title on a Home row
        label = '%s  -  %s' % (prog['title'], prog['callSign'])
        # Poster art for the programme, not the channel mark - a Home row is about what is
        # on, so it should look like one. The logo stays as the fallback for an entity with
        # no artwork of its own.
        tpl = prog['logo']
        eid = prog.get('entityId')
        item = xbmcgui.ListItem(label)
        item.setArt({k: v or _ICON for k, v in (
            ('poster', xtvapi.image_url(eid, 342, 513) or xtvapi.logo_url(tpl, 342, 513)),
            ('thumb', xtvapi.image_url(eid, 480, 270, '16x9') or xtvapi.logo_url(tpl, 480, 270)),
            ('icon', xtvapi.logo_url(tpl, 256, 256)))})
        item.setInfo('video', _listing_info(prog['title'], prog.get('seriesTitle'),
                                            prog['startTime'], prog['endTime'],
                                            prog['callSign'], prog.get('releaseYear'),
                                            airing=prog))
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            plugin.handle, plugin.url_for(play, channel_id=prog['channelId']), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/groups/<kind>')
def groups(kind):
    """One folder - so, one row - per ROW_SIZE channels, labelled by channel number."""
    listing = _channels(kind)
    if listing is None:
        return

    for start in range(0, len(listing), ROW_SIZE):
        chunk = listing[start:start + ROW_SIZE]
        # channel numbers have gaps, so a row of ten can span more than ten numbers (1-11 has
        # no channel 4). Say how many are actually in it rather than leave that to be counted.
        label = '%s - %s  (%d)' % (chunk[0]['number'], chunk[-1]['number'], len(chunk))
        _folder(label, plugin.url_for(channels, kind=kind, start=start))
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/channels/<kind>')
def channels(kind):
    """Entitled channels, optionally one ROW_SIZE slice of them.

    The stream url is already in the channel map, so this needs no per-channel call.
    """
    listing = _channels(kind)
    if listing is None:
        return

    start = plugin.args.get('start', [None])[0]
    if start is not None:
        listing = listing[int(start):int(start) + ROW_SIZE]

    # What each of these channels is showing right now. One grid call covers the whole
    # row, so this costs a single request however many channels are on screen; the url
    # is the limit, not the count, and a row is well inside it. A failure here must not
    # cost the user the channel list, so fall back to no metadata rather than an error.
    now = {}
    try:
        # asked for by channelId, answered by stationId - the channel map carries both
        now = Rogers().now_playing([c['channelId'] for c in listing])
    except Exception as e:
        xbmc.log('[plugin.video.rogers] listings unavailable: %s' % e, xbmc.LOGWARNING)

    for chan in listing:
        airing = now.get(str(chan['stationId']))
        label = '%s  %s' % (chan['number'], chan['callSign'])
        if airing and airing['title']:
            label = '%s  -  %s' % (label, airing['title'])
        # NextPVR's bridge takes the first of poster/thumb/landscape, and a portrait poster is
        # what makes a row lay out as the usual grid - a 16:9 thumb gives wide tiles and only
        # about four fit across. The mark is padded into each box rather than scaled to fill it,
        # so the same logo suits both shapes.
        tpl = chan['logo']
        art = {
            'poster': xtvapi.logo_url(tpl, 342, 513),
            'thumb': xtvapi.logo_url(tpl, 480, 270),
            'icon': xtvapi.logo_url(tpl, 256, 256),
        }
        item = xbmcgui.ListItem(label)
        item.setArt({k: v or _ICON for k, v in art.items()})
        if airing:
            item.setInfo('video', _listing_info(airing['title'], None, airing['startTime'],
                                                airing['endTime'], chan['callSign'],
                                                airing=airing))
        else:
            item.setInfo('video', {'title': chan['callSign'], 'mediatype': 'video'})
        item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            plugin.handle, plugin.url_for(play, channel_id=chan['channelId']), item, False)
    xbmcplugin.endOfDirectory(plugin.handle)


@plugin.route('/play/<channel_id>')
def play(channel_id):
    try:
        # fresh: the stream ids in these urls rotate, and a cached one is a failed tune
        wanted = [c for c in Rogers().channels(fresh=True)
                  if str(c['channelId']) == str(channel_id)]
    except LoginRequired as e:
        notify_error(str(e))
        return
    except Exception as e:
        notify_error('Rogers playback error: %s' % e)
        return

    if not wanted:
        notify_error('That channel is no longer in your line-up.')
        return

    url = wanted[0]['url']
    api = Rogers()
    try:
        license_key = api.license_key(url)
    except Exception as e:
        notify_error('Rogers licence error: %s' % e)
        return

    item = xbmcgui.ListItem(wanted[0]['callSign'], path=url)
    item.setProperty('inputstream', 'inputstream.adaptive')
    # the channel map carries .m3u8 for some channels and .mpd for others, so take the type
    # from the url rather than assuming one
    item.setProperty('inputstream.adaptive.manifest_type', 'hls' if '.m3u8' in url else 'mpd')
    if license_key:
        item.setProperty('inputstream.adaptive.license_type', 'com.widevine.alpha')
        item.setProperty('inputstream.adaptive.license_key', license_key)
        # Decrypt on the server, not in the client. Comcast only licenses the device class its
        # own session describes - provisionWeb mints a pcWin device - so an Android or TV CDM
        # is refused 403 however the request is formed. NextPVR's dasher does the exchange on
        # the server and re-serves clear HLS, which works for every client.
        item.setProperty('nextpvr.server_decrypt', 'true')
        # this server requires privacy mode: without the certificate the CDM sends its client
        # id in the clear and the licence request is refused with a bare 403
        if api.certificate:
            item.setProperty('inputstream.adaptive.server_certificate', api.certificate)
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.setResolvedUrl(plugin.handle, True, item)


@plugin.route('/provision')
def provision():
    """Settings action: trade the pasted identity token for a device token now."""
    try:
        Rogers().provision()
    except (LoginRequired, RogersError) as e:
        notify_error(str(e))
        return
    xbmcgui.Dialog().ok('Rogers Xfinity Stream', 'This device is provisioned for about 14 days.')


@plugin.route('/signout')
def signout():
    Rogers().sign_out()
    xbmcgui.Dialog().ok('Rogers Xfinity Stream', 'Signed out; the device token has been removed.')


# called unconditionally, not under a __main__ guard: kodi.proxy execs this file with a globals
# dict of its own, so __name__ resolves to "builtins" and the guard would never fire
plugin.run()
