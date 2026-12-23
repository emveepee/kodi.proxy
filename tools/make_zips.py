#!/usr/bin/env python3
"""Build the release zips: the proxy on its own, and one zip per addon.

A user should never have to take the whole repository. `kodi.proxy-<ver>.zip`
holds the proxy and nothing else; each `<addon.id>-<version>.zip` holds one
addon, laid out the way Kodi's "install from zip" expects - the addon's own
folder at the root of the archive - so the same file works both through the
proxy and in a real Kodi.

    python tools/make_zips.py              # everything, into dist/
    python tools/make_zips.py plugin.video.cbc   # just these

Account data is excluded by pattern, not by trust: see SKIP_NAMES. A zip is
refused outright if a credential file slips through, because publishing one is
not an error you get to undo.
"""
import os
import sys
import zipfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, 'dist')

# The proxy itself. Everything else in the tree is an addon, a doc or a tool.
CORE = ['proxy.py', 'proxy', 'server.py', 'channels.py', 'config.ini',
        'iptv_merge.m3u8.sh', 'tv_grab_iptv_merge', 'tvh.sh', 'README.md', 'lib', 'docker',
        'tools/patch_slyguy.py']

# Addon-shaped parts of the proxy, not addons anyone chose to install. Every video
# addon here declares some of them in its <requires>, and load_dependencies refuses
# to start an addon whose dependency is missing - so leaving them to be fetched
# separately means every addon fails until all of them are present. They ship
# inside kodi.proxy.zip instead, and get no archive of their own.
STUB_ADDONS = ['inputstream.adaptive',
               'script.module.requests',
               'script.module.routing',
               'script.module.inputstreamhelper',
               'script.module.pytz',
               'script.module.tzlocal',
               'resource.images.iplayerwww']

SKIP_DIRS = {'__pycache__', '.git', '.github', '.vs', '.vscode', '.claude',
             'addon_data', 'tests', 'patch10'}

# Names that mean account data, wherever they turn up.
SKIP_NAMES = {'credentials.json', 'accounts.lst', 'msl_data.json', 'device_esn.txt',
              'settings.db', 'settings.json', 'nfauthentication.key'}

SKIP_EXT = {'.pyc', '.pyo', '.log', '.ts', '.orig', '.rej', '.pfx'}

# Artwork. It is the bulk of most addon zips, so it is left out, except for the one
# icon each addon.xml names: clients show that in their list of installed addons.
ART_EXT = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg', '.ico'}


def is_art(name):
    return os.path.splitext(name.lower())[1] in ART_EXT


def suspicious(name):
    low = name.lower()
    if low in SKIP_NAMES:
        return True
    if 'session' in low and low.endswith('.json'):
        return True
    if low.endswith('.cookies') or '.bak' in low:
        return True
    ext = os.path.splitext(low)[1]
    return ext in SKIP_EXT or ext in ART_EXT


def declared_icon(base):
    try:
        icon = ET.parse(os.path.join(base, 'addon.xml')).getroot().findtext('.//assets/icon')
    except Exception:
        return None
    return os.path.normpath(icon.strip()) if icon and icon.strip() else None


def walk(base):
    """Every file under base worth shipping, as (absolute, relative-to-base)."""
    icon = declared_icon(base)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, base)
            if suspicious(fn) and not (rel == icon and is_art(fn)):
                continue
            yield full, rel


def write_zip(path, members):
    os.makedirs(DIST, exist_ok=True)
    for _, arc in members:
        if suspicious(os.path.basename(arc)) and not is_art(arc):
            raise SystemExit('refusing to write %s: %s looks like account data' % (path, arc))
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for full, arc in members:
            z.write(full, arc)
    print('%-44s %6.1f KiB  %d files' % (os.path.basename(path),
                                        os.path.getsize(path) / 1024.0, len(members)))


def addon_version(addon_dir):
    try:
        return ET.parse(os.path.join(addon_dir, 'addon.xml')).getroot().get('version') or '0.0.0'
    except Exception:
        return None


# Marks a zip as built here. Without it these filenames collide with upstream's
# own: ours would be plugin.video.amazon-test-1.2.3.zip, and so is Sandmann79's
# release of the same version - a different zip, since ours carries local changes.
BUILD_TAG = 'kodiproxy'


def file_version(ver):
    """The version as a filename: 1.2.3+matrix.1 -> 1.2.3-kodiproxy.

    Everything after '+' is semver build metadata, and Kodi's addons use it to say
    which Kodi a release was packaged for - matrix is Kodi 19. It is noise in a list
    of downloads, so it comes out, and -kodiproxy goes on so the name cannot be
    mistaken for the upstream zip it is built from.

    addon.xml is untouched either way: that is the version Kodi reads, and it stays
    exactly as upstream wrote it, so nothing here diverges from the original.
    """
    return '%s-%s' % (ver.split('+', 1)[0] or ver, BUILD_TAG)


def build_addon(addon_id):
    base = os.path.join(ROOT, 'addons', addon_id)
    ver = addon_version(base)
    if ver is None:
        print('skip %s: no readable addon.xml' % addon_id)
        return
    members = [(f, os.path.join(addon_id, rel)) for f, rel in walk(base)]
    write_zip(os.path.join(DIST, '%s-%s.zip' % (addon_id, file_version(ver))), members)


def build_core():
    # KODI_PROXY_VERSION is how CI names a tagged build: the tag is already in hand
    # there, and asking git for it would mean fetching the whole history just to
    # learn something the runner was told. Falling back to describe keeps a local
    # build named after the commit.
    ver = (os.environ.get('KODI_PROXY_VERSION') or '').strip()
    if not ver:
        ver = '0.0.0'
        try:
            import subprocess
            ver = subprocess.check_output(['git', 'describe', '--tags', '--always'],
                                          cwd=ROOT, stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            pass
    members = []
    for item in CORE:
        full = os.path.join(ROOT, item)
        if os.path.isdir(full):
            members += [(f, os.path.join('kodi.proxy', item, rel)) for f, rel in walk(full)]
        elif os.path.isfile(full):
            members.append((full, os.path.join('kodi.proxy', item)))
    for item in STUB_ADDONS:
        full = os.path.join(ROOT, 'addons', item)
        if os.path.isdir(full):
            members += [(f, os.path.join('kodi.proxy', 'addons', item, rel))
                        for f, rel in walk(full)]
    write_zip(os.path.join(DIST, 'kodi.proxy-%s.zip' % ver), members)


def main(argv):
    if argv:
        for a in argv:
            build_addon(a)
        return
    build_core()
    addons = os.path.join(ROOT, 'addons')
    if os.path.isdir(addons):
        for d in sorted(os.listdir(addons)):
            if d in STUB_ADDONS:
                continue   # shipped inside kodi.proxy.zip
            if os.path.isfile(os.path.join(addons, d, 'addon.xml')):
                build_addon(d)


if __name__ == '__main__':
    main(sys.argv[1:])
