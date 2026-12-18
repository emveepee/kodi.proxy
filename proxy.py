#!/usr/bin/env python3
from __future__ import print_function
import os
import sys
import time
import json
import shutil
import subprocess
import platform
import xml.etree.ElementTree as ET
import re
import zipfile
import configparser
import hashlib
import getpass
from multiprocessing.pool import ThreadPool
import threading
import ssl
import urllib.request
from gzip import GzipFile
from collections import defaultdict
from urllib.parse import urlsplit, unquote_plus, quote_plus, parse_qsl

kodi_home = os.path.dirname(os.path.realpath(__file__))
cmd = os.path.basename(__file__)
sys.path.append(os.path.join(kodi_home, 'lib'))

import polib
import xbmc, xbmcaddon, xbmcgui, xbmcplugin, xbmcvfs, xbmcdrm

TVHEADEND = 'TVH'
SHELL = 'SHELL'
HTTP = 'HTTP'
TV_GRAB = 'TV_GRAB'
KODI = 'KODI'
JSON = 'JSON'

SETTINGS = {
    'userdata': kodi_home,
    'proxy_type': SHELL,
    'interactive': None,
    'addons_url': 'https://slyguy.uk/.repo/addons.json.gz',
    'debug': 0,
    # seconds a JSON listing may spend pre-fetching its artwork (0 disables it)
    'art_prefetch': 3,
}

config = configparser.RawConfigParser(defaults=SETTINGS)
config.read(os.path.join(kodi_home, 'config.ini'))

for key in SETTINGS:
    SETTINGS[key] = os.environ.get(key, config.get('DEFAULT', key))

addons_dir = os.path.join(SETTINGS['userdata'], 'addons')
addons_data = os.path.join(SETTINGS['userdata'], 'addon_data')
tmp_dir = os.path.join(SETTINGS['userdata'], 'tmp')

def _as_bool(value, default=False):
    # settings arrive as strings from config.ini / the environment, where "0" and "false" are
    # truthy strings - a client passing interactive=0 was still prompted, then died on EOF.
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ('', '0', 'false', 'no', 'off')

if SETTINGS['interactive'] == None:
    SETTINGS['interactive'] = SETTINGS['proxy_type'] == SHELL
else:
    SETTINGS['interactive'] = _as_bool(SETTINGS['interactive'])

SETTINGS['debug'] = _as_bool(SETTINGS['debug'])

if SETTINGS['proxy_type'] == JSON:
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass

if not os.path.exists(tmp_dir):
    os.makedirs(tmp_dir)

if not os.path.exists(addons_dir):
    os.makedirs(addons_dir)

if not os.path.exists(addons_data):
    os.makedirs(addons_data)

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

class ProxyException(Exception):
    pass

def run_plugin(path, wait=True):
    def run():
        env_mapper = os.environ.copy()
        env_mapper.update({'proxy_type': KODI})
        return subprocess.check_output([sys.executable, os.path.join(kodi_home, cmd), path], env=env_mapper).decode('utf-8').split('\n')

    if wait:
        return run()

    thread = threading.Thread(target=run)
    thread.daemon = True
    thread.start()

    return thread

def get_argv(position, default=None):
    try:
        return sys.argv[position]
    except IndexError:
        return default

CACHE = {}
def get_addons():
    # TODO: add expiry
    if 'addons' not in CACHE:
        with urllib.request.urlopen(SETTINGS['addons_url'], context=ctx) as f:
            CACHE['addons'] = json.loads(GzipFile(fileobj=f).read())

    return CACHE['addons']

def install(addon_id):
    addon_path = os.path.join(addons_dir, addon_id)
    addon = get_addons()[addon_id]
    url = addon['src'] + '{}-{}.zip'.format(addon_id, addon['version'])
    local_filename = os.path.join(addons_dir, addon_id+'.zip')

    if os.path.exists(local_filename):
        os.remove(local_filename)

    urllib.request.urlretrieve(url, local_filename)

    if os.path.exists(addon_path):
        shutil.move(addon_path, addon_path+".bu")

    try:
        zip = zipfile.ZipFile(local_filename)
        zip.extractall(path=addons_dir)
        zip.close()
    except:
        if os.path.exists(addon_path):
            shutil.rmtree(addon_path)

        if os.path.exists(addon_path+".bu"):
            shutil.move(addon_path+".bu", addon_path)
    else:
        addon_xml_path = os.path.join(addons_dir, addon_id, 'addon.xml')
        tree = ET.parse(addon_xml_path)
        root = tree.getroot()
        version = root.attrib['version']

        _print('{} ({}): Installed'.format(addon_id, version))
        if os.path.exists(addon_path+".bu"):
            shutil.rmtree(addon_path+".bu")
    finally:
        os.remove(local_filename)

def _get_installed_addons():
    return [f for f in os.listdir(addons_dir) if os.path.exists(os.path.join(addons_dir, f, 'addon.xml'))]

def list_addons(plugins_only=True):
    rows = []
    for addon_id in sorted(_get_installed_addons()):
        addon_path = os.path.join(addons_dir, addon_id)
        try:
            root = ET.parse(os.path.join(addon_path, 'addon.xml')).getroot()
        except Exception:
            continue

        points = [e.attrib.get('point', '') for e in root.findall('extension')]
        is_plugin = 'xbmc.python.pluginsource' in points
        if plugins_only and not is_plugin:
            continue

        # script.module.* are shared libraries (e.g. SlyGuy Common), not services
        if plugins_only and addon_id.startswith('script.module.'):
            continue

        icon = ''
        for elem in root.findall("./extension[@point='xbmc.addon.metadata']/assets/icon"):
            icon = elem.text or ''
        icon_path = os.path.join(addon_path, icon) if icon else os.path.join(addon_path, 'icon.png')

        rows.append({
            'id': addon_id,
            'name': root.attrib.get('name', addon_id),
            'version': root.attrib.get('version', ''),
            'is_plugin': is_plugin,
            'url': 'plugin://{}'.format(addon_id),
            'icon': icon_path if os.path.exists(icon_path) else '',
            'path': addon_path,
        })

    return rows

