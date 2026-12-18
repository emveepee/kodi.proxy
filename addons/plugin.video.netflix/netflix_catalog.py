#!/usr/bin/env python3
"""
netflix_catalog.py

Playwright-based Netflix catalog scraper.
Intercepts Netflix's Falcor API to extract structured catalog data
without the broken Kodi addon infrastructure.

Commands:
    login               Log in and save session (opens visible browser)
    home                Browse home page rows
    genre GENRE_ID      Browse a genre page (e.g. 34399 = Action)
    genres              List common Netflix genre IDs
    search QUERY        Search Netflix
    detail VIDEO_ID     Full metadata for a title (includes synopsis)
    episodes SHOW_ID    List seasons and episodes for a TV show

Options:
    --pretty            Pretty-print JSON output
    --verbose / -v      Log intercepted API calls to stderr
    --no-scroll         Skip scroll-to-load-more
    --scroll-steps N    Number of scroll steps (default 5)

Credentials:  addon_data/plugin.video.netflix/credentials.json
Session:      addon_data/plugin.video.netflix/browser_session.json
"""

import argparse
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import requests as _requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

# Credentials and the browser session live in the proxy's addon_data, not inside
# the addon: a reinstall wipes the addon folder, and a checkout of it would carry
# them into a commit. default.py passes the resolved directory; the fallback walks
# up from addons/<id>/ to the proxy root for a direct run from the command line.
PROFILE_DIR = Path(os.environ.get('NETFLIX_ADDON_DATA')
                   or Path(__file__).resolve().parent.parent.parent
                   / 'addon_data' / 'plugin.video.netflix')
CREDENTIALS_FILE = PROFILE_DIR / 'credentials.json'
SESSION_FILE = PROFILE_DIR / 'browser_session.json'
SERVER_INFO_FILE = PROFILE_DIR / 'catalog_server.json'

# --- Netflix website GraphQL gateway (persisted queries) -------------------
# Netflix is migrating episode/season/search data off the legacy memberapi
# pathEvaluator onto this gateway. Persisted-query ids are keyed by operation
# name and Netflix rotates them, so the seeds below are only a fallback: the
# request-capture hook harvests the current id live from the real browser and
# persists it to GRAPHQL_OPS_FILE, which takes precedence over the seed.
GRAPHQL_URL = 'https://web.prod.cloud.netflix.com/graphql'
GRAPHQL_PERSISTED_VERSION = 102
GRAPHQL_OPS_FILE = PROFILE_DIR / 'graphql_ops.json'
GRAPHQL_OP_EPISODES_SEED = '27b30e4e-871d-46aa-ac8b-244103d2e37d'  # PreviewModalEpisodeSelectorSeasonEpisodes
GRAPHQL_OP_SEASONS_SEED = 'dbc3b274-d4f9-4811-aaf1-d082d3b936f2'   # PreviewModalEpisodeSelector
EPISODE_FETCH_COUNT = 500

USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/127.0.0.0 Safari/537.36'
)

# ---------------------------------------------------------------------------
# Common Netflix genre IDs
# ---------------------------------------------------------------------------
GENRES = {
    'Action & Adventure': 1365,
    'Anime': 7424,
    'British TV': 52117,
    'Children & Family': 783,
    'Classic Movies': 31574,
    'Comedies': 6548,
    'Crime TV': 26146,
    'Documentaries': 6839,
    'Dramas': 5763,
    'Fantasy': 9744,
    'Horror': 8711,
    'International Movies': 78367,
    'International TV': 78367,
    'Kids TV': 27346,
    'Korean TV': 67879,
    'LGBTQ+': 5977,
    'Military': 25804,
    'Music & Musicals': 52852,
    'Mysteries': 9994,
    'Reality TV': 9833,
    'Romance': 8883,
    'Sci-Fi & Fantasy': 1492,
    'Spanish-Language TV': 67673,
    'Sports': 4370,
    'Stand-Up Comedy': 11559,
    'Thrillers': 8933,
    'True Crime': 26146,
}


# ---------------------------------------------------------------------------
# Credentials / session
# ---------------------------------------------------------------------------

def load_credentials(create_if_missing=False):
    if not CREDENTIALS_FILE.exists():
        if not create_if_missing:
            sys.exit(f'credentials.json not found at {CREDENTIALS_FILE}\n'
                     'Create it: {{"username": "...", "password": "..."}}')
        # `login` opens a visible browser and falls back to manual entry when
        # auto-fill fails, so no real values are needed to get started. Nothing
        # is written to disk - an empty file on disk would be as useless as
        # having none, so there's no point persisting one.
        return {'username': '', 'password': ''}
    return json.loads(CREDENTIALS_FILE.read_text())


def _save_esn_to_session(esn: str):
    """Persist the Netflix ESN into browser_session.json (best-effort)."""
    try:
        if not SESSION_FILE.exists():
            return
        data = json.loads(SESSION_FILE.read_text(encoding='utf-8'))
        if data.get('netflix_esn') != esn:
            data['netflix_esn'] = esn
            SESSION_FILE.write_text(json.dumps(data), encoding='utf-8')
            print(f'[session] Saved ESN: {esn}', file=sys.stderr)
    except Exception:
        pass


def save_session(context):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    context.storage_state(path=str(SESSION_FILE))
    # Try to capture the Netflix ESN from any loaded page so the MSL server
    # can reuse the browser-verified ESN instead of generating a random one.
    _try_save_esn(context)
    _try_save_profile_guid(context)


def _try_save_profile_guid(context):
    """Extract active profile GUID from page JS and save it in browser_session.json.
    The headless server can't get profile GUIDs from the CLCS interstitial, but the
    login command uses a real browser where the profile is already selected."""
    js = """() => {
        try {
            var m = window.netflix && window.netflix.reactContext && window.netflix.reactContext.models;
            if (!m) return '';
            if (m.userInfo && m.userInfo.data && m.userInfo.data.guid) return m.userInfo.data.guid;
            if (m.memberContext && m.memberContext.data && m.memberContext.data.currentProfile)
                return m.memberContext.data.currentProfile.guid || '';
            var prof = m.profiles && m.profiles.data;
            if (prof) {
                for (var k in prof) { if (prof[k] && prof[k].isAccountOwner) return prof[k].guid || ''; }
                for (var k in prof) { if (prof[k] && prof[k].guid) return prof[k].guid; }
            }
        } catch(e) {}
        return '';
    }"""
    for page in context.pages:
        try:
            if 'netflix.com' not in (page.url or ''):
                continue
            guid = page.evaluate(js)
            if guid and isinstance(guid, str) and len(guid) > 8:
                data = json.loads(SESSION_FILE.read_text(encoding='utf-8'))
                if data.get('netflix_profile_guid') != guid:
                    data['netflix_profile_guid'] = guid
                    SESSION_FILE.write_text(json.dumps(data), encoding='utf-8')
                    print(f'[session] Saved profile GUID: {guid[:12]}…', file=sys.stderr)
                return
        except Exception:
            continue


def _try_save_esn(context):
    """Extract x-netflix.esn from page JS and persist it in browser_session.json."""
    esn = ''
    js = """() => {
        try {
            var rc = window.netflix && window.netflix.reactContext;
            if (rc && rc.models && rc.models.serverDefs) {
                var esn = rc.models.serverDefs.data && rc.models.serverDefs.data.NETFLIX_ESN;
                if (esn) return esn;
            }
            var fc = window.netflix && window.netflix.falcorCache;
            if (fc && fc.serverDefs && fc.serverDefs.data) {
                var esn = fc.serverDefs.data.NETFLIX_ESN;
                if (esn) return esn;
            }
        } catch(e) {}
        return '';
    }"""
    for page in context.pages:
        try:
            if 'netflix.com' not in (page.url or ''):
                continue
            result = page.evaluate(js)
            if result and result.startswith('NF'):
                esn = result
                break
        except Exception:
            continue
    if esn:
        _save_esn_to_session(esn)


def session_kwargs():
    return {'storage_state': str(SESSION_FILE)} if SESSION_FILE.exists() else {}


def _load_saved_profile_guid() -> str:
    """Return the profile GUID saved during login, or '' if not found.
    Checks explicit 'netflix_profile_guid' field first, then MDX_PROFILEID in localStorage."""
    try:
        if not SESSION_FILE.exists():
            return ''
        data = json.loads(SESSION_FILE.read_text(encoding='utf-8'))
        guid = data.get('netflix_profile_guid', '')
        if guid:
            return guid
        # Fallback: extract from localStorage MDX_PROFILEID
        for origin in data.get('origins', []):
            if origin.get('origin') != 'https://www.netflix.com':
                continue
            for item in origin.get('localStorage', []):
                if item.get('name') == 'MDX_PROFILEID':
                    val = json.loads(item['value'])
                    guid = val.get('id') or val.get('data', '')
                    if guid and guid != 'null':
                        return guid
    except Exception:
        pass
    return ''


# ---------------------------------------------------------------------------
# Direct Falcor API calls using saved session cookies
# ---------------------------------------------------------------------------

def _load_session_cookies() -> dict:
    """Extract Netflix cookies from the saved Playwright storage state."""
    if not SESSION_FILE.exists():
        return {}
    state = json.loads(SESSION_FILE.read_text())
    return {
        c['name']: c['value']
        for c in state.get('cookies', [])
        if 'netflix.com' in c.get('domain', '')
    }


