# -*- coding: utf-8 -*-

import sys
import os
import re
from operator import itemgetter
from resources.lib.ipwww_common import translation, AddMenuEntry, OpenURL, OpenRequest, \
                                       CheckLogin, CreateBaseDirectory, GeoBlockedError, ProgressDlg

from urllib.parse import urljoin

import xbmc
import xbmcvfs
import xbmcgui
import xbmcplugin
import xbmcaddon
import random
import json

ADDON = xbmcaddon.Addon(id='plugin.video.iplayerwww')


def GetJWT(url):
    html = OpenURL(url)
    try:
        match = re.search(r'<script> window.__PRELOADED_STATE__ = (.*?);\s*</script>', html, re.DOTALL)
        if match:
            json_data = json.loads(match[1])
            if 'smp' in json_data:
                if 'liveStreamJwt' in json_data['smp']:
                   return json_data['smp']['liveStreamJwt']
    except:
        pass
    return None


def GetAtoZPage(page_url, just_episodes=False):
    """   Generic Radio page scraper.   """

    with ProgressDlg(translation(30319)) as pDialog:
        html = OpenURL(page_url)
        total_pages = 1
        current_page = 1
        page_range = list(range(1))
        paginate = re.search(r'<ol class="pagination">.*?</ol>', html, re.DOTALL)
        next_page = 1
        if paginate:
            if int(ADDON.getSetting('radio_paginate_episodes')) == 0:
                current_page_match = re.search(r'page=(\d*)', page_url)
                if current_page_match:
                    current_page = int(current_page_match.group(1))
                page_range = list(range(current_page, current_page+1))
                next_page_match = re.search(r'<li class="pagination__next"><a href="(.*?page=)(.*?)">', paginate.group(0))
                if next_page_match:
                    page_base_url = next_page_match.group(1)
                    next_page = int(next_page_match.group(2))
                else:
                    next_page = current_page
                page_range = list(range(current_page, current_page+1))
            else:
                pages = re.findall(r'<li.+?class="pagination__page.*?</li>',paginate.group(0),re.DOTALL)
                if pages:
                    last = pages[-1]
                    last_page = re.search(r'<a.+?href="(.*?=)(.*?)"',last)
                    page_base_url = page_url+last_page.group(1)
                    total_pages = int(last_page.group(2))
                page_range = list(range(1, total_pages+1))

        for page in page_range:

            if page > current_page:
                page_url = page_base_url + str(page)
                html = OpenURL(page_url)

            masthead_title = ''
            masthead_title_match = re.search(r'<div.+?id="programmes-main-content".*?<span property="name">(.+?)</span>', html)
            if masthead_title_match:
                masthead_title = masthead_title_match.group(1)
            else:
                alternative_masthead_title_match = re.search(r'<div class="br-masthead__title">.*?<a href="[^"]+">([^<]+?)</a>', html, re.M | re.S)
                if alternative_masthead_title_match:
                    masthead_title = alternative_masthead_title_match.group(1)

            list_item_num = 1

            programmes = html.split('<li class="grid 1/1 atoz-title">')
            for programme in programmes:

                if not re.search(r'programme--radio', programme):
                    continue

                series_id = ''
                series_id_match = re.search(r'/programmes/(.+?)/episodes/player', programme)
                if series_id_match:
                    series_id = series_id_match.group(1)

                programme_id = ''
                programme_id_match = re.search(r'data-pid="(.+?)"', programme)
                if programme_id_match:
                    programme_id = programme_id_match.group(1)

                name = ''
                name_match = re.search(r'<span class="programme__title delta"><span>(.+?)</span>', programme)
                if name_match:
                    name = name_match.group(1)
                else:
                    alternative_name_match = re.search(r'<meta property="name" content="([^"]+?)"', programme)
                    if alternative_name_match:
                        name = alternative_name_match.group(1)

                image = ''
                image_match = re.search(r'data-src="(.+?)" />', programme)
                if image_match:
                    image = image_match.group(1)

                synopsis = ''
                synopsis_match = re.search(r'p class="programme__synopsis.*?<span>(.+?)<\/span>', programme)
                if synopsis_match:
                    synopsis = synopsis_match.group(1)

                station = ''
                station_match = re.search(r'<p class="programme__service micro text--subtle">(.+?)<\/p>', programme)
                if station_match:
                    station = station_match.group(1).strip()

                series_title = "[B]%s - %s[/B]" % (station, name)
                if just_episodes:
                    title = "[B]%s[/B] - %s" % (masthead_title, name)
                else:
                    title = "[B]%s[/B] - %s" % (station, name)

                if series_id:
                    AddMenuEntry(series_title, series_id, 131, image, synopsis, '')
                elif programme_id: #TODO maybe they are not always mutually exclusive
                    url = "https://www.bbc.co.uk/sounds/play/%s" % programme_id
                    CheckAutoplay(title, url, image, ' ', '')

                percent = int(100*(page+list_item_num/len(programmes))/total_pages)
                pDialog.update(percent,translation(30319),name)

                list_item_num += 1

            percent = int(100*page/total_pages)
            pDialog.update(percent,translation(30319))


        if int(ADDON.getSetting('radio_paginate_episodes')) == 0:
            if current_page < next_page:
                page_url = 'http://www.bbc.co.uk' + page_base_url + str(next_page)
                AddMenuEntry(" [COLOR ffffa500]%s >>[/COLOR]" % translation(30320), page_url, 138, '', '', '')

        #BUG: this should sort by original order but it doesn't (see http://trac.kodi.tv/ticket/10252)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)


