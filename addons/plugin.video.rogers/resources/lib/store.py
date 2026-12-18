"""Persistent JSON state - the device token and the channel cache.

Written atomically (temp file + os.replace) so a crash, or the client running several listings
at once, never leaves a half-written file behind.
"""
import json
import os
import threading

import xbmcaddon

_FILE = 'session.json'
_LOCK = threading.Lock()
_FOLDER = []


def _folder():
    # resolved once per process: under kodi.proxy every xbmcaddon.Addon() rewrites settings.json
    if not _FOLDER:
        folder = xbmcaddon.Addon().getAddonInfo('profile')
        try:
            from xbmcvfs import translatePath
            folder = translatePath(folder)
        except ImportError:
            pass
        os.makedirs(folder, exist_ok=True)
        _FOLDER.append(folder)
    return _FOLDER[0]


def path(name=_FILE):
    return os.path.join(_folder(), name)


def load(name=_FILE):
    try:
        with open(path(name), 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(data, name=_FILE):
    tmp = path(name) + '.%d.tmp' % os.getpid()
    with _LOCK:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.replace(tmp, path(name))


def update(**fields):
    data = load()
    data.update(fields)
    save(data)
    return data


def clear(name=_FILE):
    try:
        os.remove(path(name))
    except OSError:
        pass
