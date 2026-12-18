# plugin.video.amazon-test - Amazon Prime Video

| | |
|---|---|
| Upstream | <https://github.com/Sandmann79/xbmc> (master at `b8e46013`) |
| Version here | 1.2.3+matrix.1 |
| Licence | GPL-3.0-or-later (`LICENSE` in the addon) |
| Account needed | **Yes** |
| Credentials stored in | `addon_data/plugin.video.amazon-test/config/accounts.lst` |

Upstream publishes no tag for the 1.2.3 release and the zips on its `repo` branch stopped at
0.9.5, so the base here is the last commit on master carrying `1.2.3~beta1+matrix.1`. Local
changes are the commit after that one.

## Needs installed alongside it

No addons: every module it names is either shipped inside `kodi.proxy.zip` or optional, and
`pyxbmct` - which `login.py` imports as its classes are defined - is stubbed in the proxy's
`lib/`. From pip, into the same Python the proxy runs:

```
pip install requests mechanicalsoup pycryptodomex
pip install amazoncaptcha      # optional: solves a sign-in captcha automatically
```

Without `amazoncaptcha` a captcha has to be read and typed in by hand, which the sign-in
command below supports.

## Signing in

Sign-in is a command, not a settings file - it has to negotiate a device registration that
cannot be expressed as a username and password:

```
python addons/plugin.video.amazon-test/amazon_login.py
```

It prompts for the email and password (the password is not echoed), handles the captcha and
any one-time code, and writes `addon_data/plugin.video.amazon-test/config/accounts.lst`.
That file holds OAuth tokens and session cookies for the account - treat it as the password
itself. It is ignored by git and never goes into a release zip.

Set your marketplace afterwards if you are not in the default region:

```
python proxy.py settings plugin.video.amazon-test region=0
```

| Setting | Meaning |
|---|---|
| `login_acc` | which stored account to use, by name |
| `region` | marketplace index; wrong value gives an empty catalogue |
| `playmethod` | leave at `3` - resolve through inputstream.adaptive |
| `multiuser`, `pin` | household profiles and the parental PIN |

## Picture quality and DRM

Amazon decides which rendition to license from what the playing client can decrypt, so this
addon is told about the client rather than the server. The proxy passes
`KODI_PROXY_WIDEVINE` (`L1`, `L3` or `NONE`) and `KODI_PROXY_PLAYER`:

- **`L1`** - a certified device decrypting for itself, so Amazon is asked for HD
- **`L3`** or **`NONE`** - a software CDM, or server-side decryption, so Amazon is asked for
  SD. Asking for HD here gets the licence refused outright
  (`PRS.Dependency.DRM.Widevine.HdContentNotAllowed`)

Relevant settings: `wvl1_device`, `wv_l3` (force SD by hand), `enable_uhd`, `use_h265`.

During playback the addon starts `resources/lib/drm_proxy.py`, a small local HTTP server in
front of Amazon's licence endpoint, so a client can fetch a Widevine licence using the
addon's cookies - which the client does not have. It listens on all interfaces on an
ephemeral port and the client is given the LAN address.

> **Note.** The config handing that server its licence URL and cookie headers is written to
> `amazon_drm_cfg.json` in the system temp directory, under a fixed name. On a shared
> machine anyone who can read the temp directory can read those cookies for as long as the
> file exists.

## Titles you are not entitled to

Channel subscriptions and purchase-only titles appear in Amazon's rows whether or not you can
play them, and used to fail only at play time with `prs.norights.notowned` - which reached
the client as a silent placeholder rather than an error. They are now filtered out: tiles on
their `entitlementCues`, and individual titles by a flag recorded when their detail page is
read. A series is hidden only when **every** season the addon knows about is flagged, so a
show whose newest season has moved behind a channel still lists.

The flag is cached with the catalogue, so a title becoming available clears on the next
cache refresh (`catalog_cache_expiry`).

## What lands in addon_data

Under `addon_data/plugin.video.amazon-test/`:

| Path | What it is |
|---|---|
| `config/accounts.lst` | **account tokens and cookies** |
| `settings.json` | addon settings |
| `PVCatalog*.pvcp`, `PVVideoData*.pvdp` | catalogue and per-title metadata cache |
| `log/avod_debug.log` | the addon's own log, with `logging=true` |
| `log/drm_proxy.log` | the licence proxy's log - licence requests and sizes |

## Checking it worked

```
python proxy.py addons
python proxy.py "plugin://plugin.video.amazon-test/"
```

The root listing shows your profile name when sign-in worked. If it asks to log in again,
`accounts.lst` is missing or its tokens were rejected - run `amazon_login.py` again.