def GetPage(page_url, just_episodes=False):
    """   Generic Radio page scraper.   """

    with ProgressDlg(translation(30319)) as pDialog:
        html = OpenURL(page_url)

        total_pages = 1
        current_page = 1
        page_range = list(range(1))
        paginate = re.search(r'<ol.+?class="pagination.*?</ol>',html)
        next_page = 1
        if paginate:
            if int(ADDON.getSetting('radio_paginate_episodes')) == 0:
                current_page_match = re.search(r'page=(\d*)', page_url)
                if current_page_match:
                    current_page = int(current_page_match.group(1))
                page_range = list(range(current_page, current_page+1))
                next_page_match = re.search(r'<li class="pagination__next"><a href="(.*?page=)(.*?)">', paginate.group(0))
                if next_page_match:
                    page_base_url = next_page_match.group(1)
                    next_page = int(next_page_match.group(2))
                else:
                    next_page = current_page
                page_range = list(range(current_page, current_page+1))
            else:
                pages = re.findall(r'<li.+?class="pagination__page.*?</li>',paginate.group(0))
                if pages:
                    last = pages[-1]
                    last_page = re.search(r'<a.+?href="(.*?=)(.*?)"',last)
                    page_base_url = last_page.group(1)
                    total_pages = int(last_page.group(2))
                page_range = list(range(1, total_pages+1))

        for page in page_range:

            if page > current_page:
                page_url = 'http://www.bbc.co.uk' + page_base_url + str(page)
                html = OpenURL(page_url)

            masthead_title = ''
            masthead_title_match = re.search(r'<div.+?id="programmes-main-content".*?<span property="name">(.+?)</span>', html)
            if masthead_title_match:
                masthead_title = masthead_title_match.group(1)
            else:
                alternative_masthead_title_match = re.search(r'<div class="br-masthead__title">.*?<a href="[^"]+">([^<]+?)</a>', html, re.M | re.S)
                if alternative_masthead_title_match:
                    masthead_title = alternative_masthead_title_match.group(1)

            list_item_num = 1
            data = ''
            data_match = re.findall(r'<script type="application\/ld\+json">(.*?)<\/script>',
                                    html, re.S)
            if data_match:
                for matches in data_match:
                    json_data = json.loads(matches)
                    if 'episode' in json_data:
                        for episode in json_data['episode']:
                            programme_id = ''
                            programme_id = episode['identifier']

                            name = ''
                            name = episode['name']
                            title = "[B]%s[/B] - %s" % (masthead_title, name)

                            image = ''
                            image = episode['image']

                            synopsis = ''
                            synopsis = episode['description']

                            url = "https://www.bbc.co.uk/sounds/play/%s" % programme_id
                            CheckAutoplay(title, url, image, synopsis, '')

                            percent = int(100*(page+list_item_num/len(json_data['episode']))/total_pages)
                            pDialog.update(percent,translation(30319),name)

                            list_item_num += 1

            percent = int(100*page/total_pages)
            pDialog.update(percent,translation(30319))


        if int(ADDON.getSetting('radio_paginate_episodes')) == 0:
            if current_page < next_page:
                page_url = 'http://www.bbc.co.uk' + page_base_url + str(next_page)
                AddMenuEntry(" [COLOR ffffa500]%s >>[/COLOR]" % translation(30320), page_url, 136, '', '', '')

        #BUG: this should sort by original order but it doesn't (see http://trac.kodi.tv/ticket/10252)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)


RMS_API = 'https://rms.api.bbc.co.uk/v2/'
RMS_PAGE_SIZE = 100


def GetSounds(path):
    """One response from the BBC Sounds catalogue API."""
    return json.loads(OpenRequest('get', RMS_API + path))


