# Per-addon notes

One file per addon, named for its addon id. Each says where the addon came from, what it
needs installed alongside it, whether it needs an account, and exactly which settings to
write for that account.

| Addon | Service | Account |
|---|---|---|
| [plugin.video.amazon-test](plugin.video.amazon-test.md) | Amazon Prime Video | yes |
| [plugin.video.cbc](plugin.video.cbc.md) | CBC Gem | yes |
| [plugin.video.citytv](plugin.video.citytv.md) | Citytv+ | TV provider |
| [plugin.video.cnn](plugin.video.cnn.md) | CNN, CNN International, HLN | TV provider |
| [plugin.video.ctv](plugin.video.ctv.md) | CTV | Bell Media |
| [plugin.video.iplayerwww](plugin.video.iplayerwww.md) | BBC iPlayer | optional |
| [plugin.video.netflix](plugin.video.netflix.md) | Netflix | yes |
| [plugin.video.rogers](plugin.video.rogers.md) | Rogers Xfinity Stream | token |
| [plugin.video.stacktv](plugin.video.stacktv.md) | STACKTV (Corus) | TV provider |
| [SlyGuy's addons](slyguy.md) | Disney+, Paramount+, many more | yes, per service |

[SlyGuy's addons](slyguy.md) are **not** in this repository - they carry no licence and he
asks for them to be installed from his own repository. That page explains how, and how to
make them work here.

**No credentials are in this repository, and none may be committed to it.** Nothing here
contains a username, password, cookie or token - only the names of the settings you fill in
yourself, on your own machine.

## Setting credentials

Never hand-edit `addon_data/<addon.id>/settings.json`. It is JSON: a backslash or a double
quote in a password has to be escaped, a stray comma is a syntax error, and the proxy wrote
over the whole file on a parse error until recently. Use the command instead, which takes
the values as arguments and does the escaping for you:

```
python proxy.py settings <addon.id> key=value [key=value ...]
```

A value of `-` prompts for it without echoing, so a password stays out of your shell
history:

```
python proxy.py settings plugin.video.iplayerwww bbc_id_password=-
```

With no `key=value` pairs the command only reads, printing every setting the addon has.

## Where account data goes

Under `addon_data/<addon.id>/`, beside `proxy.py` - generated at runtime, ignored by git,
and never part of a release zip. An addon that writes credentials inside its own folder in
`addons/` is a bug; the file for that addon says so, and the aim is for every addon to use
`addon_data/`.

## Installing an addon

Take `<addon.id>-<version>-kodiproxy.zip` from the release and unpack it into `addons/`, so
the addon's own folder sits at `addons/<addon.id>/`. The `-kodiproxy` says the zip was built
here rather than by the addon's own author, whose zip of the same version is a different
file; the version inside is untouched, so Kodi still reports whatever upstream declared -
`1.2.3+matrix.1` where the name says `1.2.3`. There is no second addon to chase: the
`script.module.*` an addon declares are shipped inside `kodi.proxy.zip`, because an addon
whose required dependency is missing refuses to start at all. **Needs installed alongside
it** on each page lists only pip packages, where there are any.

Then check it loads, which needs no network and no account:

```
python proxy.py addons
python proxy.py "plugin://<addon.id>/"
```

After editing any addon file, delete the stale bytecode or the old code keeps running:
`del /q addons\<addon.id>\resources\lib\__pycache__\*.pyc`.