def menu(url='', module='default'):
    cmds = ['install', 'uninstall', 'update', 'plugin']

    installed_addons = _get_installed_addons()

    split = urlsplit(url)
    addon_id = split.netloc.lower()
    cmd = split.scheme.lower()

    if not cmd and not SETTINGS['interactive']:
        return

    _print("")

    if cmd not in cmds:
        for idx, option in enumerate(cmds):
            _print('{}: {}'.format(idx, option))

        selected = int(get_input('\nSelect: '))
        if selected < 0:
            return

        return menu(url='{}://'.format(cmds[selected]))

    if cmd == 'install':
        addons = get_addons()

        if not addon_id:
            _print('{}: {}'.format(0, 'ALL'))

            options = ['ALL']

            for idx, addon_id in enumerate(sorted(addons, key=lambda x: addons[x]['name'].lower()), start=1):
                addon = addons[addon_id]
                label = '{name} ({version})'.format(**addon)
                options.append(addon_id)
                if addon_id in installed_addons:
                    label += ' [INSTALLED]'

                _print('{}: {}'.format(idx, label))

            addon_id = options[int(get_input('\nSelect: '))]
            return menu(url='install://{}'.format(addon_id))

        if addon_id == 'all':
            to_install = addons.keys()
        elif addon_id in installed_addons:
            raise ProxyException('{} already installed'.format(addon_id))
        else:
            to_install = [addon_id]

        for addon_id in to_install:
            load_dependencies(addon_id, install_missing=True)

    elif cmd == 'uninstall':
        if not installed_addons:
            raise ProxyException('No addons installed')

        if not addon_id:
            options = installed_addons[:]
            options.insert(0, 'all')

            for idx, addon in enumerate(options):
                _print('{}: {}'.format(idx, addon))

            addon_id = options[int(get_input('\nSelect: '))]
            return menu(url='uninstall://{}'.format(addon_id))

        if addon_id == 'all':
            to_uninstall = installed_addons
        elif addon_id not in installed_addons:
            raise ProxyException('{} is not installed.'.format(addon_id))
        else:
            to_uninstall = [addon_id]

        for addon_id in to_uninstall:
            addon_data = os.path.join(addons_data, addon_id)
            if os.path.exists(addon_data) and int(get_input('{}\n\n0: Keep addon data\n1: Delete addon data\n\nSelect :'.format(addon_id), 0)) == 1:
                shutil.rmtree(addon_data)

            addon_dir = os.path.join(addons_dir, addon_id)
            shutil.rmtree(addon_dir)

            _print('{} Uninstalled'.format(addon_id))

    elif cmd == 'update':
        if not addon_id:
            options = installed_addons[:]
            options.insert(0, 'all')

            for idx, addon in enumerate(options):
               _print('{}: {}'.format(idx, addon))

            addon_id = options[int(get_input('\nSelect: '))]
            return menu(url='update://{}'.format(addon_id))

        if addon_id == 'all':
            to_update = installed_addons
        else:
            to_update = [addon_id]

        if not to_update:
            raise ProxyException('No addons to update')

        addons = get_addons()
        for addon in to_update:
            addon_xml_path = os.path.join(addons_dir, addon, 'addon.xml')
            tree = ET.parse(addon_xml_path)
            root = tree.getroot()
            version = root.attrib['version']

            if version == addons[addon]['version']:
                _print('{} ({}): Upto date'.format(addon, version))
                continue

            install(addon)

    elif cmd == 'plugin':
        if not addon_id:
            options = []
            for addon in installed_addons:
                addon_xml_path = os.path.join(addons_dir, addon, 'addon.xml')
                with open(addon_xml_path) as f:
                    if 'xbmc.python.pluginsource' not in f.read():
                        continue
                options.append(addon)

            for idx, addon in enumerate(options):
                _print('{}: {}'.format(idx, addon))

            addon_id = options[int(get_input('\nSelect: '))]
            return menu(url='plugin://{}'.format(addon_id))

        run(url, module)
        while next_path:
            run(next_path, module)

start_path = None
last_path = None
current_path = None
next_path = None

def run(url=None, module='default'):
    global last_path, current_path, start_path, next_path

    next_path = None

    url = url or get_argv(0, '')
    split = urlsplit(url)
    addon_id = split.netloc or os.path.basename(os.getcwd())

    addon_path = os.path.join(addons_dir, addon_id)
    # Quote what a hand-typed plugin url may contain raw (spaces and the like) but keep '%' and
    # '+' safe: the query handed to us is already encoded - Kodi passes it to the addon verbatim -
    # and re-escaping those two turns "name=New+To+Paramount%2B" into something no addon can
    # decode back. That double-encoding silently emptied lists and broke any url passed as a param.
    SAFE = ':&=%+'
    fragment = quote_plus(split.fragment, SAFE) if split.fragment else ''
    query = quote_plus(split.query, SAFE) if split.query else ''
    filename = module + '.py'
    file_path = os.path.join(addon_path, filename)

    if not os.path.exists(file_path):
        filename = 'default.py'
        file_path = os.path.join(addon_path, filename)

    if query and fragment:
        query = '?' + query + '%23' + fragment
    elif query:
        query = '?' + query
    elif fragment:
        query = '#' + fragment

    if not start_path:
        start_path = url

    if last_path == start_path:
        last_path = None
    else:
        last_path = current_path

    current_path = url

    _print(current_path+'\n')

    url = '{}://{}{}'.format(split.scheme or 'plugin', addon_id, split.path or '/')

    sys.argv = [url, 1, query, 'resume:false']

    _opath = sys.path[:]
    _ocwd = os.getcwd()

    load_dependencies(addon_id, install_missing=True)
    sys.path.insert(0, addon_path)
    os.chdir(addon_path)

    log("Calling {} {} {}".format(addon_id, module, sys.argv))

    start = time.time()
    exec(open(file_path, encoding="utf-8").read(), dict(__file__=file_path))
    if SETTINGS['proxy_type'] != JSON:
        print("**** time: {0:.3f} s *****\n".format(time.time() - start))

    sys.path = _opath
    os.chdir(_ocwd)

def load_dependencies(addon_id, optional=False, install_missing=False):
    addon_xml_path = os.path.join(addons_dir, addon_id, 'addon.xml')
    if not os.path.exists(addon_xml_path):
        if optional:
            return

        if install_missing:
            install(addon_id)
        else:
            raise Exception('Required addon dependency "{}" not installed'.format(addon_id))

    addon_path = os.path.join(addons_dir, addon_id)
    addon_xml_path = os.path.join(addon_path, 'addon.xml')
    if not os.path.exists(addon_xml_path):
        return

    tree = ET.parse(addon_xml_path)
    root = tree.getroot()

    for elem in root.findall("./extension"):
        if elem.attrib.get('point').lower() == 'xbmc.python.module':
            path = os.path.normpath(os.path.join(addon_path, elem.attrib['library']))
            sys.path.insert(0, path)

    for elem in root.findall("./requires/import"):
        # xbmc.* / kodi.* are the platform itself (xbmc.python, xbmc.gui, kodi.resource ...),
        # declared by addons written for real Kodi. There is nothing to install for them.
        if elem.attrib['addon'].split('.')[0] in ('xbmc', 'kodi'):
            continue

        if elem.attrib['addon'] != addon_id:
            load_dependencies(elem.attrib['addon'], optional=elem.attrib.get('optional', 'false').lower() == 'true', install_missing=install_missing)

