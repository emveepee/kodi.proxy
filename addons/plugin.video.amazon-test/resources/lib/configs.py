#!/usr/bin/env python
# -*- coding: utf-8 -*-
import os
import time
from os.path import join as OSPJoin


def getConfig(cfile, defvalue=''):
    cfgfile = OSPJoin(getConfig.configPath, cfile)
    if os.path.exists(cfgfile):
        with open(cfgfile, 'r', encoding='utf-8') as f:
            value = f.read()
        return value if value else defvalue
    return defvalue

def writeConfig(cfile, value):
    cfgfile = OSPJoin(writeConfig.configPath, cfile)
    cfglockfile = cfgfile + '.lock'

    os.makedirs(writeConfig.configPath, exist_ok=True)

    while True:
        if not os.path.exists(cfglockfile):
            with open(cfglockfile, 'w', encoding='utf-8') as l:
                l.write(str(time.time()))
            if value == '':
                if os.path.exists(cfgfile):
                    os.remove(cfgfile)
            else:
                # Write via a temp file + atomic replace. The lock above is
                # advisory (check-then-create), so two processes can still write
                # concurrently; writing in place lets a shorter payload leave the
                # tail of a longer one behind, producing a file that parses and
                # then has trailing bytes ("Extra data" from json.loads).
                tmpfile = f'{cfgfile}.{os.getpid()}.tmp'
                with open(tmpfile, 'w', encoding='utf-8') as f:
                    f.write(str(value))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmpfile, cfgfile)
            os.remove(cfglockfile)
            return True
        else:
            try:
                with open(cfglockfile, 'r', encoding='utf-8') as l:
                    modified = float('0' + l.read())
            except OSError:
                modified = 0
            if time.time() - modified > 0.1:
                os.remove(cfglockfile)

def langSettings(config_id):
    from .common import Globals
    _g = Globals()
    supported_langs = ['all', 'ar', 'bg', 'ca', 'cmn', 'cs', 'da', 'de', 'en', 'es', 'et', 'fi', 'fr', 'he', 'hi', 'hr', 'hu', 'is', 'it', 'ja',
                       'ko', 'lt', 'lv', 'nb', 'nl', 'pl', 'pt', 'ro', 'ru', 'sk', 'sl', 'sr', 'sv', 'ta', 'te', 'th', 'tr', 'uk', 'vi', 'yue']
    langs = getConfig(config_id, supported_langs[0])
    presel = [supported_langs.index(x) for x in langs.split(',') if x in supported_langs]
    sel = _g.dialog.multiselect('Languages', supported_langs, preselect=presel)

    if not sel is None:
        if len(sel) == 0:
            sel = supported_langs[0]
        elif 0 in sel and len(sel) > 1:
            sel.remove(0)
        langs = ','.join([supported_langs[x] for x in sel])
        writeConfig(config_id, langs)
        _g.addon.setSetting(config_id, langs)
