# plugin.video.iplayerwww - BBC iPlayer

| | |
|---|---|
| Upstream | <https://github.com/vonH/plugin.video.iplayerwww> |
| Version here | 4.1.4 (upstream tag `4.1.4`) |
| Licence | GPL-2.0-or-later (`LICENSE.txt` in the addon) |
| Account needed | **No**, for playback. Optional, for personal rows |
| Credentials stored in | `addon_data/plugin.video.iplayerwww/` |

Playback needs a **UK IP address** and a UK TV Licence. Browsing works from anywhere - the
catalogue APIs and the artwork host answer worldwide - but the stream resolver returns
`{"result":"geolocation"}` outside the UK. There is no DRM anywhere in iPlayer, so no
licence server and no Widevine is involved.

## Needs installed alongside it

No addons: all five it requires ship inside `kodi.proxy.zip` as stubs. From pip:

```
pip install requests pytz
```

`pytz` is imported inside one function, for the schedule times - without it that one path
raises and the rest of the addon is unaffected. `tzlocal` is declared by the addon but never
imported, so nothing needs it.

The menu and channel icons are in a separate addon, `resource.images.iplayerwww`, which
NextPVR downloads from its author when it installs this one. `kodi.proxy.zip` has only an
empty stand-in for it. If you install by hand, download
[the icons](https://github.com/CaptainTK/resource.images.iplayerwww/archive/4d3150a9943326bc1a3e284356bd3e0ea159b14a.zip)
and copy the contents of the folder inside that zip into
`addons/resource.images.iplayerwww/`. Listings and playback work without them.

## Signing in (optional)

Playback needs no account. Sign-in is only for the personal rows - Continue Watching,
Watchlist and Recommendations.

Confirmed working: a user in the UK has signed in with his own BBC account and seen his
personal rows. Upstream's own developers run without an account, so this path gets little
exercise there.

```
python proxy.py settings plugin.video.iplayerwww bbc_id_enabled=true bbc_id_username=you@example.com bbc_id_password=-
```

| Setting | Meaning |
|---|---|
| `bbc_id_enabled` | `true` to sign in at all |
| `bbc_id_username` | the email address on the BBC account |
| `bbc_id_password` | the password; `-` prompts without echoing |
| `bbc_id_autologin` | leave it alone - see below |

`bbc_id_autologin` needs no attention. The proxy forces it to `true` whatever the addon's
own default says, because with it off the addon asks "sign in now?", and a non-interactive
run answers that prompt with its default, which is No - the service would never sign in and
nothing would say why.

## Checking it worked

This addon has no login command, so use the Watchlist, which signs in on the way:

```
python proxy.py "plugin://plugin.video.iplayerwww/?url=url&mode=108"
```

On success it writes `addon_data/plugin.video.iplayerwww/iplayer.cookies` - check for that
file. Once it exists the session is reused and the password is not sent again until it
expires. A failure now names the empty setting, or reports a login failure, rather than
posting blank credentials to BBC iD and returning an unexplained error.

## Known gaps

- **Radio Watchlist** and **Radio Following** return nothing, so they appear as empty rows.
  BBC removed the pages they scraped, and the replacement API needs a signed-in Sounds
  session the addon does not establish.
- Live and catch-up are served as **HLS** deliberately. ffmpeg's DASH demuxer advances past
  a fragment it cannot fetch instead of waiting, so it runs away from a live edge and never
  recovers - on BBC Two that was 26s of playback followed by a 404 every half second. A
  stream published in only one format still falls back to DASH.