def _func_print(name, locals):
    locals.pop('self')
    log("{}: {}".format(name, locals))

## xbmc ##

INFO_LABELS = {
    'System.BuildVersion': '19.2',
}

LOG_LABELS = {
    xbmc.LOGNONE: 'None',
    xbmc.LOGDEBUG: 'DEBUG',
    xbmc.LOGINFO: 'INFO',
    xbmc.LOGWARNING: 'WARNING',
    xbmc.LOGERROR: 'ERROR',
    xbmc.LOGFATAL: 'FATAL',
}

def log(msg, level=xbmc.LOGDEBUG):
    if SETTINGS['debug']:
        _print('{} - {}'.format(LOG_LABELS[level], msg))

def getInfoLabel(cline):
    return INFO_LABELS.get(cline, '')

def executebuiltin(function, wait=False):
    log("XBMC Builtin: {}".format(function))
    global next_path

    if function == 'Container.Refresh':
        next_path = last_path

    elif function.startswith('RunPlugin'):
        path = function.replace('RunPlugin(', '').rstrip('")')
        run_plugin(path, wait=False)

    elif function.startswith('Skin.SetString'):
        key, value = function.replace('Skin.SetString(', '').rstrip(')').split(',')
        INFO_LABELS['Skin.String({})'.format(key)] = value

def translatePath(path):
    translates = {
        'special://home/': kodi_home,
        'special://temp/': tmp_dir,
        'special://userdata/addon_data/': addons_data,
    }

    for translate in translates:
        if translate in path:
            path = os.path.join(translates[translate], path.replace(translate, ''))
            return os.path.realpath(path)

    return path

def getCondVisibility(condition):
    log("Get visibility condition: {}".format(condition))
    # The downstream client (yauiclient) is an Android L1 Widevine device, so report
    # System.Platform.Android = True (drives slyguy's IS_ANDROID). Notably Paramount+
    # mints its Irdeto license session-token as 'androidphone' vs 'desktop' based on this
    # (api.py: "desktop doesnt work on Android"); reporting Android makes the minted
    # license_url + ls_session match the device that actually decrypts, clearing Irdeto's
    # "platform status (noVerification)" license rejection.
    if condition and 'system.platform.android' in condition.lower():
        return True
    return False

def getLanguage(format):
    return 'eng'

def Player_play(self, item="", listitem=None, windowed=False, startpos=-1):
    _func_print('Play', locals())

ABORTED = False
def Montor_waitForAbort(self, timeout=0):
    global ABORTED
    log("Wait for Abort: {}".format(timeout))

    try:
        for i in range(timeout):
            if ABORTED:
                break
            time.sleep(1)
    except:
        ABORTED = True

    return ABORTED

def Montor_abortRequested(self):
    return ABORTED

def executeJSONRPC(json_string):
    log('JSON RPC Request: {}'.format(json_string))

    request = json.loads(json_string)
    result = {}

    if request['method'] == 'Addons.GetAddons':
        addons = _get_installed_addons()
        rows = [{'addonid': addon} for addon in addons]
        result = {'result': {'addons': rows}}

    return json.dumps(result)

xbmc.log = log
xbmc.getInfoLabel = getInfoLabel
xbmc.executebuiltin = executebuiltin
xbmc.getCondVisibility = getCondVisibility
xbmc.Player.play = Player_play
xbmc.Monitor.waitForAbort = Montor_waitForAbort
xbmc.Monitor.abortRequested = Montor_abortRequested
xbmc.getLanguage = getLanguage
xbmc.executeJSONRPC = executeJSONRPC
xbmcvfs.translatePath = xbmc.translatePath = translatePath

## xbmcaddon ##

_warned_unreadable = set()


def _read_settings_json(path, attempts=5):
    """Read a settings.json, waiting out another proxy process that is writing it.

    Returns (data, why, error, tries). why is None on success, 'parse' if the file was
    read but is not JSON, 'open' if it could never be opened.

    _save_settings writes with a temp file and os.replace, so concurrent readers never
    see half a file - but on Windows the replace briefly makes the name unopenable, and
    a reader landing in that window gets EACCES. A client running several listings at
    once hits it, and the addon then silently ran on its defaults. Retry: the window is
    sub-millisecond, so a few short waits cover it, and a real permission problem costs
    only half a second before it is reported as what it is.
    """
    err = None
    for attempt in range(1, attempts + 1):
        try:
            with open(path, 'rb') as f:
                return json.load(f), None, None, attempt
        except ValueError as e:
            # json.JSONDecodeError subclasses ValueError: the file opened, so retrying
            # would only read the same bad bytes again
            return None, 'parse', e, attempt
        except OSError as e:
            err = e
            if attempt < attempts:
                time.sleep(0.05 * attempt)
    return None, 'open', err, attempts

