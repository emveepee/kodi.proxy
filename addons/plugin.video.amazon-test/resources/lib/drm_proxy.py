#!/usr/bin/env python3
"""
Amazon DRM license proxy.

Accepts raw Widevine challenge bytes via POST /license, wraps them in
Amazon's widevine2Challenge={base64url} format (ISA 22.x / CHA-B64U style),
POSTs to the real Amazon
license endpoint (URL + auth headers from a JSON config file), parses
the widevine2License.license JSON field from the response, and returns
raw license bytes to the caller (ExoPlayer/yauiclient).

Usage:
    python drm_proxy.py <port> <config_json_path>

config_json_path must contain:
    {
        "license_url": "https://atv-ps-eu.primevideo.com/...",
        "req_headers": {"Cookie": "...", "Content-Type": "..."}
    }

The proxy listens for <timeout_sec> seconds of idle time, then exits.
"""

import sys
import json
import base64
import threading
import time
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import urlopen, Request

IDLE_TIMEOUT = 900  # 15 minutes with no requests → exit
# Set from the config playback.py writes, so the log lands in addon_data beside
# the addon's own debug log rather than inside the addon folder. The fallback is
# only reached if this is run by hand with no config.
_LOG = os.path.join(os.path.dirname(__file__), 'drm_proxy.log')


def _log(msg):
    with open(_LOG, 'a') as _f:
        _f.write(f'[{time.strftime("%H:%M:%S")}] {msg}\n')


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.last_request = time.time()
        try:
            length = int(self.headers.get('content-length', 0))
            raw_challenge = self.rfile.read(length)
            _log(f'license request from {self.client_address[0]}, challenge={length} bytes')

            b64url_challenge = base64.urlsafe_b64encode(raw_challenge).rstrip(b'=').decode('utf-8')
            body = f'widevine2Challenge={b64url_challenge}'.encode('utf-8')

            send_headers = dict(self.server.req_headers)
            send_headers['Content-Type'] = 'application/x-www-form-urlencoded'

            req = Request(
                self.server.license_url,
                data=body,
                headers=send_headers,
                method='POST',
            )
            with urlopen(req, timeout=30) as resp:
                response_body = resp.read()

            data = json.loads(response_body)
            if 'widevine2License' not in data:
                err = data.get('errorsByResource', {}).get('Widevine2License', {})
                if err.get('errorCode'):
                    raise RuntimeError(
                        '{} ({}) reason={}'.format(err['errorCode'], err.get('message', ''),
                                                   err.get('downstreamReason', 'n/a')))
                _log(f'license response keys: {list(data.keys())} body={response_body[:500]}')
            b64_license = data['widevine2License']['license']
            license_bytes = base64.b64decode(b64_license)

            # Licence size is the same for SD and HD, so log the rendition Amazon
            # actually granted - it is the only way to tell the two apart.
            quality = data.get('returnedTitleRendition', {}).get('assetBundleVideoQuality', '?')
            _log(f'license OK, returning {len(license_bytes)} bytes, quality={quality}')
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(len(license_bytes)))
            self.end_headers()
            self.wfile.write(license_bytes)
        except Exception as exc:
            _log(f'license error: {exc}')
            sys.stderr.write(f'[amazon drm proxy] license error: {exc}\n')
            self.send_error(500, str(exc))


def _watchdog(server):
    while True:
        time.sleep(30)
        if time.time() - server.last_request > IDLE_TIMEOUT:
            server.shutdown()
            break


if __name__ == '__main__':
    port = int(sys.argv[1])
    config_path = sys.argv[2]

    with open(config_path) as f:
        cfg = json.load(f)

    if cfg.get('log_path'):
        _LOG = cfg['log_path']

    server = HTTPServer(('0.0.0.0', port), _Handler)
    server.license_url = cfg['license_url']
    server.req_headers = cfg['req_headers']
    server.last_request = time.time()
    _log(f'listening on 0.0.0.0:{port}, license_url={cfg["license_url"][:120]}')

    t = threading.Thread(target=_watchdog, args=(server,), daemon=True)
    t.start()
    server.serve_forever()
