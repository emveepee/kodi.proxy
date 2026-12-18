# kodi.proxy

A basic Kodi "emulator" that lets non-Kodi programs get playable URLs out of Kodi video
addons. Commonly used with TVHeadend and NextPVR.

Originally written by **Matt Huisman** ([matthuisman/kodi.proxy](https://github.com/matthuisman/kodi.proxy))
to drive the SlyGuy addons. This repository continues that work - the history here is his,
commit for commit - and extends it to run a wider set of addons headlessly: Kodi's
`xbmc*` modules are stubbed in `lib/`, so an addon runs unmodified with no Kodi present.

## Getting it

You do not need the whole repository. Each release carries separate zips:

- `kodi.proxy-<version>.zip` - the proxy, with the `script.module.*` stubs every addon
  here depends on, so one zip is enough to start
- `<addon.id>-<version>.zip` - one addon, laid out the way Kodi's *install from zip*
  expects, so the same file works through the proxy or in a real Kodi

Take the proxy plus only the addons you actually want. No addon needs a second addon
fetched to satisfy it; some need a pip package, named in that addon's page under
[docs/addons](docs/addons). To build them yourself:

```
python tools/make_zips.py                    # everything, into dist/
python tools/make_zips.py plugin.video.cbc   # just one
```

## Running it

```
git clone <this repo>
cd kodi.proxy
pip install virtualenv
virtualenv --python=python3 .env
source .env/bin/activate
chmod +x proxy.py tvh.sh
python3 proxy.py
```

Example TVHeadend URL:

```
pipe:///root/kodi.proxy/tvh.sh "plugin://plugin.video.tester/?_=play_video&_play=1&index=0"
```

To use the SlyGuy proxy for its own features (force quality, DNS / proxy overrides) run its
service alongside, and `proxy.py` will return URLs routed through it:

```
./proxy.py "plugin://script.module.slyguy" service
```

## Accounts and credentials

**No account data is in this repository, and none may ever be committed to it.** Every
addon writes its settings, cookies and tokens under `addon_data/`, which is generated at
runtime and ignored by git. A few addons default to writing account data inside their own
folder instead; those are being changed to use `addon_data/` as well, and `.gitignore`
blocks the known filenames in the meantime.

Do not hand-edit the JSON. Tell the proxy and let it write the file:

```
python proxy.py settings plugin.video.iplayerwww bbc_id_username=you@example.com bbc_id_password=-
```

A value of `-` means "ask me", and the prompt does not echo, so the password stays out of
your shell history. With no `key=value` pairs the command only reads the settings back.

**Per-addon instructions - which account you need, which keys to set, and how to check that
sign-in worked - are in [`docs/addons/`](docs/addons/), one file per addon.**

## Licensing

The proxy itself carries the licensing of the upstream project it continues. Each addon
under `addons/` keeps its own `LICENSE` and its upstream history: the first commit for an
addon is its unmodified upstream source, and any local change lands in a later commit, so
what is ours and what is theirs stays legible. See `docs/addons/<addon.id>.md` for each
addon's upstream and licence.