def Addon_init(self, id=None):
    if not id:
        id = urlsplit(sys.argv[0]).netloc

    self._info = {
        'id': id,
        'name': id,
        'path': os.path.join(addons_dir, id),
        'profile': os.path.join(addons_data, id),
        'version': '100.0.0',
        'fanart': 'fanart.jpg',
        'icon': 'icon.png',
    }

    # simulate pre-multi-instance
    if id == 'pvr.iptvsimple':
        self._info['version'] = '19.0.0'

    self._settings = {}
    self._strings  = {}

    self._settings_defaults = {
        'live_play_type': '1', #From live
        'default_quality': '1', #Best (requires proxy to be running)
        'persist_cache': 'false',
        'use_ia_hls_live': 'false',
        'use_ia_hls_vod': 'false',
        'verify_ssl': 'false',
        'bbc_id_autologin': 'true', #off, iplayerwww asks "sign in now?" and a headless run says No
        '_proxy_path': '', #start with: proxy.py "plugin://script.module.slyguy" service
    }

    addon_xml_path = os.path.join(self._info['path'], 'addon.xml')
    settings_path = os.path.join(self._info['path'], 'resources', 'settings.xml')
    po_path = os.path.join(self._info['path'], 'resources', 'language', 'resource.language.en_gb', 'strings.po')
    settings_json_path = os.path.join(self._info['profile'], 'settings.json')

    if not os.path.exists(addon_xml_path):
        log("WARNING: Missing {}".format(addon_xml_path))
    else:
        tree = ET.parse(addon_xml_path)
        root = tree.getroot()
        for key in root.attrib:
            self._info[key] = root.attrib[key]

    if os.path.exists(settings_path):
        tree = ET.parse(settings_path)
        # two formats: the old <settings><category><setting id default="x"> and the Kodi 19+
        # <settings><section><category><group><setting id><default>x</default>. Walk the whole
        # tree rather than one fixed depth, and take the default from either place.
        for elem in tree.iter('setting'):
            setting_id = elem.attrib.get('id')
            if not setting_id:
                continue

            default = elem.find('default')
            default = elem.attrib.get('default', '') if default is None else (default.text or '')
            self._settings[setting_id] = self._settings_defaults.get(setting_id, default)

    if not os.path.exists(po_path):
        log("WARNING: Missing {}".format(po_path))
    else:
        try:
            po = polib.pofile(po_path)
            for entry in po:
                index = int(entry.msgctxt.lstrip('#'))
                self._strings[index] = entry.msgid
        except:
            log("WARNING: Failed to parse PO File: {}".format(po_path))

    # Set before the read: _save_settings refuses to touch a file it could not parse.
    self._unreadable = None

    if os.path.exists(settings_json_path):
        data, why, err, tries = _read_settings_json(settings_json_path)
        if why is None:
            self._settings.update(_as_settings_strings(data))
            if tries > 1 and settings_json_path not in _warned_unreadable:
                # worth saying: it means another proxy process was mid-write, and silence
                # here is what made the failure below look like a corrupt file
                _warned_unreadable.add(settings_json_path)
                _print('NOTE: {} was locked by another process; read it on try {}.'.format(
                    settings_json_path, tries))
        else:
            # A file we could not read is a file _save_settings must not write over: the
            # only thing we could save is a set of defaults, and one stray character used
            # to cost the lot - credentials typed in by hand vanished and nothing said why.
            # never print to stdout: in JSON mode stdout is the response the client parses
            self._unreadable = str(err)
            # once per file, not once per Addon() - a single run builds several
            if settings_json_path not in _warned_unreadable:
                _warned_unreadable.add(settings_json_path)
                if why == 'parse':
                    _print('WARNING: {} is not valid JSON ({}).'.format(settings_json_path, err))
                    _print('         Keeping the file as it is and running on {}\'s defaults,'.format(id))
                    _print('         so nothing in it is lost. Fix that line, or let the proxy')
                    _print('         write it for you: {} settings {} key=value'.format(cmd, id))
                else:
                    # nothing in the file is wrong, so do not send anyone to go and edit it
                    _print('WARNING: {} could not be opened after {} tries ({}).'.format(
                        settings_json_path, tries, err))
                    _print('         Running on {}\'s defaults for this call only. The file is'.format(id))
                    _print('         unchanged and is not written over. If this repeats, check that')
                    _print('         the account running the proxy can read it.')

    _save_settings(self)

    # After the save, so a value forced for this run is never written back into
    # settings.json and left to govern the next one (see _setting_overrides).
    # _stored keeps what was on disk: an addon that writes a setting mid-run makes
    # _save_settings fire again, and this is what it puts back for these keys.
    # plugin.video.amazon-test does exactly that - its Settings.__setattr__ calls
    # setSetting, and detectWidevine() assigns wvl1_device straight after probing.
    overrides = _setting_overrides()
    self._stored = {k: self._settings.get(k) for k in overrides}
    self._settings.update(overrides)

def _as_settings_strings(values):
    """Settings are strings in Kodi, and addons compare them to "true" / "0" and the like.

    A file this proxy wrote is already all strings, but these files get edited by hand, and JSON
    invites `true` where Kodi means `"true"`. Left alone, str(True) is "True", which matches
    nothing an addon tests for, and _save_settings writes the bool straight back - so one slip
    stays broken and silent. Normalise on the way in.
    """
    out = {}
    for key, value in values.items():
        if isinstance(value, bool):
            out[key] = 'true' if value else 'false'
        elif value is None:
            out[key] = ''
        elif isinstance(value, (int, float)):
            out[key] = repr(value) if isinstance(value, float) else str(value)
        else:
            out[key] = value
    return out

def _save_settings(addon):
    # A file we could not read is a file we must not write: what is in it was put there on
    # purpose, and the only thing we could save over it is a set of defaults. Addon_init has
    # already said so on stderr; `proxy.py settings <addon> key=value` is the way out.
    if getattr(addon, '_unreadable', None):
        log('not saving over unreadable settings.json for {}'.format(addon._info['id']))
        return

    # atomic write (unique temp file + os.replace) so concurrent proxy processes, eg a client running
    # several listings at once, never read a half-written settings.json
    if not os.path.exists(addon._info['profile']):
        os.makedirs(addon._info['profile'], exist_ok=True)

    path = os.path.join(addon._info['profile'], 'settings.json')
    tmp = '{}.{}.{}.tmp'.format(path, os.getpid(), threading.get_ident())

    # Write the stored value for anything this run forced, not the forced value, and
    # drop a key that had none - otherwise a per-run choice silently becomes permanent.
    persist = dict(addon._settings)
    for key, was in getattr(addon, '_stored', {}).items():
        if was is None:
            persist.pop(key, None)
        else:
            persist[key] = was

    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(persist, f, indent=4, separators=(',', ': '), sort_keys=True, ensure_ascii=False)

    # Windows refuses to replace a file another process has open; retry briefly
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)

    log("WARNING: Failed to save {}".format(path))
    try:
        os.remove(tmp)
    except OSError:
        pass

def Addon_getLocalizedString(self, id):
    return self._strings.get(id, '')

def Addon_openSettings(self):
    _print("OPEN SETTINGS!")
    _print(self._settings)
    #do settings dialog here!

def Addon_getSetting(self, id):
    return str(self._settings.get(id, ""))