def falcor_request(paths: list) -> dict:
    """
    Make a direct POST to Netflix's pathEvaluator using saved session cookies.
    Netflix expects URL-encoded path= params, one per path (not JSON body).
    Returns the jsonGraph dict, or {} on failure.
    """
    cookies = _load_session_cookies()
    if not cookies:
        return {}

    url = 'https://www.netflix.com/nq/website/memberapi/release/pathEvaluator'
    params = {
        'webp': 'true',
        'drmSystem': 'widevine',
        'falcor_server': '0.1.0',
        'withSize': 'true',
        'materialize': 'true',
        'original_path': '/shakti/mre/pathEvaluator',
    }
    headers = {
        'User-Agent': USER_AGENT,
        'Content-Type': 'application/x-www-form-urlencoded',
        'Accept': 'application/json, text/javascript, */*',
        'Origin': 'https://www.netflix.com',
        'Referer': 'https://www.netflix.com/browse',
    }
    # Each path is a separate path= field in the URL-encoded body
    body = '&'.join(f'path={json.dumps(p, separators=(",", ":"))}'
                    for p in paths)
    try:
        resp = _requests.post(url, params=params, data=body,
                              cookies=cookies, headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json().get('jsonGraph', {})
    except Exception as e:
        print(f'[falcor] request failed: {e}', file=sys.stderr)
        return {}


# ---------------------------------------------------------------------------
# Falcor parser
#
# Netflix Falcor graph shape on browse/title pages:
#
#   locos.LOCO_KEY.N  →  $ref → ["lists", "LIST_ID"]      (shelf order)
#
#   lists.LIST_ID
#     ├─ componentSummary.value.displayName                  (row label)
#     └─ N
#          └─ itemSummary.value
#               ├─ videoId / id
#               ├─ title
#               ├─ type                     "movie" | "show"
#               ├─ releaseYear
#               ├─ numSeasonsLabel / seasonCount
#               ├─ synopsis                 (present on some shelves)
#               ├─ synopses.regularSynopsis (present on recommendation shelves)
#               ├─ contextualSynopsis.text  (alternative)
#               ├─ maturity.rating.value    e.g. "R", "TV-14"
#               ├─ boxArt.url              landscape 342×192 thumb
#               └─ top10BoxArt.url         portrait fallback
#
#   videos.VIDEO_ID
#     ├─ summary.type / .episode / .season   (episode-level detail)
#     ├─ title
#     └─ runtime
# ---------------------------------------------------------------------------

def _synopsis_from_item(val: dict) -> str:
    """Extract best available synopsis string from an itemSummary value."""
    # Direct field
    s = val.get('synopsis')
    if s and isinstance(s, str):
        return s
    # Nested synopses object
    synopses = val.get('synopses')
    if isinstance(synopses, dict):
        for key in ('regularSynopsis', 'shortSynopsis', 'infoDensitySynopsis'):
            s = synopses.get(key)
            if s and isinstance(s, str):
                return s
    # Contextual synopsis (alternative phrasing Netflix sometimes uses)
    ctx = val.get('contextualSynopsis')
    if isinstance(ctx, dict):
        s = ctx.get('text')
        if s and isinstance(s, str):
            return s
    return ''


def _parse_item_summary(val: dict) -> dict | None:
    video_id = val.get('videoId') or val.get('id')
    if not video_id:
        return None
    title = val.get('title', '')
    if not title:
        return None

    video_type = (val.get('type') or 'unknown').lower()
    year = val.get('releaseYear')
    seasons_label = val.get('numSeasonsLabel')
    season_count = val.get('seasonCount')
    runtime = val.get('infoDensityRuntime') or val.get('runtime')

    rating = ''
    maturity = val.get('maturity', {})
    if isinstance(maturity, dict):
        rating_obj = maturity.get('rating', {})
        if isinstance(rating_obj, dict):
            rating = rating_obj.get('value', '')

    thumb = None
    # Old schema: boxArt / top10BoxArt as separate Falcor nodes (removed 2024+)
    box_art = val.get('boxArt')
    if isinstance(box_art, dict):
        thumb = box_art.get('url')
    if not thumb:
        top10 = val.get('top10BoxArt')
        if isinstance(top10, dict):
            thumb = top10.get('url')
    # New schema: artwork embedded in itemSummary.value.assets (role-keyed dict)
    if not thumb:
        assets = val.get('assets')
        if isinstance(assets, dict):
            for role in ('background', 'logo', 'poster'):
                a = assets.get(role)
                if isinstance(a, dict) and a.get('url'):
                    thumb = a['url']
                    break
        elif isinstance(assets, list):
            for a in assets:
                if isinstance(a, dict) and a.get('url'):
                    thumb = a['url']
                    break

    synopsis = _synopsis_from_item(val)
    is_original = val.get('isOriginal', False)

    item = {
        'video_id': int(video_id),
        'title': title,
        'type': video_type,
        'year': int(year) if year else None,
        'rating': rating,
        'thumb': thumb,
    }
    if synopsis:
        item['synopsis'] = synopsis
    if seasons_label:
        item['seasons_label'] = seasons_label
    if season_count:
        item['season_count'] = int(season_count)
    if runtime:
        item['runtime_sec'] = int(runtime)
    if is_original:
        item['netflix_original'] = True
    return item


def _parse_episode_from_video_node(vid_id: int, node: dict) -> dict | None:
    """Parse a videos.ID node that represents an episode."""
    summary = node.get('summary', {})
    if isinstance(summary, dict) and summary.get('$type') == 'atom':
        summary = summary.get('value', {})
    if not isinstance(summary, dict):
        return None
    if summary.get('type') != 'episode':
        return None

    title_node = node.get('title')
    title = ''
    if isinstance(title_node, dict) and title_node.get('$type') == 'atom':
        title = title_node.get('value', '')
    elif isinstance(title_node, str):
        title = title_node

    runtime = node.get('runtime')
    if isinstance(runtime, dict) and runtime.get('$type') == 'atom':
        runtime = runtime.get('value')

    bookmark = node.get('bookmarkPosition')
    if isinstance(bookmark, dict) and bookmark.get('$type') == 'atom':
        bookmark = bookmark.get('value')

    return {
        'video_id': int(vid_id),
        'title': title or f'Episode {summary.get("episode", "?")}',
        'episode': summary.get('episode'),
        'season': summary.get('season'),
        'runtime_sec': int(runtime) if runtime else None,
        'bookmark_sec': int(bookmark) if bookmark else None,
        'is_playable': summary.get('isPlayable', True),
    }


def parse_falcor_graph(graph: dict, acc) -> None:
    """
    Parse a Falcor jsonGraph and update the accumulator in-place.
    Handles both browse (lists + locos) and title-page (videos) structures.
    """
    lists_node = graph.get('lists', {})
    locos_node = graph.get('locos', {})
    videos_node = graph.get('videos', {})

    # --- Row / shelf structure ---
    if lists_node:
        # Determine shelf order from locos refs
        ordered_ids = []
        for loco_val in locos_node.values():
            if not isinstance(loco_val, dict):
                continue
            entries = []
            for k, v in loco_val.items():
                try:
                    idx = int(k)
                except (ValueError, TypeError):
                    continue
                if isinstance(v, dict) and v.get('$type') == 'ref':
                    ref = v.get('value', [])
                    if len(ref) == 2 and ref[0] == 'lists':
                        entries.append((idx, ref[1]))
            entries.sort(key=lambda x: x[0])
            ordered_ids.extend(lid for _, lid in entries)

        seen_ids: set = set()
        unique_ids = []
        for lid in (ordered_ids or list(lists_node.keys())):
            if lid not in seen_ids:
                seen_ids.add(lid)
                unique_ids.append(lid)

        for list_id in unique_ids:
            list_data = lists_node.get(list_id)
            if not isinstance(list_data, dict):
                continue

            label = ''
            cs = list_data.get('componentSummary', {})
            if isinstance(cs, dict):
                cs_val = cs.get('value', {})
                if isinstance(cs_val, dict):
                    label = cs_val.get('displayName', '')

            slots = []
            for k, v in list_data.items():
                try:
                    slot_idx = int(k)
                except (ValueError, TypeError):
                    continue
                if not isinstance(v, dict):
                    continue
                item_summary = v.get('itemSummary', {})
                if not (isinstance(item_summary, dict) and item_summary.get('$type') == 'atom'):
                    continue
                val = item_summary.get('value', {})
                if not isinstance(val, dict):
                    continue
                item = _parse_item_summary(val)
                if item:
                    slots.append((slot_idx, item))
                    acc.video_index[item['video_id']] = item

            if not slots:
                continue
            slots.sort(key=lambda x: x[0])
            items = [item for _, item in slots]

            existing = next((r for r in acc.rows if r['label'] == label and label), None)
            if existing:
                existing_ids = {i['video_id'] for i in existing['items']}
                existing['items'].extend(i for i in items if i['video_id'] not in existing_ids)
            else:
                acc.rows.append({'label': label or list_id[:40], 'items': items})

    # --- Video-level nodes (episodes, individual titles) ---
    for vid_id_str, node in videos_node.items():
        if not isinstance(node, dict):
            continue
        try:
            vid_id = int(vid_id_str)
        except (ValueError, TypeError):
            continue
        ep = _parse_episode_from_video_node(vid_id, node)
        if ep:
            acc.episodes[vid_id] = ep


# ---------------------------------------------------------------------------
# Accumulator
# ---------------------------------------------------------------------------

class CatalogAccumulator:
    def __init__(self, verbose=False):
        self.rows = []
        self.video_index: dict = {}
        self.episodes: dict = {}
        self.api_paths: list = []
        self.api_requests: list = []  # captured Netflix-originated pathEvaluator requests
        self.verbose = verbose
        self._seen_urls: set = set()
        self.graphql_requests: dict = {}  # op_name -> full payload (id, version, variables)

    def handle_request(self, request):
        """Capture Netflix's own pathEvaluator requests so we can replicate their headers,
        and harvest live GraphQL persisted-query ids so cold calls track Netflix's rotation."""
        url = request.url
        if 'web.prod.cloud.netflix.com/graphql' in url:
            try:
                payload = json.loads(request.post_data or '')
                op_name = payload.get('operationName')
                pq = (payload.get('extensions') or {}).get('persistedQuery') or {}
                if op_name and pq.get('id'):
                    variables = payload.get('variables') or {}
                    _save_graphql_op(op_name, pq['id'],
                                     pq.get('version', GRAPHQL_PERSISTED_VERSION),
                                     variables)
                    self.graphql_requests[op_name] = {
                        'id': pq['id'],
                        'version': pq.get('version', GRAPHQL_PERSISTED_VERSION),
                        'variables': variables,
                    }
            except Exception:
                pass
            return
        if 'pathEvaluator' not in url:
            return
        try:
            hdrs = dict(request.headers)
            self.api_requests.append({
                'url': request.url,
                'headers': hdrs,
                'body': (request.post_data or '')[:500],
            })
            esn = hdrs.get('x-netflix.esn', '')
            if esn and esn.startswith('NF'):
                _save_esn_to_session(esn)
        except Exception:
            pass

    def handle_response(self, response):
        url = response.url
        if 'pathEvaluator' not in url and 'memberapi' not in url:
            return
        if 'json' not in response.headers.get('content-type', ''):
            return
        try:
            data = response.json()
        except Exception:
            return

        from urllib.parse import urlparse
        path = urlparse(url).path
        if url not in self._seen_urls:
            self._seen_urls.add(url)
            self.api_paths.append(path)
            if self.verbose:
                print(f'[api] {path}', file=sys.stderr)

        graph = data.get('jsonGraph', {})
        if graph:
            parse_falcor_graph(graph, self)
            if self.verbose:
                print(f'  rows={len(self.rows)} videos={len(self.video_index)} '
                      f'episodes={len(self.episodes)}', file=sys.stderr)


# ---------------------------------------------------------------------------
# DOM helpers
# ---------------------------------------------------------------------------

def _extract_video_id(url: str) -> int | None:
    m = re.search(r'/(?:watch|title)/(\d+)', url or '')
    return int(m.group(1)) if m else None


def _dom_items(links) -> list:
    items, seen = [], set()
    for link in links:
        vid_id = _extract_video_id(link.get_attribute('href') or '')
        if not vid_id or vid_id in seen:
            continue
        seen.add(vid_id)
        title = (link.get_attribute('aria-label') or
                 link.get_attribute('data-title') or '').strip()
        img = link.query_selector('img')
        thumb = img.get_attribute('src') if img else None
        items.append({'video_id': vid_id, 'title': title, 'type': 'unknown', 'thumb': thumb})
    return items


def dom_scrape_rows(page) -> list:
    for sel in ('.lolomoRow', '[data-list-context]', 'div[class*="lolomo"]'):
        row_els = page.query_selector_all(sel)
        if not row_els:
            continue
        rows = []
        for el in row_els:
            label_el = (el.query_selector('[class*="rowTitle"]') or
                        el.query_selector('h2') or el.query_selector('h3'))
            label = label_el.inner_text().strip() if label_el else 'Row'
            items = _dom_items(el.query_selector_all('a[href*="/watch/"], a[href*="/title/"]'))
            if items:
                rows.append({'label': label, 'items': items})
        return rows
    items = _dom_items(page.query_selector_all('a[href*="/watch/"], a[href*="/title/"]'))
    return [{'label': 'Browse', 'items': items}] if items else []


def dom_scrape_synopsis(page) -> str:
    """Scrape synopsis text from a Netflix title page."""
    selectors = [
        '.title-info-synopsis',
        '[data-uia="synopsis"]',
        'p[class*="synopsis"]',
        'div[class*="synopsis"]',
        '.previewModal--metaData-synopsis',
    ]
    for sel in selectors:
        el = page.query_selector(sel)
        if el:
            text = el.inner_text().strip()
            if text:
                return text
    return ''


def dom_scrape_episodes(page) -> list:
    """Scrape episode rows from a show page episode list (DOM fallback)."""
    episodes = []
    seen = set()
    ep_links = page.query_selector_all('a[href*="/watch/"]')
    for link in ep_links:
        vid_id = _extract_video_id(link.get_attribute('href') or '')
        if not vid_id or vid_id in seen:
            continue
        seen.add(vid_id)
        # Try to find episode title and number from nearby elements
        parent = link.evaluate_handle('el => el.closest("[class*=episode]") || el.parentElement')
        title = ''
        ep_num = None
        if parent:
            title_el = page.query_selector(f'a[href*="/watch/{vid_id}"] [class*="title"]')
            if title_el:
                title = title_el.inner_text().strip()
        episodes.append({'video_id': vid_id, 'title': title, 'episode_number': ep_num})
    return episodes


# ---------------------------------------------------------------------------
# Browser helpers
# ---------------------------------------------------------------------------

def login(page, credentials: dict):
    print('[login] Signing out any existing session...', file=sys.stderr)
    page.goto('https://www.netflix.com/signout', wait_until='domcontentloaded')
    try:
        # Confirm sign-out if a confirmation button appears
        page.wait_for_selector('button[data-uia="signout-submit-btn"], a[href*="/signout"]',
                               timeout=4000)
        page.click('button[data-uia="signout-submit-btn"]')
    except PlaywrightTimeoutError:
        pass

    print('[login] Opening Netflix login...', file=sys.stderr)
    page.goto('https://www.netflix.com/login', wait_until='domcontentloaded')

    # Try automated fill; fall back to manual if the page structure has changed
    try:
        email_sel = 'input[name="userLoginId"], input[type="email"], input[name="email"]'
        page.wait_for_selector(email_sel, timeout=10000)
        page.fill(email_sel, credentials['username'])
        page.fill('input[name="password"], input[type="password"]', credentials['password'])
        page.click('button[data-uia="login-submit-button"], button[type="submit"]')
        print('[login] Credentials submitted automatically', file=sys.stderr)
    except PlaywrightTimeoutError:
        print('[login] Auto-fill failed — please log in manually in the browser window.', file=sys.stderr)

    print('[login] Waiting for browse page (log in manually if needed, up to 5 min)...', file=sys.stderr)
    # Wait until we reach a profile-picker or browse page
    page.wait_for_url(re.compile(r'netflix\.com/(browse|Kids|ManageProfiles|SwitchProfile)'),
                      timeout=300000)
    # If we're at ManageProfiles or the profile-picker interstitial, keep waiting
    # until a profile is selected and we land on /browse or /Kids.
    if any(x in page.url for x in ('ManageProfiles', 'SwitchProfile', 'profiles')):
        print('[login] Profile selection needed — please select a profile in the browser...',
              file=sys.stderr)
        page.wait_for_url(re.compile(r'netflix\.com/(browse|Kids)'), timeout=300000)
    print(f'[login] Done — url={page.url}', file=sys.stderr)


def ensure_browse(page):
    if not any(x in page.url for x in ('netflix.com/browse', 'netflix.com/Kids')):
        page.goto('https://www.netflix.com/browse', wait_until='domcontentloaded')


def wait_for_content(page, timeout=12000):
    try:
        page.wait_for_selector('a[href*="/watch/"], a[href*="/title/"]', timeout=timeout)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state('networkidle', timeout=8000)
    except PlaywrightTimeoutError:
        pass


def scroll_for_more(page, steps: int):
    for _ in range(steps):
        page.evaluate('window.scrollBy(0, window.innerHeight * 2)')
        time.sleep(0.8)
    try:
        page.wait_for_load_state('networkidle', timeout=5000)
    except PlaywrightTimeoutError:
        pass


def enrich_rows(rows: list, acc: CatalogAccumulator) -> list:
    """Supplement DOM-scraped items with API-sourced metadata."""
    for row in rows:
        for item in row['items']:
            vid_id = item.get('video_id')
            if vid_id and vid_id in acc.video_index:
                for k, v in acc.video_index[vid_id].items():
                    if v is not None and not item.get(k):
                        item[k] = v
    return rows


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_home(page, acc: CatalogAccumulator, args, ctx=None, auth_url: str = '',
             api_base_url: str = '', browse_page=None):
    # Fast path: Falcor 'loco' API — no page nav, bypasses headless detection.
    if ctx:
        rows = _home_via_falcor(ctx, auth_url=auth_url, api_base_url=api_base_url,
                                browse_page=browse_page)
        if rows:
            return {
                'page': 'home',
                'rows': rows,
                'row_count': len(rows),
                'total_items': sum(len(r['items']) for r in rows),
            }

    # Slow path: browser page navigation (needed for genre/search/detail)
    ensure_browse(page)
    print(f'[home] browser url={page.url}', file=sys.stderr, flush=True)
    _select_profile_if_needed(page)
    wait_for_content(page)
    if not args.no_scroll:
        scroll_for_more(page, args.scroll_steps)

    rows = acc.rows
    if not rows and ctx:
        rows = _home_via_graphql(ctx, acc.graphql_requests)
    if not rows:
        rows = enrich_rows(dom_scrape_rows(page), acc)

    print(f'[home] acc.rows={len(acc.rows)} graphql_reqs={len(acc.graphql_requests)} final_rows={len(rows)}',
          file=sys.stderr, flush=True)
    return {
        'page': 'home',
        'rows': rows,
        'row_count': len(rows),
        'total_items': sum(len(r['items']) for r in rows),
    }


def cmd_genre(page, acc: CatalogAccumulator, args):
    page.goto(f'https://www.netflix.com/browse/genre/{args.genre_id}',
              wait_until='domcontentloaded')
    wait_for_content(page)
    if not args.no_scroll:
        scroll_for_more(page, args.scroll_steps)
    rows = acc.rows or enrich_rows(dom_scrape_rows(page), acc)
    return {
        'page': 'genre',
        'genre_id': args.genre_id,
        'rows': rows,
        'row_count': len(rows),
        'total_items': sum(len(r['items']) for r in rows),
    }


def cmd_genres(_page, _acc, _args):
    return {'genres': [{'label': name, 'genre_id': gid} for name, gid in sorted(GENRES.items())]}


def cmd_search(page, acc: CatalogAccumulator, args):
    page.goto(f'https://www.netflix.com/search?q={args.query}', wait_until='domcontentloaded')
    wait_for_content(page)
    time.sleep(2)
    seen, items = set(), []
    for source in (acc.video_index.values(),
                   _dom_items(page.query_selector_all('a[href*="/watch/"], a[href*="/title/"]'))):
        for item in source:
            vid_id = item.get('video_id')
            if vid_id and vid_id not in seen:
                seen.add(vid_id)
                items.append(item)
    return {'page': 'search', 'query': args.query, 'items': items, 'count': len(items)}


def _extract_falcor_cache(page, video_id: int) -> dict:
    """Extract rich metadata for a video from window.netflix.falcorCache."""
    return page.evaluate("""(vid) => {
        const cache = window.netflix && window.netflix.falcorCache;
        if (!cache) return {};
        const node = (cache.videos || {})[String(vid)];
        if (!node) return {};

        function atomVal(key) {
            const v = node[key];
            if (!v) return null;
            return (v.$type === 'atom') ? v.value : (typeof v === 'object' ? null : v);
        }

        const jaw = node.jawSummary && node.jawSummary.value ? node.jawSummary.value : {};
        const summary = atomVal('summary') || {};

        function listVals(key) {
            const obj = jaw[key] || {};
            return Object.values(obj)
                .filter(v => v && v.value && typeof v.value === 'string')
                .map(v => v.value);
        }

        // Extract season video IDs from titleGroups (skipping slot 0 = show itself)
        const tg = node.titleGroups || {};
        const seasonIds = [];
        for (const [k, v] of Object.entries(tg)) {
            if (isNaN(parseInt(k))) continue;
            if (parseInt(k) === 0) continue;  // slot 0 = show itself
            if (v && v.$type === 'ref' && v.value) seasonIds.push(v.value[1]);
        }

        const maturity = jaw.maturity || {};
        const rating = maturity.rating ? (maturity.rating.value || '') :
                       (atomVal('maturityRating') || '');

        // Box arts
        const boxarts = node.boxarts || {};
        let thumb = null;
        for (const [size, art] of Object.entries(boxarts)) {
            if (art && art.url) { thumb = art.url; break; }
        }

        // Extract episodes embedded in SSR falcorCache.
        // Netflix title pages do NOT call pathEvaluator for episodes; episode
        // data is embedded in the SSR falcorCache under videos.SHOW_ID.episodes
        // or under season video nodes.
        function extractEpsFromNode(vidNode) {
            const eps = [];
            const epsMap = vidNode.episodes || {};
            for (const [k, ref] of Object.entries(epsMap)) {
                if (isNaN(parseInt(k))) continue;
                if (!ref || ref.$type !== 'ref' || !Array.isArray(ref.value)) continue;
                const epId = ref.value[1];
                if (!epId) continue;
                const epNode = (cache.videos || {})[String(epId)];
                if (!epNode) continue;
                const s = epNode.summary;
                const epSummary = (s && s.$type === 'atom' && s.value) ? s.value
                                : (s && typeof s === 'object' ? s : {});
                if (epSummary.episode && epSummary.season) {
                    eps.push({
                        video_id: parseInt(epId),
                        title:    epSummary.title || '',
                        episode:  epSummary.episode,
                        season:   epSummary.season,
                        runtime:  epSummary.runtime || null,
                    });
                }
            }
            return eps;
        }

        // Try episodes directly on show node, then via titleGroups season nodes
        let cachedEps = extractEpsFromNode(node);
        if (!cachedEps.length && seasonIds.length) {
            for (const sid of seasonIds) {
                const sNode = (cache.videos || {})[String(sid)];
                if (sNode) cachedEps = cachedEps.concat(extractEpsFromNode(sNode));
            }
        }

        return {
            title:          atomVal('title') || jaw.title || '',
            type:           (summary.type || jaw.type || 'unknown').toLowerCase(),
            synopsis:       atomVal('synopsis') || jaw.synopsis || (jaw.contextualSynopsis && jaw.contextualSynopsis.text) || '',
            year:           atomVal('releaseYear') || jaw.releaseYear || null,
            season_count:   atomVal('seasonCount') || jaw.seasonCount || null,
            seasons_label:  atomVal('numSeasonsLabel') || jaw.numSeasonsLabel || null,
            rating:         typeof rating === 'string' ? rating : (rating.value || ''),
            thumb:          thumb,
            cast:           listVals('cast').slice(0, 10),
            genres:         listVals('genres').slice(0, 8),
            creators:       listVals('creators').slice(0, 5),
            related_ids:    seasonIds.map(Number).filter(Boolean),
            current_ep_id:  (node.current && node.current.value) ? parseInt(node.current.value[1]) : null,
            cached_episodes: cachedEps,
        };
    }""", video_id)


def cmd_detail(page, acc: CatalogAccumulator, args):
    vid_id = int(args.video_id)
    page.goto(f'https://www.netflix.com/title/{vid_id}', wait_until='domcontentloaded')
    wait_for_content(page)
    time.sleep(2)

    # Pull from falcorCache first — has synopsis, cast, genres, creators
    cache_data = _extract_falcor_cache(page, vid_id)

    # Merge: cache_data wins over API-intercepted index
    item = dict(acc.video_index.get(vid_id, {'video_id': vid_id}))
    for k, v in cache_data.items():
        if v not in (None, '', [], {}):
            item[k] = v
    item['video_id'] = vid_id

    # DOM fallbacks for anything still missing
    if not item.get('synopsis'):
        item['synopsis'] = dom_scrape_synopsis(page)

    return item


_SCRAPE_EPISODES_JS = """() => {
    // Try episode-specific selector first, then fall back to all titleCard containers.
    let items = document.querySelectorAll(
        '[data-uia="titleCard--container"][class*="episode-item"]'
    );
    if (items.length === 0) {
        items = document.querySelectorAll('[data-uia="titleCard--container"]');
    }
    const eps = [];
    for (const item of items) {
        const title = (item.querySelector('.titleCard-title_text') || {}).textContent?.trim()
                      || item.getAttribute('aria-label') || '';
        const epNum = parseInt((item.querySelector('.titleCard-title_index') || {}).textContent) || null;

        const imgPtrack = item.querySelector(
            '.titleCard-imageWrapper .ptrack-content[data-ui-tracking-context]'
        );
        let videoId = null;
        if (imgPtrack) {
            try {
                const ctx = JSON.parse(decodeURIComponent(
                    imgPtrack.getAttribute('data-ui-tracking-context')
                ));
                videoId = ctx.video_id || null;
            } catch(e) {}
        }

        const durEl = item.querySelector('.duration');
        const durationText = durEl ? durEl.textContent.trim() : '';

        const synEl = item.querySelector('.titleCard-synopsis .ptrack-content');
        const synopsis = synEl ? synEl.textContent.trim() : '';

        if (videoId && title) {
            eps.push({ video_id: videoId, episode: epNum, title, duration_text: durationText, synopsis });
        }
    }
    return eps;
}"""

def _scrape_season_episodes(page) -> list:
    return page.evaluate(_SCRAPE_EPISODES_JS)


def _get_auth_url(page) -> str:
    """Extract Netflix's authURL from the current page JS context."""
    try:
        return page.evaluate("""() => {
            var n = window.netflix;
            if (!n) return '';
            if (n.contextData && n.contextData.authURL) return n.contextData.authURL;
            try {
                var m = n.reactContext && n.reactContext.models;
                if (m && m.userInfo && m.userInfo.data && m.userInfo.data.authURL)
                    return m.userInfo.data.authURL;
                if (m && m.shakti && m.shakti.data && m.shakti.data.authURL)
                    return m.shakti.data.authURL;
            } catch(e) {}
            return '';
        }""")
    except Exception:
        return ''


def _get_api_base_url(page) -> str:
    """Extract the memberapi base URL from reactContext (e.g. https://www.netflix.com/nq/website/memberapi/v-XXXX).
    Netflix rotates this path — hardcoding memberapi/release causes 404s when it changes."""
    try:
        result = page.evaluate("""() => {
            try {
                var m = window.netflix && window.netflix.reactContext && window.netflix.reactContext.models;
                if (!m) return '';
                var svc = m.services && m.services.data && m.services.data.memberapi;
                if (svc && svc.protocol && svc.hostname && svc.path && svc.path[0])
                    return svc.protocol + '://' + svc.hostname + svc.path[0];
                // Fallback: playerModel apiUrl path
                var cfg = m.playerModel && m.playerModel.data && m.playerModel.data.config;
                var u = cfg && cfg.ui && cfg.ui.initParams && cfg.ui.initParams.apiUrl;
                if (u) return u;
            } catch(e) {}
            return '';
        }""")
        return result or ''
    except Exception:
        return ''


_FALCOR_API_BASE_URL = 'https://www.netflix.com/nq/website/memberapi/release'


def _falcor_request_via_page_fetch(page, paths: list,
                                   auth_url: str = '',
                                   api_base_url: str = '') -> dict:
    """Make a Falcor pathEvaluator request using page.evaluate(fetch(...)).
    Runs inside Chromium's renderer process so the request has the same TLS
    fingerprint / headers as Netflix's own JS — useful when ctx.request gets
    a different fingerprint and Netflix gates the response."""
    from urllib.parse import quote as _quote
    parts = [
        'path=' + _quote(json.dumps(p, separators=(',', ':')), safe='')
        for p in paths
    ]
    if auth_url:
        parts.append('authURL=' + _quote(auth_url, safe=''))
    body = '&'.join(parts)
    qs = ('webp=true&drmSystem=widevine&falcor_server=0.1.0'
          '&withSize=true&materialize=true'
          '&original_path=%2Fshakti%2Fmre%2FpathEvaluator')
    base = (api_base_url or _FALCOR_API_BASE_URL).rstrip('/')
    url = f'{base}/pathEvaluator?{qs}'
    try:
        result = page.evaluate("""async ([url, body]) => {
            const resp = await fetch(url, {
                method: 'POST',
                credentials: 'include',
                headers: {
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Accept': 'application/json, text/javascript, */*; q=0.01',
                },
                body: body,
            });
            if (!resp.ok) return {__status: resp.status};
            return await resp.json();
        }""", [url, body])
        if not isinstance(result, dict):
            return {}
        if '__status' in result:
            print(f'[falcor-fetch] pathEvaluator {result["__status"]}', file=sys.stderr)
            return {}
        return result.get('jsonGraph', {})
    except Exception as e:
        print(f'[falcor-fetch] failed: {e}', file=sys.stderr)
        return {}


def _falcor_request_via_context(ctx, paths: list,
                                referer: str = 'https://www.netflix.com/browse',
                                auth_url: str = '',
                                api_base_url: str = '') -> dict:
    """
    Make a Falcor pathEvaluator request using Playwright's APIRequestContext.

    Uses Chromium's network stack with all browser context cookies.
    Pass referer='https://www.netflix.com/title/{id}' when requesting
    episode data — Netflix gates some paths on the Referer.
    Pass auth_url (from _get_auth_url) for profile-level paths like 'loco'.
    Pass api_base_url (from _get_api_base_url) to use the dynamic memberapi URL
    instead of the hardcoded fallback — Netflix rotates this path.
    """
    from urllib.parse import quote as _quote
    parts = [
        'path=' + _quote(json.dumps(p, separators=(',', ':')), safe='')
        for p in paths
    ]
    if auth_url:
        parts.append('authURL=' + _quote(auth_url, safe=''))
    body = '&'.join(parts)
    qs = ('webp=true&drmSystem=widevine&falcor_server=0.1.0'
          '&withSize=true&materialize=true'
          '&original_path=%2Fshakti%2Fmre%2FpathEvaluator')
    base = (api_base_url or _FALCOR_API_BASE_URL).rstrip('/')
    url = f'{base}/pathEvaluator?{qs}'
    try:
        resp = ctx.request.post(
            url,
            headers={
                'Content-Type': 'application/x-www-form-urlencoded',
                'Accept': 'application/json, text/javascript, */*; q=0.01',
                'Origin': 'https://www.netflix.com',
                'Referer': referer,
            },
            data=body,
        )
        if not resp.ok:
            print(f'[falcor] pathEvaluator {resp.status} (referer={referer})', file=sys.stderr)
            return {}
        return resp.json().get('jsonGraph', {})
    except Exception as e:
        print(f'[falcor] request failed: {e}', file=sys.stderr)
        return {}


def _save_graphql_op(operation_name: str, op_id: str, version: int,
                     variables: dict = None):
    """Persist a GraphQL persisted-query id (and optional variables) harvested from the browser."""
    try:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        ops = {}
        if GRAPHQL_OPS_FILE.exists():
            ops = json.loads(GRAPHQL_OPS_FILE.read_text(encoding='utf-8'))
        existing = ops.get(operation_name, {})
        changed = existing.get('id') != op_id
        if variables and not existing.get('variables'):
            changed = True
        if changed:
            entry = {'id': op_id, 'version': version}
            if variables:
                entry['variables'] = variables
            ops[operation_name] = entry
            GRAPHQL_OPS_FILE.write_text(json.dumps(ops), encoding='utf-8')
            print(f'[graphql] harvested op id for {operation_name}: {op_id}',
                  file=sys.stderr)
    except Exception:
        pass


def _graphql_op(operation_name: str, seed_id: str,
                seed_version: int = GRAPHQL_PERSISTED_VERSION) -> tuple:
    """Return the freshest known (id, version) for an operation — a live-harvested
    id from GRAPHQL_OPS_FILE if present, else the hardcoded seed."""
    try:
        if GRAPHQL_OPS_FILE.exists():
            entry = json.loads(GRAPHQL_OPS_FILE.read_text(encoding='utf-8')).get(operation_name)
            if entry and entry.get('id'):
                return entry['id'], entry.get('version', seed_version)
    except Exception:
        pass
    return seed_id, seed_version


def _graphql_request_via_context(ctx, operation_name: str, variables: dict,
                                 op_id: str, version: int,
                                 referer: str = 'https://www.netflix.com/browse') -> dict:
    """Cold persisted-GraphQL POST via Playwright's APIRequestContext (browser cookies,
    no page navigation). Returns the `data` dict, or {} on any failure."""
    payload = {
        'operationName': operation_name,
        'variables': variables,
        'extensions': {'persistedQuery': {'id': op_id, 'version': version}},
    }
    try:
        resp = ctx.request.post(
            GRAPHQL_URL,
            headers={
                'Content-Type': 'application/json',
                'Accept': '*/*',
                'Origin': 'https://www.netflix.com',
                'Referer': referer,
                'x-netflix.nq.stack': 'prod',
            },
            data=json.dumps(payload, separators=(',', ':')),
        )
        if not resp.ok:
            print(f'[graphql] {operation_name} HTTP {resp.status}', file=sys.stderr)
            return {}
        body = resp.json()
        if body.get('errors'):
            print(f'[graphql] {operation_name} errors: '
                  f'{body["errors"][0].get("message")}', file=sys.stderr)
            return {}
        return body.get('data') or {}
    except Exception as e:
        print(f'[graphql] {operation_name} request failed: {e}', file=sys.stderr)
        return {}


def _parse_lolomo_graphql_data(data: dict) -> list:
    """Parse Netflix lolomo GraphQL response data into the standard rows format.
    Handles several known response shapes: lolomo.rows, lomos[], shelves[].
    Returns [] when no recognisable structure is found."""
    rows = []

    def _item_from_node(node: dict) -> dict | None:
        vid_id = node.get('videoId') or node.get('id')
        title = node.get('title') or node.get('name', '')
        if not vid_id or not title:
            return None
        vtype = (node.get('type') or node.get('contentType') or 'unknown').lower()
        year = node.get('releaseYear') or node.get('year')
        images = node.get('images') or node.get('artworkImageGroups') or {}
        thumb = None
        for img_group in (images.values() if isinstance(images, dict) else [images]):
            if isinstance(img_group, dict):
                thumb = img_group.get('url') or img_group.get('p1280x720')
                if thumb:
                    break
        return {
            'video_id': int(vid_id),
            'title': str(title),
            'type': vtype,
            'year': int(year) if year else None,
            'thumb': thumb,
        }

    def _items_from_edges(edges) -> list:
        items = []
        for edge in (edges or []):
            node = edge.get('node') or edge
            item = _item_from_node(node)
            if item:
                items.append(item)
        return items

    def _add_row(label, items):
        if items:
            rows.append({'label': label or 'More to Watch', 'items': items})

    # Shape 1: data.lolomo.rows[] or data.interstitialLolomo.rows[]
    for key in ('lolomo', 'interstitialLolomo', 'clcsInterstitialLolomo'):
        lolomo = data.get(key)
        if isinstance(lolomo, dict):
            for row in (lolomo.get('rows') or lolomo.get('shelves') or []):
                label = (row.get('label') or row.get('displayName') or
                         (row.get('componentSummary') or {}).get('displayName', ''))
                edges = (row.get('items') or {}).get('edges') or row.get('items') or []
                _add_row(label, _items_from_edges(edges))
            if rows:
                return rows

    # Shape 2: data.lomos[] (array of row objects)
    lomos = data.get('lomos') or data.get('shelves')
    if isinstance(lomos, list):
        for row in lomos:
            label = row.get('label') or row.get('displayName') or ''
            edges = (row.get('items') or {}).get('edges') or row.get('items') or []
            _add_row(label, _items_from_edges(edges))
        if rows:
            return rows

    # Shape 3: generic — scan top-level for any list with video items
    for v in data.values():
        if isinstance(v, list):
            items = [i for i in (_item_from_node(n) for n in v) if i]
            if items:
                rows.append({'label': 'Netflix', 'items': items})
                return rows

    return rows


def _home_via_falcor(ctx, auth_url: str = '', api_base_url: str = '',
                     browse_page=None) -> list:
    """Fetch home lolomo via direct Falcor 'loco' path — no page navigation needed,
    immune to headless detection. 'loco' is the session-level shorthand for the
    current user's home lolomo. Artwork arrives in itemSummary.value.assets.
    auth_url is required for profile-level paths; extract via _get_auth_url(browse_page).
    api_base_url is the dynamic memberapi base from _get_api_base_url(browse_page).
    browse_page: if provided, used as page.evaluate fetch fallback when ctx.request 404s."""
    # Step 1: get the loco ID (PR #1796 — direct range access on loco removed 07/2026).
    g1 = _falcor_request_via_context(ctx, [
        ["loco", "componentSummary"],
    ], auth_url=auth_url, api_base_url=api_base_url)
    if not g1:
        print('[home] falcor loco step1: empty graph', file=sys.stderr, flush=True)
        return []

    # loco is a $ref → ["locos", loco_id]; with materialize=true the graph has both
    # loco (possibly a ref atom) and locos (the resolved data).
    loco_id = None
    # Try: loco node has componentSummary with id inline (if ref was resolved)
    loco_node = g1.get("loco", {})
    if isinstance(loco_node, dict):
        # Could be a ref: {"$type":"ref","value":["locos","ID"]}
        if loco_node.get("$type") == "ref":
            ref_val = loco_node.get("value", [])
            if len(ref_val) >= 2:
                loco_id = str(ref_val[1])
        else:
            cs_atom = loco_node.get("componentSummary", {})
            cs_val = cs_atom.get("value", {}) if isinstance(cs_atom, dict) else {}
            loco_id = (cs_val.get("id") if isinstance(cs_val, dict) else None)
    # Fallback: pick the first key under locos (added by materialize)
    if not loco_id:
        locos_top = g1.get("locos", {})
        if isinstance(locos_top, dict):
            loco_id = next((k for k in locos_top if k != "$size"), None)
    if not loco_id:
        print(f'[home] falcor loco step1: no loco_id, keys={list(g1.keys())[:8]}, '
              f'loco={str(g1.get("loco","?"))[:120]}', file=sys.stderr, flush=True)
        return []
    print(f'[home] falcor loco_id={loco_id}', file=sys.stderr, flush=True)

    # Step 2: fetch rows via locos/loco_id (the stable indexed form).
    # 07/2026: items moved behind a "page"/0 level — the old direct
    # {row}/{item}/reference nesting now 404s the whole request (confirmed by
    # capturing the real browse page's own pathEvaluator traffic).
    _step2_paths = [
        ["locos", loco_id, {"from": 0, "to": 50}, "componentSummary"],
        ["locos", loco_id, {"from": 0, "to": 50}, "page", 0,
         {"from": 0, "to": 24}, "itemSummary"],
    ]
    graph = _falcor_request_via_context(ctx, _step2_paths,
                                        auth_url=auth_url, api_base_url=api_base_url)
    if not graph and browse_page:
        # ctx.request may get a different TLS fingerprint than browser-native fetch;
        # fall back to page.evaluate so the request looks like Netflix's own JS.
        print('[home] falcor locos step2: ctx.request failed, trying page fetch fallback',
              file=sys.stderr, flush=True)
        graph = _falcor_request_via_page_fetch(browse_page, _step2_paths,
                                               auth_url=auth_url, api_base_url=api_base_url)
    if not graph:
        print('[home] falcor locos step2: empty graph', file=sys.stderr, flush=True)
        return []

    # Graph shape (07/2026): locos[loco_id][row] is a ref to lists[list_id];
    # lists[list_id] has componentSummary plus items either directly under
    # numeric keys or behind page/"0"/{idx} refs into another lists node.
    locos_root = graph.get("locos", {})
    lists_root = graph.get("lists", {})
    loco_rows = locos_root.get(str(loco_id), {}) if isinstance(locos_root, dict) else {}
    if not loco_rows:
        print(f'[home] falcor locos step2: no rows for loco_id={loco_id}',
              file=sys.stderr, flush=True)
        return []

    def _deref_list(node):
        if isinstance(node, dict) and node.get("$type") == "ref":
            rv = node.get("value", [])
            if len(rv) >= 2 and rv[0] == "lists":
                return lists_root.get(str(rv[1]), {}), rv
        return (node if isinstance(node, dict) else {}), None

    rows = []
    for row_idx in range(51):
        row_node = loco_rows.get(str(row_idx))
        if row_node is None:
            break
        list_node, _ = _deref_list(row_node)
        if not list_node:
            continue

        cs = list_node.get("componentSummary", {})
        cs_val = cs.get("value", {}) if isinstance(cs, dict) else {}
        if not isinstance(cs_val, dict):
            cs_val = {}
        label = cs_val.get("displayName") or cs_val.get("name") or f"Row {row_idx}"

        page0 = list_node.get("page", {})
        page0 = page0.get("0", {}) if isinstance(page0, dict) else {}

        items = []
        for item_idx in range(25):
            node = list_node.get(str(item_idx))
            if node is None and isinstance(page0, dict):
                node = page0.get(str(item_idx))
            if isinstance(node, dict) and node.get("$type") == "ref":
                # page refs point at lists[page_list_id][item_idx]
                rp = node.get("value", [])
                if len(rp) >= 3 and rp[0] == "lists":
                    node = lists_root.get(str(rp[1]), {}).get(str(rp[2]))
                elif len(rp) == 2 and rp[0] == "lists":
                    node = lists_root.get(str(rp[1]))
                else:
                    node = None
            if not isinstance(node, dict):
                continue
            item_sum = node.get("itemSummary")
            val = item_sum.get("value") if isinstance(item_sum, dict) else None
            if isinstance(val, dict):
                parsed = _parse_item_summary(val)
                if parsed:
                    items.append(parsed)

        if items:
            rows.append({"label": label, "items": items})

    if rows:
        total = sum(len(r["items"]) for r in rows)
        print(f'[home] falcor locos: {len(rows)} rows, {total} items',
              file=sys.stderr, flush=True)
    else:
        print('[home] falcor locos: graph present but no parseable rows',
              file=sys.stderr, flush=True)
    return rows


def _home_via_graphql(ctx, captured: dict | None = None) -> list:
    """Try to fetch home lolomo rows via direct GraphQL API calls.
    First tries the real 'Lolomo' op (harvested from non-headless login).
    Falls back to 'CLCSInterstitialLolomo' (always harvested by headless sessions).
    Returns [] when nothing works (caller should fall back to DOM scraping)."""
    ops_data = {}
    try:
        if GRAPHQL_OPS_FILE.exists():
            ops_data = json.loads(GRAPHQL_OPS_FILE.read_text(encoding='utf-8'))
    except Exception:
        pass

    candidates = ['Lolomo']
    for op_name in candidates + ['CLCSInterstitialLolomo']:
        # Prefer live-captured payload (has real variables) over saved file
        entry = (captured or {}).get(op_name) or ops_data.get(op_name)
        if not entry or not entry.get('id'):
            continue
        op_id = entry['id']
        version = entry.get('version', GRAPHQL_PERSISTED_VERSION)
        variables = entry.get('variables') or {}
        data = _graphql_request_via_context(ctx, op_name, variables, op_id, version)
        if not data:
            continue
        rows = _parse_lolomo_graphql_data(data)
        if rows:
            total = sum(len(r['items']) for r in rows)
            print(f'[home] graphql {op_name}: {len(rows)} rows, {total} items',
                  file=sys.stderr, flush=True)
            return rows
        # Log structure to help refine the parser
        sub = data.get(list(data.keys())[0]) if data else {}
        sub_keys = list(sub.keys())[:10] if isinstance(sub, dict) else type(sub).__name__
        print(f'[home] graphql {op_name}: unknown response shape, '
              f'top_keys={list(data.keys())[:8]} sub_keys={sub_keys}',
              file=sys.stderr, flush=True)

    return []


def _graphql_episode_node_to_ep(node: dict, season_number) -> dict | None:
    """Map a GraphQL episode node to the same episode dict shape the Falcor
    parser produces (see _parse_episode_from_video_node)."""
    vid = node.get('videoId')
    if not vid:
        return None
    runtime = node.get('runtimeSec') or node.get('displayRuntimeSec')
    bookmark = (node.get('bookmark') or {}).get('offset')
    synopsis = (node.get('contextualSynopsis') or {}).get('text') or ''
    return {
        'video_id': int(vid),
        'title': node.get('title') or f'Episode {node.get("number", "?")}',
        'episode': node.get('number'),
        'season': season_number,
        'runtime_sec': int(runtime) if runtime else None,
        'bookmark_sec': int(bookmark) if bookmark else None,
        'is_playable': bool(node.get('isPlayable', True)),
        'synopsis': synopsis,
    }


def _season_ids_via_graphql(ctx, show_id: int) -> list:
    """Resolve a show's season video IDs via the GraphQL seasons query. Needed for
    single-season shows, which carry no titleGroups season refs. Returns [] on failure."""
    op_id, version = _graphql_op('PreviewModalEpisodeSelector', GRAPHQL_OP_SEASONS_SEED)
    data = _graphql_request_via_context(
        ctx, 'PreviewModalEpisodeSelector',
        {'showId': int(show_id), 'seasonCount': 50},
        op_id, version,
        referer=f'https://www.netflix.com/title/{show_id}')
    try:
        edges = data['videos'][0]['seasons']['edges']
    except (KeyError, IndexError, TypeError):
        return []
    ids = []
    for edge in edges:
        sid = (edge.get('node') or edge).get('videoId')
        if sid:
            try:
                ids.append(int(sid))
            except (TypeError, ValueError):
                pass
    return ids


def _episodes_via_graphql(ctx, season_ids: list, show_id: int, show_title: str) -> dict | None:
    """Fetch all episodes for a show via the GraphQL episode selector, one cold call
    per season id. Returns the assembled result dict, or None so the caller falls back
    to the legacy paths (any missing/short data → None, never partial)."""
    # Single-season shows have no titleGroups season refs — resolve the season id(s)
    # straight from GraphQL so the fast path still applies to them.
    if not season_ids:
        season_ids = _season_ids_via_graphql(ctx, show_id)
    if not season_ids:
        return None
    op_id, version = _graphql_op('PreviewModalEpisodeSelectorSeasonEpisodes',
                                 GRAPHQL_OP_EPISODES_SEED)
    eps_by_season: dict = {}
    for sid in season_ids:
        data = _graphql_request_via_context(
            ctx, 'PreviewModalEpisodeSelectorSeasonEpisodes',
            {'seasonId': int(sid), 'count': EPISODE_FETCH_COUNT,
             'opaqueImageFormat': 'JPG', 'artworkContext': {}},
            op_id, version,
            referer=f'https://www.netflix.com/title/{show_id}')
        try:
            season_data = data['videos'][0]
        except (KeyError, IndexError, TypeError):
            return None  # unexpected shape → fall back rather than return partial
        season_number = season_data.get('number')
        if season_number is None:
            return None
        edges = (season_data.get('episodes') or {}).get('edges') or []
        for edge in edges:
            ep = _graphql_episode_node_to_ep(edge.get('node') or edge, season_number)
            if ep and ep.get('season'):
                eps_by_season.setdefault(ep['season'], []).append(ep)
    if not eps_by_season:
        return None
    seasons = [
        {'season': s,
         'episodes': sorted(eps_by_season[s], key=lambda e: e.get('episode') or 0)}
        for s in sorted(eps_by_season)
    ]
    return {
        'show_id': show_id, 'title': show_title, 'season_count': len(seasons),
        'seasons': seasons,
        'total_episodes': sum(len(s['episodes']) for s in seasons),
    }


def _episodes_via_falcor(ctx, _browse_page, show_id: int) -> dict | None:
    """
    Attempt to fetch episode data via direct Falcor API calls without page navigation.

    Step 1: Get season IDs via ctx.request.post (~2s, always works).
    Step 2: Try episode paths via ctx.request.post — returns HTTP 404 for
            season-level video IDs unless a fresh title page has been loaded
            (something in Netflix's session state gates this endpoint).

    Returns None when the fast path fails so the caller falls back to
    cmd_episodes (full title-page load, ~28-35s, always correct).

    IMPORTANT: We deliberately do NOT navigate any page to the title URL here.
    Doing so primes the shared HTTP cache, causing cmd_episodes's req_page to
    also load from cache in ~1s. With a fast cached load Netflix's JS doesn't
    fully initialise, falcorCache isn't populated, and cmd_episodes falls to
    the DOM fallback which returns only Season 1 instead of all seasons.
    """
    import time as _time
    t0 = _time.monotonic()

    # Step 1: title + season IDs via Playwright APIRequestContext (~2s)
    meta = _falcor_request_via_context(ctx, [
        ['videos', show_id, ['title']],
        ['videos', show_id, 'titleGroups', {'from': 0, 'to': 20}],
    ])
    if not meta:
        return None

    vid_node = meta.get('videos', {}).get(str(show_id), {})
    t = vid_node.get('title', {})
    show_title = (t.get('value') if isinstance(t, dict) else t) or ''

    tg = vid_node.get('titleGroups', {})
    season_ids = []
    for k in sorted((k for k in tg if str(k).isdigit()), key=int):
        if int(k) == 0:
            continue  # slot 0 = show itself
        v = tg[k]
        if isinstance(v, dict) and v.get('$type') == 'ref':
            ref = v.get('value', [])
            if len(ref) == 2 and ref[0] == 'videos':
                try:
                    season_ids.append(int(ref[1]))
                except (TypeError, ValueError):
                    pass

    # season_ids contains only REAL titleGroups refs (not [show_id] fallback).
    # These are passed as a hint to cmd_episodes so it can use them even when
    # falcorCache is empty.  For the direct Falcor episode call, try season IDs
    # if we have them, otherwise try show_id directly.
    ep_paths_to_try = (
        [['videos', sid, 'episodes', {'from': 0, 'to': 49},
          ['summary', 'title', 'runtime', 'bookmarkPosition']]
         for sid in season_ids]
        if season_ids else
        [['videos', show_id, 'episodes', {'from': 0, 'to': 49},
          ['summary', 'title', 'runtime', 'bookmarkPosition']]]
    )

    # Step 2 (primary): GraphQL episode selector.  Cold-callable with no page
    # navigation, and it's the endpoint Netflix is migrating episode data onto —
    # the legacy memberapi episode pathEvaluator below now 404s for season-level
    # video IDs unless a title page was freshly loaded (that's the ~30s slow path
    # this whole fast-path exists to avoid).
    gql = _episodes_via_graphql(ctx, season_ids, show_id, show_title)
    if gql:
        print(f'[graphql] episodes fast path OK in {_time.monotonic()-t0:.1f}s '
              f'({gql["season_count"]} seasons, {gql["total_episodes"]} eps)',
              file=sys.stderr, flush=True)
        return gql, []

    # Step 2 (secondary/legacy): try memberapi episode paths directly — works only
    # when Netflix's session has been refreshed by a recent title page load.
    # Returns 404 otherwise, in which case we fall through to the full page load.
    title_url = f'https://www.netflix.com/title/{show_id}'
    ep_graph = _falcor_request_via_context(ctx, ep_paths_to_try, referer=title_url)
    if ep_graph:
        tmp = CatalogAccumulator()
        parse_falcor_graph(ep_graph, tmp)
        eps_by_season: dict = {}
        for ep in tmp.episodes.values():
            s = ep.get('season')
            if s:
                eps_by_season.setdefault(s, []).append(ep)
        if eps_by_season:
            seasons = [
                {'season': s,
                 'episodes': sorted(eps_by_season[s], key=lambda e: e.get('episode') or 0)}
                for s in sorted(eps_by_season)
            ]
            print(f'[falcor] fast path OK in {_time.monotonic()-t0:.1f}s '
                  f'({len(seasons)} seasons)', file=sys.stderr, flush=True)
            return {
                'show_id': show_id, 'title': show_title, 'season_count': len(seasons),
                'seasons': seasons,
                'total_episodes': sum(len(s['episodes']) for s in seasons),
            }, []

    # Fast path failed.  Return only the real titleGroups season IDs (not [show_id])
    # so cmd_episodes can use them when falcorCache is empty.
    # Do NOT navigate any browser page here (see docstring).
    print(f'[falcor] fast path failed in {_time.monotonic()-t0:.1f}s — '
          f'falling back to full page load (real_season_ids={season_ids})',
          file=sys.stderr, flush=True)
    return None, season_ids


def _falcor_fetch_in_browser(page, paths: list, _label: str = '') -> dict:
    """
    POST to Netflix's pathEvaluator from within the browser context.
    Using page.evaluate() means the browser's own session cookies and headers
    are sent automatically — no need to manage auth state separately.
    """
    result = page.evaluate(
        """async (paths) => {
            const body = paths
                .map(p => 'path=' + encodeURIComponent(JSON.stringify(p)))
                .join('&');
            const qs = 'webp=true&drmSystem=widevine&falcor_server=0.1.0'
                     + '&withSize=true&materialize=true'
                     + '&original_path=%2Fshakti%2Fmre%2FpathEvaluator';
            try {
                const resp = await fetch(
                    '/nq/website/memberapi/release/pathEvaluator?' + qs,
                    {
                        method: 'POST',
                        headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                        body: body,
                    }
                );
                if (!resp.ok) return {_err: resp.status};
                const graph = (await resp.json()).jsonGraph;
                return graph || {_err: 'empty_graph'};
            } catch(e) {
                return {_err: String(e)};
            }
        }""",
        paths,
    )
    if isinstance(result, dict) and '_err' in result:
        print(f'[falcor/browser]{" " + _label if _label else ""} HTTP {result["_err"]}',
              file=sys.stderr, flush=True)
        return {}
    return result or {}


def cmd_episodes(page, acc: CatalogAccumulator, args):
    show_id = int(args.show_id)
    import time as _time
    _t0 = _time.monotonic()

    page.goto(f'https://www.netflix.com/title/{show_id}', wait_until='domcontentloaded')
    _t_dcl = _time.monotonic() - _t0
    print(f'[episodes] domcontentloaded {_t_dcl:.1f}s  intercepted_eps={len(acc.episodes)}',
          file=sys.stderr, flush=True)

    try:
        page.wait_for_load_state('networkidle', timeout=5000)
    except PlaywrightTimeoutError:
        pass
    _t_idle = _time.monotonic() - _t0
    print(f'[episodes] networkidle {_t_idle:.1f}s  intercepted_eps={len(acc.episodes)}',
          file=sys.stderr, flush=True)

    # Wait for the episode section to render — necessary when scripts are cached and
    # networkidle fires before Netflix's JS has rendered the UI.
    # Use the dropdown TOGGLE button (always visible in DOM) not items (only after click).
    try:
        page.wait_for_selector(
            'button[data-uia="dropdown-toggle"], [data-uia="episode-item"]',
            timeout=12000,
        )
    except PlaywrightTimeoutError:
        pass
    _t_ui = _time.monotonic() - _t0
    print(f'[episodes] episode-UI ready {_t_ui:.1f}s  intercepted_eps={len(acc.episodes)}',
          file=sys.stderr, flush=True)

    cache_data = _extract_falcor_cache(page, show_id)
    show_title = cache_data.get('title', '')
    # Prefer falcorCache season IDs; fall back to hint from _episodes_via_falcor
    # which already fetched titleGroups via ctx.request.post (avoids DOM fallback).
    season_ids = cache_data.get('related_ids') or getattr(args, 'season_ids_hint', [])
    cached_episodes = cache_data.get('cached_episodes', [])
    print(f'[episodes] falcorCache: title={show_title!r} season_ids={season_ids} '
          f'cached_eps={len(cached_episodes)} (hint={getattr(args, "season_ids_hint", [])})',
          file=sys.stderr, flush=True)

    # Use episodes embedded in SSR falcorCache if we have a complete set.
    if cached_episodes:
        by_season = {}
        for ep in cached_episodes:
            s = ep.get('season')
            if s:
                by_season.setdefault(s, []).append(ep)
        expected = cache_data.get('season_count') or len(season_ids) or len(by_season)
        print(f'[episodes] SSR cached_episodes: {len(cached_episodes)} eps '
              f'across {len(by_season)} seasons (expected {expected})',
              file=sys.stderr, flush=True)
        if len(by_season) >= max(expected, 1):
            seasons = [
                {'season': s, 'episodes': sorted(by_season[s], key=lambda e: e.get('episode') or 0)}
                for s in sorted(by_season)
            ]
            return {
                'show_id': show_id, 'title': show_title, 'season_count': len(seasons),
                'seasons': seasons,
                'total_episodes': sum(len(s['episodes']) for s in seasons),
            }

    def _build_result(episodes_dict: dict) -> dict | None:
        eps_by_season: dict = {}
        for ep in episodes_dict.values():
            s = ep.get('season')
            if s:
                eps_by_season.setdefault(s, []).append(ep)
        if not eps_by_season:
            return None
        seasons = [
            {'season': s,
             'episodes': sorted(eps_by_season[s], key=lambda e: e.get('episode') or 0)}
            for s in sorted(eps_by_season)
        ]
        return {
            'show_id': show_id, 'title': show_title,
            'season_count': len(seasons), 'seasons': seasons,
            'total_episodes': sum(len(s['episodes']) for s in seasons),
        }

    if season_ids:
        # Multi-season show (has titleGroups): batch-fetch all seasons.
        # First check if Netflix's own JS already fetched episode data during
        # page load (acc.handle_response captured it).  Contamination from
        # recommendations is unlikely on a specific title page.
        acc_seasons = {}
        for ep in acc.episodes.values():
            s = ep.get('season')
            if s and 1 <= s <= len(season_ids):
                acc_seasons.setdefault(s, []).append(ep)
        if len(acc_seasons) >= len(season_ids):
            print(f'[episodes] using intercepted data: {sum(len(v) for v in acc_seasons.values())} eps '
                  f'across {len(acc_seasons)} seasons at {_time.monotonic()-_t0:.1f}s',
                  file=sys.stderr, flush=True)
            flat = {}
            for s_eps in acc_seasons.values():
                for ep in s_eps:
                    flat[ep['video_id']] = ep
            result = _build_result(flat)
            if result:
                return result

        # Intercepted data incomplete — explicit Falcor call per season ID.
        print(f'[episodes] intercepted {len(acc_seasons)}/{len(season_ids)} seasons '
              f'— explicit Falcor call', file=sys.stderr, flush=True)
        paths = [
            ['videos', sid, 'episodes', {'from': 0, 'to': 500},
             ['summary', 'title', 'runtime', 'bookmarkPosition']]
            for sid in season_ids
        ]
        graph = _falcor_fetch_in_browser(page, paths, _label='season-ids')
        print(f'[episodes] season Falcor: {"ok" if graph else "empty"} at '
              f'{_time.monotonic()-_t0:.1f}s', file=sys.stderr, flush=True)
        if graph:
            tmp = CatalogAccumulator()
            parse_falcor_graph(graph, tmp)
            result = _build_result(tmp.episodes)
            if result:
                return result
    else:
        # No titleGroups — Netflix stores some shows as all episodes under show_id.
        # Try fetching episodes directly using show_id (known to work, returns all
        # episodes grouped by season number in their summary).
        print(f'[episodes] no season_ids — trying show_id episode path',
              file=sys.stderr, flush=True)
        paths = [['videos', show_id, 'episodes', {'from': 0, 'to': 500},
                  ['summary', 'title', 'runtime', 'bookmarkPosition']]]
        graph = _falcor_fetch_in_browser(page, paths, _label='show-id')
        print(f'[episodes] show_id Falcor: {"ok" if graph else "empty"} at '
              f'{_time.monotonic()-_t0:.1f}s', file=sys.stderr, flush=True)
        if graph:
            tmp = CatalogAccumulator()
            parse_falcor_graph(graph, tmp)
            result = _build_result(tmp.episodes)
            if result:
                return result

    # Last resort: DOM scraping via season dropdown cycling.
    print(f'[episodes] DOM fallback at {_time.monotonic()-_t0:.1f}s', file=sys.stderr, flush=True)
    return _episodes_dom_fallback(page, show_id, show_title)


def _episodes_dom_fallback(page, show_id: int, show_title: str) -> dict:
    """Last-resort episode scraping via Playwright season dropdown cycling."""
    page.evaluate("document.querySelector('button[data-uia=\"dropdown-toggle\"]')?.click()")
    time.sleep(0.8)
    option_count = page.evaluate("""() => {
        const items = [...document.querySelectorAll('li[data-uia="dropdown-menu-item"]')];
        return items.filter(el => !el.textContent.includes('See All')).length;
    }""")
    page.evaluate("document.querySelector('button[data-uia=\"dropdown-toggle\"]')?.click()")
    time.sleep(0.4)

    if option_count == 0:
        eps = _scrape_season_episodes(page)
        seasons = [{'season': 1, 'episodes': eps}] if eps else []
    else:
        seasons = []
        for idx in range(option_count):
            page.evaluate("document.querySelector('button[data-uia=\"dropdown-toggle\"]')?.click()")
            time.sleep(0.8)
            page.evaluate(f"""() => {{
                const el = document.querySelector('li[data-uia="dropdown-menu-item"][data-index="{idx}"]');
                if (el) el.click();
            }}""")
            time.sleep(2)
            try:
                page.wait_for_load_state('networkidle', timeout=5000)
            except PlaywrightTimeoutError:
                pass
            eps = _scrape_season_episodes(page)
            if eps:
                seasons.append({'season': idx + 1, 'episodes': eps})

    return {
        'show_id': show_id,
        'title': show_title,
        'season_count': len(seasons),
        'seasons': seasons,
        'total_episodes': sum(len(s['episodes']) for s in seasons),
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def build_context(browser, headless: bool):
    ctx = browser.new_context(
        **session_kwargs(),
        viewport={'width': 1280, 'height': 800},
        user_agent=USER_AGENT,
    )
    ctx.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    ctx.route(
        '**/*',
        lambda route: route.abort()
        if route.request.resource_type in ('image', 'media', 'font')
        else route.continue_(),
    )
    return ctx


def _select_profile_if_needed(page):
    """Click the first profile if the Netflix 'Who's Watching?' picker is showing."""
    _profile_sels = [
        'a[href*="SwitchProfile"]',
        '[data-uia="profile-name"]',
        '.profile-name',
        '[class*="profileName"]',
        'li.profile a',
        '.choose-profile li a',
        '[class*="profile-link"]',
    ]
    for sel in _profile_sels:
        try:
            page.wait_for_selector(sel, timeout=3000)
            page.click(sel)
            page.wait_for_url(
                re.compile(r'netflix\.com/(browse|Kids)'), timeout=15000
            )
            try:
                page.wait_for_selector('a[href*="/watch/"]', timeout=10000)
            except PlaywrightTimeoutError:
                pass
            print(
                f'[catalog-server] Profile selected — now at {page.url}',
                file=sys.stderr, flush=True,
            )
            return True
        except (PlaywrightTimeoutError, Exception):
            pass
    return False


def _get_profile_guids(page) -> list:
    """Extract profile GUIDs from Netflix page reactContext (works on profile-picker / CLCS interstitial)."""
    try:
        result = page.evaluate("""() => {
            try {
                var models = window.netflix && window.netflix.reactContext && window.netflix.reactContext.models;
                if (!models) return [];
                // profiles model: keyed by guid or index
                var pd = models.profiles && models.profiles.data;
                if (pd) {
                    var guids = [];
                    for (var k in pd) {
                        var p = pd[k];
                        if (p && p.guid) guids.push(p.guid);
                    }
                    if (guids.length) return guids;
                }
                // profilesList model
                var pl = models.profilesList && models.profilesList.data;
                if (Array.isArray(pl)) return pl.map(function(p){return p && p.guid;}).filter(Boolean);
            } catch(e) {}
            return [];
        }""")
        return result or []
    except Exception:
        return []


def _switch_profile_api(ctx, guid: str) -> bool:
    """Activate a profile via GET /SwitchProfile?tkn=GUID (Method 1 — working as of 07/2026).
    Method 2 (/api/shakti/mre/profiles/switch) is broken per PR #1796."""
    try:
        resp = ctx.request.get(
            'https://www.netflix.com/SwitchProfile',
            params={'tkn': guid},
            headers={
                'Accept': 'text/html,application/xhtml+xml,application/xml',
                'Referer': 'https://www.netflix.com/browse',
            },
        )
        print(f'[profile] SwitchProfile GET status={resp.status}', file=sys.stderr, flush=True)
        return resp.ok
    except Exception as e:
        print(f'[profile] SwitchProfile failed: {e}', file=sys.stderr, flush=True)
        return False


def _activate_default_profile(ctx, auth_url: str = '', api_base_url: str = '') -> bool:
    """Get profile GUIDs via Falcor and switch to the first one.
    Used when the page-JS extraction can't find GUIDs (e.g. CLCS interstitial)."""
    try:
        graph = _falcor_request_via_context(ctx, [
            ["profiles", {"from": 0, "to": 10}, ["guid", "firstName"]],
        ], auth_url=auth_url, api_base_url=api_base_url)
        profiles_node = graph.get("profiles", {})
        guids = []
        for key, val in (profiles_node.items() if isinstance(profiles_node, dict) else []):
            if isinstance(val, dict):
                g = (val.get("guid", {}) or {})
                guid = g.get("value") if isinstance(g, dict) else g
                if guid and isinstance(guid, str):
                    guids.append(guid)
        if not guids:
            print('[profile] Falcor profiles: no GUIDs found', file=sys.stderr, flush=True)
            return False
        print(f'[profile] Falcor profiles: found {len(guids)} GUID(s)', file=sys.stderr, flush=True)
        return _switch_profile_api(ctx, guids[0])
    except Exception as e:
        print(f'[profile] activate_default_profile failed: {e}', file=sys.stderr, flush=True)
        return False


def server_main(port: int):
    """
    Persistent catalog server — Chrome stays alive between requests.

    Handles GET /catalog?cmd=CMD[&param=VAL...]  →  JSON response.
    Handles GET /ping                             →  {"ok":true} health check.

    Startup sequence (everything on the main thread — required by Playwright):
      1. HTTPServer binds the port.  default.py detects the bound port via
         a TCP connect check and sends its first HTTP request right away.
      2. Chrome launches and session is validated (browse navigation).
      3. serve_forever() starts processing the queued HTTP request.

    The first request sits in the kernel TCP backlog (~20-30s) while steps
    1-2 complete.  All subsequent requests are served in ~5-10s.
    """
    credentials = load_credentials()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            params = {k: v[0] for k, v in qs.items()}

            if parsed.path == '/ping':
                self._send(200, b'{"ok":true}')
                return

            if parsed.path != '/catalog':
                self._send(404, b'not found')
                return

            cmd = params.get('cmd', '')

            # episodes: try fast Falcor path first (~0.5s); always returns
            # season_ids even on failure so cmd_episodes can use them when
            # falcorCache is empty (avoids slow DOM dropdown fallback).
            _ep_season_ids_hint: list = []
            if cmd == 'episodes':
                try:
                    _ep_result, _ep_season_ids_hint = _episodes_via_falcor(
                        ctx, browse_page, int(params['show_id']))
                    if _ep_result:
                        save_session(ctx)
                        self._send(200, json.dumps(_ep_result).encode())
                        return
                except Exception as _exc:
                    print(f'[catalog-server] _episodes_via_falcor failed: {_exc}',
                          file=sys.stderr, flush=True)

            req_page = ctx.new_page()
            try:
                acc = CatalogAccumulator()
                req_page.on('response', acc.handle_response)
                req_page.on('request', acc.handle_request)
                args = SimpleNamespace(
                    headless=True, no_scroll=True, scroll_steps=5, verbose=False,
                    season_ids_hint=_ep_season_ids_hint,
                )
                if cmd == 'home':
                    result = cmd_home(req_page, acc, args, ctx=ctx, auth_url=_auth_url,
                                      api_base_url=_api_base_url, browse_page=browse_page)
                elif cmd == 'genre':
                    args.genre_id = int(params['genre_id'])
                    result = cmd_genre(req_page, acc, args)
                elif cmd == 'search':
                    args.query = params['query']
                    result = cmd_search(req_page, acc, args)
                elif cmd == 'episodes':
                    args.show_id = params['show_id']
                    result = cmd_episodes(req_page, acc, args)
                elif cmd == 'genres':
                    result = cmd_genres(None, None, None)
                else:
                    self._send(400, json.dumps({'error': f'Unknown cmd: {cmd}'}).encode())
                    return

                save_session(ctx)
                self._send(200, json.dumps(result).encode())
            except Exception as exc:
                import traceback
                traceback.print_exc(file=sys.stderr)
                self._send(500, json.dumps({'error': str(exc)}).encode())
            finally:
                req_page.close()

        def _send(self, code: int, body: bytes):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    # Bind the port before Chrome starts so default.py's TCP-connect check
    # can detect the server early without waiting for browse validation.
    httpd = HTTPServer(('localhost', port), _Handler)
    SERVER_INFO_FILE.parent.mkdir(parents=True, exist_ok=True)
    SERVER_INFO_FILE.write_text(json.dumps({'port': port, 'pid': os.getpid()}))
    print(f'[catalog-server] Port {port} bound — starting browser…',
          file=sys.stderr, flush=True)

    # Everything Playwright runs on the main thread (sync_playwright requirement).
    # serve_forever() is also on the main thread so request handlers share
    # the same thread — no cross-thread Playwright calls.
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=['--disable-blink-features=AutomationControlled'],
        )
        ctx = build_context(browser, headless=True)

        browse_page = ctx.new_page()
        browse_page.goto('https://www.netflix.com/browse', wait_until='domcontentloaded')
        if 'login' in browse_page.url:
            print('[catalog-server] Session expired — logging in…', file=sys.stderr, flush=True)
            login(browse_page, credentials)
        if not _select_profile_if_needed(browse_page):
            # UI click failed (CLCS interstitial / headless detection).
            # Resolution order: saved GUID → page JS → Falcor profiles path.
            guid = _load_saved_profile_guid()
            if not guid:
                guid = ((_get_profile_guids(browse_page) or [''])[0])
            if not guid:
                # Last resort: Falcor profiles path (may also fail without profile context)
                _activate_default_profile(ctx)
            if guid:
                print(f'[catalog-server] Switching profile {guid[:12]}… via page navigation',
                      file=sys.stderr, flush=True)
                # Use page.goto so the browser handles cookies/redirects exactly like a
                # real navigation — ctx.request.get doesn't reliably update session state.
                browse_page.goto(
                    f'https://www.netflix.com/SwitchProfile?tkn={guid}',
                    wait_until='domcontentloaded',
                )
                print(f'[catalog-server] After SwitchProfile url={browse_page.url}',
                      file=sys.stderr, flush=True)
                if 'browse' not in browse_page.url and 'Kids' not in browse_page.url:
                    browse_page.goto('https://www.netflix.com/browse', wait_until='domcontentloaded')
        # Extract dynamic memberapi base URL — Netflix rotates this; hardcoding causes 404s.
        _api_base_url = _get_api_base_url(browse_page)
        if _api_base_url:
            print(f'[catalog-server] memberapi URL: {_api_base_url}', file=sys.stderr, flush=True)
        else:
            print(f'[catalog-server] memberapi URL not found, using fallback: {_FALCOR_API_BASE_URL}',
                  file=sys.stderr, flush=True)
        # Extract authURL for profile-level Falcor paths (loco etc.)
        _auth_url = _get_auth_url(browse_page)
        if _auth_url:
            print(f'[catalog-server] authURL extracted ({len(_auth_url)} chars)',
                  file=sys.stderr, flush=True)
        else:
            print('[catalog-server] authURL not found (loco paths may 404)',
                  file=sys.stderr, flush=True)
        # Always save at startup — captures browser ESN for the MSL server
        save_session(ctx)
        # Keep browse_page open — keeps the session warm (ctx.request uses ctx cookies)

        print(f'[catalog-server] Ready on localhost:{port}', file=sys.stderr, flush=True)
        httpd.serve_forever()


def main():
    parser = argparse.ArgumentParser(description='Netflix catalog scraper')
    parser.add_argument('--server', action='store_true',
                        help='Run as a persistent catalog server (keeps Chrome alive)')
    parser.add_argument('--port', type=int, default=8089,
                        help='Port for --server mode (default 8089)')
    parser.add_argument('--headless', action='store_true', default=True)
    parser.add_argument('--no-headless', dest='headless', action='store_false')
    parser.add_argument('--no-scroll', action='store_true')
    parser.add_argument('--scroll-steps', type=int, default=5)
    parser.add_argument('--verbose', '-v', action='store_true')
    parser.add_argument('--pretty', action='store_true')

    sub = parser.add_subparsers(dest='command')
    sub.add_parser('login')
    sub.add_parser('home')
    gp = sub.add_parser('genre')
    gp.add_argument('genre_id', type=int)
    sub.add_parser('genres')
    sp = sub.add_parser('search')
    sp.add_argument('query')
    dp = sub.add_parser('detail')
    dp.add_argument('video_id')
    ep = sub.add_parser('episodes')
    ep.add_argument('show_id')

    args = parser.parse_args()

    if args.server:
        server_main(args.port)
        return

    if not args.command:
        parser.print_help()
        sys.exit(1)

    # genres command needs no browser
    if args.command == 'genres':
        print(json.dumps(cmd_genres(None, None, None),
                         indent=2 if args.pretty else None, ensure_ascii=False))
        return

    credentials = load_credentials(create_if_missing=(args.command == 'login'))
    acc = CatalogAccumulator(verbose=args.verbose)
    headless = args.headless and args.command != 'login'

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=['--disable-blink-features=AutomationControlled'],
        )
        ctx = build_context(browser, headless)
        page = ctx.new_page()
        page.on('response', acc.handle_response)
        page.on('request', acc.handle_request)

        if args.command == 'login':
            login(page, credentials)
            _select_profile_if_needed(page)
            # Navigate to browse to harvest real Lolomo GraphQL op ID + variables.
            # A visible (non-headless) browser sees the full home page, not the CLCS
            # interstitial, so this captures the real 'Lolomo' op for future API calls.
            if 'browse' not in page.url and 'Kids' not in page.url:
                page.goto('https://www.netflix.com/browse', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('a[href*="/watch/"]', timeout=15000)
                print('[login] Browse content loaded — Lolomo op should be harvested',
                      file=sys.stderr)
            except Exception:
                print('[login] Browse content wait ended (page may have navigated)',
                      file=sys.stderr)
            try:
                save_session(ctx)
                print('[session] Saved.', file=sys.stderr)
            except Exception as e:
                print(f'[session] Save failed: {e}', file=sys.stderr)
            browser.close()
            return

        # Validate/refresh session
        page.goto('https://www.netflix.com/browse', wait_until='domcontentloaded')
        if 'login' in page.url:
            print('[session] Expired — logging in...', file=sys.stderr)
            login(page, credentials)
            save_session(ctx)
        _select_profile_if_needed(page)

        if args.command == 'home':
            result = cmd_home(page, acc, args)
        elif args.command == 'genre':
            result = cmd_genre(page, acc, args)
        elif args.command == 'search':
            result = cmd_search(page, acc, args)
        elif args.command == 'detail':
            result = cmd_detail(page, acc, args)
        elif args.command == 'episodes':
            result = cmd_episodes(page, acc, args)
        else:
            browser.close()
            sys.exit(1)

        save_session(ctx)
        browser.close()

    print(json.dumps(result, indent=2 if args.pretty else None, ensure_ascii=False))


if __name__ == '__main__':
    main()
