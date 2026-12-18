"""
Routing stub for kodi.proxy — covers all patterns used by plugin.video.cbc.
Supports simple routes, <name> path params, and <path:name> multi-segment params.
"""
import re
import sys
from urllib.parse import urlsplit, parse_qsl, urlencode, quote


class Plugin:
    def __init__(self):
        split = urlsplit(sys.argv[0])
        self._base = '{}://{}'.format(split.scheme, split.netloc)
        self._routes = {}  # pattern -> (func, compiled_regex, param_names)
        self.handle = int(sys.argv[1]) if len(sys.argv) > 1 else 1
        self.args = {}
        qs = sys.argv[2].lstrip('?') if len(sys.argv) > 2 else ''
        for k, v in parse_qsl(qs):
            self.args.setdefault(k, []).append(v)

    @staticmethod
    def _compile(pattern):
        """Convert a route pattern to (regex, param_names)."""
        param_names = []
        parts = re.split(r'(<[^>]+>)', pattern)
        regex_parts = []
        for part in parts:
            m = re.match(r'<(?:([^>:]+):)?([^>]+)>', part)
            if m:
                typ, name = m.group(1), m.group(2)
                param_names.append(name)
                regex_parts.append(r'(.+)' if typ == 'path' else r'([^/]+)')
            else:
                regex_parts.append(re.escape(part))
        return re.compile('^' + ''.join(regex_parts) + '$'), param_names

    def route(self, pattern):
        regex, param_names = self._compile(pattern)
        def decorator(func):
            self._routes[pattern] = (func, regex, param_names)
            return func
        return decorator

    def url_for(self, func, *args, **kwargs):
        for pattern, (f, _, param_names) in self._routes.items():
            if f is func:
                path = pattern
                # positional args fill path params in order
                for i, val in enumerate(args):
                    if i < len(param_names):
                        path = re.sub(
                            r'<(?:[^>:]+:)?' + re.escape(param_names[i]) + r'>',
                            quote(str(val), safe='/:@!$&\'()*+,;='),
                            path,
                        )
                # kwargs fill remaining path params or become query string
                remaining = dict(kwargs)
                for name in param_names[len(args):]:
                    if name in remaining:
                        path = re.sub(
                            r'<(?:[^>:]+:)?' + re.escape(name) + r'>',
                            quote(str(remaining.pop(name)), safe='/:@!$&\'()*+,;='),
                            path,
                        )
                qs = ('?' + urlencode(remaining)) if remaining else ''
                return '{}{}{}'.format(self._base, path, qs)
        raise ValueError('No route registered for {!r}'.format(func))

    def run(self):
        split = urlsplit(sys.argv[0])
        path = split.path or '/'
        for pattern, (func, regex, param_names) in self._routes.items():
            m = regex.match(path)
            if m:
                func(**dict(zip(param_names, m.groups())))
                return
        raise KeyError('No route for path: {!r}'.format(path))