def Addon_setSetting(self, id, value):
    key = str(id)
    if key in getattr(self, '_stored', {}):
        # Forced for this run, so an addon writing the same key must not win. The Prime
        # addon re-applies its own kodi_proxy_settings.json through setSetting as it
        # imports, which undid the per-run choice before anything could read it.
        log('ignoring setSetting({}) - forced for this run'.format(key))
        return
    self._settings[key] = str(value)
    _save_settings(self)

def Addon_getAddonInfo(self, id):
    return self._info.get(id, "")

## xbmcdrm ##

# Which Widevine level the client that will PLAY this stream can do - not this host.
# An addon asks Kodi through xbmcdrm (plugin.video.amazon-test's detectWidevine() is
# the case this exists for) and chooses its quality tier from the answer: L1 earns the
# HD manifest, anything else the SD one. Running headless there is no CDM to probe, so
# the answer has to be told to us, per run, by whoever knows who is about to play:
#
#   KODI_PROXY_WIDEVINE=L1   the client decrypts for itself on certified hardware
#   KODI_PROXY_WIDEVINE=L3   a software CDM, or dasher decrypting on the server
#
# L3 is the default because it is the safe one: asking for HD a client cannot play
# leaves a stream that will not start, while asking for SD always plays.
def _client_widevine_level():
    level = (os.environ.get('KODI_PROXY_WIDEVINE') or 'L3').strip().upper()
    return level if level in ('L1', 'L2', 'L3') else 'L3'

def CryptoSession_init(self, UUID, cipherAlgorithm, macAlgorithm):
    self._uuid = UUID

def CryptoSession_GetPropertyString(self, name):
    # Kodi answers 'securityLevel' from the platform's MediaDrm; we answer for the client.
    if str(name) == 'securityLevel':
        return _client_widevine_level()
    return ''

xbmcdrm.CryptoSession.__init__ = CryptoSession_init
xbmcdrm.CryptoSession.GetPropertyString = CryptoSession_GetPropertyString


def _setting_overrides():
    """Settings forced for this run only, as "id=value" pairs separated by ";".

    An addon that caches a decision in its own config cannot be steered by the DRM
    probe alone - plugin.video.amazon-test writes autoWV=1 after detecting once and
    from then on reads the stored wvl1_device - so a per-run override has the last
    word. These are applied after settings.json is read and are deliberately NOT
    written back: the next run must be free to decide differently.
    """
    raw = os.environ.get('KODI_PROXY_SETTINGS') or ''
    out = {}
    for pair in raw.split(';'):
        if '=' in pair:
            key, _, value = pair.partition('=')
            key = key.strip()
            if key:
                out[key] = value.strip()
    return out


xbmcaddon.Addon.__init__ = Addon_init
xbmcaddon.Addon.getLocalizedString = Addon_getLocalizedString
xbmcaddon.Addon.openSettings = Addon_openSettings
xbmcaddon.Addon.getSetting = Addon_getSetting
xbmcaddon.Addon.setSetting = Addon_setSetting
xbmcaddon.Addon.getAddonInfo = Addon_getAddonInfo

## xbmcgui ##

def get_input(text, default=''):
    if SETTINGS['interactive']:
        return input(text)
    else:
        _print(text)
        return default

def _print(text):
    print(text, file=sys.stderr)

    # if SETTINGS['interactive'] or SETTINGS['debug']:
    #     print(text)

def Dialog_yesno(self, heading, line1, line2="", line3="", nolabel="No", yeslabel="Yes", autoclose=0):
    _print("{}\n{} {} {}\n0: {}\n1: {}".format(heading, line1, line2, line3, nolabel, yeslabel))
    return int(get_input('Select: ', '0').strip()) == 1

def Dialog_ok(self, heading, line1, line2="", line3=""):
    get_input('\n{}\n {} {} {} [OK]'.format(heading, line1, line2, line3))
    return True

def Dialog_textviewer(self, heading, message):
    get_input('\n{}\n {} [OK]'.format(heading, message))
    return True

def Dialog_notification(self, heading, message, icon="", time=0, sound=True):
    _func_print('Notification', locals())

def Dialog_select(self, heading, list, autoclose=0, preselect=-1, useDetails=False):
    _print('-1: Cancel')

    for idx, item in enumerate(list):
        try:
            label = _as_text(item.getLabel())
        except:
            label = item

        _print('{}: {}'.format(idx, label))

    return int(get_input('{}: '.format(heading), preselect))

def Dialog_input(self, heading, defaultt="", type=0, option=0, autoclose=0):
    return get_input('{0} ({1}): '.format(heading, defaultt)).strip() or defaultt

def Dialog_numeric(self, type, heading, defaultt="", bHiddenInput=False):
    return get_input('{0} ({1}): '.format(heading, defaultt)).strip() or defaultt

def DialogProgress_create(self, heading, line1="", line2="", line3=""):
    _print('{}\n{} {} {}'.format(heading, line1, line2, line3))

def Dialog_browseSingle(self, type, heading, shares, mask='', useThumbs=False, treatAsFolder=False, defaultt=''):
    return get_input('{0} ({1}): '.format(heading, defaultt)).strip() or defaultt

def ListItem_init(self, label="", label2="", iconImage="", thumbnailImage="", path="", offscreen=False):
    self._data = defaultdict(dict)
    _locals = locals()
    _locals.pop('self')
    self._data.update(_locals)

def ListItem_setLabel(self, label):
    self._data['label'] = label

def ListItem_getLabel(self):
    return self._data.get('label', '')

def ListItem_setArt(self, dictionary):
    self._data['art'] = dictionary

def ListItem_setInfo(self, type, infoLabels):
    self._data['info'][type] = infoLabels

def ListItem_addStreamInfo(self, cType, dictionary):
    self._data['stream_info'][cType] = dictionary

def ListItem_addContextMenuItems(self, items, replaceItems=False):
    self._data['context'] = items

def ListItem_setProperty(self, key, value):
    self._data['property'][key] = value

def ListItem_getProperty(self, key):
    return self._data['property'].get(key, '')

def ListItem_setPath(self, path):
    self._data['path'] = path

def ListItem_getPath(self):
    return self._data.get('path', '')

def ListItem_str(self):
    return str(json.loads(json.dumps(self._data)))

def ListItem_repr(self):
    return self.__str__()

def Window_init(self, existingWindowId=-1):
    self._window_id   = existingWindowId
    self._window_path = os.path.join(tmp_dir, 'window-{}.json'.format(self._window_id))

    try:
        with open(self._window_path) as f:
            self._win_data = json.loads(f.read())
    except:
        self._win_data = {}

