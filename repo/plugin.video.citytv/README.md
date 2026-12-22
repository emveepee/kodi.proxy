# plugin.video.citytv - Citytv+

| | |
|---|---|
| Upstream | none - written for this proxy |
| Version here | 0.1.0 |
| Licence | declared GPL-2.0-or-later in `addon.xml` |
| Account needed | **Yes** - a TV provider subscription |
| Credentials stored in | `addon_data/plugin.video.citytv/` |

Live Citytv, OMNI and whichever specialty channels your TV provider includes (HGTV, Food Network, Discovery, Bravo and the rest), with what is on now, plus the Citytv+ home row.

## Needs installed alongside it

```
pip install requests
```

No other addon. Every `script.module.*` this addon requires ships inside `kodi.proxy.zip`.

## Signing in

A browser round trip - see [_provider-signin.md](https://github.com/emveepee/kodi.proxy/blob/master/docs/addons/_provider-signin.md) for the full
procedure and why `debug=1` is needed to see the URL:

```bat
cmd /c "set debug=1 && python proxy.py "plugin://plugin.video.citytv/login""
```

## Checking it worked

```
python proxy.py "plugin://plugin.video.citytv/"
```

The root listing shows the signed-in provider. If it offers Login instead, the registration
has expired or was never completed.
