# plugin.video.netflix - Netflix

| | |
|---|---|
| Upstream | <https://github.com/CastagnaIT/plugin.video.netflix> (tag `v1.23.5`) |
| Version here | 1.23.5+matrix.1 |
| Licence | MIT (`LICENSE.md`, `LICENSES/` in the addon) |
| Account needed | **Yes** |
| Credentials stored in | `addon_data/plugin.video.netflix/` |

**This is not the upstream addon.** Only `addon.xml` is kept from it - the addon id and the
credit to its authors. The plugin itself is a reimplementation for this proxy: `default.py`
drives two helper processes, `netflix_catalog.py` for catalogue metadata and
`netflix_msl.py` for MSL playback. It imports nothing from upstream's `resources/lib`. If
you want the real Netflix addon under Kodi, install it from the tag above instead.

## Needs installed alongside it

Nothing from `addons/`. It needs two things from pip, into the same Python the proxy runs:

```
pip install requests playwright
python -m playwright install chromium
```

`playwright` drives a real Chromium to sign in and to read the catalogue - Netflix's web
pages are not scrapeable without one. The browser download is a few hundred MB, and it is
the one hard requirement that no other addon here has.

## Signing in

Credentials are **not** proxy settings for this addon; they are a file, because the helper
processes run outside the proxy and read it directly. Create
`addon_data/plugin.video.netflix/credentials.json`:

```json
{"username": "you@example.com", "password": "your-password"}
```

Then sign in once, which opens a visible browser window:

```
python addons/plugin.video.netflix/netflix_catalog.py login
```

Auto-fill is attempted from the file and falls back to typing it in yourself, so the login
command works even with the values left empty - useful if you would rather not put a
password on disk at all. On success it writes `browser_session.json` beside it, and that
session is what every later run uses.

## What lands in addon_data

All of it under `addon_data/plugin.video.netflix/`, and **none of it inside the addon
folder** - an addon folder is replaced wholesale when it is reinstalled or updated, and
account data there would go with it:

| File | What it is |
|---|---|
| `credentials.json` | the email and password you wrote |
| `browser_session.json` | the signed-in browser session |
| `msl_data.json` | MSL keys and tokens |
| `device_esn.txt` | the device ESN, if you set one by hand |
| `catalog_cache/` | catalogue responses, 1 hour TTL |
| `catalog_server.json`, `msl_server.json` | which port each helper is listening on |
| `catalog_server.log`, `msl_server.log` | the helpers' output - look here first when something fails |

Every one of these is ignored by git and never goes into a release zip.

If you move the proxy's userdata elsewhere (`userdata=/config` in `config.ini`, as the
docker image sets), they follow it: `default.py` resolves the directory through
`getAddonInfo('profile')` and passes it to both helpers as `NETFLIX_ADDON_DATA`.

## Ports

| Helper | Port |
|---|---|
| `netflix_catalog.py --server` | 8089 |
| `netflix_msl.py` | 8088 |

Both are started on demand and left running. The catalogue server binds its port 8-12
seconds after launch, because Chromium has to come up first, so the first listing after a
cold start is slow.

## Checking it worked

```
python proxy.py addons                        # the addon loads at all
python proxy.py "plugin://plugin.video.netflix/"
```

A failure to sign in shows up in `addon_data/plugin.video.netflix/catalog_server.log`, not
on the console - the helpers' output is redirected there.