def Window_getProperty(self, key):
    return self._win_data.get(key, "")

def Window_setProperty(self, key, value):
    self._win_data[key] = value
    self.save()

def Window_clearProperty(self, key):
    self._win_data.pop(key, None)
    self.save()

def Window_save(self):
    with open(self._window_path, 'w') as f:
        f.write(json.dumps(self._win_data))

xbmcgui.Dialog.yesno = Dialog_yesno
xbmcgui.Dialog.ok = Dialog_ok
xbmcgui.Dialog.textviewer = Dialog_textviewer
xbmcgui.Dialog.notification = Dialog_notification
xbmcgui.Dialog.input = Dialog_input
xbmcgui.Dialog.numeric = Dialog_numeric
xbmcgui.DialogProgress.create = DialogProgress_create
xbmcgui.DialogProgress.iscanceled = lambda self:False
xbmcgui.Dialog.select = Dialog_select
xbmcgui.Dialog.browseSingle = Dialog_browseSingle

xbmcgui.ListItem.__init__ = ListItem_init
xbmcgui.ListItem.setLabel = ListItem_setLabel
xbmcgui.ListItem.getLabel = ListItem_getLabel
xbmcgui.ListItem.setArt = ListItem_setArt
xbmcgui.ListItem.setInfo = ListItem_setInfo
xbmcgui.ListItem.addStreamInfo = ListItem_addStreamInfo
xbmcgui.ListItem.addContextMenuItems = ListItem_addContextMenuItems
xbmcgui.ListItem.setProperty = ListItem_setProperty
xbmcgui.ListItem.getProperty = ListItem_getProperty
xbmcgui.ListItem.setPath = ListItem_setPath
xbmcgui.ListItem.getPath = ListItem_getPath
xbmcgui.ListItem.__str__ = ListItem_str
xbmcgui.ListItem.__repr__ = ListItem_repr

xbmcgui.Window.__init__ = Window_init
xbmcgui.Window.getProperty = Window_getProperty
xbmcgui.Window.setProperty = Window_setProperty
xbmcgui.Window.clearProperty = Window_clearProperty
xbmcgui.Window.save = Window_save

def edit_settings(addon_id, pairs):
    """Read or write an addon's settings.json the way Kodi's settings dialog would.

    Kodi has a dialog for this; headless, the file was the only interface, and JSON is a poor
    one to type into - a password holding a backslash or a quote is a parse error, and the
    whole file was lost to it. Here the values arrive as arguments and json.dump does the
    escaping, so there is nothing to get wrong:

        proxy.py settings plugin.video.iplayerwww
        proxy.py settings plugin.video.iplayerwww bbc_id_enabled=true bbc_id_username=you@x.com
        proxy.py settings plugin.video.iplayerwww bbc_id_password=-     (prompts, no echo)
    """
    if not addon_id:
        raise ProxyException('usage: {} settings <addon_id> [key=value ...]'.format(cmd))

    if not os.path.isdir(os.path.join(addons_dir, addon_id)):
        raise ProxyException('{} is not installed'.format(addon_id))

    values = []
    for pair in pairs:
        key, sep, value = pair.partition('=')
        key = key.strip()
        if not sep or not key:
            raise ProxyException('expected key=value, got "{}"'.format(pair))
        if value == '-':
            value = getpass.getpass('{}: '.format(key))
        values.append((key, value))

    addon = xbmcaddon.Addon(addon_id)
    path = os.path.join(addon._info['profile'], 'settings.json')

    if values and addon._unreadable:
        # Asked to write, with a file we refused to read. Keep it, under a name that says
        # what it is, and start the new one from this addon's defaults plus what was asked.
        bad = path + '.bad'
        os.replace(path, bad)
        _print('{} would not parse; kept as {}'.format(os.path.basename(path), os.path.basename(bad)))
        addon._unreadable = None
        _save_settings(addon)

    declared = set(addon._settings)
    for key, value in values:
        if key in getattr(addon, '_stored', {}):
            _print('NOTE: {} is forced for this run by KODI_PROXY_SETTINGS; not written'.format(key))
            continue
        if key not in declared:
            _print('NOTE: {} is not a setting {} declares - writing it anyway'.format(key, addon_id))
        addon.setSetting(key, value)

    if values:
        _print('wrote {}'.format(path))

    return {k: v for k, v in sorted(addon._settings.items())}


def fetch_art(url, addon_id=None):
    """Download one art image and print the local file path it was cached to.

    Some services answer 406 Not Acceptable to a plain http client on any image not already
    in their CDN edge cache (Paramount+ does), while serving the addon's own session fine.
    A JSON client that cannot fetch the art itself can shell out to this instead, which
    fetches it the way Kodi would - through the addon http stack, with whatever headers the
    addon attached to the art path.
    """
    bare, _, header_blob = url.partition('|')
    headers = dict(parse_qsl(header_blob)) if header_blob else {}

    local_path = art_cache_path(bare)
    art_cache = os.path.dirname(local_path)
    if not os.path.exists(art_cache):
        os.makedirs(art_cache)

    if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
        print(local_path)
        return

    addon_id = addon_id or _art_session_addon()
    if not addon_id:
        raise ProxyException('No addon available to fetch art with')

    addon_path = os.path.join(addons_dir, addon_id)
    _opath, _ocwd = sys.path[:], os.getcwd()
    try:
        load_dependencies(addon_id, install_missing=True)
        sys.path.insert(0, addon_path)
        os.chdir(addon_path)
        sys.argv = ['plugin://{}/'.format(addon_id), 1, '', 'resume:false']

        from slyguy.session import Session
        resp = Session(headers=headers).get(bare, timeout=30)
        if not resp.ok:
            raise ProxyException('Art fetch returned {} for {}'.format(resp.status_code, bare))

        with open(local_path, 'wb') as f:
            f.write(resp.content)
    finally:
        sys.path = _opath
        os.chdir(_ocwd)

    print(local_path)


def art_cache_path(url):
    """The file fetch_art caches the given art url to (whether or not it exists yet)."""
    bare = url.split('|')[0]
    extension = os.path.splitext(urlsplit(bare).path)[1]
    if not extension or len(extension) > 5:
        extension = '.img'
    return os.path.join(SETTINGS['userdata'], 'art_cache',
                        hashlib.sha1(bare.encode('utf-8')).hexdigest() + extension)


