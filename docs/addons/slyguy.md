# SlyGuy's addons - Disney+, Paramount+ and the rest

**These addons are not in this repository, and will not be.** They carry no licence: every
`addon.xml` has an empty `<license></license>`, there is no LICENSE file in
[matthuisman/slyguy.addons](https://github.com/matthuisman/slyguy.addons), and the author
asks for them to be installed from his repository rather than from a zip. Redistributing
them here would be neither legal nor what he asked for.

They work through the proxy. Get them from his mirror, and if you use them,
**[support his work](https://www.matthuisman.nz/p/support-me.html)** - there is a Patreon
with supporter perks. He maintains a large number of these addons.

| | |
|---|---|
| Where to get them | <https://github.com/matthuisman/slyguy.addons> |
| Support | <https://www.matthuisman.nz/p/support-me.html> |
| Account needed | **Yes** - one per service (Disney+, Paramount+, ...) |
| Credentials stored in | `addon_data/script.module.slyguy/settings.db` |

His usual instructions install a Kodi repository, which then fetches and updates the addons
for you. There is no Kodi here to do that, so the zips have to be fetched by hand. Use the
GitHub mirror: `https://slyguy.uk/.repo/` is the machine-readable repository Kodi talks to
and returns 403 to a browser, so there is nothing to click through there.

## Installing

Four addons at least. The first three are **required**, not optional - `script.module.slyguy`
names `slyguy.dependencies` and `repository.slyguy` in its `<requires>`, and an addon whose
required dependency is missing will not start at all, which is what his README means by
saying they cannot be installed as a bare zip:

```
repository.slyguy    script.module.slyguy    slyguy.dependencies
```

plus the service you want - `slyguy.disney.plus`, `slyguy.paramount.plus` and so on.

`repository.slyguy` is only the repository definition and does nothing useful without Kodi,
but it still has to be present for the dependency check to pass.

For each one, open its folder in the
[mirror](https://github.com/matthuisman/slyguy.addons), take the **highest-numbered zip**
in it, and unpack that into `addons/` so the addon's own folder ends up at
`addons/<addon.id>/` - the zips already have that folder at their root, so unpacking into
`addons/` is all it takes.

To fetch one without a browser, the raw URL follows the same shape:

```
curl -LO https://github.com/matthuisman/slyguy.addons/raw/master/script.module.slyguy/script.module.slyguy-0.87.9.zip
```

`slyguy.dependencies` is large - around 18 MB, since it carries its own copies of the
libraries the addons import. That is also why nothing extra is needed from pip.

Updating is the same exercise again: there is no repository client here to notice a new
version, so re-download when you want one.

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
