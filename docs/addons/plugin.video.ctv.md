# plugin.video.ctv - CTV

| | |
|---|---|
| Upstream | none - written for this proxy |
| Version here | 0.1.0 |
| Licence | declared GPL-2.0-or-later in `addon.xml` |
| Account needed | **Yes** - a Bell Media account with a TV provider linked |
| Credentials stored in | `addon_data/plugin.video.ctv/` |

Live CTV, CTV2 and the CTV specialty channels your Bell Media account is entitled to, with
what is on now, plus shows and movies.

## Needs installed alongside it

```
pip install requests
```

No other addon. Every `script.module.*` this addon requires ships inside `kodi.proxy.zip`.

## Signing in

**This one is a username and password**, not a browser round trip like the other provider
addons. Bell Media holds the TV provider link itself: you make that link once on
<https://crave.ca>, and the addon only authenticates against your Bell Media account.

```
python proxy.py "plugin://plugin.video.ctv/login"
```

It prompts for the email and then the password, with input hidden. Run it interactively -
through a JSON client there is nobody to answer the prompt. Tokens are written to
`addon_data/plugin.video.ctv/`.

If channels are missing rather than sign-in failing, the TV provider link on crave.ca is
what decides entitlement - not this addon.

## Checking it worked

```
python proxy.py "plugin://plugin.video.ctv/live"
```
