# kodi.proxy

A basic Kodi "emulator" that lets non-Kodi programs get playable URLs out of Kodi video
addons. Commonly used with NextPVR and TVHeadend.

Originally written by **Matt Huisman** ([matthuisman/kodi.proxy](https://github.com/matthuisman/kodi.proxy))
to drive the SlyGuy addons. This repository continues that work - the history here is his,
commit for commit - and extends it to run a wider set of addons headlessly: Kodi's
`xbmc*` modules are stubbed in `lib/`, so an addon runs unmodified with no Kodi present.

## Getting it

You do not need the whole repository. Each
[release](https://github.com/emveepee/kodi.proxy/releases) carries separate zips - download
only the ones you want:

- `kodi.proxy-<version>.zip` - the proxy, with the `script.module.*` stubs every addon
  here depends on, so one zip is enough to start
- `<addon.id>-<version>-kodiproxy.zip` - one addon, laid out the way Kodi's *install from
  zip* expects, so the same file works through the proxy or in a real Kodi. `-kodiproxy`
  marks it as built here: an addon's own author publishes a zip of the same version, and
  this is not that file. What is inside declares the upstream version unchanged

Take the proxy plus only the addons you actually want. No addon needs a second addon
fetched to satisfy it; some need a pip package, named in that addon's page under
[docs/addons](docs/addons).

*Code → Download ZIP* is not the way to get one addon: it gives you every addon at once,
nested under a folder Kodi will not install from. To build the zips yourself instead:

```
python tools/make_zips.py                    # everything, into dist/
python tools/make_zips.py plugin.video.cbc   # just one
```

## Python

Python 3 is all the proxy itself needs; individual addons may want a pip package, and each
page in [`docs/addons/`](docs/addons/) names them.

What matters is **which account can run `python`**. A PVR launches the proxy as
`python proxy.py ...`, by name and with no shell involved, so the interpreter has to be on
the `PATH` of the account the PVR runs under - not yours.

- **Windows**: install [from python.org](https://www.python.org/downloads/windows/) with
  **Add python.exe to PATH** and **Install for all users** both ticked. An all-users install
  writes the *machine* `PATH`, which a service account sees; a per-user install does not.
  Install pip packages from an **Administrator** prompt for the same reason. Avoid the
  Microsoft Store build: it is per-user and leaves an app-execution stub a service account
  cannot run.
- **Linux**: most distributions have no `python`, only `python3`. Install
  `python-is-python3`, or `ln -s /usr/bin/python3 /usr/local/bin/python`. A shell alias will
  not do, as there is no shell. Also `chown` the tree to the account the PVR runs as.

Check which one you have, and that an addon's packages are visible to it:

```
where python          # Windows - expect a path under C:\Program Files\
python -c "import sys, requests; print(sys.version, requests.__version__)"
```

## Running it by hand

Unpack it anywhere and run it. With no arguments it lists what it can do:

```
cd kodi.proxy
python proxy.py                              # usage
python proxy.py addons                       # which addons loaded - no network needed
python proxy.py "plugin://plugin.video.cbc/" # browse, as a numbered menu
```

Browsing interactively prints a numbered menu: type an index and press Enter to walk into
it. Every non-JSON line - progress, warnings, an addon's own notices - goes to **stderr**,
so piping the output to a JSON parser stays clean.

The proxy keeps its state beside `proxy.py`: `addon_data/`, `tmp/` and `art_cache/` are
created there on first run. Put it somewhere the PVR's account can write.

## With NextPVR

NextPVR looks for the proxy in two places, in order:

1. `KODI_PROXY_PATH`, if that environment variable is set
2. `kodi.proxy` inside its own userdata directory, if that folder exists

So the simplest install needs **no configuration at all**: unpack it as `kodi.proxy` inside
the data directory NextPVR is already using, for example

```
C:\Users\Public\NPVR-data\kodi.proxy\proxy.py
```

That also solves write access, since NextPVR's account already owns that tree. To keep it
elsewhere, set the variable instead - machine-wide, from an **Administrator** prompt:

```bat
setx /M KODI_PROXY_PATH "D:\somewhere\kodi.proxy"
```

Then **restart NextPVR**: a process reads its environment only at startup.

Downloaded artwork is cached by NextPVR under `watch-cache` in its userdata directory, not
by the proxy.

### What NextPVR passes, and reproducing it

Each browse or resolve runs `python proxy.py "<plugin url>"` with:

| Variable | Value | Meaning |
|---|---|---|
| `proxy_type` | `JSON` | answer as JSON, not as a menu |
| `interactive` | `0` | never prompt; there is nobody to answer |
| `KODI_PROXY_WIDEVINE` | `L1` / `L3` | what the **client** that will play can decrypt |
| `KODI_PROXY_PLAYER` | engine name | which player is about to play |
| `KODI_PROXY_SETTINGS` | `key=value,...` | settings forced for this run, not written to disk |

`KODI_PROXY_WIDEVINE` is the one that changes what you get: `L1` means a certified device
decrypting for itself, so a service is asked for HD, while `L3` means a software CDM or
server-side decryption and asks for SD. Ask for HD on behalf of a software CDM and the
licence is refused outright.

To see exactly what NextPVR sees, set the same variables for one command:

```bat
cmd /c "set proxy_type=JSON && set interactive=0 && python proxy.py "plugin://plugin.video.cbc/""
```

In PowerShell use `$env:proxy_type='JSON'` on its own line first. Add `debug=1` the same way
to turn on the addon's own logging, which is how sign-in URLs and similar get printed.

## With TVHeadend

```
pipe:///root/kodi.proxy/tvh.sh "plugin://plugin.video.tester/?_=play_video&_play=1&index=0"
```

`tvh.sh` needs to be executable (`chmod +x proxy.py tvh.sh`). A virtualenv keeps the pip
packages off the system Python if you prefer:

```
pip install virtualenv
virtualenv --python=python3 .env
source .env/bin/activate
```

## With the SlyGuy service

To use the SlyGuy proxy for its own features (force quality, DNS / proxy overrides) run its
service alongside, and `proxy.py` will return URLs routed through it:

```
./proxy.py "plugin://script.module.slyguy" service
```

SlyGuy's addons are not shipped here - see [`docs/addons/slyguy.md`](docs/addons/slyguy.md)
for where to get them and the one change they need.

## Accounts and credentials

**No account data is in this repository, and none may ever be committed to it.** Every
addon writes its settings, cookies and tokens under `addon_data/`, which is generated at
runtime and ignored by git.

Do not hand-edit the JSON. Tell the proxy and let it write the file:

```
python proxy.py settings plugin.video.iplayerwww bbc_id_username=you@example.com bbc_id_password=-
```

A value of `-` means "ask me", and the prompt does not echo, so the password stays out of
your shell history. With no `key=value` pairs the command only reads the settings back.

**Per-addon instructions - which account you need, which keys to set, and how to check that
sign-in worked - are in [`docs/addons/`](docs/addons/), one file per addon.**

## After editing an addon

Python caches bytecode per module, so clear the stale entry or the old code keeps running:

```bat
del /q addons\<addon.id>\resources\lib\__pycache__\*.pyc
```

`proxy.py` itself needs no such step: it is the `__main__` script and is never cached.

## Licensing

The proxy itself carries the licensing of the upstream project it continues. Each addon
under `addons/` keeps its own `LICENSE` and its upstream history: the first commit for an
addon is its unmodified upstream source, and any local change lands in a later commit, so
what is ours and what is theirs stays legible. See `docs/addons/<addon.id>.md` for each
addon's upstream and licence.
