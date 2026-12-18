# TV provider sign-in, for the addons that use it

`plugin.video.citytv`, `plugin.video.cnn` and `plugin.video.stacktv` sign in the same way:
the addon asks the service for a short-lived code, prints a URL, and polls until you have
signed in to your TV provider in a browser. Nothing is typed into the addon.

**The URL goes to the addon's log, not to stdout**, so a plain run shows nothing useful.
Run the login with `debug=1`, which puts the addon's logging on stderr:

```bat
cmd /c "set debug=1 && python proxy.py "plugin://<addon.id>/login""
```

PowerShell: `$env:debug='1'` on its own line first. Then open the URL it prints, sign in
with your provider, and leave the command running - it polls until the provider confirms,
then reports how many days the registration is good for.

Run it interactively, not through a JSON client: it uses a progress dialog and waits.

To sign out again:

```
python proxy.py "plugin://<addon.id>/logout"
```

The device registration and provider profile are written to
`addon_data/<addon.id>/`, through the addon's own profile directory - never inside the
addon folder.
