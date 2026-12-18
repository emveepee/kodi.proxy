"""Persistent JSON state (device id, Adobe client registration, provider profile).

Written atomically (per-process temp file + os.replace) so a crash, or the client running several
listings at once, never leaves a half-written file.
"""
import json
import os
import uuid

import xbmcaddon

_FILE = 'credentials.json'


_FOLDER = []


def _folder():
    # resolved once per process: under kodi.proxy every xbmcaddon.Addon() rewrites settings.json, and
    # concurrent listings reading it mid-write print an error onto the JSON output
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
    tmp = '{}.{}.tmp'.format(path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def device_id(state):
    """Stable device id; Adobe ties the provider authentication to it, so never regenerate."""
    if not state.get('device_id'):
        state['device_id'] = str(uuid.uuid4())
        save(state)
    return state['device_id']