def AddSoundsProgrammes(programmes, container_url=''):
    """Adds a list of Sounds playable items, and a directory for each one's brand.

    This is the shape the Sounds pages used to embed and this module used to pick out of them, so
    the API's items need no translating.
    """
    for programme in programmes:
        titles = programme.get('titles') or {}
        pro_name = titles.get('primary') or ''
        if titles.get('secondary'):
            pro_name += ' - ' + titles['secondary']
        if titles.get('tertiary'):
            pro_name += ' - ' + titles['tertiary']

        pro_icon = ''
        if programme.get('image_url'):
            pro_icon = programme['image_url'].replace("{recipe}", "624x624")

        if not programme.get('urn'):
            continue
        pro_url = 'https://www.bbc.co.uk/sounds/play/' + programme['urn'][-8:]

        synopses = programme.get('synopses') or {}
        pro_syn = synopses.get('long') or synopses.get('medium') or synopses.get('short') or ''

        CheckAutoplay(pro_name, pro_url, pro_icon, pro_syn, '')

        container = programme.get('container')
        if container and container.get('type') == 'brand' and container.get('id'):
            pro_brand_url = 'https://www.bbc.co.uk/sounds/brand/' + container['id']
            # inside that brand already, every episode would add a link back to it
            if container_url.startswith(pro_brand_url):
                continue
            brand_synopses = container.get('synopses') or {}
            pro_brand_syn = (brand_synopses.get('long') or brand_synopses.get('medium')
                             or brand_synopses.get('short') or '')
            AddMenuEntry('[B]%s[/B]' % container.get('title', ''), pro_brand_url, 137, pro_icon,
                         pro_brand_syn, '')


def GetCategoryPage(category, just_episodes=False):
    """Lists one page of a Sounds category or brand.

    The /sounds/category/<id> and /sounds/brand/<id> pages stopped embedding the
    window.__PRELOADED_STATE__ blob this scraped, so both listed nothing at all. The catalogue API
    serves the same items. These listings are long - Comedy alone runs to 19,181 episodes - so
    they come a page at a time with a Next entry rather than being walked to the end.
    """
    offset = 0
    offset_match = re.search(r'[?&]offset=(\d+)', category)
    if offset_match:
        offset = int(offset_match.group(1))
        category = category.split('?')[0]

    container_id = category.rstrip('/').rsplit('/', 1)[-1]
    selector = 'container' if '/brand/' in category else 'category'

    with ProgressDlg(translation(30319)) as pDialog:
        page = GetSounds('programmes/playable?%s=%s&limit=%d&offset=%d'
                         % (selector, container_id, RMS_PAGE_SIZE, offset))
        AddSoundsProgrammes(page.get('data') or [], category)
        pDialog.update(100, translation(30319))

    if offset + RMS_PAGE_SIZE < (page.get('total') or 0):
        AddMenuEntry(" [COLOR ffffa500]%s >>[/COLOR]" % translation(30320),
                     '%s?offset=%d' % (category, offset + RMS_PAGE_SIZE), 137, '', '', '')

    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)
    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)


def GetEpisodes(url):
    new_url = 'https://www.bbc.co.uk/programmes/%s/episodes/player' % url
    GetPage(new_url,True)


def AddAvailableLiveStreamItem(name, channelname, iconimage):
    """Play a live stream based on settings for preferred live source and bitrate."""
    streams = ParseLiveStreams(channelname)
    if not streams:
        # no region served us a playable stream; say so rather than falling off an empty list
        xbmcgui.Dialog().ok(translation(30403), translation(30404))
        return
    source = int(ADDON.getSetting('radio_source'))
    if source > 0:
        # Case 1: Selected source
        match = [x for x in streams if (x[2] == source)]
        if len(match) == 0:
            # Fallback: Use any source and any bitrate
            match = streams
    else:
        # Case 3: Any source
        # Play highest available bitrate
        match = streams
    PlayStream(name, match[0][0], iconimage, '', '')


def AddAvailableLiveStreamsDirectory(name, channelname, iconimage):
    streams = ParseLiveStreams(channelname)
    if not streams:
        xbmcgui.Dialog().ok(translation(30403), translation(30404))
        return
    suppliers = ['', 'Akamai', 'Limelight', 'Cloudfront']
    for href, protocol, supplier, transfer_format, bitrate in streams:
        title = name + ' - [I][COLOR ffd3d3d3]%s - %s kbps[/COLOR][/I]' % (suppliers[supplier], bitrate)
        AddMenuEntry(title, href, 211, iconimage, '', '', '')


