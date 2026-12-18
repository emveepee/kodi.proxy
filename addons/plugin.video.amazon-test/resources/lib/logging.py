# -*- coding: utf-8 -*-
import os
import time
from inspect import currentframe, getframeinfo
from os.path import join as OSPJoin, basename as opb

import xbmc, xbmcvfs

from .common import Globals, Settings

_g = Globals()
_s = Settings()

_LEVEL_NAMES = {xbmc.LOGDEBUG: 'DEBUG', xbmc.LOGINFO: 'INFO', xbmc.LOGWARNING: 'WARNING',
                xbmc.LOGERROR: 'ERROR', xbmc.LOGFATAL: 'FATAL'}


def _fileLog(msg, level):
    """ Mirror the message to a file.

    xbmc.log is a no-op outside Kodi, so without this every Log() call in the
    addon is discarded and addon-side failures leave no trace at all. Browses
    run as concurrent processes, so open/append/close per line and tag each
    with a pid to keep interleaved writes readable.
    """
    try:
        with open(OSPJoin(_g.LOG_PATH, 'avod_debug.log'), 'a', encoding='utf-8') as f:
            f.write('[{}] [{}] {} {}\n'.format(time.strftime('%H:%M:%S'), os.getpid(),
                                               _LEVEL_NAMES.get(level, level), msg))
    except Exception:
        pass  # logging must never be the thing that breaks a browse


def Log(msg, level=xbmc.LOGINFO):
    if level == xbmc.LOGDEBUG and _s.logging:
        level = xbmc.LOGINFO
    fi = getframeinfo(currentframe().f_back)
    msg = f"[{_g.__plugin__}]{('' if not _s.logging else f' {opb(fi.filename)}:{fi.lineno}')} {msg}"
    xbmc.log(msg, level)
    if _s.logging:
        _fileLog(msg, level)


Log.DEBUG = xbmc.LOGDEBUG
Log.ERROR = xbmc.LOGERROR
Log.FATAL = xbmc.LOGFATAL
Log.INFO = xbmc.LOGINFO
Log.WARNING = xbmc.LOGWARNING


def LogCaller():
    frame = currentframe().f_back
    fcaller = getframeinfo(frame.f_back)
    fcallee = getframeinfo(frame)
    msg = f'[{_g.__plugin__}] {opb(fcallee.filename)}:{fcallee.lineno} called from: {opb(fcaller.filename)}:{fcaller.lineno}'
    xbmc.log(msg, Log.INFO)


def WriteLog(data, fn='avod', force=False, comment=None):
    if not _s.logging and not force:
        return

    cnt = 0
    while True:
        file = f"{fn}{cnt * -1 if cnt > 0 else ''}.log"
        path = OSPJoin(_g.LOG_PATH, file)
        if not xbmcvfs.exists(path):
            break
        cnt += 1
    logfile = xbmcvfs.File(path, 'w')
    if comment:
        logfile.write(comment)
    logfile.write(data)
    logfile.close()
    Log(f'Saved Log with filename “{file}”', Log.DEBUG)


def LogJSON(o, comment=None, optionalName=None):
    from json import dump

    if (not o) or (not _s.json_dump):
        return
    from codecs import open as co
    from datetime import datetime
    try:
        LogJSON.counter += 1
    except:
        LogJSON.counter = 0
    fn = '{}_{}{}.json'.format(
        datetime.now().strftime('%Y%m%d_%H%M%S%f'),
        LogJSON.counter,
        '_' + optionalName if optionalName else ''
    )
    with co(OSPJoin(_g.LOG_PATH, fn), 'w+', 'utf-8') as f:
        if comment:
            f.write(f'/* {comment} */\n')
        dump(o, f, sort_keys=True, indent=4)
        Log(f'Saved JSON data with filename “{fn}”', Log.DEBUG)


def createZIP():
    from zipfile import ZipFile, ZIP_DEFLATED
    from datetime import datetime
    from .common import translatePath, getString

    kodilog = OSPJoin(translatePath('special://logpath'), 'kodi.log')
    arcfile = OSPJoin(_g.DATA_PATH, f"logfiles_{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip")
    arccmp = {'compresslevel': 5} if _g.KodiVersion >= 19 else {}
    arc = ZipFile(arcfile, 'w', ZIP_DEFLATED, **arccmp)

    for fn in xbmcvfs.listdir(_g.LOG_PATH)[1]:
        arc.write(OSPJoin(_g.LOG_PATH, fn), arcname=(OSPJoin('log', fn)))
    arc.write(kodilog, arcname='kodi.log')
    arc.close()
    _g.dialog.notification(_g.__plugin__, getString(30281).format(arcfile))
    Log(f'Archive created at {arcfile}', Log.DEBUG)


def removeLogs():
    for fn in xbmcvfs.listdir(_g.LOG_PATH)[1]:
        xbmcvfs.delete(OSPJoin(_g.LOG_PATH, fn))
    Log('Logfiles removed', Log.DEBUG)