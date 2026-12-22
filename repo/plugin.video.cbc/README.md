# plugin.video.cbc - CBC Gem

| | |
|---|---|
| Upstream | <https://github.com/micahg/plugin.video.cbc> (master, no tags) |
| Version here | 4.0.22+matrix.1 |
| Licence | GPL-2.0-or-later (`LICENSE.txt` in the addon) |
| Account needed | **Yes** - a free CBC Gem account; Premium for some content |
| Credentials stored in | `addon_data/plugin.video.cbc/credentials.json` |

Live CBC television and radio, plus the Gem catalogue.

## Needs installed alongside it

```
pip install requests
```

No other addon. Upstream requires `beautifulsoup4` and `unidecode`; the local changes removed the
code paths that used them, so neither is needed here.

## Signing in

Username and password, set as settings:

```
python proxy.py settings plugin.video.cbc username=you@example.com password=-
```

`-` prompts without echoing. On first use the addon exchanges them for a token and writes
`addon_data/plugin.video.cbc/credentials.json`, which keeps the sign-in through a settings
wipe. **That file holds your password in clear text**, as Kodi's own settings would. It is
ignored by git and never goes into a release zip - do not copy it anywhere.

Alongside it the addon writes `authorization` and `cookies`, which are the live session.
Delete all three to sign out completely.

## Listings

Listings here are sorted, which upstream's are not: CBC Gem returns rows in the order its
website wants to promote them, which does not suit a client showing hundreds of shows. A
leading article is ignored when sorting, in English and French (`the`, `a`, `an`, `le`,
`la`, `les`, `l'`, `un`, `une`), so *The National* files under N. A list past 50 entries is
split into alphabetic buckets of roughly 60.

Curated sections, and any row containing playable items, keep the order CBC sent - an
episode list must not be alphabetised.

## Checking it worked

```
python proxy.py "plugin://plugin.video.cbc/"
```

Live channels list without an account. If the catalogue is empty but live channels work,
the sign-in is the thing that failed.