def PlayStream(name, url, iconimage, description, subtitles_url):
    html = OpenURL(url)

    check_geo = re.search(
        '<H1>Access Denied</H1>', html)
    if check_geo or not html:
        # print "Geoblock detected, raising error message"
        raise GeoBlockedError(translation(30414))
    liz = xbmcgui.ListItem(name)
    liz.setArt({'icon':'DefaultVideo.png', 'thumb':iconimage})

    liz.setInfo(type='Audio', infoLabels={'Title': name})
    liz.setProperty("IsPlayable", "true")
    liz.setPath(url)
    liz.setProperty('inputstream', 'inputstream.adaptive')
    liz.setProperty('inputstream.adaptive.manifest_type',
                    'hls' if '.m3u8' in url else 'mpd')
    xbmcplugin.setResolvedUrl(int(sys.argv[1]), True, liz)


def AddAvailableStreamsDirectory(name, stream_id, iconimage, description):
    """Will create one menu entry for each available stream of a particular stream_id"""

    streams = ParseStreams(stream_id, None)
    suppliers = ['', 'Akamai', 'Limelight', 'Cloudfront']
    for href, protocol, supplier, transfer_format, bitrate in streams:
        title = name + ' - [I][COLOR ffd3d3d3]%s - %s kbps[/COLOR][/I]' % (suppliers[supplier], bitrate)
        AddMenuEntry(title, href, 211, iconimage, description, '', '')


def AddAvailableStreamItem(name, url, iconimage, description):
    """Play a streamm based on settings for preferred catchup source and bitrate."""
    stream_ids = ScrapeAvailableStreams(url)
    if len(stream_ids) < 1:
        #TODO check CBeeBies for special cases
        xbmcgui.Dialog().ok(translation(30403), translation(30404))
        return
    streams = ParseStreams(stream_ids, None)
    source = int(ADDON.getSetting('radio_source'))
    if source > 0:
        # Case 1: Selected source
        match = [x for x in streams if (x[2] == source)]
        if len(match) == 0:
            # Fallback: Use any source and any bitrate
            match = streams
    else:
        # Case 3: Any source
        # Play highest available bitrate
        match = streams
    PlayStream(name, match[0][0], iconimage, description, '')



def ListAtoZ():
    """List programmes based on alphabetical order.

    Only creates the corresponding directories for each character.
    """
    characters = [
        ('A', 'a'), ('B', 'b'), ('C', 'c'), ('D', 'd'), ('E', 'e'), ('F', 'f'),
        ('G', 'g'), ('H', 'h'), ('I', 'i'), ('J', 'j'), ('K', 'k'), ('L', 'l'),
        ('M', 'm'), ('N', 'n'), ('O', 'o'), ('P', 'p'), ('Q', 'q'), ('R', 'r'),
        ('S', 's'), ('T', 't'), ('U', 'u'), ('V', 'v'), ('W', 'w'), ('X', 'x'),
        ('Y', 'y'), ('Z', 'z'), ('0-9', '@')]

    for name, url in characters:
        url = 'https://www.bbc.co.uk/programmes/a-z/by/%s/player' % url
        AddMenuEntry(name, url, 138, '', '', '')


def ListGenres():
    """Creates a directory per Sounds category.

    The /sounds/categories page stopped embedding the window.__PRELOADED_STATE__ blob this
    scraped, so the menu was empty. The catalogue API lists the categories directly.
    """
    for category in GetSounds('categories').get('data') or []:
        if category.get('id') and category.get('title'):
            AddMenuEntry(category['title'],
                         'https://www.bbc.co.uk/sounds/category/' + category['id'],
                         137, '', '', '')


