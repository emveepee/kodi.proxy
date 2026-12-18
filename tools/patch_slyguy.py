#!/usr/bin/env python3
"""Make an installed script.module.slyguy work under kodi.proxy.

SlyGuy's addons are not redistributed here - install them from his own repository,
which is how he asks for them to be installed, and then run this once:

    python tools/patch_slyguy.py

It changes one thing. slyguy.inputstream.install_widevine() gates playback on
finding and installing a Widevine CDM for the running platform. Under the proxy
there is no CDM to find: either the client that will play the stream has its own,
or the server decrypts. proxy.py already reports platform.system() as
'kodi.proxy', so the gate is told to stand aside when it sees that.

Safe to re-run: it does nothing if the patch is already in place. Run it again
after updating script.module.slyguy, since the update replaces the file.
"""
import io
import os
import re
import sys

REL = os.path.join('addons', 'script.module.slyguy', 'resources', 'modules',
                   'slyguy', 'inputstream.py')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MARKER = 'kodi.proxy patch'
ANCHOR = '    if KODI_VERSION < 18:'
FUNC = 'def install_widevine('

PATCH = """
    # kodi.proxy patch: the player supplies its own Widevine CDM, or the server
    # decrypts, so there is nothing to install here - resolve the stream instead.
    import platform as _platform
    if _platform.system() == 'kodi.proxy':
        return True

"""


def main(argv):
    path = argv[0] if argv else os.path.join(ROOT, REL)
    if not os.path.exists(path):
        sys.exit('not found: {}\nInstall script.module.slyguy from SlyGuy\'s repository first:\n'
                 '  https://www.matthuisman.nz/2020/02/slyguy-kodi-repository.html'.format(path))

    src = io.open(path, encoding='utf-8', newline='').read()

    if MARKER in src:
        print('already patched: {}'.format(path))
        return 0

    if src.count(ANCHOR) != 1:
        sys.exit('cannot patch: expected exactly one "{}", found {}.\n'
                 'This version of script.module.slyguy is laid out differently - patch it by '
                 'hand, or report it.'.format(ANCHOR.strip(), src.count(ANCHOR)))

    before = src[:src.index(ANCHOR)]
    if FUNC not in before or before.rindex(FUNC) < before.rfind('\ndef ') - 1:
        # the anchor must sit inside install_widevine, not some later function
        last_def = before.rfind('\ndef ')
        if last_def != -1 and not before[last_def + 1:].startswith(FUNC):
            sys.exit('cannot patch: the anchor is no longer inside {}...'.format(FUNC))

    io.open(path, 'w', encoding='utf-8', newline='').write(
        src.replace(ANCHOR, PATCH.lstrip('\n') + ANCHOR, 1))

    xml = os.path.join(os.path.dirname(path), '..', '..', '..', 'addon.xml')
    version = ''
    if os.path.exists(xml):
        m = re.search(r'id="script\.module\.slyguy"[^>]*?version="([^"]+)"',
                      io.open(xml, encoding='utf-8').read().replace('\n', ' '))
        if m:
            version = ' ' + m.group(1)
    print('patched script.module.slyguy{}: {}'.format(version, path))
    print('Re-run this after any update to script.module.slyguy.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