def prefetch_art(urls, budget):
    """Fetch the art urls that aren't cached yet, in parallel, giving up after budget seconds.

    Called while a listing is still inside its addon's context, so the addon's own http session
    is available - which matters because some CDNs refuse other clients (see fetch_art). One
    process fetching the whole listing is far cheaper than the client shelling out per image,
    and whatever does not make the budget simply stays a remote url for the client to handle.
    """
    urls = [url for url in urls if not os.path.exists(art_cache_path(url))]
    if not urls:
        return

    try:
        # Only addons with a slyguy session prefetch. Their CDNs (Paramount's) refuse the client's
        # own http stack, so fetching here is the only way the art arrives at all. For everything
        # else the client fetches images itself, in parallel with rendering - doing it here would
        # just move that cost into the listing and delay the first paint.
        from slyguy.session import Session
    except ImportError:
        return

    session = Session()

    def fetch_one(url):
        return session.get(url, timeout=20).content

    art_cache = os.path.join(SETTINGS['userdata'], 'art_cache')
    if not os.path.exists(art_cache):
        os.makedirs(art_cache)

    deadline = time.time() + budget

    def fetch(url):
        if time.time() > deadline:
            return
        try:
            content = fetch_one(url)
            if content:
                local_path = art_cache_path(url)
                with open(local_path + '.part', 'wb') as f:
                    f.write(content)
                os.replace(local_path + '.part', local_path)
        except Exception as e:
            log('art prefetch failed for {}: {}'.format(url, e))

    pool = ThreadPool(8)
    try:
        pool.map(fetch, remove_duplicates(urls))
    finally:
        pool.close()


def remove_duplicates(values):
    seen = set()
    return [v for v in values if not (v in seen or seen.add(v))]


def _art_session_addon():
    """An installed addon whose http session can be used to fetch art (any slyguy plugin)."""
    for addon_id in sorted(os.listdir(addons_dir)):
        addon_xml = os.path.join(addons_dir, addon_id, 'addon.xml')
        if not os.path.exists(addon_xml):
            continue
        with open(addon_xml, encoding='utf-8', errors='replace') as f:
            xml = f.read()
        if 'script.module.slyguy' in xml and 'xbmc.python.pluginsource' in xml:
            return addon_id
    return None


## xbmcplugin ##
KODI_MARKUP = re.compile(r'\[/?(?:B|I|LIGHT|UPPERCASE|LOWERCASE|CAPITALIZE|COLOR\b[^]]*)]', re.I)


def _as_text(value):
    """Decode a bytes value an addon handed us where Kodi expects a string.

    Kodi's own bindings accept either - plugin.video.amazon-test stores the Prime profile
    name as `p['name'].encode('utf-8')` and uses it as a list item label - so bytes reaching
    json.dumps killed the whole listing with "Object of type bytes is not JSON
    serializable", and the plain-text outputs would have printed it as b'...'."""
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return value


def _strip_markup(text):
    """Drop Kodi's own markup ("[B]Collection: ...[/B]") from text meant for a JSON client."""
    text = _as_text(text)
    if not isinstance(text, str):
        return text
    return KODI_MARKUP.sub('', text).replace('[CR]', '\n')


def _is_playable(url, is_folder, data):
    """Whether a row plays directly.

    slyguy marks its playable paths with _play=1, but that is its own convention. Kodi's own is
    the IsPlayable property, which every other addon sets - without reading it, every episode an
    addon listed looked neither playable nor a folder, and a client with nothing to do with such
    a row (NextPVR skips them) showed an empty list.
    """
    if '_play=1' in url:
        return True

    for key, value in dict(data.get('property', {})).items():
        if key.lower() == 'isplayable':
            return str(value).strip().lower() == 'true'

    return False


def _json_info(info):
    # the label was always cleaned, info.title never was - and a client that prefers the title
    # (NextPVR does) showed the raw markup instead
    return {key: _strip_markup(value) for key, value in dict(info).items()}


def _json_art(art):
    # Kodi allows "url|header=value" on art paths (slyguy appends a user-agent to
    # every image). A plain HTTP image loader treats the whole string as the URL and
    # fails, so hand the client just the URL.
    cleaned = {}
    for key, value in dict(art or {}).items():
        if not value:
            continue

        if isinstance(value, str):
            # "resource://<addon id>/<path>" is Kodi's own VFS: an image inside an installed
            # resource addon. A JSON client cannot fetch that scheme, so hand it the file.
            if value.lower().startswith('resource://'):
                parts = value[len('resource://'):].split('/')
                local = os.path.join(addons_dir, parts[0], 'resources', *parts[1:])
                if not os.path.exists(local):
                    continue
                value = local

            # bare "DefaultFolder.png" and friends are skin built-ins that only exist inside Kodi
            elif '/' not in value and '\\' not in value and value.lower().startswith('default'):
                continue

        if isinstance(value, str) and value.lower().startswith(('http', 'plugin')):
            value = value.split('|')[0]
            # an image "proxy.py art" has already fetched is handed back as a local file, so a
            # client that cannot fetch these urls itself only has to go remote once per image
            if value.lower().startswith('http'):
                value = _ART_CACHED.get(value) or value
        cleaned[key] = value
    return cleaned


class _ArtCacheLookup(dict):
    """url -> local file, for art already in the cache. Misses are remembered as None."""

    def get(self, url, default=None):
        if url not in self:
            local = art_cache_path(url)
            self[url] = local if os.path.exists(local) else None
        return dict.get(self, url) or default


_ART_CACHED = _ArtCacheLookup()

def _init_data():
    return {'items': [], 'sort': [], 'content': '', 'category': ''}

DATA = _init_data()

def addDirectoryItem(handle, url, listitem, isFolder=False, totalItems=0):
    global DATA
    DATA['items'].append((url, listitem, isFolder))
    return True

def addDirectoryItems(handle, items, totalItems=0):
    global DATA
    for item in items:
        DATA['items'].append(item)
    return True

