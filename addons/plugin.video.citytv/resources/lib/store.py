"""Persistent JSON state (Bell Media tokens, channel and catalog caches).

Written atomically (per-process/thread temp file + os.replace) so a crash, or the client running
several listings at once, never leaves a half-written file.
"""
import json
import os
import threading

import xbmcaddon

_FILE = 'credentials.json'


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


def _path(name=_FILE):
    return os.path.join(_folder(), name)


def load(name=_FILE):
    try:
        with open(_path(name), 'r', encoding='utf-8') as f:
            return json.load(f)
    except (IOError, ValueError):
        return {}


def save(data, name=_FILE):
    path = _path(name)
    tmp = '{}.{}.{}.tmp'.format(path, os.getpid(), threading.get_ident())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def delete(name=_FILE):
    try:
        os.remove(_path(name))
    except OSError:
        pass
