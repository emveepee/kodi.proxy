#!/usr/bin/env python3
"""Build repo/, the Kodi repository that NextPVR and Kodi install addons from.

    python tools/make_repo.py

Run it after changing an addon, then commit repo/. An addon whose contents changed
must have a new version in its addon.xml: clients only compare versions, so the
build stops rather than replace a zip that is already published.
"""
import hashlib
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

import make_zips

ROOT = make_zips.ROOT
REPO = os.path.join(ROOT, 'repo')
DOCS = os.path.join(ROOT, 'docs', 'addons')
DOCS_URL = 'https://github.com/emveepee/kodi.proxy/blob/master/docs/addons/'
REPO_ADDON = 'repository.emveepee'
TEXT_EXT = {'.py', '.xml', '.po', '.md', '.txt', '.json', ''}


def read(path):
    with open(path, 'rb') as f:
        data = f.read()
    if os.path.splitext(path)[1].lower() in TEXT_EXT:
        data = data.replace(b'\r\n', b'\n')
    return data


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def zip_contents(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def write_zip(path, members):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in sorted(members):
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, members[name])


def build(addon_id, base):
    root = ET.fromstring(read(os.path.join(base, 'addon.xml')))
    if root.get('id') != addon_id:
        sys.exit('%s: addon.xml says id="%s"' % (addon_id, root.get('id')))

    members = {'%s/%s' % (addon_id, rel.replace(os.sep, '/')): read(full)
               for full, rel in make_zips.walk(base)}
    version = root.get('version')
    path = os.path.join(REPO, addon_id, '%s-%s.zip' % (addon_id, version))

    if not os.path.exists(path):
        write_zip(path, members)
        print('built     %s' % os.path.basename(path))
    elif zip_contents(path) == members:
        print('unchanged %s' % os.path.basename(path))
    else:
        sys.exit('%s changed but is still version %s: raise the version in its addon.xml'
                 % (addon_id, version))

    doc = os.path.join(DOCS, addon_id + '.md')
    if os.path.exists(doc):
        text = read(doc).decode('utf-8')
        text = re.sub(r'\]\((?!https?://|#|mailto:)([^)]+)\)',
                      lambda m: '](%s%s)' % (DOCS_URL, m.group(1)), text)
        write(os.path.join(REPO, addon_id, 'README.md'), text.encode('utf-8'))

    return root, members


def main():
    found = [(REPO_ADDON, os.path.join(ROOT, 'tools', REPO_ADDON))]
    addons = os.path.join(ROOT, 'addons')
    for addon_id in sorted(os.listdir(addons)):
        base = os.path.join(addons, addon_id)
        if addon_id.startswith('plugin.') and os.path.isfile(os.path.join(base, 'addon.xml')):
            found.append((addon_id, base))

    index = ET.Element('addons')
    for addon_id, base in found:
        root, members = build(addon_id, base)
        root.tail = '\n'
        index.append(root)
        if addon_id == REPO_ADDON:
            path = os.path.join(REPO, REPO_ADDON + '.zip')
            if not os.path.exists(path) or zip_contents(path) != members:
                write_zip(path, members)

    index.text = '\n'
    data = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' \
        + ET.tostring(index, encoding='utf-8').split(b'?>\n', 1)[-1] + b'\n'
    write(os.path.join(REPO, 'addons.xml'), data)
    write(os.path.join(REPO, 'addons.xml.md5'), hashlib.md5(data).hexdigest().encode('ascii'))
    write(os.path.join(REPO, '.gitattributes'), b'* -text\n')
    print('indexed   %d addons' % len(found))


if __name__ == '__main__':
    main()
