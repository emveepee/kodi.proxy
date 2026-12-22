# plugin.video.cnn - CNN

| | |
|---|---|
| Upstream | none - written for this proxy |
| Version here | 0.1.0 |
| Licence | declared GPL-2.0-or-later in `addon.xml` |
| Account needed | **Yes** - a TV provider subscription carrying CNN |
| Credentials stored in | `addon_data/plugin.video.cnn/` |

CNN, CNN International and HLN live, plus CNN series episodes and films. Authentication is
Adobe Pass by device code; playback is WBD Bolt.

## Needs installed alongside it

```
pip install requests
```

No other addon. Every `script.module.*` this addon requires ships inside `kodi.proxy.zip`.

## Signing in

A browser round trip - see [_provider-signin.md](https://github.com/emveepee/kodi.proxy/blob/master/docs/addons/_provider-signin.md) for the full procedure
and why `debug=1` is needed to see the URL:

```bat
cmd /c "set debug=1 && python proxy.py "plugin://plugin.video.cnn/login""
```

Adobe Pass issues a code with a short expiry; if it lapses before you finish, run the
command again for a fresh one. Signing in again while a valid registration exists reports
how many days are left rather than starting over.

## Checking it worked

```
python proxy.py "plugin://plugin.video.cnn/live"
```