def ListLive():
    channel_list = [
        ('bbc_radio_one', 'BBC Radio 1'),
        ('bbc_radio_one_dance', 'BBC Radio 1 Dance'),
        ('bbc_radio_one_relax', 'BBC Radio 1 Relax'),
        ('bbc_1xtra', 'BBC Radio 1Xtra'),
        ('bbc_radio_two', 'BBC Radio 2'),
        ('bbc_radio_three', 'BBC Radio 3'),
        ('bbc_radio_fourfm', 'BBC Radio 4'),
        ('bbc_radio_fourlw', 'BBC Radio 4 LW'),
        ('bbc_radio_four_extra', 'BBC Radio 4 Extra'),
        ('bbc_radio_five_live', 'BBC Radio 5 Live'),
        ('bbc_radio_five_live_sports_extra', 'BBC Radio 5 Sports Extra'),
        ('bbc_6music', 'BBC Radio 6 Music'),
        ('bbc_asian_network', 'BBC Asian Network'),
        ('bbc_world_service', 'BBC World Service'),
        ('bbc_radio_scotland_fm', 'BBC Radio Scotland'),
        ('bbc_radio_scotland_mw', 'BBC Radio Scotland Extra'),
        ('bbc_radio_orkney', 'BBC Radio Orkney'),
        ('bbc_radio_shetland', 'BBC Radio Shetland'),
        ('bbc_radio_nan_gaidheal', u'BBC Radio nan Gàidheal'),
        ('bbc_radio_ulster', 'BBC Radio Ulster'),
        ('bbc_radio_foyle', 'BBC Radio Foyle'),
        ('bbc_radio_wales_fm', 'BBC Radio Wales'),
        ('bbc_radio_wales_am', 'BBC Radio Wales Extra'),
        ('bbc_radio_cymru', 'BBC Radio Cymru'),
        ('bbc_radio_cymru_2', 'BBC Radio Cymru 2'),
        ('cbeebies_radio', 'CBeebies Radio'),
        ('bbc_radio_berkshire', 'BBC Radio Berkshire'),
        ('bbc_radio_bristol', 'BBC Radio Bristol'),
        ('bbc_radio_cambridge', 'BBC Radio Cambridgeshire'),
        ('bbc_radio_cornwall', 'BBC Radio Cornwall'),
        ('bbc_radio_coventry_warwickshire', 'BBC Coventry & Warwickshire'),
        ('bbc_radio_cumbria', 'BBC Radio Cumbria'),
        ('bbc_radio_derby', 'BBC Radio Derby'),
        ('bbc_radio_devon', 'BBC Radio Devon'),
        ('bbc_radio_essex', 'BBC Essex'),
        ('bbc_radio_gloucestershire', 'BBC Radio Gloucestershire'),
        ('bbc_radio_guernsey', 'BBC Radio Guernsey'),
        ('bbc_radio_hereford_worcester', 'BBC Hereford & Worcester'),
        ('bbc_radio_humberside', 'BBC Radio Humberside'),
        ('bbc_radio_jersey', 'BBC Radio Jersey'),
        ('bbc_radio_kent', 'BBC Radio Kent'),
        ('bbc_radio_lancashire', 'BBC Radio Lancashire'),
        ('bbc_radio_leeds', 'BBC Radio Leeds'),
        ('bbc_radio_leicester', 'BBC Radio Leicester'),
        ('bbc_radio_lincolnshire', 'BBC Radio Lincolnshire'),
        ('bbc_london', 'BBC Radio London'),
        ('bbc_radio_manchester', 'BBC Radio Manchester'),
        ('bbc_radio_merseyside', 'BBC Radio Merseyside'),
        ('bbc_radio_newcastle', 'BBC Newcastle'),
        ('bbc_radio_norfolk', 'BBC Radio Norfolk'),
        ('bbc_radio_northampton', 'BBC Radio Northampton'),
        ('bbc_radio_nottingham', 'BBC Radio Nottingham'),
        ('bbc_radio_oxford', 'BBC Radio Oxford'),
        ('bbc_radio_sheffield', 'BBC Radio Sheffield'),
        ('bbc_radio_shropshire', 'BBC Radio Shropshire'),
        ('bbc_radio_solent', 'BBC Radio Solent'),
        ('bbc_radio_solent_west_dorset', 'BBC Radio Solent Dorset'),
        ('bbc_radio_somerset_sound', 'BBC Somerset'),
        ('bbc_radio_stoke', 'BBC Radio Stoke'),
        ('bbc_radio_suffolk', 'BBC Radio Suffolk'),
        ('bbc_radio_surrey', 'BBC Surrey'),
        ('bbc_radio_sussex', 'BBC Sussex'),
        ('bbc_tees', 'BBC Tees'),
        ('bbc_three_counties_radio', 'BBC Three Counties Radio'),
        ('bbc_radio_wiltshire', 'BBC Wiltshire'),
        ('bbc_wm', 'BBC WM'),
        ('bbc_radio_york', 'BBC Radio York'),
    ]
    for id, name in channel_list:
        iconimage = 'resource://resource.images.iplayerwww/media/'+id+'.png'
        if ADDON.getSetting('streams_autoplay') == 'true':
            AddMenuEntry(name, id, 213, iconimage, '', '')
        else:
            AddMenuEntry(name, id, 133, iconimage, '', '')


