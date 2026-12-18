# SlyGuy's addons - Disney+, Paramount+ and the rest

**These addons are not in this repository, and will not be.** They carry no licence: every
`addon.xml` has an empty `<license></license>`, there is no LICENSE file in
[matthuisman/slyguy.addons](https://github.com/matthuisman/slyguy.addons), and the author
asks for them to be installed from his repository rather than from a zip. Redistributing
them here would be neither legal nor what he asked for.

They work through the proxy. Install them from the source, and if you use them,
**[support his work](https://www.matthuisman.nz/p/support-me.html)** - there is a Patreon
with supporter perks. He maintains a large number of these addons.

| | |
|---|---|
| Upstream | <https://slyguy.uk/.repo/> (mirror: <https://github.com/matthuisman/slyguy.addons>) |
| Installing | <https://www.matthuisman.nz/2020/02/slyguy-kodi-repository.html> |
| Support | <https://www.matthuisman.nz/p/support-me.html> |
| Account needed | **Yes** - one per service (Disney+, Paramount+, ...) |
| Credentials stored in | `addon_data/script.module.slyguy/settings.db` |

## Installing

Follow his instructions above. In proxy terms, unpack into `addons/` so each folder sits at
`addons/<addon.id>/`. At minimum you need:

```
repository.slyguy        script.module.slyguy        slyguy.dependencies
```

plus the service you want - `slyguy.disney.plus`, `slyguy.paramount.plus` and so on. All
three of the first are **required**, not optional: `script.module.slyguy` declares
`slyguy.dependencies` and `repository.slyguy` in its `<requires>`, and an addon whose
required dependency is missing will not start at all. That is why his README says they
cannot be installed as a bare zip.

Nothing extra is needed from pip: `slyguy.dependencies` carries its own libraries.

## Then run the patcher

```
python tools/patch_slyguy.py
```

One change, to `script.module.slyguy`. `slyguy.inputstream.install_widevine()` gates
playback on finding and installing a Widevine CDM for the platform it is running on. Under
the proxy there is nothing to install: either the client that plays the stream has its own
CDM, or the server decrypts. `proxy.py` already reports `platform.system()` as
`'kodi.proxy'`, so the patch tells that gate to stand aside when it sees it.

Re-run it after updating `script.module.slyguy` - an update replaces the file. It is safe to
run repeatedly and tells you if the patch is already there. Verified against 0.87.9.

## Signing in

Each service addon signs in its own way, through its own menu. SlyGuy keeps the result in a
shared store at `addon_data/script.module.slyguy/settings.db`, **not** in each addon's
`settings.json` - so that one file holds the tokens for every service you have signed into.
It is ignored by git and must not be copied anywhere.

## Local changes not shipped here

`slyguy.paramount.plus` was modified locally - a brand/collection hub endpoint, concurrent
loading of the featured rows, and asking Paramount's image service for the quality-capped
variant the web player uses, which is about a third of the bytes at the same pixel size.
Those changes are going upstream as a pull request rather than being carried here, so that
everyone gets them and there is one copy to maintain.
