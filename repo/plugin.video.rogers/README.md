# plugin.video.rogers - Rogers Xfinity Stream

| | |
|---|---|
| Upstream | none - written for this proxy |
| Version here | 0.1.0 |
| Licence | declared GPL-2.0-or-later in `addon.xml` |
| Account needed | **Yes** - a Rogers Xfinity Stream (Ignite TV) subscription |
| Credentials stored in | `addon_data/plugin.video.rogers/` |

Live channels over the Comcast X1 catalogue API.

## Needs installed alongside it

```
pip install requests
```

No other addon. Every `script.module.*` this addon requires ships inside `kodi.proxy.zip`.

This one declares no inputstreamhelper - it does not resolve through
inputstream.adaptive.

## Signing in

There is **no sign-in flow**. Rogers offers no device-code path, so the addon takes an
`identity_token` lifted from an already signed-in session:

```
python proxy.py settings plugin.video.rogers identity_token=-
```

A value of `-` prompts without echoing. Then register this device against it:

```
python proxy.py "plugin://plugin.video.rogers/provision"
```

The token is the account, so treat it as the password. It expires, and when it does every
listing fails at once - replace it the same way. `plugin://plugin.video.rogers/signout`
clears the registration.

## In-home only

**TV Go** channels stream anywhere. Everything else is in-home only and is refused from
outside the subscriber's own network however valid the token is - that is Rogers' rule, not
a fault in the addon. A failure that looks like entitlement is usually this.

## Checking it worked

```
python proxy.py "plugin://plugin.video.rogers/"
```