def ListListenList():
    """Scrapes all episodes of the favourites page."""
    html = OpenURL('http://www.bbc.co.uk/radio/favourites')

    programmes = html.split('<div class="favourites box-link favourite ')
    for programme in programmes:

        if not programme.startswith('media'):
            continue

        data_available_match = re.search(r'data-is-available="(.*?)"', programme)
        if ((not data_available_match) or (data_available_match.group(1) == '')):
            continue

        series_id = ''
        series_name = ''
        series_id_match = re.search(r'<a href="/programmes/(.*?)" class="media__meta-row size-f clr-light-grey text--single-line">\s*(.*?)\s*</a>',programme)
        if series_id_match:
            series_name = series_id_match.group(2)
            series_id = series_id_match.group(1)

        episode_name = ''
        episode_id = ''
        episode_id_match = re.search(r'<a aria-label="(.*?) Duration: (.*?)" class="favourites__brand-link(.*?)" href="/programmes/(.*?)#play">',programme)
        if episode_id_match:
            episode_name = episode_id_match.group(1)
            episode_id = episode_id_match.group(4)

        episode_image = ''
        episode_image_match = re.search(r'<img alt="" class="favourites__brand-image media__image " src="(.*?)"',programme)
        if episode_image_match:
            episode_image = "http:%s" % episode_image_match.group(1)

        series_image = ''
        series_image_match = re.search(r'<img class="media__image avatar-image--small" src="(.*?)">',programme)
        if series_image_match:
            series_image = "http:%s" % series_image_match.group(1)
            series_image = re.sub(r'96x96','640x360',series_image)

        station = ''
        station_match = re.search(r'<span class="favourites__network-name.*?<a href="(.*?)" class="clr-light-grey">\s+?(.*?)\s+?<',programme, flags=(re.DOTALL | re.MULTILINE))
        if station_match:
            station = station_match.group(2).strip()

        description = ''
        description_match = re.search(r'<p class="favourites__description media__meta-row size-f clr-white.*?">\s+?(.*?)\s+?</p>',programme, flags=(re.DOTALL | re.MULTILINE))
        if description_match:
            description = description_match.group(1).strip()

        if series_id:
            series_title = "[B]%s - %s[/B]" % (station, series_name)
            AddMenuEntry(series_title, series_id, 131, series_image, description, '')

        if episode_id:
            if series_name:
                episode_title = "[B]%s[/B] - %s - %s" % (station, series_name, episode_name)
                episode_url = "http://www.bbc.co.uk/programmes/%s" % episode_id
            else:
                episode_title = "[B]%s[/B] - %s" % (station, episode_name)
                episode_url = "http://www.bbc.co.uk/radio/play/%s" % episode_id
            # xbmc.log(episode_url)
            CheckAutoplay(episode_title, episode_url, episode_image, ' ', '')

    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)
    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)


def ListFollowing():
    """Scrapes all episodes of the favourites page."""
    html = OpenURL('https://www.bbc.co.uk/radio/favourites/programmes')

    programmes = html.split('<div class="favourites follow ')
    for programme in programmes:

        if not programme.startswith('media'):
            continue

        series_id = ''
        series_name = ''
        series_id_match = re.search(r'<a aria-label="(.*?)" class="follows__image-link" href="http://www.bbc.co.uk/programmes/(.*?)">',programme)
        if series_id_match:
            series_name = series_id_match.group(1)
            series_id = series_id_match.group(2)

        episode_name = ''
        episode_id = ''
        episode_id_match = re.search(r'<a aria-label="(.*?)" class="size-e clr-white" href="http://www.bbc.co.uk/programmes/(.*?)#play"',programme)
        if episode_id_match:
            episode_name = episode_id_match.group(1)
            episode_id = episode_id_match.group(2)

        episode_image = ''
        series_image = ''
        series_image_match = re.search(r'<img class="media__image" src="(.*?)"',programme)
        if series_image_match:
            series_image = "https:%s" % series_image_match.group(1)
            episode_image = series_image

        station = ''
        station_match = re.search(r'<a href="(.*?)" class="clr-light-grey">\s*(.*?)\s*</a>',programme, flags=(re.DOTALL | re.MULTILINE))
        if station_match:
            station = station_match.group(2).strip()

        description = ''

        if series_id:
            series_title = "[B]%s - %s[/B]" % (station, series_name)
            AddMenuEntry(series_title, series_id, 131, series_image, description, '')

        if episode_id:
            if series_name:
                episode_title = "[B]%s[/B] - %s - %s" % (station, series_name, episode_name)
            else:
                episode_title = "[B]%s[/B] - %s" % (station, episode_name)
            episode_url = "http://www.bbc.co.uk/programmes/%s" % episode_id
            # xbmc.log(episode_url)
            CheckAutoplay(episode_title, episode_url, episode_image, ' ', '')

    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)
    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)


def ListMostPopular():
    """Lists the most played programmes.

    BBC radio moved to Sounds and took /radio/popular with it - that page is now a 404, so this
    listed nothing. The catalogue API ranks the whole catalogue by popularity.
    """
    page = GetSounds('programmes/playable?sort=popular&limit=%d' % RMS_PAGE_SIZE)
    AddSoundsProgrammes(page.get('data') or [])

    # the chart order is the point, so do not offer to re-sort it away by default
    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)
    xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)