def endOfDirectory(handle, succeeded=True, updateListing=False, cacheToDisc=True):
    global DATA, last_path, next_path

    if SETTINGS['proxy_type'] == KODI:
        for item in DATA['items']:
            print(item[0])

        return

    elif SETTINGS['proxy_type'] == JSON:
        budget = float(SETTINGS['art_prefetch'] or 0)
        if budget > 0:
            urls = []
            for item in DATA['items']:
                for value in dict(getattr(item[1], '_data', {}).get('art', {})).values():
                    if value and isinstance(value, str) and value.lower().startswith('http'):
                        urls.append(value.split('|')[0])
            if urls:
                prefetch_art(urls, budget)

        rows = []
        for item in DATA['items']:
            url = item[0]
            li = item[1]
            is_folder = item[2] if len(item) > 2 else False

            data = getattr(li, '_data', {})
            rows.append({
                'label': _strip_markup(li.getLabel() or '').strip(),
                'url': url,
                'is_folder': bool(is_folder),
                'is_playable': _is_playable(url, is_folder, data),
                'art': _json_art(data.get('art')),
                'info': {k: _json_info(v) for k, v in dict(data.get('info', {})).items()},
            })

        print(json.dumps(rows, ensure_ascii=False))
        return

    elif SETTINGS['proxy_type'] == TV_GRAB:
        for item in DATA['items']:
            print(unquote_plus(item[0]))
        sys.exit(200)

    if not succeeded:
        return

    if SETTINGS['debug']:
        _print('Title: {category}\nContent: {content}'.format(**DATA))

    if last_path:
        DATA['items'].insert(0, [last_path, xbmcgui.ListItem(label='BACK')])

    FORMAT_TAGS = ['B', 'COLOR']
    for idx, item in enumerate(DATA['items']):
        label = _as_text(item[1].getLabel())
        for tag in FORMAT_TAGS:
            label = re.sub(r'\[/?{}.*?]'.format(tag), '', label)

        _print("{}: {}".format(idx, label))

    index = int(get_input('\nSelect: ', -1))
    if index >= 0:
        selected = DATA['items'][index]
        url = selected[0]
        DATA = _init_data()
        next_path = url

def setResolvedUrl(handle, succeeded, listitem):
    log("Resolved: {0}".format(listitem))

    if SETTINGS['proxy_type'] == TVHEADEND:
        output_tvh(listitem)
    elif SETTINGS['proxy_type'] == HTTP:
        output_http(listitem)
    elif SETTINGS['proxy_type'] == TV_GRAB:
        output_tv_grab(listitem)
    elif SETTINGS['proxy_type'] == JSON:
        output_json(listitem)
    else:
        output_shell(listitem)

def output_json(listitem):
    path = listitem.getPath()

    if '|' in path:
        url, headers = path.split('|', 1)
        headers = dict(parse_qsl(headers))
    else:
        url, headers = path, {}

    data = getattr(listitem, '_data', {})
    print(json.dumps({
        'url': url,
        'headers': headers,
        'label': (_as_text(listitem.getLabel()) or '').strip(),
        'properties': dict(data.get('property', {})),
    }, ensure_ascii=False))
    sys.exit(200)

def output_tv_grab(listitem):
    print(listitem.getPath())
    sys.exit(200)

def output_http(listitem):
    raise Exception('Replace me!')

def output_shell(listitem):
    path = listitem.getPath()

    if '|' in path:
        url, headers = path.split('|')
    else:
        url, headers = path, ''

    _print('URL: {}'.format(url))
    _print('Headers: {}'.format(headers))

def output_tvh(listitem):
    path = listitem.getPath()
    name = (_as_text(listitem.getLabel()) or '').strip()

    def escape(value):
        return value.replace('"', r'\"')

    if '|' in path:
        url, headers = path.split('|')
        _headers = parse_qsl(headers)
        headers = ' -headers "'
        for pair in _headers:
            headers += '{key}: {value}\r\n'.format(key=escape(pair[0]), value=escape(pair[1]))
        headers += '"'
    else:
        url, headers = path, ''

    seek = listitem.getProperty('ResumeTime')
    if seek:
        seek = ' -ss {}'.format(seek)

    if name:
        name = ' -metadata service_name="{}"'.format(escape(name))

    print('-loglevel fatal -probesize 10M -analyzeduration 0 -fpsprobesize 0{headers}{seek} -i "{url}"{name}'.format(headers=headers, seek=seek, url=url, name=name))
    sys.exit(200)

def addSortMethod(handle, sortMethod, label2Mask=""):
    global DATA
    DATA['sort'].append(sortMethod)

def setContent(handle, content):
    global DATA
    DATA['content'] = content

def setPluginCategory(handle, category):
    global DATA
    DATA['category'] = category

def platform_system():
    return 'kodi.proxy'

platform.system = platform_system
xbmcplugin.addDirectoryItem = addDirectoryItem
xbmcplugin.addDirectoryItems = addDirectoryItems
xbmcplugin.endOfDirectory = endOfDirectory
xbmcplugin.setResolvedUrl = setResolvedUrl
xbmcplugin.addSortMethod = addSortMethod
xbmcplugin.setContent = setContent
xbmcplugin.setPluginCategory = setPluginCategory

## xbmcvfs ##

def exists(path):
    return os.path.exists(path)

def mkdir(path):
    return os.mkdir(path)

def mkdirs(path):
    return os.makedirs(path, exist_ok=True)

def delete(file):
    return os.remove(file)

def copy(src, dst):
    return shutil.copy(src, dst)

def listdir(path):
    if path.startswith('plugin://'):
        output = run_plugin(unquote_plus(path))
        return [], [x for x in output if x]
    else:
        return [], os.listdir(path)

xbmcvfs.exists = exists
xbmcvfs.copy = copy
xbmcvfs.mkdir = mkdir
xbmcvfs.mkdirs = mkdirs
xbmcvfs.delete = delete
xbmcvfs.listdir = listdir

if __name__ == "__main__":
    if get_argv(1, '') == 'art':
        # fetch one artwork url through an addon session and print its local path
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except AttributeError:
            pass
        try:
            fetch_art(get_argv(2, ''), get_argv(3, '') or None)
        except ProxyException as e:
            _print(str(e))
            sys.exit(1)
    elif get_argv(1, '') == 'settings':
        # read or write one addon's settings.json without hand-editing JSON
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except AttributeError:
            pass
        try:
            print(json.dumps(edit_settings(get_argv(2, ''), sys.argv[3:]),
                             ensure_ascii=False, indent=4))
        except ProxyException as e:
            _print(str(e))
            sys.exit(1)
    elif get_argv(1, '') == 'addons':
        # list installed addons as JSON. Pass "all" to include modules/repos.
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except AttributeError:
            pass
        plugins_only = get_argv(2, '') != 'all'
        print(json.dumps(list_addons(plugins_only=plugins_only), ensure_ascii=False, indent=2))
    else:
        try:
            menu(get_argv(1, ''), get_argv(2, 'default'))
        except ProxyException as e:
            print(str(e))