def Search(search_entered):
    """Simply calls the online search function. The search is then evaluated in EvaluateSearch."""
    if search_entered is None:
        keyboard = xbmc.Keyboard('', 'Search iPlayer')
        keyboard.doModal()
        if keyboard.isConfirmed():
            search_entered = keyboard.getText()

    if search_entered is None:
        return False

    url = 'https://www.bbc.co.uk/sounds/search?q=%s' % search_entered
    html = OpenURL(url)

    with ProgressDlg(translation(30319)) as pDialog:
        total_pages = 1
        current_page = 1
        page_range = list(range(1))
        pages = re.findall(r'<div class="ssrcss-16didf7-StyledButtonContent e1b2sq420">(.+?)</div>',html)
        next_page = 1
        if pages:
            total_pages = int(pages[-2])
            page_base_url = url+'&page='
            page_range = list(range(1, total_pages+1))

        for page in page_range:

            if page > current_page:
                page_url = page_base_url + str(page)
                html = OpenURL(page_url)

            match = re.search(r'window.__INITIAL_DATA__=(.*?);\s*</script>', html, re.DOTALL)

            if match:
                data = match.group(1)
                json_data = json.loads(data)
                # print(json_data)
                if 'data' in json_data:
                    # print('Has data')
                    for data in json_data['data']:
                        if data.startswith('search-results'):
                            data = json_data['data'][data]
                        # print(data)
                        if ('name' in data and data['name'] == 'search-results'):
                            # print(data['name'])
                            if 'data' in data:
                               if 'initialResults' in data['data']:
                                   if 'items' in data['data']['initialResults']:
                                       for programme in data['data']['initialResults']['items']:
                                           pro_name = []
                                           pro_url = []
                                           pro_icon = []
                                           pro_syn = []
                                           if 'headline' in programme:
                                               pro_name = programme['headline']
                                           if 'image' in programme:
                                               if 'src' in programme['image']:
                                                   pro_icon = programme['image']['src'].replace("314x176","416x234")
                                           if 'url' in programme:
                                               pro_url = 'https://www.bbc.co.uk/sounds/play/'+programme['url'][-8:]
                                           if 'description' in programme:
                                               pro_syn = programme['description']
                                           # print(pro_name)
                                           # print(pro_icon)
                                           # print(pro_url)
                                           # print(pro_syn)
                                           CheckAutoplay(pro_name, pro_url, pro_icon, pro_syn, '')

            percent = int(100*page/total_pages)
            pDialog.update(percent,translation(30319))

        if int(ADDON.getSetting('radio_paginate_episodes')) == 0:
            if current_page < next_page:
                page_url = 'http://www.bbc.co.uk' + page_base_url + str(next_page)
                AddMenuEntry(" [COLOR ffffa500]%s >>[/COLOR]" % translation(30320), page_url, 136, '', '', '')

        #BUG: this should sort by original order but it doesn't (see http://trac.kodi.tv/ticket/10252)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_UNSORTED)
        xbmcplugin.addSortMethod(int(sys.argv[1]), xbmcplugin.SORT_METHOD_VIDEO_TITLE)


def GetAvailableStreams(name, url, iconimage, description):
    """Calls AddAvailableStreamsDirectory based on user settings"""
    stream_ids = ScrapeAvailableStreams(url)
    # print('Scraped streams for '+url)
    # print(stream_ids)
    if stream_ids:
        AddAvailableStreamsDirectory(name, stream_ids, iconimage, description)


# The Sounds player plays a live station from a simulcast manifest published under this fixed
# key, not from mediaselector - mediaselector 404s for a station id on every mediaset, and the old
# as-hls-ww-live / as-dash-ww-live endpoints are 410 Gone.
#
# HLS rather than the DASH published beside it, deliberately: ffmpeg's dash demuxer advances past
# a fragment it cannot fetch instead of waiting for it, so once playback reaches the live edge it
# runs away from the stream and 404s every segment from there on. Its hls demuxer re-reads the
# playlist and waits. Same station, same 25 seconds: hls 303KB, dash 44 bytes.
LIVE_SIMULCAST = ('https://a.files.bbci.co.uk/ms6/live/3441A116-B12E-4D2F-ACA8-C1984642FA4B'
                  '/audio/simulcast/hls/%s/pc_hd_abr_v2/aks/%s.m3u8')


def ParseLiveStreams(channelname):
    """The live simulcast stream for a station, in the best region that will serve us.

    The uk variant carries 128k and 320k on top of 48k/96k and is refused outside the UK, so
    fetching the master playlist is itself the region test.
    """
    for region in ('uk', 'nonuk'):
        url = LIVE_SIMULCAST % (region, channelname)
        try:
            master = OpenRequest('get', url)
        except Exception as e:
            xbmc.log('No %s simulcast for %s: %r' % (region, channelname, e))
            continue

        bandwidths = sorted(int(b) for b in re.findall(r'BANDWIDTH=(\d+)', master))
        if not bandwidths:
            continue

        # the master playlist is served worldwide; the media playlist behind it is not, so that
        # is what tells us whether this region will actually play here
        variants = [l.strip() for l in master.splitlines() if l.strip() and not l.startswith('#')]
        try:
            OpenRequest('get', urljoin(url, variants[0]))
        except Exception as e:
            xbmc.log('%s simulcast of %s is not playable from here: %r' % (region, channelname, e))
            continue

        # supplier 1 is Akamai, matching the "aks" service location in the url
        return [(url, 'https', 1, 'hls', bandwidths[-1] // 1000)]

    return []


def ParseStreams(stream_id, jwt):
    retlist = []
    # callers pass whatever ScrapeAvailableStreams found, which may be a list of version pids.
    # Interpolated as-is that put "['p0pm0xpf']" in the url and mediaselector answered 400.
    if isinstance(stream_id, (list, tuple)):
        if not stream_id:
            return retlist
        stream_id = stream_id[0]
    # print('Parsing streams for PID:')
    # print(stream_id)
    # Open the page with the actual strem information and display the various available streams.
    if jwt:
        NEW_URL = 'https://open.live.bbc.co.uk/mediaselector/6/select/version/2.0/mediaset/pc/vpid/%s/format/json/jsfunc/JS_callbacks0?jwt_auth=%s' % (stream_id, jwt)
    else:
        NEW_URL = 'https://open.live.bbc.co.uk/mediaselector/6/select/version/2.0/mediaset/pc/vpid/%s/format/json/jsfunc/JS_callbacks0' % stream_id
    # print(NEW_URL)
    html = OpenURL(NEW_URL)

    match = re.search(r'JS_callbacks0.*?\((.*?)\);', html, re.DOTALL)
    if match:
        json_data = json.loads(match.group(1))
        if json_data:
            # print(json.dumps(json_data, sort_keys=True, indent=2))
            if 'media' in json_data:
                for media in json_data['media']:
                    if 'kind' in media:
                        if media['kind'].startswith('audio'):
                            bitrate = ''
                            if 'bitrate' in media:
                                bitrate = media['bitrate']
                            if 'connection' in media:
                                for connection in media['connection']:
                                    href = ''
                                    protocol = ''
                                    supplier = ''
                                    transfer_format = ''
                                    if 'href' in connection:
                                        href = connection['href']
                                    if 'protocol' in connection:
                                        protocol = connection['protocol']
                                    if 'supplier' in connection:
                                        supplier = connection['supplier']
                                        if ('akamai' in supplier):
                                            supplier = 1
                                        elif ('limelight' in supplier or 'll' in supplier):
                                            supplier = 2
                                        elif ('cloudfront' in supplier):
                                            supplier = 3
                                        else:
                                            supplier = 0
                                    if 'transferFormat' in connection:
                                        transfer_format = connection['transferFormat']
                                    if transfer_format == 'dash':
                                        retlist.append((href, protocol, supplier, transfer_format, bitrate))
            elif 'result' in json_data:
                if json_data['result'] == 'geolocation':
                    # print "Geoblock detected, raising error message"
                    raise GeoBlockedError(translation(30414))
    return retlist


def ScrapeAvailableStreams(url):
    """The version pid(s) to ask mediaselector for, given a /sounds/play/<pid> url."""
    # Open page and retrieve the stream ID
    html = OpenURL(url)
    # Search for standard programmes.
    stream_id_st = re.compile('"vpid":"(.+?)"').findall(html)
    if stream_id_st:
        return stream_id_st

    match = re.search(r'window.__PRELOADED_STATE__ = (.*?);\s*</script>', html, re.DOTALL)
    if match:
        return json.loads(match.group(1))['programmes']['current']['id']

    # The Sounds page carries neither any more, so nothing played at all. The catalogue maps the
    # episode pid - which is what our own listings put in the url - to the version pid that
    # mediaselector wants.
    pid = url.rstrip('/').rsplit('/', 1)[-1]
    if ':' not in pid:
        try:
            playable = GetSounds('programmes/%s/playable' % pid)
            if playable.get('id'):
                return [playable['id']]
        except Exception as e:
            xbmc.log('Failed to look up the playable version of %s: %r' % (pid, e))

    dialog = xbmcgui.Dialog()
    dialog.ok(translation(30400), translation(30412))
    # a bare raise here is itself an error ("No active exception to reraise"), which hid the real
    # problem behind a traceback about the traceback
    raise Exception(translation(30412))


def CheckAutoplay(name, url, iconimage, plot, aired=None):
    if ADDON.getSetting('streams_autoplay') == 'true':
        AddMenuEntry(name, url, 212, iconimage, plot, '', aired=aired)
    else:
        AddMenuEntry(name, url, 132, iconimage, plot, '', aired=aired)

