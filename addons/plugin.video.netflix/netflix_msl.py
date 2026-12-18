#!/usr/bin/env python3
"""
Standalone Netflix MSL service for kodi.proxy.

Provides HTTP endpoints:
  GET  /manifest?vid=VIDEO_ID   → DASH MPD XML
  POST /license?vid=VIDEO_ID    → Widevine license response (body: b64_challenge!b64_sid)
  GET  /ping                    → 'ok'
  GET  /info                    → JSON with host/port for default.py to read

Usage:
  python netflix_msl.py [--port PORT]

All MSL crypto is pure Python (DefaultMSLCrypto / ASYMMETRIC_WRAPPED RSA scheme).
Netflix session cookies are read from browser_session.json.
MSL session data (mastertoken + AES keys) are cached in msl_data.json.
"""
import sys
import os
import re
import json
import base64
import time
import random
import zlib
import socket
import uuid
import argparse
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, urlencode
from pathlib import Path

try:
    from Cryptodome.Hash import HMAC, SHA256
    from Cryptodome.Cipher import PKCS1_OAEP, AES
    from Cryptodome.PublicKey import RSA
    from Cryptodome.Util import Padding
except ImportError:
    from Crypto.Hash import HMAC, SHA256
    from Crypto.Cipher import PKCS1_OAEP, AES
    from Crypto.PublicKey import RSA
    from Crypto.Util import Padding

import requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_ROOT = Path(__file__).parent
# See netflix_catalog.py: account data goes in the proxy's addon_data, never in
# the addon folder. NETFLIX_ADDON_DATA comes from default.py; the fallback walks
# up from addons/<id>/ to the proxy root.
ADDON_DATA = Path(os.environ.get('NETFLIX_ADDON_DATA')
                  or _ROOT.parent.parent / 'addon_data' / 'plugin.video.netflix')
SESSION_FILE = ADDON_DATA / 'browser_session.json'
MSL_DATA_FILE = ADDON_DATA / 'msl_data.json'
MANIFEST_CACHE_DIR = ADDON_DATA / 'msl_manifest_cache'
SERVER_INFO_FILE = ADDON_DATA / 'msl_server.json'

MANIFEST_CACHE_TTL = 7200  # 2 hours
ESN_FILE = ADDON_DATA / 'device_esn.txt'  # optional: put your Android device ESN here

HANDSHAKE_ENDPOINT = 'https://www.netflix.com/msl/playapi/cadmium/licensedmanifest/1'
MANIFEST_ENDPOINT = 'https://www.netflix.com/nq/msl_v1/cadmium/pbo_manifests/%5E1.0.0/router'
LICENSE_ENDPOINT = 'https://www.netflix.com/nq/msl_v1/cadmium/pbo_licenses/%5E1.0.0/router'
CREDENTIALS_FILE = ADDON_DATA / 'credentials.json'

# --- MSL crypto bridge (Android MediaDrm-backed WIDEVINE_KEYX) ---
# See "MSL Crypto Bridge" section below and yauiclient_msl_bridge_handoff.md.
BRIDGE_DATA_FILE = ADDON_DATA / 'msl_bridge_data.json'
# The real Android device ESN, required for WIDEVINE_KEYX (Netflix rejects this
# key-exchange scheme for Chrome-family ESNs). Reuses the same value captured
# earlier for the direct-RSA experiment (kept ".disabled" for that RSA path,
# since an Android ESN breaks it there - but it's exactly what the bridge needs).
BRIDGE_ESN_FILE = ADDON_DATA / 'device_esn.txt.disabled'
# Fixed WIDEVINE_KEYX init data Netflix expects in the key request (matches the
# constant the official addon's AndroidMSLCrypto passes to MediaDrm.getKeyRequest()).
BRIDGE_KEYX_INIT_DATA = bytes([10, 122, 0, 108, 56, 43])
# How long a pending multi-step exchange is kept in memory before being
# considered abandoned (client crashed / never finished the choreography).
BRIDGE_OP_TTL = 120  # seconds

# Experiment: our WIDEVINE_KEYX handshake above succeeds, but it's negotiated
# against the *web/Cadmium* MSL backend (www.netflix.com/msl/playapi/cadmium/...)
# - the same one the RSA/Chrome path uses. Real Netflix clients talk to dedicated
# per-device-class backends instead. 'BRIDGE_BACKEND' selects which one the
# bridge's keyx handshake targets, so we can test each in isolation (Tier 1 only,
# via the existing spike - no client changes needed) before investing in moving
# manifest/license/auth over too.
#
#   'cadmium'     - the original bridge behaviour (www.netflix.com), works but
#                   user-auth against it fails (205032/205007) regardless of scheme.
#   'android_ftl' - android.prod.ftl.netflix.com, the real Android *phone* backend
#                   (ESN prefix NFANDROID1-PRV-P-). Tested: handshake succeeds, but
#                   its mastertoken produced the SAME 205007 when used against a
#                   Cadmium-shaped manifest call - inconclusive on its own since
#                   auth there needs its own VerifyLoginMslRequest call, untested.
#   'tv'          - nrdp25.prod.ftl.netflix.com, the real Android *TV* backend.
#                   ESN prefix NFANDROID2-PRV- - matches our REAL device's actual
#                   ESN prefix exactly (unlike the phone backend). Best match found
#                   so far; untested. Current default.
BRIDGE_BACKEND = 'tv'

# TV OTP (pairing-code) login instead of email/password. Default OFF: the OTP
# rendezvous flow is fully implemented and correct, but Netflix's rendezvous
# backend refuses to mint a code for this device entity ('Something went wrong /
# use your TV remote') - the same provisioning ceiling as getPartnerToken. Left
# in place for the record; re-enable with env NF_TV_OTP=1 (or flip the default).
# NOTE: when ON, the flow strips member cookies to pair anonymously, so leaving
# it ON degrades the email/password baseline when pairing fails.
NF_TV_OTP = os.environ.get('NF_TV_OTP', '0') not in ('', '0', 'false', 'False')

ANDROID_FTL_HANDSHAKE_ENDPOINT = 'https://android.prod.ftl.netflix.com/nq/androidui/pbo_license/~1.0.0/router'
ANDROID_FTL_USER_AGENT = (
    'com.netflix.mediaclient/63988 (Linux; U; Android 15; en_US; SM-F711N; '
    'Build/AP3A.240905.015.A2; Cronet/143.0.7445.0)')
ANDROID_FTL_HTTP_HEADERS = {
    # Host is deliberately NOT android.prod.ftl.netflix.com - this is the virtual
    # host name real Android clients present for this route (Netflix's edge routes
    # by this header, not the connection's actual hostname).
    'Host': 'android15.prod.cloud.netflix.com',
    'Accept': '*/*',
    'User-Agent': ANDROID_FTL_USER_AGENT,
    'Accept-Language': 'en-US,en',
    'Accept-Encoding': 'gzip, deflate, br',
    'Content-Type': 'application/json',
    'Connection': 'keep-alive',
    'Content-Encoding': 'msl_v1',
    'X-DeviceModel': 'SM-F711N',
    'x-netflix.client.request.name': 'mintCookies',
    'x-netflix.request.attempt': '1',
    'x-netflix.request.client.context': '{"appState":"foreground","appView":"unknown"}',
    'x-netflix.request.client.languages': 'en-US',
    'x-netflix.request.client.timezoneid': 'America/New_York',
    'x-netflix.clienttype': 'samurai',
    'x-netflix.deviceformfactor': 'PHONE',
    'x-netflix.devicememorylevel': 'HIGH',
    'x-netflix.androidapi': '35',
    'x-netflix.context.os-version': '35',
    'x-netflix.context.form-factor': 'phone',
    'x-netflix.context.ui-flavor': 'android',
    'x-netflix.appver': '9.60.0',
    'x-netflix.context.app-version': '9.60.0',
    'x-netflix.esnprefix': 'NFANDROID1-PRV-P-',
    'x-netflix.zuul.brotli.allowed': 'true',
    'x-netflix.request.routing': '{"path":"\\/nq\\/android\\/playback\\/~1.0.0\\/router"}',
    'x-netflix.context.locales': 'en-US',
    'x-netflix.request.expiry.timeout': '12750',
}

# --- TV backend (NVIDIA Shield-class - matches our real device's ESN prefix) ---
TV_HANDSHAKE_ENDPOINT = 'https://nrdp25.prod.ftl.netflix.com/nq/nrdjs/pbo_tokens/%5E1.0.0/router'
TV_CONFIG_ENDPOINT = ('https://nrdp25.prod.ftl.netflix.com/nq/nrdjs/pbo_config/%5E1.0.0/router'
                       '?ab_ui_ver=darwin&nrdapp_version=2025.2.3.0')
# Confirmed via two independent reference implementations (NF-MSL's MSL_TV and
# Hugoved's MSL-MGK both hardcode this exact URL as the TV manifest endpoint).
TV_MANIFEST_ENDPOINT = 'https://api-global.netflix.com/playapi/nrdjs/manifest/1'
# --- Real device persona (Rocktek SEI 4K OTT box) --------------------------
# 2026-07-15: the bridge's WIDEVINE keyx already identifies as the real box
# (BRIDGE_ESN_FILE = the SEI ESN), but the CLCS login / PBO calls were declaring
# an NVIDIA Shield.  Netflix's auth service can't reconcile a SEI-box mastertoken
# with a Shield-declared account session -> getPartnerToken
# UNABLE_TO_TALK_TO_AUTHENTICATION_SERVICE + manifest 205007.  The box streams
# fine through its own Android Netflix app (so it IS entitled), and that app
# presents SEI everywhere - so we must too.  device_type is the ESN's model
# segment (everything before the '-SEI=RRT-...' serial).
#
# CONFIRMED from the ESN:
TV_REAL_DEVICE_TYPE = 'NFANDROID2-PRV-REFPLUSSEI4K905X4BOXOTT'
# CONFIRMED from the box's Android props (getprop): RockTek SEI804RT / RT-G2,
# Android 14 (API 34), fingerprint RockTek/SEI804RT/YYJ:14/UKG3.250803.001/7475,
# Netflix app 13.1.0 build 26026.
TV_REAL_DEVICE_MODEL = 'RockTek_RT-G2'   # Build.MANUFACTURER_MODEL (Shield: 'NVIDIA_SHIELD Android TV')
TV_REAL_DEVICE_NAME = 'RT-G2'            # Build.MODEL (Shield: 'SHIELD')
# The prior Shield NOTE that "aligning device_type made no difference" was for the
# OTP RENDEZVOUS only - never for this getPartnerToken/manifest auth path.
TV_USER_AGENT = (
    f'Netflix/2025.2.3.0 (DEVTYPE={TV_REAL_DEVICE_TYPE}; '
    'Milo=1.0.6315; build_number=6315; build_sha=a1b915de)')
# Step 0: obtain the 'nfvdid' cookie before the handshake, matching real TV clients.
# This is a plain config-fetch endpoint (no DRM/attestation involved) - it just tells
# Netflix's edge which endpoints to hand back.  SoC-level fields below are the real
# RockTek box's Android props (getprop).  osBoard is set to the device codename 'YYJ'
# as a proxy (ro.product.board wasn't captured); ramSizeMB is still the Shield's
# placeholder (RockTek RAM not captured) - neither is device-binding.
TV_NFVDID_BOOTSTRAP_URL = 'https://androidtv.prod.cloud.netflix.com/android/ninja/config'
TV_NFVDID_BOOTSTRAP_HEADERS = {
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 14; RT-G2 Build/UKG3.250803.001)',
    'Accept': '*/*',
    'X-Netflix.Client.Request.Name': 'androidninjaconfig',
    'X-Netflix.Request.Client.Context': '{"appState":"foreground"}',
}


def _tv_nfvdid_bootstrap_params(esn):
    return {
        'responseFormat': 'json', 'progressive': 'false', 'method': 'get',
        'routing': 'redirect', 'appType': 'ninja', 'mnf': 'RockTek',
        'mId': 'RT-G2', 'appVer': '26026', 'appVerName': '13.1.0 build 26026',
        'api': '34', 'modelgroup': 'SEI804RT', 'oemmodel': 'RT-G2',
        'esn': esn, 'osBoard': 'YYJ', 'osDevice': 'YYJ',
        'osDisplay': 'UKG3.250803.001',
        'osFingerprint': 'RockTek/SEI804RT/YYJ:14/UKG3.250803.001/7475:user/release-keys',
        'osCpu': 'arm64-v8a', 'osProduct': 'SEI804RT', 'validation': 'ninja_6',
        'ramSizeMB': '2946',
    }


def _tv_http_headers(request_name, esn):
    return {
        'Host': 'nrdp25.prod.ftl.netflix.com',
        'Language': 'en-US,en-PH,en',
        'User-Agent': TV_USER_AGENT,
        'Accept': '*/*',
        'Connection': 'Keep-Alive',
        'Accept-Encoding': 'deflate,gzip',
        'Content-Type': 'application/json',
        'Content-Encoding': 'msl_v1',
        'X-Gibbon-Cache-Control': 'no-cache',
        'X-AllowCompression': 'true',
        'X-Client-Request-Id': str(random.SystemRandom().randint(10 ** 17, 10 ** 18 - 1)),
        'X-DeviceModel': TV_REAL_DEVICE_MODEL.replace(' ', '%20'),
        'x-netflix.client.nrdjs.version': 'v3.12.55',
        'X-Netflix.Client.Request.Name': request_name,
        'X-Netflix.request.attempt': '1',
        'X-Netflix.Request.NonJson.Headers': 'true',
        'X-Netflix.Request.Client.Context': '{"appstate":"foreground","reason":"unknown"}',
        'x-netflix.client.netjs.version': '3.0.5',
        'x-netflix.client.last-interacted-days': '0',
        'x-netflix.request.expiry.timeout': '12750',
        'x-netflix.client.ftl.esn': esn,
        'x-netflix.esn': esn,
    }


# --- TV backend: CLCS "Legacy Moneyball" login flow ---
# The WIDEVINE_KEYX handshake above only proves device identity. Real TV clients
# get an actual account-bound useridtoken through a completely separate, non-MSL
# mechanism: a multi-step GraphQL flow (plain HTTPS + cookies, same HTTP session
# as the handshake) that authenticates the account and sets NetflixId/
# SecureNetflixId. A follow-up MSL message (bridge_tv_mintcookies_start) then
# picks up a useridtoken bound to this mastertoken, because Netflix correlates
# the two via cookies/nfvdid on the shared HTTP session - not via MSL userauthdata.
TV_GRAPHQL_URL = 'https://nrdp.prod.cloud.netflix.com/graphql'
TV_DEVICE_TYPE = TV_REAL_DEVICE_TYPE
TV_QUERY_IDS = {
    'clcsLegacyMoneyballInitiateSession': {'id': '5152154d-6b61-4333-a738-92dc4ab712bd', 'version': 102},
    'clcsLegacyMoneyballSubmit': {'id': 'e8ef3234-6525-4975-8796-1299602e3297', 'version': 102},
    'clcsScreenUpdate': {'id': '8daa70b0-fc21-4b5e-8c7e-ce0f31c8ca66', 'version': 102},
}
# NOTE: sdk/platform/clientVersion/uiversion below are the nrdjs *SDK* version
# (2025.2.3.0 / v3.12.55), still the Shield's - the real nrdjs SDK embedded in
# RockTek's Netflix app 13.1.0 wasn't captured (a traffic sample would confirm it).
# The apkVersion/appVer and the device fingerprint in 'application' ARE the real box.
TV_PBO_COMMON = {
    'sdk': '2025.2.3.0', 'platform': '2025.2.3.0',
    'application': ('13.1.0-26026 R 2025.2 android-34-JPLAYER2 '
                     'ninja_6==RockTek/SEI804RT/YYJ:14/UKG3.250803.001/'
                     '7475:user/release-keys'),
    'uiversion': 'UI-release-20260407_44745-gibbon-r100-darwinql-69067=5,80198=2,80211=3',
    'uiPlatform': 'tv_ui', 'clientVersion': 'v3.12.55', 'apkVersion': '13.1.0',
}


def _tv_request_args(esn):
    return [
        {'name': 'deviceModel', 'value': {'stringValue': TV_REAL_DEVICE_MODEL}},
        {'name': 'deviceName', 'value': {'stringValue': TV_REAL_DEVICE_NAME}},
        {'name': 'deviceTypeOverride', 'value': {'stringValue': TV_DEVICE_TYPE}},
        {'name': 'esn', 'value': {'stringValue': esn}},
        {'name': 'fetchPartnerStrings', 'value': {'booleanValue': False}},
        {'name': 'isSuspendedMode', 'value': {'booleanValue': False}},
        {'name': 'nglVersion', 'value': {'stringValue': 'NGL_3'}},
        {'name': 'resolution', 'value': {'stringValue': '720p'}},
        {'name': 'secureVLV', 'value': {'stringValue': 'true'}},
        {'name': 'deviceLocale', 'value': {'stringValue': 'en-CA'}},
        {'name': 'hasGooglePlayServiceOnTenfoot', 'value': {'booleanValue': True}},
        {'name': 'ab_ui_ver', 'value': {'stringValue': 'darwin'}},
        {'name': 'application_name', 'value': {'stringValue': 'htmltvui'}},
        {'name': 'dh', 'value': {'stringValue': '720'}},
        {'name': 'dw', 'value': {'stringValue': '1280'}},
        {'name': 'falcor_server', 'value': {'stringValue': '0.1.0'}},
        {'name': 'materialize', 'value': {'booleanValue': True}},
        {'name': 'nrdp', 'value': {'booleanValue': True}},
        {'name': 'revision', 'value': {'stringValue': 'latest'}},
        {'name': 'tag', 'value': {'stringValue': 'latest'}},
        {'name': 'webapiConfigAppName', 'value': {'stringValue': 'htmltvui'}},
        {'name': 'withSize', 'value': {'booleanValue': True}},
    ]


def _tv_request_args_dict(request_args):
    result = {}
    for arg in request_args:
        value = arg['value']
        result[arg['name']] = value.get('stringValue', value.get('booleanValue'))
    return result


def _tv_parse_flow_data(response_data):
    """Walk a CLCS GraphQL response tree for flow/session metadata - ported
    from the reference tool's helpers.parse_flow_data()."""
    flow = {}
    data = response_data.get('data', {}) or {}
    operation_key = next(iter(data.keys()), '')
    inner = data.get(operation_key, {}) or {}
    screen = inner.get('screen', inner) if isinstance(inner, dict) else {}

    stack = [screen]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            tracking_info = value.get('trackingInfo')
            if isinstance(tracking_info, str) and tracking_info:
                try:
                    tracking = json.loads(tracking_info)
                except Exception:
                    tracking = {}
                if tracking.get('clcsSessionId') and not flow.get('clcsSessionId'):
                    flow['clcsSessionId'] = tracking.get('clcsSessionId', '')
                if tracking.get('clcsRenditionId') and not flow.get('renditionId'):
                    flow['renditionId'] = tracking.get('clcsRenditionId', '')
            payload_json = value.get('payloadJson')
            if isinstance(payload_json, str) and payload_json:
                try:
                    payload = json.loads(payload_json)
                except Exception:
                    payload = {}
                if payload.get('flwssn') and not flow.get('flowSessionId'):
                    flow['flowSessionId'] = payload.get('flwssn', '')
            if value.get('membershipStatus'):
                flow['membershipStatus'] = value.get('membershipStatus', '')
            for child in value.values():
                stack.append(child)
        elif isinstance(value, list):
            for item in value:
                stack.append(item)
    return flow


def _tv_clcs_headers(operation_name, referer):
    trace_uuid = str(uuid.uuid4())
    return {
        'Language': 'en-CA,en-US,en',
        'User-Agent': TV_USER_AGENT,
        'Accept': '*/*',
        'Accept-Language': 'en-CA,en-US,en',
        'Accept-Encoding': 'deflate,gzip',
        'Content-Type': 'application/json',
        'Connection': 'Keep-Alive',
        'x-netflix.context.sdk-version': '2025.2.3.0',
        'X-Netflix.request.id': uuid.uuid4().hex.upper(),
        'X-Netflix.Request.Client.Context':
            '{"canvas":"OTHER","feature":"OTHER","appView":"appLoading","appstate":"foreground","reason":"unknown"}',
        'X-Gibbon-Cache-Control': 'no-cache',
        'x-netflix.request.expiry.timeout': '20000',
        'x-Netflix.context.app-version': '44798.0.0',
        'x-Netflix.context.cloud-games-enabled': 'false',
        'X-Netflix.context.device-height': '720',
        'x-Netflix.context.device-image-capability': 'scalingFactor=1.0;supportedFormats=jpg,png,astc',
        'x-Netflix.context.dt': '',
        'x-Netflix.context.hawkins-version': '5.13.0',
        'X-Netflix.context.locales': '["en-CA","en-US","en"]',
        'X-Netflix.context.ui-flavor': 'photon',
        'X-Netflix.request.device-model': TV_REAL_DEVICE_MODEL.replace(' ', '%20'),
        'X-Netflix.request.is-suspended': 'false',
        'x-netflix.request.clcs.bucket': 'high',
        'X-Netflix.request.toplevel.uuid': trace_uuid,
        'X-Netflix.tracing.cl.userActionId': trace_uuid,
        'x-netflix.client.last-interacted-days': '0',
        'X-Netflix.Request.NonJson.Headers': 'true',
        'x-netflix.client.netjs.version': '3.0.5',
        'X-Netflix.request.attempt': '1',
        'X-Netflix.context.operation-name': operation_name,
        'Referer': referer,
    }


def _tv_clcs_login(session):
    """Runs the TV backend's CLCS 'Legacy Moneyball' GraphQL login flow, using
    the SAME requests.Session (and therefore cookies) as the WIDEVINE_KEYX
    handshake above - this is what ties an actual account to this mastertoken,
    not any MSL userauthdata scheme. Returns the final membershipStatus."""
    if not session.credentials.get('username') or not session.credentials.get('password'):
        raise MSLError('No credentials available for TV CLCS login')
    email = session.credentials['username']
    password = session.credentials['password']
    esn = session.esn
    aui_referer = 'https://secure.netflix.com/us/tvui/aui/20260408_44798/release_v8/auiStartup.js'

    request_args = _tv_request_args(esn)
    request_args_dict = _tv_request_args_dict(request_args)
    state = {'flowSessionId': '', 'clcsSessionId': '', 'renditionId': ''}

    def post_clcs(query_id_key, variables, referer=aui_referer):
        headers = _tv_clcs_headers(query_id_key, referer)
        resp = session.http.post(
            TV_GRAPHQL_URL + f'?device_type={quote(TV_DEVICE_TYPE, safe="")}&esn={quote(esn, safe="")}&o={query_id_key}',
            json={
                'extensions': {'persistedQuery': TV_QUERY_IDS[query_id_key]},
                'operationName': query_id_key,
                'variables': variables,
            },
            headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        flow = _tv_parse_flow_data(data)
        for key in ('flowSessionId', 'clcsSessionId', 'renditionId', 'membershipStatus'):
            if flow.get(key):
                state[key] = flow[key]
        return data

    def server_state(mode):
        return json.dumps({
            'realm': 'moneyball', 'flow': 'tenfootSignUp', 'mode': mode,
            'flowSessionId': state['flowSessionId'], 'requestArguments': request_args_dict,
            'clcsSessionId': state['clcsSessionId'],
        }, separators=(',', ':'))

    def screen_update(mode, action, input_fields, replace_current=None):
        update = {
            'realm': 'moneyball', 'action': action, 'loggingAction': 'Submitted',
            'loggingCommand': 'SubmitCommand', 'referrerRenditionId': state['renditionId'],
        }
        if replace_current is not None:
            update['replaceCurrentScreen'] = replace_current
        return post_clcs('clcsScreenUpdate', {
            'imageFormat': 'PNG', 'inputFields': input_fields, 'resolutionMode': 'TV_720P',
            'serverScreenUpdate': json.dumps(update, separators=(',', ':')),
            'serverState': server_state(mode),
        })

    # Step 1: initiate session
    post_clcs('clcsLegacyMoneyballInitiateSession', {
        'action': '', 'flow': 'tenfootSignUp', 'hasGooglePlayService': False,
        'imageFormat': 'ASTC', 'inputFields': [], 'legacyRequestArguments': request_args,
        'mode': 'none', 'resolutionMode': 'TV_720P', 'supportedVideoFormat': 'mp4',
    })
    if not state['flowSessionId'] or not state['clcsSessionId']:
        raise MSLError('TV CLCS: failed to extract flow/session IDs from initiate session response')

    # Step 2: signInAction on welcomeContentLanding
    post_clcs('clcsLegacyMoneyballSubmit', {
        'action': 'signInAction', 'flow': 'tenfootSignUp', 'flwssn': state['flowSessionId'],
        'imageFormat': 'ASTC', 'inputFields': [], 'mode': 'welcomeContentLanding',
        'requestArguments': request_args, 'resolutionMode': 'TV_720P',
        'serverState': server_state('welcomeContentLanding'),
    })
    # Step 3: lrudSignInAction on webSignIn
    screen_update('webSignIn', 'lrudSignInAction', [])
    # Step 4: submitUserIdAction on enterMemberCredentials (email only)
    screen_update('enterMemberCredentials', 'submitUserIdAction',
                  [{'name': 'userLoginId', 'value': {'stringValue': email}}])
    # Step 5: usePasswordAction on loginLinkOption
    screen_update('loginLinkOption', 'usePasswordAction', [], replace_current=True)
    # Step 6: submit email+password (nextAction) on enterMemberCredentials
    screen_update('enterMemberCredentials', 'nextAction',
                  [{'name': 'userLoginId', 'value': {'stringValue': email}},
                   {'name': 'password', 'value': {'stringValue': password}}])

    membership = state.get('membershipStatus', '')
    print(f'[MSL-bridge] tv CLCS login: membershipStatus={membership!r}', flush=True)

    if membership == 'CURRENT_MEMBER':
        # Post-login bootstrap for a 'gsid' cookie - the reference implementation
        # always does this between login and the getPartnerToken calls that
        # actually refresh a useridtoken. Our first getPartnerToken attempt
        # (without this) completed with no MSL error but no token either -
        # trying this next before resorting to a multi-call getPartnerToken/ping
        # loop on the client side.
        try:
            headers = _tv_clcs_headers('useNavItemsQuery', aui_referer)
            resp = session.http.post(
                TV_GRAPHQL_URL + '?o=useNavItemsQuery',
                json={
                    'extensions': {'persistedQuery': {'id': '77a2fe81-a789-4b80-8c4c-0e962194cd09', 'version': 102}},
                    'operationName': 'useNavItemsQuery',
                    'query': None,
                    'variables': {'artworkCapability': {
                        'artworkResolution': 'TVUI_720P', 'deviceResolution': 'TVUI_720P',
                        'disablePersonalization': False, 'supportsAstcFormat': True,
                        'useWebPForAllImages': True, 'useWebPForLargeImages': True,
                    }},
                },
                headers=headers, timeout=30)
            resp.raise_for_status()
            gsid = session.http.cookies.get('gsid')
            print(f'[MSL-bridge] tv gsid bootstrap: {"obtained" if gsid else "NOT set"}', flush=True)
        except Exception as exc:
            print(f'[MSL-bridge] tv gsid bootstrap failed (continuing without it): {exc}', flush=True)

    return membership


# --- TV OTP (pairing-code) login: same CLCS flow, but authenticate via an
# 8-digit rendezvous code activated at netflix.com/tv2 instead of email/password.
# Ported from the reference tool's tv_otp platform. The point: entitlement is
# granted by the account holder *activating this device*, so the resulting
# session is device-paired - unlike credential-in-MSL, which gets 205007. ---

TV_OTP_CODE_FILE = ADDON_DATA / 'tv_otp_code.json'


TV_OTP_DEBUG_FILE = ADDON_DATA / 'tv_otp_debug.log'


def _tv_otp_debug(label, text):
    """Append a raw CLCS response to a debug log so we can see exactly what
    Netflix returned (and where the real pairing code lives). Best-effort."""
    try:
        ADDON_DATA.mkdir(parents=True, exist_ok=True)
        with open(TV_OTP_DEBUG_FILE, 'a', encoding='utf-8') as fh:
            fh.write(f'\n===== {label} @ {int(time.time())} =====\n')
            fh.write(text if isinstance(text, str) else repr(text))
            fh.write('\n')
    except Exception:
        pass


def _tv_extract_rendezvous_code(text):
    """Pull the 8-digit tvLoginRendezvousCode out of a CLCS response body.
    Returns (code, source) so callers can warn when they're guessing. The
    netflix.com/tv2 page validates this field as exactly ^[0-9]{8}$. Tries the
    labeled code fields in both direct ("field":"NNNNNNNN") and nested-object
    ("field":{... "value":"NNNNNNNN" ...}) forms before any loose fallback -
    and the loose fallback refuses digit runs that touch a hyphen or hex char,
    so it can't grab a UUID fragment (the mistake that got 05726541 rejected as
    failed_to_retrieve_tv_login_rendezvous_code_from_database)."""
    for field in ('tvLoginRendezvousCode', 'previousRendezvousCode',
                  'rendezvousCode', 'registrationCode', 'pairingCode'):
        m = re.search(r'"' + field + r'":"(\d{6,9})"', text)
        if m:
            return m.group(1), field
        m = re.search(r'"' + field + r'"\s*:\s*\{[^{}]*?"value":"(\d{6,9})"', text)
        if m:
            return m.group(1), field + '.value'
    m = re.search(r'(?<![\dA-Fa-f-])(\d{8})(?![\dA-Fa-f-])', text)
    if m:
        return m.group(1), 'loose8'
    return None, None


def _tv_find_continue_action(node):
    """Recursively search a parsed CLCS response for a serverScreenUpdate string
    that carries action=continueAction, returning the parsed object. That object
    is what Netflix hands back once the account holder activates the code."""
    if isinstance(node, dict):
        for value in node.values():
            if isinstance(value, str) and 'continueAction' in value:
                try:
                    obj = json.loads(value)
                except Exception:
                    obj = None
                if isinstance(obj, dict) and obj.get('action') == 'continueAction':
                    return obj
            found = _tv_find_continue_action(value)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _tv_find_continue_action(item)
            if found:
                return found
    return None


def _tv_otp_strip_member_cookies(session):
    """Make the device HTTP session anonymous for the pairing flow. A rendezvous
    SIGN-IN only mints a code for a not-yet-signed-in device; our session.http is
    seeded with the browser's member cookies (NetflixId/SecureNetflixId from
    browser_session.json), so Netflix sees CURRENT_MEMBER and refuses the code
    ('Something went wrong / use your remote'). Drop just those member-auth
    cookies and keep device context (nfvdid etc.). Returns the names removed."""
    member = ('NetflixId', 'SecureNetflixId')
    kept = [(c.name, c.value, c.domain, c.path)
            for c in session.http.cookies if c.name not in member]
    removed = [c.name for c in session.http.cookies if c.name in member]
    session.http.cookies.clear()
    for name, value, domain, path in kept:
        session.http.cookies.set(name, value, domain=domain, path=path)
    if removed:
        print(f'[MSL-bridge] tv OTP: stripped member cookies for anonymous pairing: '
              f'{sorted(set(removed))}', flush=True)
    return removed


def _tv_otp_publish_code(session, code):
    """Expose the current pairing code so the automated activator (Playwright at
    netflix.com/tv2) or a human can pick it up. Best-effort - never fatal."""
    try:
        ADDON_DATA.mkdir(parents=True, exist_ok=True)
        TV_OTP_CODE_FILE.write_text(json.dumps({
            'code': code, 'esn': session.esn, 'timestamp': int(time.time()),
            'url': 'https://www.netflix.com/tv2',
        }))
    except Exception as exc:
        print(f'[MSL-bridge] tv OTP: could not publish code file: {exc}', flush=True)


def _tv_clcs_login_otp(session, poll_timeout=180):
    """TV OTP variant of the CLCS 'Legacy Moneyball' login. Steps 1-2 are
    identical to _tv_clcs_login (initiate + signInAction); the signInAction
    response carries an 8-digit rendezvous code. We surface the code, then poll
    clcsScreenUpdate every 5s until the account holder activates it at
    netflix.com/tv2, then echo back the continueAction to finalize. The
    useridtoken itself is still minted by the later MSL mintCookies/getPartnerToken
    calls - but now against a device-paired session. Returns membershipStatus."""
    esn = session.esn
    aui_referer = 'https://secure.netflix.com/us/tvui/aui/20260408_44798/release_v8/auiStartup.js'
    request_args = _tv_request_args(esn)
    request_args_dict = _tv_request_args_dict(request_args)
    state = {'flowSessionId': '', 'clcsSessionId': '', 'renditionId': ''}

    # The pairing flow must run as an anonymous device (see helper) - otherwise
    # the rendezvous code screen errors with 'Something went wrong'.
    _tv_otp_strip_member_cookies(session)
    print(f'[MSL-bridge] tv OTP: device_type={TV_DEVICE_TYPE!r} esn={esn!r}', flush=True)

    def post_clcs(query_id_key, variables, referer=aui_referer):
        headers = _tv_clcs_headers(query_id_key, referer)
        resp = session.http.post(
            TV_GRAPHQL_URL + f'?device_type={quote(TV_DEVICE_TYPE, safe="")}&esn={quote(esn, safe="")}&o={query_id_key}',
            json={
                'extensions': {'persistedQuery': TV_QUERY_IDS[query_id_key]},
                'operationName': query_id_key,
                'variables': variables,
            },
            headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        flow = _tv_parse_flow_data(data)
        for key in ('flowSessionId', 'clcsSessionId', 'renditionId', 'membershipStatus'):
            if flow.get(key):
                state[key] = flow[key]
        return data, resp.text

    def server_state(mode):
        return json.dumps({
            'realm': 'moneyball', 'flow': 'tenfootSignUp', 'mode': mode,
            'flowSessionId': state['flowSessionId'], 'requestArguments': request_args_dict,
            'clcsSessionId': state['clcsSessionId'],
        }, separators=(',', ':'))

    # Step 1: initiate session
    post_clcs('clcsLegacyMoneyballInitiateSession', {
        'action': '', 'flow': 'tenfootSignUp', 'hasGooglePlayService': False,
        'imageFormat': 'ASTC', 'inputFields': [], 'legacyRequestArguments': request_args,
        'mode': 'none', 'resolutionMode': 'TV_720P', 'supportedVideoFormat': 'mp4',
    })
    if not state['flowSessionId'] or not state['clcsSessionId']:
        raise MSLError('TV OTP CLCS: failed to extract flow/session IDs from initiate session response')

    # Step 2: signInAction on welcomeContentLanding - response carries the code
    _, submit_text = post_clcs('clcsLegacyMoneyballSubmit', {
        'action': 'signInAction', 'flow': 'tenfootSignUp', 'flwssn': state['flowSessionId'],
        'imageFormat': 'ASTC', 'inputFields': [], 'mode': 'welcomeContentLanding',
        'requestArguments': request_args, 'resolutionMode': 'TV_720P',
        'serverState': server_state('welcomeContentLanding'),
    })

    _tv_otp_debug('signInAction response', submit_text)

    # Steps 5-7: render + poll the webSignIn rendezvous screen. The first
    # clcsScreenUpdate on mode 'webSignIn' carries ONLY poll metadata (NO
    # action) - that is what makes Netflix generate and return the 8-digit
    # tvLoginRendezvousCode (a continueAction here just loops back to the
    # client/continue screen). Subsequent polls carry the code back and watch
    # for the account holder's activation (a continueAction in the response).
    code = None
    continue_action = None
    polls = 0
    deadline = time.time() + poll_timeout
    while time.time() < deadline:
        ssu = {
            'realm': 'custom',
            'name': 'tenfootSignUp.loginRendezvous.polling',
            'metadata': {'pollInterval': 5000, 'previousRendezvousCode': code or ''},
            'referrerRenditionId': state['renditionId'],
        }
        data, text = post_clcs('clcsScreenUpdate', {
            'imageFormat': 'PNG', 'inputFields': [], 'resolutionMode': 'TV_720P',
            'serverScreenUpdate': json.dumps(ssu, separators=(',', ':')),
            'serverState': server_state('webSignIn'),
        })
        _tv_otp_debug(f'webSignIn poll #{polls}', text)
        polls += 1

        new_code, source = _tv_extract_rendezvous_code(text)
        if new_code and new_code != code:
            code = new_code
            print(f'[MSL-bridge] tv OTP: ENTER THIS CODE at https://www.netflix.com/tv2 '
                  f'-> {code} (from {source})', flush=True)
            _tv_otp_publish_code(session, code)

        continue_action = _tv_find_continue_action(data)
        if continue_action:
            break
        if not code and polls >= 3:
            raise MSLError('TV OTP CLCS: webSignIn screen never returned a rendezvous code '
                           f'after {polls} polls (see {TV_OTP_DEBUG_FILE})')
        time.sleep(5)

    if not code:
        raise MSLError(f'TV OTP CLCS: no rendezvous code obtained (see {TV_OTP_DEBUG_FILE})')
    if not continue_action:
        raise MSLError(f'TV OTP CLCS: code {code} not activated within {poll_timeout}s')

    # Finalize: send the moneyball continueAction on webSignIn to complete sign-in.
    finalize_ssu = {
        'realm': 'moneyball', 'action': 'continueAction',
        'loggingAction': 'Submitted', 'loggingCommand': 'SubmitCommand',
        'referrerRenditionId': state['renditionId'],
    }
    _, finalize_text = post_clcs('clcsScreenUpdate', {
        'imageFormat': 'PNG', 'inputFields': [], 'resolutionMode': 'TV_720P',
        'serverScreenUpdate': json.dumps(finalize_ssu, separators=(',', ':')),
        'serverState': server_state('webSignIn'),
    })
    _tv_otp_debug('finalize continueAction response', finalize_text)

    membership = state.get('membershipStatus', '')
    print(f'[MSL-bridge] tv OTP CLCS login: membershipStatus={membership!r}', flush=True)
    return membership


HTTP_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/132.0.0.0 Safari/537.36'),
    'Content-Type': 'text/plain',
    'Accept': '*/*',
    'Host': 'www.netflix.com',
}

# Bridge requests declare an Android ESN + platform='android' at the MSL/payload level -
# sending them over the same Chrome-desktop User-Agent as the RSA path is an internal
# contradiction Netflix's fraud checks can plausibly key on (independent of whatever the
# entity/cookie-binding explanation for MSL 205032 turns out to be). Keep it consistent.
BRIDGE_HTTP_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Linux; Android 11; K) AppleWebKit/537.36 (KHTML, like Gecko) '
        'Version/4.0 Chrome/126.0.0.0 Mobile Safari/537.36'),
    'Content-Type': 'text/plain',
    'Accept': '*/*',
    'Host': 'www.netflix.com',
}

# Netflix profile IDs for Widevine DRM playback.
# The 'playready-' prefix is Netflix's naming convention for these H.264 DASH profiles;
# Widevine DRM is served when drmType='widevine' is specified in the manifest request.
PROFILES = [
    'playready-h264mpl30-dash',
    'playready-h264hpl30-dash',
    'heaac-2-dash',
    'heaac-2hq-dash',
    'ddplus-2.0-dash',
    'webvtt-lssdh-ios8',
    'BIF240',
]


# ---------------------------------------------------------------------------
# MSL Crypto – pure-Python RSA/AES (DefaultMSLCrypto equivalent)
# ---------------------------------------------------------------------------

class MSLCrypto:
    """Software Widevine-free MSL crypto using RSA-2048 + AES-CBC + HMAC-SHA256."""

    def __init__(self):
        self.rsa_key = None
        self.encryption_key = None
        self.sign_key = None
        self.mastertoken = None
        self.sequence_number = 0
        self.renewal_window = None
        self.expiration = None
        self.bound_esn = None
        self._msl_data = {}

    # ---- Keys ----

    def generate_rsa(self):
        self.rsa_key = RSA.generate(2048)

    def load(self, data):
        try:
            self.encryption_key = base64.standard_b64decode(data['encryption_key'])
            self.sign_key = base64.standard_b64decode(data['sign_key'])
            self.rsa_key = RSA.import_key(base64.standard_b64decode(data['rsa_key']))
            self.set_mastertoken(data['tokens']['mastertoken'])
            self._msl_data = data
            self.bound_esn = data.get('bound_esn')
            return True
        except Exception as exc:
            print(f'[MSL] load failed: {exc}')
            return False

    def dump(self):
        d = dict(self._msl_data)
        d.update({
            'encryption_key': base64.standard_b64encode(self.encryption_key).decode(),
            'sign_key': base64.standard_b64encode(self.sign_key).decode(),
            'rsa_key': base64.standard_b64encode(self.rsa_key.export_key()).decode(),
            'tokens': {'mastertoken': self.mastertoken},
            'bound_esn': self.bound_esn,
        })
        return d

    def key_request_data(self):
        pub = base64.standard_b64encode(
            self.rsa_key.publickey().export_key(format='DER')).decode()
        return [{'scheme': 'ASYMMETRIC_WRAPPED', 'keydata': {
            'publickey': pub,
            'mechanism': 'JWK_RSA',
            'keypairid': 'rsaKeypairId',
        }}]

    def init_keys_from_response(self, key_response_data):
        cipher = PKCS1_OAEP.new(self.rsa_key)
        enc_key_raw = base64.standard_b64decode(
            key_response_data['keydata']['encryptionkey'])
        sign_key_raw = base64.standard_b64decode(
            key_response_data['keydata']['hmackey'])
        self.encryption_key = _unwrap_jwk(enc_key_raw, cipher)
        self.sign_key = _unwrap_jwk(sign_key_raw, cipher)

    def set_mastertoken(self, mastertoken):
        td = json.loads(base64.standard_b64decode(mastertoken['tokendata']))
        self.mastertoken = mastertoken
        self.sequence_number = td.get('sequencenumber', 0)
        self.renewal_window = td['renewalwindow']
        self.expiration = td['expiration']

    def is_expired(self):
        return (self.expiration or 0) <= time.time()

    # ---- Crypto ops ----

    def encrypt(self, plaintext, esn):
        from secrets import token_bytes
        iv = token_bytes(16)
        cipher = AES.new(self.encryption_key, AES.MODE_CBC, iv)
        ct = base64.standard_b64encode(
            cipher.encrypt(Padding.pad(plaintext.encode('utf-8'), 16))).decode()
        return json.dumps({
            'ciphertext': ct,
            'keyid': f'{esn}_{self.sequence_number}',
            'sha256': 'AA==',
            'iv': base64.standard_b64encode(iv).decode(),
        })

    def decrypt(self, iv_bytes, ciphertext_bytes):
        cipher = AES.new(self.encryption_key, AES.MODE_CBC, iv_bytes)
        return Padding.unpad(cipher.decrypt(ciphertext_bytes), 16)

    def sign(self, data):
        raw = data if isinstance(data, bytes) else data.encode('utf-8')
        return base64.standard_b64encode(
            HMAC.new(self.sign_key, raw, SHA256).digest()).decode()

    def decrypt_header_data(self, data, enveloped=True):
        hd = json.loads(base64.standard_b64decode(data))
        if enveloped:
            iv = base64.standard_b64decode(hd['iv'])
            ct = base64.standard_b64decode(hd['ciphertext'])
            return json.loads(self.decrypt(iv, ct))
        return hd

    # ---- User ID tokens ----

    def get_user_id_token(self):
        uid_tokens = self._msl_data.get('user_id_tokens', {})
        token = uid_tokens.get('main')
        if token and not self._uid_token_expired(token) and self._uid_token_matches_mastertoken(token):
            return token
        return None

    def save_user_id_token(self, token):
        if 'user_id_tokens' not in self._msl_data:
            self._msl_data['user_id_tokens'] = {}
        self._msl_data['user_id_tokens']['main'] = token

    def clear_user_id_token(self):
        self._msl_data.pop('user_id_tokens', None)

    def _uid_token_expired(self, token):
        td = json.loads(base64.standard_b64decode(token['tokendata']))
        return (td['expiration'] - 300) < time.time()

    def _uid_token_matches_mastertoken(self, token):
        if not self.mastertoken:
            return False
        try:
            uid_td = json.loads(base64.standard_b64decode(token['tokendata']))
            mt_td = json.loads(base64.standard_b64decode(self.mastertoken['tokendata']))
            return uid_td.get('mtserialnumber') == mt_td.get('serialnumber')
        except Exception:
            return False


def _unwrap_jwk(encrypted_key, cipher):
    """Decrypt a JWK-RSA-OAEP-wrapped AES key."""
    jwk = json.loads(cipher.decrypt(encrypted_key))
    b64 = jwk['k']
    pad = len(b64) % 4
    if pad:
        b64 += '=' * (4 - pad)
    return base64.urlsafe_b64decode(b64.encode('utf-8'))


# ---------------------------------------------------------------------------
# MSL Session
# ---------------------------------------------------------------------------

class MSLSession:
    """Manages one MSL session: key handshake, MSL requests, cookie auth."""

    def __init__(self):
        self.cookies = {}
        self.http = requests.Session()
        self.crypto = MSLCrypto()
        self.esn = _device_esn() or _browser_esn() or _gen_esn()
        self.credentials = {}
        self._init()

    def _init(self):
        # Load Netflix session cookies
        if SESSION_FILE.exists():
            with open(SESSION_FILE, encoding='utf-8') as f:
                sd = json.load(f)
            for c in sd.get('cookies', []):
                name = c['name']
                value = c['value']
                self.cookies[name] = value
                self.http.cookies.set(name, value, domain='.netflix.com')
            print(f'[MSL] Loaded {len(self.cookies)} Netflix cookies')
        else:
            print(f'[MSL] WARNING: {SESSION_FILE} not found — requests will likely fail')

        # Load Netflix credentials for MSL user authentication
        if CREDENTIALS_FILE.exists():
            try:
                self.credentials = json.loads(CREDENTIALS_FILE.read_bytes())
            except Exception:
                pass

        # Restore cached MSL data
        if MSL_DATA_FILE.exists():
            try:
                data = json.loads(MSL_DATA_FILE.read_bytes())
                if self.crypto.load(data):
                    # Must use the same ESN that was bound during the handshake.
                    # The mastertoken is tied to that ESN; the encryption keyid must match.
                    if self.crypto.bound_esn:
                        self.esn = self.crypto.bound_esn
                    exp = time.ctime(self.crypto.expiration or 0)
                    print(f'[MSL] Loaded MSL data (mastertoken expires {exp})')
            except Exception as exc:
                print(f'[MSL] Failed to load MSL data: {exc}')

        if not self.crypto.rsa_key:
            self.crypto.generate_rsa()
            print('[MSL] Generated new RSA-2048 key pair')

    def _save(self):
        if self.crypto.mastertoken:
            MSL_DATA_FILE.write_text(json.dumps(self.crypto.dump()), encoding='utf-8')

    def _reload_cookies(self):
        """Re-read browser_session.json and update the HTTP session cookies."""
        if not SESSION_FILE.exists():
            return
        try:
            sd = json.loads(SESSION_FILE.read_bytes())
            self.cookies.clear()
            self.http.cookies.clear()
            for c in sd.get('cookies', []):
                self.cookies[c['name']] = c['value']
                self.http.cookies.set(c['name'], c['value'], domain='.netflix.com')
            print(f'[MSL] Reloaded {len(self.cookies)} cookies from {SESSION_FILE}', flush=True)
        except Exception as exc:
            print(f'[MSL] Cookie reload failed: {exc}', flush=True)

    def _reset_session(self):
        """Delete stored MSL tokens, reload cookies, and reset ESN."""
        print('[MSL] Resetting MSL session — clearing stored tokens')
        if MSL_DATA_FILE.exists():
            MSL_DATA_FILE.unlink()
        # Manifest playback contexts are tied to the old MSL session — clear them
        # so the next play fetches a fresh manifest with the new ESN's context.
        for f in MANIFEST_CACHE_DIR.glob('manifest_*.json'):
            try:
                f.unlink()
            except Exception:
                pass
        _license_urls.clear()
        _cad_tokens.clear()
        self._reload_cookies()
        # Prefer the browser ESN (already verified by Netflix PIN login);
        # only fall back to random if the session file has none.
        self.esn = _device_esn() or _browser_esn() or _gen_esn()
        self.crypto = MSLCrypto()
        self.crypto.generate_rsa()
        print(f'[MSL] ESN after reset: {self.esn}')

    # ---- Combined key-exchange + payload request ----

    def combined_request(self, payload, url_params=''):
        """
        Send a combined MSL key-exchange + payload request to licensedmanifest/1.

        Netflix supports sending the actual data payload together with the initial
        key-exchange request (NONE entity-auth scheme + keyrequestdata).  Netflix
        responds with the new AES session keys (RSA-OAEP wrapped) in the header
        AND the encrypted response payload in the body – all in one round trip.
        This avoids the need to authenticate a second request against pbo_manifests.
        """
        if not self.crypto.rsa_key:
            self.crypto.generate_rsa()
            print('[MSL] Generated new RSA-2048 key pair')

        msg_id = random.SystemRandom().randint(0, 2 ** 52)

        # Unencrypted headerdata: key exchange only — no userauthdata allowed here
        # (Netflix rejects MSL 106042 if userauthdata appears in an unencrypted header).
        # renewable:True is required for the response encryption negotiation (106018 without it).
        headerdata = {
            'messageid': msg_id,
            'renewable': True,
            'capabilities': {'languages': ['en-US'], 'compressionalgos': []},
            'keyrequestdata': self.crypto.key_request_data(),
        }

        data_b64 = base64.standard_b64encode(
            json.dumps(payload).encode('utf-8')).decode()

        outer_header = json.dumps({
            'entityauthdata': {'scheme': 'NONE', 'authdata': {'identity': self.esn}},
            'headerdata': base64.standard_b64encode(
                json.dumps(headerdata).encode('utf-8')).decode(),
            'signature': '',
        })
        outer_payload = json.dumps({
            'payload': base64.standard_b64encode(json.dumps({
                'messageid': msg_id,
                'data': data_b64,
                'sequencenumber': 1,
                'endofmsg': True,
            }).encode('utf-8')).decode(),
            'signature': '',
        })

        resp = self.http.post(
            HANDSHAKE_ENDPOINT + url_params,
            data=outer_header + outer_payload,
            headers=HTTP_HEADERS,
            timeout=30)
        print(f'[MSL] Handshake HTTP {resp.status_code} ({len(resp.content)} bytes)')
        resp.raise_for_status()

        parts = _parse_msl_response(resp.text)
        _check_msl_error(parts[0])

        # Response header is plain (base64 JSON, not encrypted)
        resp_hd = self.crypto.decrypt_header_data(parts[0]['headerdata'], enveloped=False)

        # Extract session keys and mastertoken from the key response
        if 'keyresponsedata' in resp_hd:
            self.crypto.set_mastertoken(resp_hd['keyresponsedata']['mastertoken'])
            self.crypto.init_keys_from_response(resp_hd['keyresponsedata'])
            self.crypto.bound_esn = self.esn
            self._save()
            print('[MSL] Key exchange successful, mastertoken stored')

        if 'useridtoken' in resp_hd:
            self.crypto.save_user_id_token(resp_hd['useridtoken'])
            self._save()
            print('[MSL] useridtoken stored from combined_request')

        # The response payload is encrypted with the new AES keys
        chunks = [p for p in parts if 'payload' in p]
        return _decrypt_chunks(chunks, self.crypto)

    def _ensure_keys(self):
        """
        Ensure AES session keys are established.

        Only runs a combined key-exchange handshake when there is NO valid crypto
        state (fresh server start or after _reset_session).  Useridtoken mismatch
        after mastertoken rotation is intentionally NOT handled here — breaking
        session continuity with a new combined_request causes Netflix DRM to
        reject license renewals with playapi-1044.  Instead, encrypted_request
        falls back to NETFLIXID cookies when no matching useridtoken is available,
        which Netflix accepts and uses to issue a new useridtoken bound to the
        existing mastertoken.
        """
        if (self.crypto.mastertoken
                and not self.crypto.is_expired()
                and self.crypto.encryption_key
                and self.crypto.sign_key):
            return  # have valid AES keys; user identity handled by encrypted_request

        print('[MSL] Establishing session keys via combined handshake…')
        # Any payload triggers key exchange; use a minimal one.
        dummy = {
            'version': 2, 'url': 'licensedManifest',
            'id': int(time.time() * 100000000),
            'languages': ['en-US'],
            'params': {'type': 'standard', 'manifestVersion': 'v2',
                       'viewableId': 0, 'profiles': [], 'licenseType': 'standard',
                       'xid': '0'},
            'echo': '',
        }
        try:
            # combined_request stores keys regardless of app-level error in payload
            self.combined_request(dummy, url_params='?reqAttempt=1&reqName=handshake')
        except MSLError as _e:
            print(f'[MSL] combined_request error (expected if ACCOUNT_NON_MEMBER): {_e}', flush=True)

        if not self.crypto.mastertoken or not self.crypto.encryption_key:
            raise MSLError('Failed to establish MSL session keys')

    def encrypted_request(self, payload, url_params='', _retry=True, endpoint=None):
        """
        Send an encrypted MSL request using the established AES session keys.

        The MSL header is encrypted and includes ``userauthdata`` (EMAIL_PASSWORD)
        so that Netflix's PBCS can verify the user identity and authorise streaming.
        On subsequent calls, the ``useridtoken`` issued by Netflix is reused instead.
        """
        self._ensure_keys()

        uid_token = self.crypto.get_user_id_token()
        msg_id = random.SystemRandom().randint(0, 2 ** 52)

        # renewable=True tells Netflix it may issue/refresh tokens in this response.
        # Required for initial EMAIL_PASSWORD auth (so Netflix issues a new useridtoken)
        # and for any request where a token is present (uid_token renewal) or the
        # mastertoken is in its renewal window.  Always True is safe — Netflix simply
        # doesn't include new tokens when nothing needs refreshing.
        renewable = True
        print(f'[MSL] encrypted_request: uid={uid_token is not None} '
              f'mt_renewal_window={self.crypto.renewal_window} '
              f'mt_expires={self.crypto.expiration} '
              f'renewable={renewable}', flush=True)
        inner_header = {
            'messageid': msg_id,
            'renewable': renewable,
            'capabilities': {'languages': ['en-US'], 'compressionalgos': []},
        }
        if uid_token:
            # Reuse previously issued user identity token
            inner_header['useridtoken'] = uid_token
        elif self.cookies.get('NetflixId') and self.cookies.get('SecureNetflixId'):
            inner_header['userauthdata'] = {
                'scheme': 'NETFLIXID',
                'authdata': {
                    'netflixid': self.cookies['NetflixId'],
                    'securenetflixid': self.cookies['SecureNetflixId'],
                },
            }
        else:
            raise MSLError('No useridtoken and no NETFLIXID cookies available for MSL user auth')

        # Encrypt the header; sign over the raw cipher-envelope bytes
        enc_hd_env = self.crypto.encrypt(json.dumps(inner_header), self.esn)
        enc_hd_bytes = enc_hd_env.encode('utf-8')
        headerdata_b64 = base64.standard_b64encode(enc_hd_bytes).decode()
        sig_hd = self.crypto.sign(enc_hd_bytes)

        # Build and encrypt the payload; sign over raw cipher-envelope bytes
        data_b64 = base64.standard_b64encode(
            json.dumps(payload).encode('utf-8')).decode()
        inner_payload = {
            'messageid': msg_id,
            'data': data_b64,
            'sequencenumber': 1,
            'endofmsg': True,
        }
        enc_pl_env = self.crypto.encrypt(json.dumps(inner_payload), self.esn)
        enc_pl_bytes = enc_pl_env.encode('utf-8')
        payload_b64 = base64.standard_b64encode(enc_pl_bytes).decode()
        sig_pl = self.crypto.sign(enc_pl_bytes)

        outer_header = json.dumps({
            'mastertoken': self.crypto.mastertoken,
            'headerdata': headerdata_b64,
            'signature': sig_hd,
        })
        outer_payload = json.dumps({
            'payload': payload_b64,
            'signature': sig_pl,
        })

        resp = self.http.post(
            (endpoint or HANDSHAKE_ENDPOINT) + url_params,
            data=outer_header + outer_payload,
            headers=HTTP_HEADERS,
            timeout=30)
        print(f'[MSL] Encrypted request HTTP {resp.status_code} ({len(resp.content)} bytes)')
        resp.raise_for_status()

        parts = _parse_msl_response(resp.text)
        try:
            _check_msl_error(parts[0])
        except MSLError as exc:
            err_s = str(exc)
            if '205044' in err_s and _retry:
                print(f'[MSL] {exc} — resetting session and retrying…')
                self._reset_session()
                return self.encrypted_request(payload, url_params, _retry=False, endpoint=endpoint)
            if '205064' in err_s and _retry:
                if self.crypto.get_user_id_token():
                    # useridtoken was rejected (expired) — clear it and retry with EMAIL_PASSWORD.
                    # Do NOT call _reset_session(): that destroys the RSA key pair and makes
                    # Netflix treat us as a new unverified device, causing another 205064 loop.
                    print(f'[MSL] {exc} — useridtoken rejected, clearing token and retrying…')
                    self.crypto.clear_user_id_token()
                    self._save()
                else:
                    # No useridtoken — NETFLIXID auth rejected
                    print(f'[MSL] {exc} — NETFLIXID auth rejected (no useridtoken)')
                self._reload_cookies()
                return self.encrypted_request(payload, url_params, _retry=False, endpoint=endpoint)
            if '205000' in err_s and _retry:
                # Full session reset: discard the old mastertoken (bound to wrong ESN) and
                # reload cookies + pick up the browser ESN, then re-handshake.
                print(f'[MSL] {exc} — resetting session (ESN mismatch) and retrying…')
                self._reset_session()
                return self.encrypted_request(payload, url_params, _retry=False, endpoint=endpoint)
            raise

        # Response header: try encrypted first, fall back to plain
        resp_hd_raw = parts[0].get('headerdata', '')
        try:
            hd_probe = json.loads(base64.standard_b64decode(resp_hd_raw))
            if 'ciphertext' in hd_probe:
                resp_hd = self.crypto.decrypt_header_data(resp_hd_raw, enveloped=True)
            else:
                resp_hd = hd_probe
        except Exception:
            resp_hd = {}

        # Extract and persist new useridtoken if returned
        if 'useridtoken' in resp_hd:
            self.crypto.save_user_id_token(resp_hd['useridtoken'])
            self._save()
            print('[MSL] useridtoken stored')

        # Refresh mastertoken if Netflix sent a new one
        if 'mastertoken' in resp_hd and resp_hd['mastertoken'] != self.crypto.mastertoken:
            self.crypto.set_mastertoken(resp_hd['mastertoken'])
            self._save()

        chunks = [p for p in parts if 'payload' in p]
        return _decrypt_chunks(chunks, self.crypto)


def _gen_esn():
    from secrets import choice
    chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
    return 'NFCDCH-02-' + ''.join(choice(chars) for _ in range(30))


def _device_esn():
    """Return the Android device ESN from device_esn.txt if present, else empty string.

    To use your Android device's ESN (fixes playapi-1044 for ExoPlayer playback):
      1. Open Netflix on your Android device
      2. Tap the menu → Settings → About → ESN (or Help & Settings → About)
      3. Copy the ESN string (e.g. NFANDROID2-PRV-P-SAMSUNG SM-G998B-...)
      4. Paste it into:  addon_data/plugin.video.netflix/device_esn.txt
      5. Delete msl_data.json and msl_manifest_cache/ so a fresh MSL session is created
    """
    try:
        if ESN_FILE.exists():
            esn = ESN_FILE.read_text(encoding='utf-8').strip()
            if esn:
                print(f'[MSL] Using device ESN from {ESN_FILE.name}: {esn[:30]}…')
                return esn
    except Exception:
        pass
    return ''


def _browser_esn():
    """Return the ESN the catalog server saved from the browser, or empty string."""
    try:
        if SESSION_FILE.exists():
            data = json.loads(SESSION_FILE.read_bytes())
            return data.get('netflix_esn', '')
    except Exception:
        pass
    return ''


def _bridge_esn():
    """Real Android device ESN required for WIDEVINE_KEYX (see BRIDGE_ESN_FILE)."""
    try:
        if BRIDGE_ESN_FILE.exists():
            esn = BRIDGE_ESN_FILE.read_text(encoding='utf-8').strip()
            if esn:
                return esn
    except Exception:
        pass
    return ''


def _parse_msl_response(text):
    return json.loads('[' + text.replace('}{', '},{') + ']')


def _check_msl_error(part):
    if 'errordata' in part:
        ed = json.loads(base64.standard_b64decode(part['errordata']))
        eauth = part.get('entityauthdata', {})
        if isinstance(eauth, str):
            try: eauth = json.loads(base64.standard_b64decode(eauth))
            except Exception: pass
        print(f'[MSL] errordata: {json.dumps(ed)} entityauth: {json.dumps(eauth)}', flush=True)
        raise MSLError(f"MSL {ed.get('internalcode')}: {ed.get('errormsg')}")
    if 'error' in part:
        err = part['error']
        raise MSLError(f"MSL error: {err.get('errorDisplayMessage', str(err))}")
    if ('result' in part and isinstance(part.get('result'), list)
            and part['result'] and 'error' in part['result'][0]):
        e = part['result'][0]['error']
        raise MSLError(f"MSL result error: {e.get('errorDisplayMessage', str(e))}")


def _decrypt_chunks(chunks, crypto):
    decrypted = ''
    for chunk in chunks:
        payload = base64.standard_b64decode(chunk['payload'])
        env = json.loads(payload)
        iv = base64.standard_b64decode(env['iv'])
        ct = base64.standard_b64decode(env['ciphertext'])
        pt = json.loads(crypto.decrypt(iv, ct))
        data = pt.get('data')
        if pt.get('compressionalgo') == 'GZIP':
            data = zlib.decompress(
                base64.standard_b64decode(data), 16 + zlib.MAX_WBITS).decode('utf-8')
        else:
            data = base64.standard_b64decode(data).decode('utf-8')
        decrypted += data
    return json.loads(decrypted)


class MSLError(Exception):
    pass


# ---------------------------------------------------------------------------
# Singleton MSL session
# ---------------------------------------------------------------------------

_session: MSLSession = None


def get_session() -> MSLSession:
    global _session
    if _session is None:
        _session = MSLSession()
    return _session


# ---------------------------------------------------------------------------
# Manifest fetching
# ---------------------------------------------------------------------------

# Map video_id → license_url (populated by manifest fetch, used by license proxy)
_license_urls: dict = {}
# Map video_id → cadToken (Netflix cross-service token, must be forwarded to license)
_cad_tokens: dict = {}


def fetch_manifest(video_id: int) -> tuple:
    """Return (mpd_bytes, license_url) for video_id. Uses disk cache."""
    MANIFEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = MANIFEST_CACHE_DIR / f'manifest_{video_id}.json'

    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age < MANIFEST_CACHE_TTL:
            try:
                cached = json.loads(cache_file.read_bytes())
                if 'manifest' in cached:
                    manifest_json = cached['manifest']
                    lic_url = cached['license_url']
                    _license_urls[str(video_id)] = lic_url
                    cad = cached.get('cad_token', '')
                    if cad:
                        _cad_tokens[str(video_id)] = cad
                    mpd_xml = convert_to_dash(manifest_json)
                    print(f'[MSL] Returning cached manifest for {video_id}')
                    return mpd_xml.encode('utf-8'), lic_url
            except Exception:
                pass

    session = get_session()
    xid = str(time.time_ns())[:18]

    nf_payload = {
        'version': 2,
        'url': 'licensedManifest',
        'id': int(time.time() * 100000000),
        'languages': ['en-US'],
        'params': {
            'type': 'standard',
            'manifestVersion': 'v2',
            'viewableId': int(video_id),
            'profiles': PROFILES,
            'flavor': 'PRE_FETCH',
            'drmType': 'widevine',
            'drmVersion': 25,
            'usePsshBox': True,
            'isBranching': False,
            'useHttpsStreams': True,
            'supportsUnequalizedDownloadables': True,
            'imageSubtitleHeight': 1080,
            'uiVersion': '',
            'uiPlatform': 'SHAKTI',
            'clientVersion': '',
            'platform': 'chrome',
            'osVersion': '10.0',
            'osName': 'windows',
            'supportsPreReleasePin': True,
            'supportsWatermark': True,
            'showAllSubDubTracks': False,
            'videoOutputInfo': [{
                'type': 'DigitalVideoOutputDescriptor',
                'outputType': 'unknown',
                'supportedHdcpVersions': [],
                'isHdcpEngaged': False,
            }],
            'titleSpecificData': {str(video_id): {'unletterboxed': True}},
            'preferAssistiveAudio': False,
            'isUIAutoPlay': False,
            'isNonMember': False,
            'desiredVmaf': 'plus_lts',
            'desiredSegmentVmaf': 'plus_lts',
            'requestSegmentVmaf': False,
            'supportsPartialHydration': False,
            'contentPlaygraph': ['start'],
            'supportsAdBreakHydration': False,
            'liveMetadataFormat': 'INDEXED_SEGMENT_TEMPLATE',
            'useBetterTextUrls': True,
            'profileGroups': [{'name': 'default', 'profiles': PROFILES}],
            'licenseType': 'standard',
            'xid': xid,
        },
        'echo': '',
    }

    params = '?reqAttempt=1&reqName=prefetch/licensedManifest'
    raw_result = session.encrypted_request(nf_payload, url_params=params)

    # MSL response envelope: {id, version, serverTime, result: {...manifest...}, common, from}
    manifest = raw_result.get('result', raw_result)

    if isinstance(manifest, list):
        # Some responses wrap in a list — unwrap
        manifest = manifest[0] if manifest else {}

    if manifest.get('error'):
        err = manifest['error']
        raise MSLError(
            f"{err.get('code', 'UNKNOWN')} [{err.get('displayCode', '')}]: "
            f"{err.get('detail', err.get('errorDisplayMessage', str(err)))[:200]}"
        )

    # Check top-level envelope for errors too
    if raw_result.get('error'):
        err = raw_result['error']
        raise MSLError(
            f"{err.get('code', 'UNKNOWN')}: "
            f"{err.get('detail', err.get('errorDisplayMessage', str(err)))[:200]}"
        )

    # Prefer the limited/streaming license (ldl) over the standard (download) license.
    # licenseType=standard triggers playapi-1044 IssueLicensePolicyError for streaming.
    links = manifest.get('links', {})
    lic_url = (links.get('ldl', {}).get('href', '')
               or links.get('license', {}).get('href', ''))
    print(f'[MSL] Using license link: {"ldl" if "ldl" in links else "license"} '
          f'licenseType={lic_url.split("licenseType=")[1].split("&")[0] if "licenseType=" in lic_url else "?"}')
    _license_urls[str(video_id)] = lic_url

    cad_token = raw_result.get('common', {}).get('cadToken', '')
    if cad_token:
        _cad_tokens[str(video_id)] = cad_token
        print(f'[MSL] cadToken captured from manifest response: {cad_token[:30]}…')

    mpd_xml = convert_to_dash(manifest)
    mpd_bytes = mpd_xml.encode('utf-8')

    cache_file.write_text(
        json.dumps({'manifest': manifest, 'license_url': lic_url, 'cad_token': cad_token}),
        encoding='utf-8')

    return mpd_bytes, lic_url


# ---------------------------------------------------------------------------
# DASH MPD Converter (adapted from converter.py, no Kodi deps)
# ---------------------------------------------------------------------------

def convert_to_dash(manifest: dict) -> str:
    """Convert Netflix manifest JSON to an MPEG-DASH MPD string."""
    ET.register_namespace('', 'urn:mpeg:dash:schema:mpd:2011')
    ET.register_namespace('cenc', 'urn:mpeg:cenc:2013')

    duration_secs = int(manifest.get('duration', manifest.get('runtime', 7200000)) / 1000)

    mpd = ET.Element('MPD')
    mpd.set('xmlns', 'urn:mpeg:dash:schema:mpd:2011')
    mpd.set('xmlns:cenc', 'urn:mpeg:cenc:2013')
    mpd.set('mediaPresentationDuration', f'PT{duration_secs}.00S')
    mpd.set('minBufferTime', 'PT12S')
    mpd.set('type', 'static')
    mpd.set('profiles', 'urn:mpeg:dash:profile:isoff-main:2011')

    cdn_index = 0
    movie_id = str(manifest.get('movieId', 'nf'))
    adapt_id = 0  # global counter — DASH requires unique id per AdaptationSet

    period = ET.SubElement(mpd, 'Period', id=movie_id, start='PT0S',
                           duration=f'PT{duration_secs}.00S')

    # ----- Video tracks -----
    vt_list = manifest.get('video_tracks', [])
    has_video_drm = vt_list[0].get('hasDrmStreams', False) if vt_list else False
    video_prot = None
    if has_video_drm and vt_list:
        pssh = vt_list[0].get('drmHeader', {}).get('bytes')
        keyid = vt_list[0].get('drmHeader', {}).get('keyId')
        video_prot = {'pssh': pssh, 'keyid': keyid}

    for vt in vt_list:
        adapt = ET.SubElement(period, 'AdaptationSet',
                              id=str(adapt_id),
                              mimeType='video/mp4',
                              contentType='video')
        adapt_id += 1
        if video_prot:
            _add_protection(vt.get('profile', ''), adapt, **video_prot)
        for stream in vt.get('streams', []):
            if stream.get('isDrm') != has_video_drm:
                continue
            _video_representation(adapt, stream, cdn_index)

    # ----- Audio tracks -----
    at_list = manifest.get('audio_tracks', [])

    for at in at_list:
        adapt = ET.SubElement(period, 'AdaptationSet',
                              id=str(adapt_id),
                              lang=at.get('language', 'und'),
                              contentType='audio',
                              mimeType='audio/mp4')
        adapt_id += 1
        if at.get('hasDrmStreams') and at.get('drmHeader', {}).get('bytes'):
            audio_prot = {
                'pssh': at['drmHeader'].get('bytes'),
                'keyid': at['drmHeader'].get('keyId'),
            }
            _add_protection('audio', adapt, **audio_prot)
        elif video_prot:
            # Netflix uses the same key for video and audio; reuse video PSSH
            _add_protection('audio', adapt, **video_prot)
        # Netflix lists an audio-description track per language with the same lang as
        # the regular one (trackType ASSISTIVE, "English - Audio Description"). With
        # only lang in the MPD the two are identical to the player, and ExoPlayer would
        # sometimes start on the narrated one. Say which is which, in the DASH terms
        # ExoPlayer reads: Role main -> default selection flag, Role description and
        # the AudioPurposeCS accessibility value 1 -> "describes video", never preferred.
        if (at.get('trackType') or at.get('rawTrackType') or '').upper() == 'ASSISTIVE':
            ET.SubElement(adapt, 'Accessibility',
                          schemeIdUri='urn:tva:metadata:cs:AudioPurposeCS:2007', value='1')
            ET.SubElement(adapt, 'Role', schemeIdUri='urn:mpeg:dash:role:2011',
                          value='description')
        else:
            ET.SubElement(adapt, 'Role', schemeIdUri='urn:mpeg:dash:role:2011',
                          value='main')
        if at.get('languageDescription'):
            ET.SubElement(adapt, 'Label').text = at['languageDescription']
        for stream in at.get('streams', []):
            _audio_representation(adapt, stream, cdn_index)

    # ----- Text tracks -----
    tt_list = manifest.get('timedtexttracks', [])
    for tt in tt_list:
        if tt.get('isNoneTrack', False):
            continue
        dls = tt.get('ttDownloadables')
        if not dls:
            continue
        profile = next(iter(dls))
        dl = dls[profile]
        is_vtt = profile == 'webvtt-lssdh-ios8'
        adapt = ET.SubElement(period, 'AdaptationSet',
                              id=str(adapt_id),
                              lang=tt.get('language', 'und'),
                              contentType='text',
                              mimeType='text/vtt' if is_vtt else 'application/ttml+xml',
                              codecs='wvtt' if is_vtt else 'stpp')
        adapt_id += 1
        role = ET.SubElement(adapt, 'Role',
                             schemeIdUri='urn:mpeg:dash:role:2011',
                             value='subtitle')
        rep_id = str(list(tt.get('downloadableIds', {}).values() or ['sub'])[0])
        rep = ET.SubElement(adapt, 'Representation', id=rep_id)
        # URL can be in 'urls' list or legacy 'downloadUrls' dict; prefer IPv4 CDN
        url = ''
        if 'urls' in dl and dl['urls']:
            url = dl['urls'][min(cdn_index, len(dl['urls']) - 1)]['url']
            for u in dl['urls']:
                host = u.get('url', '').split('/')[2] if '/' in u.get('url', '') else ''
                if not host.startswith('ipv6-'):
                    url = u['url']
                    break
        elif 'downloadUrls' in dl and dl['downloadUrls']:
            urls = list(dl['downloadUrls'].values())
            url = urls[min(cdn_index, len(urls) - 1)]
        ET.SubElement(rep, 'BaseURL').text = url

    raw = ET.tostring(mpd, encoding='unicode', method='xml')
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + raw


def _add_protection(profile, adapt, pssh, keyid):
    if keyid:
        kid_str = str(uuid.UUID(bytes=base64.standard_b64decode(keyid)))
        ET.SubElement(adapt, 'ContentProtection', attrib={
            'schemeIdUri': 'urn:mpeg:dash:mp4protection:2011',
            'cenc:default_KID': kid_str,
            'value': 'cbcs' if 'av1' in profile else 'cenc',
        })
    prot = ET.SubElement(adapt, 'ContentProtection', attrib={
        'schemeIdUri': 'urn:uuid:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED',
        'value': 'widevine',
    })
    if pssh:
        ET.SubElement(prot, 'cenc:pssh').text = pssh


def _video_representation(adapt, stream, cdn_index):
    fps_val = stream.get('framerate_value', 24)
    fps_scale = stream.get('framerate_scale', 1)
    url = _pick_url(stream, cdn_index)
    if not url:
        return
    rep = ET.SubElement(adapt, 'Representation',
                        id=str(stream.get('downloadable_id', '')),
                        width=str(stream.get('res_w', 0)),
                        height=str(stream.get('res_h', 0)),
                        bandwidth=str(stream.get('bitrate', 0) * 1024),
                        codecs=_video_codec(stream.get('content_profile', '')),
                        frameRate=f'{fps_val}/{fps_scale}',
                        mimeType='video/mp4')
    ET.SubElement(rep, 'BaseURL').text = url
    _segment_base(rep, stream)


def _audio_representation(adapt, stream, cdn_index):
    url = _pick_url(stream, cdn_index)
    if not url:
        return
    ch_map = {'1.0': '1', '2.0': '2', '5.1': '6', '7.1': '8'}
    channels = ch_map.get(stream.get('channels', '2.0'), '2')
    profile = stream.get('content_profile', '')
    codec = 'ec-3' if ('ddplus-' in profile or 'dd-' in profile) else 'mp4a.40.5'
    rep = ET.SubElement(adapt, 'Representation',
                        id=str(stream.get('downloadable_id', '')),
                        codecs=codec,
                        bandwidth=str(stream.get('bitrate', 0) * 1024),
                        mimeType='audio/mp4')
    ET.SubElement(rep, 'AudioChannelConfiguration',
                  schemeIdUri='urn:mpeg:dash:23003:3:audio_channel_configuration:2011',
                  value=channels)
    ET.SubElement(rep, 'BaseURL').text = url
    _segment_base(rep, stream)


def _pick_url(stream, cdn_index):
    """Pick a CDN URL; prefer IPv4 hostnames over IPv6-only ones."""
    if 'urls' in stream and stream['urls']:
        urls = stream['urls']
        # Prefer a non-IPv6-only CDN so Android devices without IPv6 can reach it
        for u in urls:
            host = u.get('url', '').split('/')[2] if '/' in u.get('url', '') else ''
            if not host.startswith('ipv6-'):
                return u['url']
        return urls[min(cdn_index, len(urls) - 1)]['url']
    if 'downloadUrls' in stream and stream['downloadUrls']:
        vals = list(stream['downloadUrls'].values())
        return vals[min(cdn_index, len(vals) - 1)]
    return ''


def _segment_base(rep, stream):
    sidx = stream.get('sidx')
    if not sidx:
        return
    end = sidx['offset'] + sidx['size'] - 1  # inclusive end; HTTP byte ranges are [start, end]
    fps_val = stream.get('framerate_value')
    fps_scale = stream.get('framerate_scale')
    attrib = {
        'indexRange': f'{sidx["offset"]}-{end}',
        'indexRangeExact': 'true',
    }
    if fps_val and fps_scale:
        attrib['timescale'] = str(1000 * fps_val * fps_scale)
    sb = ET.SubElement(rep, 'SegmentBase', **attrib)
    ET.SubElement(sb, 'Initialization', range=f'0-{sidx["offset"] - 1}')


def _video_codec(profile):
    if profile.startswith('hevc-dv'):
        return 'dvhe'
    if profile.startswith('hevc'):
        return 'hevc'
    if profile.startswith('vp9'):
        return f'vp9.{profile[11:12]}'
    if 'av1' in profile:
        return 'av01'
    # H.264 — derive codec string from profile level
    if 'mpl30' in profile or 'hpl30' in profile:
        return 'avc1.4d401e'
    if 'mpl31' in profile or 'hpl31' in profile:
        return 'avc1.4d401f'
    if 'mpl40' in profile or 'hpl40' in profile:
        return 'avc1.4d4028'
    return 'avc1.4d401f'


# ---------------------------------------------------------------------------
# License proxy
# ---------------------------------------------------------------------------

def fetch_license(video_id: int, challenge_body: bytes) -> bytes:
    """
    Forward a Widevine challenge to Netflix MSL and return the license bytes.

    ExoPlayer's HttpMediaDrmCallback always POSTs raw Widevine protobuf bytes
    (application/octet-stream), regardless of the licenseChallenge template in
    streamConfig. The base64 / b{SSM}!b{SID} paths below are kept for Kodi's
    inputstream.adaptive but the raw-bytes path is what executes in practice.
    """
    print(f'[MSL] License body ({len(challenge_body)} bytes): {challenge_body[:120]}', flush=True)

    # Detect format: raw bytes vs base64-encoded (text) body
    try:
        body_text = challenge_body.decode('utf-8')
    except UnicodeDecodeError:
        # Raw binary challenge bytes; base64-encode for Netflix
        body_text = None

    license_url = _license_urls.get(str(video_id), '')

    _lic_params = parse_qs(urlparse(license_url).query)
    drm_ctx_id = _lic_params.get('drmContextId', [None])[0]

    if body_text is None:
        # Raw Widevine challenge — use drmContextId from license URL as session ID
        challenge_b64 = base64.standard_b64encode(challenge_body).decode('utf-8')
        sid = str(drm_ctx_id) if drm_ctx_id else f'drmsid-{video_id}'
    elif '!' in body_text:
        parts = body_text.split('!', 1)
        challenge_b64 = parts[0]
        sid_raw = parts[1]
        try:
            sid = base64.standard_b64decode(sid_raw).decode('utf-8')
        except Exception:
            sid = sid_raw
    else:
        # Just base64(challenge), no session ID
        challenge_b64 = body_text.strip()
        sid = str(drm_ctx_id) if drm_ctx_id else f'drmsid-{video_id}'

    xid = str(time.time_ns())[:18]
    cad_token = _cad_tokens.get(str(video_id), '')
    print(f'[MSL] License request: drmSessionId={sid!r} cadToken={bool(cad_token)}', flush=True)

    nf_payload = {
        'version': 2,
        'url': license_url,
        'id': int(time.time() * 100000000),
        'languages': ['en-US'],
        'params': [{
            'drmSessionId': sid,
            'clientTime': int(time.time()),
            'challengeBase64': challenge_b64,
            'xid': xid,
            'clientVersion': '',
            'platform': 'chrome',
            'osVersion': '10.0',
            'osName': 'windows',
        }],
        'echo': 'drmSessionId',
    }
    if cad_token:
        nf_payload['common'] = {'cadToken': cad_token}

    params = ('?reqAttempt=1&reqName=license'
              '&clienttype=akira&uiversion=&browsername=chrome'
              '&browserversion=&osname=windows&osversion=10.0')
    session = get_session()
    # License requests must go to the dedicated license endpoint, not the combined
    # licensedmanifest endpoint — using the wrong endpoint causes playapi-1044.
    raw_result = session.encrypted_request(
        nf_payload, url_params=params, endpoint=LICENSE_ENDPOINT)

    # Always update cadToken from the latest response (success or error)
    new_cad = raw_result.get('common', {}).get('cadToken', '')
    if new_cad:
        _cad_tokens[str(video_id)] = new_cad

    # Unwrap outer MSL envelope if present
    result = raw_result.get('result', raw_result)

    if isinstance(result, list) and result:
        lic_b64 = result[0].get('licenseResponseBase64', '')
        if lic_b64:
            return base64.standard_b64decode(lic_b64)

    print(f'[MSL] License failed — raw_result: {json.dumps(raw_result)[:1000]}', flush=True)
    raise MSLError(f'Unexpected license response: {raw_result}')


# ---------------------------------------------------------------------------
# MSL Crypto Bridge — Android MediaDrm-backed WIDEVINE_KEYX
#
# For native Android clients (e.g. yauiclient) that hold a real Widevine CDM.
# Unlike MSLCrypto (pure-Python RSA, ASYMMETRIC_WRAPPED), this path never has
# access to raw AES/HMAC session key material — Netflix's WIDEVINE_KEYX
# response only returns opaque key IDs that the *device's own* MediaDrm CDM
# resolves internally. Every encrypt/decrypt/sign/verify operation is
# therefore delegated to the client across a short HTTP round trip; this
# server only ever handles ciphertext, plaintext (once the client sends it
# back), and opaque ID strings — never actual key bytes.
#
# Full choreography (see yauiclient_msl_bridge_handoff.md for the client side):
#   1. POST /msl/keyx/start                      -> {initData}
#   2. POST /msl/keyx/finish  {keyRequest}        -> {keyResponse, mediaDrmKeyId, mediaDrmHmacKeyId}
#   3. POST /msl/manifest/start {videoId}         -> {cached:true, manifest}  OR  {opId, ...}
#      POST /msl/license/start  {videoId, challengeBase64} -> {opId, ...}
#   4. POST /msl/exchange/send  {opId, headerEnvelope, headerSignature,
#                                       payloadEnvelope, payloadSignature}
#                                                  -> {headerCiphertext?, headerIv?, chunks:[...]}
#   5. POST /msl/exchange/finish {opId, headerPlaintext?, chunkPlaintexts:[...]}
#                                                  -> {manifest} or {license}
#
# NOTE on the two different "key id" concepts used below (easy to confuse):
#   - mediaDrmKeyId / mediaDrmHmacKeyId: the opaque handles returned once by
#     /msl/keyx/finish. The client passes these to every MediaDrm.encrypt /
#     decrypt / sign / verify call for the lifetime of the bridge session.
#   - envelopeKeyId: a per-request STRING ("<esn>_<sequencenumber>") embedded
#     inside the MSL wire envelope's "keyid" JSON field. This is Netflix's own
#     MSL protocol bookkeeping label, unrelated to the MediaDrm handles above,
#     and is never passed to any MediaDrm call.
# ---------------------------------------------------------------------------

_bridge_lock = threading.Lock()
_bridge_pending: dict = {}


def _bridge_gc():
    now = time.time()
    stale = [k for k, v in _bridge_pending.items() if now - v['created'] > BRIDGE_OP_TTL]
    for k in stale:
        _bridge_pending.pop(k, None)


class BridgeSession:
    """
    MSL session state for the Android MediaDrm crypto bridge (WIDEVINE_KEYX).

    Holds only opaque references (mastertoken, MediaDrm key IDs) - never raw
    AES/HMAC key material, which stays inside the client's on-device CDM.
    """

    def __init__(self):
        self.cookies = {}
        self.credentials = {}
        self.http = requests.Session()
        self.esn = _bridge_esn()
        self.mastertoken = None
        self.sequence_number = 0
        self.renewal_window = None
        self.expiration = None
        self.media_drm_key_id = None       # base64 string from Netflix's keyresponsedata
        self.media_drm_hmac_key_id = None  # base64 string from Netflix's keyresponsedata
        self.user_id_token = None
        self._load()

    def _load(self):
        if SESSION_FILE.exists():
            try:
                sd = json.loads(SESSION_FILE.read_bytes())
                for c in sd.get('cookies', []):
                    self.cookies[c['name']] = c['value']
                    self.http.cookies.set(c['name'], c['value'], domain='.netflix.com')
            except Exception:
                pass
        if CREDENTIALS_FILE.exists():
            try:
                self.credentials = json.loads(CREDENTIALS_FILE.read_bytes())
            except Exception:
                pass
        if BRIDGE_DATA_FILE.exists():
            try:
                data = json.loads(BRIDGE_DATA_FILE.read_bytes())
                self.media_drm_key_id = data.get('media_drm_key_id')
                self.media_drm_hmac_key_id = data.get('media_drm_hmac_key_id')
                self.user_id_token = data.get('user_id_token')
                if data.get('mastertoken'):
                    self.set_mastertoken(data['mastertoken'])
            except Exception as exc:
                print(f'[MSL-bridge] Failed to load bridge session: {exc}', flush=True)

    def _save(self):
        if self.mastertoken:
            BRIDGE_DATA_FILE.write_text(json.dumps({
                'mastertoken': self.mastertoken,
                'media_drm_key_id': self.media_drm_key_id,
                'media_drm_hmac_key_id': self.media_drm_hmac_key_id,
                'user_id_token': self.user_id_token,
            }), encoding='utf-8')

    def set_mastertoken(self, mastertoken):
        td = json.loads(base64.standard_b64decode(mastertoken['tokendata']))
        self.mastertoken = mastertoken
        self.sequence_number = td.get('sequencenumber', 0)
        self.renewal_window = td['renewalwindow']
        self.expiration = td['expiration']

    def reset(self):
        """Discard mastertoken/key-id state before a fresh WIDEVINE_KEYX handshake.

        A repeat /msl/keyx/start+finish (e.g. the spike retrying at a different
        security level) while this session still holds a valid mastertoken from a
        prior attempt is exactly the scenario that produced MSL 207006 ("Request
        failed validation during key exchange") in testing — starting genuinely
        fresh avoids asking Netflix to validate a new key exchange for an entity
        that, from our side, still looks like it has one outstanding.
        """
        self.mastertoken = None
        self.sequence_number = 0
        self.renewal_window = None
        self.expiration = None
        self.media_drm_key_id = None
        self.media_drm_hmac_key_id = None
        self.user_id_token = None
        self._identity_trace = []
        if BRIDGE_DATA_FILE.exists():
            try:
                BRIDGE_DATA_FILE.unlink()
            except Exception:
                pass

    def is_ready(self):
        return bool(self.mastertoken and self.media_drm_key_id and self.media_drm_hmac_key_id
                    and (self.expiration or 0) > time.time())


_bridge_session: BridgeSession = None


def get_bridge_session() -> BridgeSession:
    global _bridge_session
    if _bridge_session is None:
        _bridge_session = BridgeSession()
    return _bridge_session


# ---------------------------------------------------------------------------
# Identity-consistency trace (getPartnerToken / 205007 diagnosis)
#
# Working hypothesis (handoff round 11, item 2): getPartnerToken's
# AUTHENTICATION_SERVICE_ERROR and the manifest 205007 are consistent with the
# WIDEVINE_KEYX mastertoken (a DEVICE entity) and the CLCS-login cookies (an
# ACCOUNT session) not belonging to one identity.  If keyx runs under one device
# visitor (nfvdid) and CLCS login binds cookies under a different one, no
# cookie-bound token mint can bridge them - which is exactly the shape of both
# failures.  These helpers snapshot every identity-bearing field at each leg so a
# divergence is visible in the log on the next clean run.  Cookie values are
# truncated - nothing sensitive is emitted.
# ---------------------------------------------------------------------------

def _esn_family(esn):
    """The device-class prefix of an ESN (e.g. 'NFANDROID2-PRV-'), which is what
    Netflix routes device-class backends by - not the full per-model string."""
    if not esn:
        return ''
    parts = esn.split('-')
    return '-'.join(parts[:2]) + '-' if len(parts) >= 2 else esn


def _mt_plaintext(session):
    """Plaintext (unencrypted) fields of the bridge mastertoken's tokendata. The
    entity 'identity' lives in the ENCRYPTED sessiondata (inside the CDM), so it's
    not here - but serialnumber/sequencenumber uniquely tag the token, which is
    enough to tell whether two legs share the same mastertoken."""
    try:
        td = json.loads(base64.standard_b64decode(session.mastertoken['tokendata']))
        return {'serialnumber': td.get('serialnumber'),
                'sequencenumber': td.get('sequencenumber'),
                'expiration': td.get('expiration')}
    except Exception:
        return {}


def _bridge_identity_snapshot(session, phase):
    """Capture and log the identity state at one point in the bridge flow.
    Appends to session._identity_trace and prints a one-line summary."""
    def _short(v, n):
        return (v[:n] + '…') if v else None
    ck = session.http.cookies.get
    snap = {
        'phase': phase,
        'esn': session.esn,
        'esn_family': _esn_family(session.esn),
        'mt': _mt_plaintext(session),
        'nfvdid': _short(ck('nfvdid'), 14),
        'gsid': _short(ck('gsid'), 14),
        'NetflixId': _short(ck('NetflixId'), 6),
        'SecureNetflixId': _short(ck('SecureNetflixId'), 6),
    }
    if not hasattr(session, '_identity_trace'):
        session._identity_trace = []
    session._identity_trace.append(snap)
    print(f'[MSL-bridge][identity] {phase}: esn_family={snap["esn_family"]} '
          f'mt_serial={snap["mt"].get("serialnumber")} '
          f'nfvdid={snap["nfvdid"]} gsid={snap["gsid"]} '
          f'NetflixId={"set" if snap["NetflixId"] else "MISSING"} '
          f'SecureNetflixId={"set" if snap["SecureNetflixId"] else "MISSING"}',
          flush=True)
    return snap


def _bridge_identity_verdict(session):
    """Cross-check the captured snapshots and print explicit PASS/WARN/FAIL lines.
    Safe to call at any point - missing legs are simply skipped."""
    trace = getattr(session, '_identity_trace', [])
    by_phase = {s['phase']: s for s in trace}
    pre = by_phase.get('post-nfvdid')
    keyx = by_phase.get('post-keyx')
    login = by_phase.get('post-clcs-login')
    print('[MSL-bridge][identity] ---- consistency verdict ----', flush=True)

    # 1. Device class: does the keyx ESN actually begin with the device_type we
    #    declare to CLCS?  The ESN is '{device_type}-{serial}', so a correctly
    #    aligned persona means keyx['esn'].startswith(TV_DEVICE_TYPE).
    if keyx:
        family_match = bool(keyx['esn_family']) and TV_DEVICE_TYPE.startswith(keyx['esn_family'])
        model_match = bool(keyx['esn']) and keyx['esn'].startswith(TV_DEVICE_TYPE)
        print(f'[MSL-bridge][identity] device-class: keyx esn={keyx["esn"]} '
              f'vs login device_type={TV_DEVICE_TYPE} -> '
              f'family {"MATCH" if family_match else "MISMATCH (FAIL)"}, '
              f'model {"MATCH (device_type is the ESN prefix)" if model_match else "MISMATCH (WARN: login declares a device_type the ESN is not)"}',
              flush=True)

    # 2. nfvdid stability: same device-visitor id before keyx and after login.
    if pre and login:
        if pre['nfvdid'] and pre['nfvdid'] == login['nfvdid']:
            print('[MSL-bridge][identity] nfvdid: PASS (stable keyx->login, one device visitor)', flush=True)
        elif not pre['nfvdid']:
            print('[MSL-bridge][identity] nfvdid: WARN (never set at bootstrap)', flush=True)
        else:
            print(f'[MSL-bridge][identity] nfvdid: FAIL (rotated: bootstrap={pre["nfvdid"]} '
                  f'!= post-login={login["nfvdid"]}; login ran under a different device visitor)',
                  flush=True)

    # 3. mastertoken continuity: the token in play now matches the one keyx minted.
    if keyx:
        now = _mt_plaintext(session)
        if now and now.get('serialnumber') == keyx['mt'].get('serialnumber'):
            print('[MSL-bridge][identity] mastertoken: PASS (same serial as keyx-minted token)', flush=True)
        else:
            print(f'[MSL-bridge][identity] mastertoken: WARN (serial now={now.get("serialnumber")} '
                  f'!= keyx={keyx["mt"].get("serialnumber")})', flush=True)

    # 4. Account cookies present after login (needed for any cookie-bound mint).
    if login:
        have = login['NetflixId'] and login['SecureNetflixId']
        print(f'[MSL-bridge][identity] account cookies: '
              f'{"PASS (NetflixId+SecureNetflixId set)" if have else "FAIL (missing; CLCS login bound no account)"}',
              flush=True)

    # 5. gsid present (the CLCS session a token mint would reference).
    if login:
        print(f'[MSL-bridge][identity] gsid: '
              f'{"PASS (obtained)" if login["gsid"] else "WARN (not set; getPartnerToken has no CLCS session to reference)"}',
              flush=True)
    print('[MSL-bridge][identity] --------------------------------', flush=True)


def _tv_bootstrap_nfvdid(session):
    """Step 0 (tv backend only): fetch the 'nfvdid' cookie real TV clients get
    before ever touching MSL. Best-effort - if it fails or Netflix doesn't set
    the cookie, we proceed without it and let the handshake itself tell us
    whether it was actually required."""
    try:
        resp = session.http.get(
            TV_NFVDID_BOOTSTRAP_URL,
            params=_tv_nfvdid_bootstrap_params(session.esn),
            headers=TV_NFVDID_BOOTSTRAP_HEADERS, timeout=15,
            # androidtv.prod.cloud.netflix.com's cert chain isn't resolving against
            # this machine's trust store (unlike the other Netflix hosts we call) -
            # this is a non-sensitive config-fetch used only to get a device-id
            # cookie, not somewhere we're exchanging credentials, so skip verification
            # here rather than block the (already best-effort) bootstrap on it.
            verify=False)
        nfvdid = session.http.cookies.get('nfvdid')
        print(f'[MSL-bridge] tv nfvdid bootstrap HTTP {resp.status_code} '
              f'(nfvdid {"obtained" if nfvdid else "NOT set"})', flush=True)
    except Exception as exc:
        print(f'[MSL-bridge] tv nfvdid bootstrap failed (continuing without it): {exc}', flush=True)
    _bridge_identity_snapshot(session, 'post-nfvdid')


# --- TV backend: pre-login AUI (App UI) bootstrap + pathEvaluator ---
# Genuinely missing until now, found by reading the reference tool's own README
# step-by-step: real TV clients run this AFTER nfvdid but BEFORE the
# WIDEVINE_KEYX handshake/login - our flow jumped straight from nfvdid to the
# handshake, skipping it entirely. Unconfirmed whether it's actually
# load-bearing for the getPartnerToken/manifest wall, but it's cheap, it's
# what real clients do here that we weren't, and it's the one concrete,
# previously-unidentified gap between our flow and the reference's.
TV_AUI_SW_VERSION = 'UI-release-20260408_44798-gibbon-sapphire-darwinql'
TV_AUI_APP_VERSION = 'UI-release-20260408_44798-gibbon-r100-aui-nrdjs=v3.12.55'
TV_AUI_UI_SEM_VER = '44798.0.0'
TV_HEALTHCHECK_URL = 'https://nrdp.prod.cloud.netflix.com/healthcheck'
TV_AUI_PATHEVALUATOR_URL = 'https://api-global.netflix.com/aui/pathEvaluator/tv/latest'
TV_AUI_STARTUP_JS_BASE = 'https://secure.netflix.com/us/tvui/aui/20260408_44798/release_v8/auiStartup.js'


def _tv_bootstrap_aui(session):
    """Pre-login 'Bootstrap AUI + pathEvaluator' step: fetches the AUI startup
    JS, a healthcheck ping, and a pathEvaluator GET - all before the
    WIDEVINE_KEYX handshake. Best-effort (matches the reference's own
    try/except around this exact block); a failure here doesn't block the
    handshake, it just means we tried without whatever session state this
    would have established."""
    esn = session.esn
    launch_uid = str(uuid.uuid4())
    aui_referer = (
        f'{TV_AUI_STARTUP_JS_BASE}?q=source_type%3D2%26launchUID%3D{launch_uid}'
        '&dw=1280&dh=720&dar=16_9&reg=false&noMemberTarget=true')
    ua = (f'Netflix/2025.2.3.0 (DEVTYPE={TV_DEVICE_TYPE}; Milo=1.0.6315; '
          'build_number=6315; build_sha=a1b915de)')
    try:
        session.http.get(aui_referer, headers={
            'User-Agent': ua,
            'Accept': 'application/javascript,text/javascript,application/x-javascript',
        }, timeout=30, verify=False)
        session.http.get(TV_HEALTHCHECK_URL, headers={
            'User-Agent': ua, 'Accept': '*/*',
            'x-netflix.context.sdk-version': '2025.2.3.0',
            'X-Netflix.request.id': uuid.uuid4().hex.upper(),
            'X-Netflix.Request.Client.Context':
                '{"canvas":"OTHER","feature":"OTHER","appView":"appLoading",'
                '"appstate":"foreground","reason":"unknown"}',
            'X-Netflix.Request.NonJson.Headers': 'true',
            'x-netflix.client.netjs.version': '3.0.5',
            'X-Netflix.request.attempt': '1',
            'Referer': aui_referer,
        }, timeout=30, verify=False)

        params = [
            ('ab_ui_ver', 'darwin'), ('application_name', 'htmltvui'),
            ('application_v', TV_AUI_APP_VERSION), ('dh', '720'), ('dw', '1280'),
            ('falcor_server', '0.1.0'), ('materialize', 'true'),
            ('mdxlib_version', '2025.2.3.0'), ('nrdapp_version', '2025.2.3.0'),
            ('nrdlib_version', '2025.2.3.0'), ('nrdp', 'true'), ('revision', 'latest'),
            ('sdk_version', '2025.2.3.0'),
            ('sw_version', ('12.1.9-23083 R 2025.2 android-30-JPLAYER2 '
                             'ninja_6==NVIDIA/mdarcy/mdarcy:11/RQ1A.210105.003/'
                             '7825230_4040.2147:user/release-keys')),
            ('tag', 'latest'), ('ui_sem_ver', TV_AUI_UI_SEM_VER),
            ('webapiConfigAppName', 'htmltvui'), ('withSize', 'true'),
            ('availableLocales', 'zh,ta,ml,ko,te,gu,zh,kn,ur,ja'),
            ('deviceLocale', 'en-CA'), ('deviceModel', TV_REAL_DEVICE_MODEL),
            ('deviceName', TV_REAL_DEVICE_NAME), ('deviceTypeOverride', TV_DEVICE_TYPE),
            ('esn', esn), ('hasGooglePlayServiceOnTenfoot', 'true'),
            ('isSuspendedMode', 'false'), ('netflixClientPlatform', 'tenfootMDS'),
            ('nglVersion', 'NGL_3'), ('resolution', '720p'), ('secureVLV', 'true'),
            ('suppScripts', ('Hant,Tibt,Thai,Taml,Sinh,Orya,Mlym,Laoo,Armn,Geor,Kore,'
                              'Telu,Beng,*,Hebr,Cyrl,Gujr,Hans,Deva,Guru,Cans,Ethi,'
                              'Cher,Mymr,Knda,Grek,Latn,Arab,Jpan')),
            ('swVersion', TV_AUI_SW_VERSION), ('ui_trace_tag', 'aui-ql'),
            ('inAppSwVersion', TV_AUI_APP_VERSION),
            ('path', '["aui",["appconfig","partnerData","requestContext","userContext"]]'),
            ('path', '["aui","truths",["project.bao.ui.enabled","tvui.aui.bugsnag.enabled","tvui.aui.clcs.enabled"]]'),
            ('json', 'true'), ('method', 'get'), ('seed', str(random.random())),
        ]
        resp = session.http.get(
            TV_AUI_PATHEVALUATOR_URL + '?' + urlencode(params, doseq=True),
            headers={
                'User-Agent': ua, 'Accept': '*/*', 'Accept-Encoding': 'deflate,gzip',
                'x-netflix.context.sdk-version': '2025.2.3.0',
                'X-Netflix.request.id': uuid.uuid4().hex.upper(),
                'X-Netflix.Request.Client.Context':
                    '{"canvas":"OTHER","feature":"OTHER","appView":"appLoading",'
                    '"appstate":"foreground","reason":"unknown"}',
                'X-Gibbon-Cache-Control': 'no-cache',
                'X-Netflix.request.expiry.timeout': '20000',
                'X-Netflix.Client.Request.Name': 'ui/falcorUnclassified',
                'X-Netflix.Request.Routing':
                    '{"control_tag":"auinqtv","path":"/nq/aui/endpoint/%5E1.0.0-tv/pathEvaluator"}',
                'x-netflix.client.last-interacted-days': '0',
                'X-Netflix.Request.NonJson.Headers': 'true',
                'x-netflix.client.netjs.version': '3.0.5',
                'X-Netflix.request.attempt': '1',
                'Referer': aui_referer,
            }, timeout=30, verify=False)
        resp.raise_for_status()
        print(f'[MSL-bridge] tv AUI bootstrap OK (HTTP {resp.status_code})', flush=True)
    except Exception as exc:
        print(f'[MSL-bridge] tv AUI bootstrap failed (non-fatal, continuing): {exc}', flush=True)


def bridge_keyx_start():
    """Step 1: hand the client the fixed init data for MediaDrm.getKeyRequest()."""
    session = get_bridge_session()
    if not session.esn:
        raise MSLError(
            'No Android device ESN configured for the bridge — '
            f'put the real device ESN in {BRIDGE_ESN_FILE}')
    # Always start a fresh handshake attempt clean — see BridgeSession.reset()'s
    # docstring for why a stale mastertoken from a prior attempt causes MSL 207006.
    session.reset()
    if BRIDGE_BACKEND == 'tv':
        _tv_bootstrap_nfvdid(session)
        _tv_bootstrap_aui(session)
    return {'initData': base64.standard_b64encode(BRIDGE_KEYX_INIT_DATA).decode()}


def bridge_keyx_finish(key_request_b64: str):
    """Step 2: exchange the device's MediaDrm key request for a Netflix mastertoken."""
    session = get_bridge_session()
    msg_id = random.SystemRandom().randint(0, 2 ** 52)

    if BRIDGE_BACKEND == 'tv':
        # TV backend experiment (NVIDIA Shield-class) - see BRIDGE_BACKEND's
        # comment above. Same real-client header shape as android_ftl below
        # (handshake/nonreplayable/recipient/timestamp/sender/encoderformats),
        # but compressionalgos includes GZIP here to match MSL_TV's default
        # exactly - untested whether that matters, but it's what real TV clients send.
        headerdata = {
            'messageid': msg_id,
            'renewable': True,
            'handshake': True,
            'nonreplayable': False,
            'recipient': 'Netflix',
            'capabilities': {
                'compressionalgos': ['GZIP'],
                'languages': ['en-US', 'en-PH', 'en'],
                'encoderformats': ['JSON'],
            },
            'timestamp': int(time.time()),
            'sender': session.esn,
            'keyrequestdata': [{
                'scheme': 'WIDEVINE',
                'keydata': {'keyrequest': key_request_b64},
            }],
        }
        data_b64 = ''
        endpoint = TV_HANDSHAKE_ENDPOINT
        url_params = ''
        headers = _tv_http_headers('mintCookies', session.esn)
    elif BRIDGE_BACKEND == 'android_ftl':
        # Native Android FTL backend experiment - see BRIDGE_BACKEND's comment
        # above. Header shape matches what real Android MSL clients send for a
        # handshake (handshake/nonreplayable/recipient/timestamp/sender +
        # encoderformats), not our existing Cadmium-shaped header below.
        headerdata = {
            'messageid': msg_id,
            'renewable': True,
            'handshake': True,
            'nonreplayable': False,
            'recipient': 'Netflix',
            'capabilities': {
                'compressionalgos': [],
                'languages': ['en-US', 'en'],
                'encoderformats': ['JSON'],
            },
            'timestamp': int(time.time()),
            'sender': session.esn,
            'keyrequestdata': [{
                'scheme': 'WIDEVINE',
                'keydata': {'keyrequest': key_request_b64},
            }],
        }
        data_b64 = ''  # real clients send an empty handshake payload, not a dummy manifest req
        endpoint = ANDROID_FTL_HANDSHAKE_ENDPOINT
        url_params = ''
        headers = dict(ANDROID_FTL_HTTP_HEADERS)
        headers['x-netflix.esn'] = session.esn
        headers['x-netflix.client.ftl.esn'] = session.esn
        headers['x-netflix.request.id'] = uuid.uuid4().hex
    else:
        headerdata = {
            'messageid': msg_id,
            'renewable': True,
            'capabilities': {'languages': ['en-US'], 'compressionalgos': []},
            'keyrequestdata': [{
                'scheme': 'WIDEVINE',
                'keydata': {'keyrequest': key_request_b64},
            }],
        }
        # Minimal dummy payload, same pattern as the RSA path's combined handshake —
        # its response is discarded; only the key-exchange header matters here, and
        # we have no way to decrypt an app-level response yet (no session keys until
        # AFTER this exchange completes).
        dummy = {
            'version': 2, 'url': 'licensedManifest',
            'id': int(time.time() * 100000000),
            'languages': ['en-US'],
            'params': {'type': 'standard', 'manifestVersion': 'v2',
                       'viewableId': 0, 'profiles': [], 'licenseType': 'standard',
                       'xid': '0'},
            'echo': '',
        }
        data_b64 = base64.standard_b64encode(json.dumps(dummy).encode('utf-8')).decode()
        endpoint = HANDSHAKE_ENDPOINT
        url_params = '?reqAttempt=1&reqName=handshake'
        headers = BRIDGE_HTTP_HEADERS

    outer_header = json.dumps({
        'entityauthdata': {'scheme': 'NONE', 'authdata': {'identity': session.esn}},
        'headerdata': base64.standard_b64encode(
            json.dumps(headerdata).encode('utf-8')).decode(),
        'signature': '',
    })
    outer_payload = json.dumps({
        'payload': base64.standard_b64encode(json.dumps({
            'messageid': msg_id, 'data': data_b64,
            'sequencenumber': 1, 'endofmsg': True,
        }).encode('utf-8')).decode(),
        'signature': '',
    })

    resp = session.http.post(
        endpoint + url_params,
        data=outer_header + outer_payload, headers=headers, timeout=30)
    print(f'[MSL-bridge] keyx HTTP {resp.status_code} ({len(resp.content)} bytes)', flush=True)
    resp.raise_for_status()

    parts = _parse_msl_response(resp.text)
    _check_msl_error(parts[0])

    resp_hd = json.loads(base64.standard_b64decode(parts[0]['headerdata']))
    keyresponsedata = resp_hd.get('keyresponsedata')
    if not keyresponsedata:
        raise MSLError(f'No keyresponsedata in WIDEVINE_KEYX response: {resp_hd}')

    session.set_mastertoken(keyresponsedata['mastertoken'])
    keydata = keyresponsedata['keydata']
    session.media_drm_key_id = keydata['encryptionkeyid']
    session.media_drm_hmac_key_id = keydata['hmackeyid']
    session._save()
    print('[MSL-bridge] WIDEVINE_KEYX successful, mastertoken stored', flush=True)
    _bridge_identity_snapshot(session, 'post-keyx')

    if BRIDGE_BACKEND == 'tv':
        # Run the CLCS login immediately, synchronously, right here - it needs no
        # device crypto (plain HTTPS + cookies), so there's no reason to wait for
        # a separate client call. This also sidesteps a real timing problem: the
        # spike fires a second /msl/keyx/start (forced L3) within ~1s of success,
        # which resets the session - there'd be no reliable window to run this as
        # a standalone step before that reset wipes the mastertoken it needs.
        try:
            if NF_TV_OTP:
                # Spike: authenticate via pairing code (activated at netflix.com/tv2)
                # instead of email/password, to test whether a device-paired session
                # clears the getPartnerToken / 205007 wall that credential-in-MSL hits.
                print('[MSL-bridge] tv CLCS: using OTP (pairing-code) login (NF_TV_OTP)', flush=True)
                membership = _tv_clcs_login_otp(session)
            else:
                membership = _tv_clcs_login(session)
            print(f'[MSL-bridge] tv CLCS login result: membershipStatus={membership!r}', flush=True)
        except Exception as exc:
            print(f'[MSL-bridge] tv CLCS login failed (keyx result still returned): {exc}', flush=True)
        _bridge_identity_snapshot(session, 'post-clcs-login')
        _bridge_identity_verdict(session)

    return {
        'keyResponse': keydata['cdmkeyresponse'],
        'mediaDrmKeyId': session.media_drm_key_id,
        'mediaDrmHmacKeyId': session.media_drm_hmac_key_id,
    }


def _bridge_inner_header(session, msg_id):
    inner_header = {
        'messageid': msg_id,
        'renewable': True,
        'capabilities': {'languages': ['en-US'], 'compressionalgos': []},
        'sender': session.esn,
    }
    if session.user_id_token:
        inner_header['useridtoken'] = session.user_id_token
    elif session.credentials.get('username') and session.credentials.get('password'):
        # NETFLIXID cookies are minted for the *web* entity (netflix_catalog.py's
        # browser login) and get MSL 205032 "does not match entity identity" when
        # presented under this Android/WIDEVINE_KEYX mastertoken - a binding
        # mismatch, not a stale-credential one (confirmed with freshly refreshed
        # cookies). EMAIL_PASSWORD is the scheme real MSL clients use to mint a
        # useridtoken natively bound to *this* mastertoken/entity in one step.
        inner_header['userauthdata'] = {
            'scheme': 'EMAIL_PASSWORD',
            'authdata': {
                'email': session.credentials['username'],
                'password': session.credentials['password'],
            },
        }
    elif session.cookies.get('NetflixId') and session.cookies.get('SecureNetflixId'):
        inner_header['userauthdata'] = {
            'scheme': 'NETFLIXID',
            'authdata': {
                'netflixid': session.cookies['NetflixId'],
                'securenetflixid': session.cookies['SecureNetflixId'],
            },
        }
    # else: omit userauthdata entirely rather than erroring - still a useful, real
    # signal (ACCOUNT_NON_MEMBER) if neither credential is available.
    return inner_header


def _rsa_cross_token_authdata():
    """Best-effort: build a USER_ID_TOKEN userauthdata block from the RSA/
    Cadmium path's own already-valid (NETFLIXID-authenticated) useridtoken,
    paired with the mastertoken it was issued under.

    Real MSL clients support presenting an identity token issued under a
    DIFFERENT mastertoken than the one currently encrypting the message (see
    Hugoved's MSL-MGK reference: UserAuthentication.UserIDToken sends
    {"useridtoken": {...}, "mastertoken": {...}} together, not just the bare
    token). The RSA path already has a working, currently-valid useridtoken
    (that's why it gets all the way to license/1044 - manifest/account-level
    auth already succeeds there) - presenting it here sidesteps minting a
    FRESH token under the TV/Android mastertoken via getPartnerToken, which
    has consistently failed with AUTHENTICATION_SERVICE_ERROR.
    """
    if not MSL_DATA_FILE.exists():
        return None
    try:
        data = json.loads(MSL_DATA_FILE.read_bytes())
        uid_token = (data.get('user_id_tokens') or {}).get('main')
        rsa_mastertoken = (data.get('tokens') or {}).get('mastertoken')
        if not uid_token or not rsa_mastertoken:
            return None
        return {
            'scheme': 'USER_ID_TOKEN',
            'authdata': {
                'useridtoken': uid_token,
                'mastertoken': rsa_mastertoken,
            },
        }
    except Exception as exc:
        print(f'[MSL-bridge] _rsa_cross_token_authdata failed: {exc}', flush=True)
        return None


def _bridge_inner_header_tv(session, msg_id):
    """Header shape for TV-backend messages (config/mintcookies/ping) - matches
    MSL_TV's real header fields. Deliberately carries NO userauthdata, matching
    the reference client (user_auth=None on all of these routes) - real TV
    clients rely purely on cookies at the raw HTTP layer, already sent
    automatically since it's the same requests.Session as the CLCS login.

    Two experiments confirmed this the hard way rather than by inspection:
    both a cross-mastertoken USER_ID_TOKEN (the RSA path's own valid token,
    paired with ITS mastertoken - see _rsa_cross_token_authdata) and NETFLIXID
    using the live, genuinely-same-session cookies from _tv_clcs_login (not the
    stale browser_session.json ones session.cookies holds) broke a call
    (tv/config/start) that works cleanly with no userauthdata at all - both
    rejected with MSL 205032/105032 "does not match entity identity". So this
    isn't a stale/wrong-cookie problem, and it isn't a wrong-userauthdata-shape
    problem either - these routes just don't accept userauthdata, period.

    The bare (unwrapped) 'useridtoken' field below is a different mechanism -
    matches Kodi's own proven same-mastertoken approach, was never implicated
    in either failure above (session.user_id_token has been None in every real
    test so far, so this branch has never actually fired), and stays in case
    something eventually populates it."""
    inner_header = {
        'messageid': msg_id,
        'renewable': True,
        'handshake': False,
        'nonreplayable': False,
        'recipient': 'Netflix',
        'capabilities': {
            'compressionalgos': ['GZIP'],
            'languages': ['en-US', 'en-PH', 'en'],
            'encoderformats': ['JSON'],
        },
        'timestamp': int(time.time()),
        'sender': session.esn,
    }
    if session.user_id_token:
        inner_header['useridtoken'] = session.user_id_token
    return inner_header


def _bridge_inner_header_tv_auth(session, msg_id):
    """Header shape for TV-backend manifest/license calls - unlike
    config/mintcookies/ping (which reject userauthdata outright), manifest/
    license are content-serving routes where real clients DO carry a user-auth
    signal.

    PREFERS NETFLIXID with the live, genuinely-same-session cookies from
    _tv_clcs_login (NOT the stale browser_session.json ones session.cookies
    holds).  Rationale (2026-07-15): EMAIL_PASSWORD has now failed twice with
    205007 on this TV route even with a full real-device persona and a fully
    consistent identity (device-class/nfvdid/gsid/mastertoken all PASS in the
    [MSL-bridge][identity] verdict), and getPartnerToken can't mint a useridtoken
    either.  The RSA/Cadmium sibling path proves NETFLIXID is the mechanism that
    works: presenting the NETFLIXID cookies with no useridtoken makes Netflix mint
    a fresh useridtoken bound to the current mastertoken in one step (that's how
    the RSA path reaches license/1044 - its manifest/account auth succeeds).  The
    earlier NETFLIXID 205032 ("does not match entity identity") happened under the
    OLD mismatched identity (Shield persona / stale cookies); with the identity
    now consistent that binding error should be resolved.  Falls back to
    EMAIL_PASSWORD only if the live cookies are missing."""
    inner_header = _bridge_inner_header_tv(session, msg_id)
    if 'useridtoken' not in inner_header:
        netflix_id = session.http.cookies.get('NetflixId')
        secure_netflix_id = session.http.cookies.get('SecureNetflixId')
        if netflix_id and secure_netflix_id:
            inner_header['userauthdata'] = {
                'scheme': 'NETFLIXID',
                'authdata': {
                    'netflixid': netflix_id,
                    'securenetflixid': secure_netflix_id,
                },
            }
        elif session.credentials.get('username') and session.credentials.get('password'):
            inner_header['userauthdata'] = {
                'scheme': 'EMAIL_PASSWORD',
                'authdata': {
                    'email': session.credentials['username'],
                    'password': session.credentials['password'],
                },
            }
    scheme = (inner_header.get('userauthdata') or {}).get('scheme') \
        or ('useridtoken' if 'useridtoken' in inner_header else 'none')
    print(f'[MSL-bridge] tv manifest/license user-auth scheme={scheme}', flush=True)
    return inner_header


def _bridge_start_exchange(session, purpose, nf_payload, endpoint, url_params,
                            send_headers=None, header_builder=None):
    """Common step 3: build plaintext header/payload, stash pending state, hand
    the client everything it needs to encrypt+sign locally via MediaDrm."""
    from secrets import token_bytes

    if not session.is_ready():
        raise MSLError('Bridge session not established — run /msl/keyx/start+finish first')

    msg_id = random.SystemRandom().randint(0, 2 ** 52)
    inner_header = (header_builder or _bridge_inner_header)(session, msg_id)
    inner_payload = {
        'messageid': msg_id,
        'data': base64.standard_b64encode(json.dumps(nf_payload).encode('utf-8')).decode(),
        'sequencenumber': 1,
        'endofmsg': True,
    }

    header_iv = token_bytes(16)
    payload_iv = token_bytes(16)
    op_id = str(uuid.uuid4())

    with _bridge_lock:
        _bridge_gc()
        _bridge_pending[op_id] = {
            'created': time.time(),
            'purpose': purpose,
            'endpoint': endpoint,
            'url_params': url_params,
            'send_headers': send_headers or BRIDGE_HTTP_HEADERS,
        }

    # The client's CryptoSession is AES/CBC/NoPadding (per the spike doc), which requires
    # exact 16-byte-aligned input — arbitrary JSON text essentially never is. Pad here
    # (PKCS7, matching MSLCrypto.encrypt's convention for the RSA path) so the client's
    # encrypt() never sees an unaligned length. bridge_exchange_finish() unpads the
    # matching direction on the way back in.
    header_pt_padded = Padding.pad(json.dumps(inner_header).encode('utf-8'), 16)
    payload_pt_padded = Padding.pad(json.dumps(inner_payload).encode('utf-8'), 16)

    return {
        'opId': op_id,
        'envelopeKeyId': f'{session.esn}_{session.sequence_number}',
        'headerPlaintext': base64.standard_b64encode(header_pt_padded).decode(),
        'headerIv': base64.standard_b64encode(header_iv).decode(),
        'payloadPlaintext': base64.standard_b64encode(payload_pt_padded).decode(),
        'payloadIv': base64.standard_b64encode(payload_iv).decode(),
    }


def bridge_manifest_start(video_id: int):
    """Step 3 (manifest): cache hit returns the MPD immediately; otherwise
    starts a bridge exchange mirroring fetch_manifest()'s RSA equivalent.

    Uses its own cache file (manifest_{id}_bridge.json, or _bridge_tv.json for
    the TV backend), deliberately NOT shared with the RSA path's
    manifest_{id}.json — a cached license_url is tied to whichever session's
    playbackContextId fetched it, so reusing the RSA/Chrome-cached entry here
    would feed the Android-identified license request a Chrome-context URL
    (and vice versa: a bridge-cached entry could silently break the working
    RSA/uiclient.html path for the same title).
    """
    MANIFEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_suffix = '_bridge_tv' if BRIDGE_BACKEND == 'tv' else '_bridge'
    cache_file = MANIFEST_CACHE_DIR / f'manifest_{video_id}{cache_suffix}.json'
    if cache_file.exists() and time.time() - cache_file.stat().st_mtime < MANIFEST_CACHE_TTL:
        try:
            cached = json.loads(cache_file.read_bytes())
            if 'manifest' in cached:
                _license_urls[str(video_id)] = cached['license_url']
                if cached.get('cad_token'):
                    _cad_tokens[str(video_id)] = cached['cad_token']
                print(f'[MSL-bridge] Returning cached manifest for {video_id}', flush=True)
                return {'cached': True, 'manifest': convert_to_dash(cached['manifest'])}
        except Exception:
            pass

    session = get_bridge_session()
    _bridge_identity_snapshot(session, 'pre-manifest')
    _bridge_identity_verdict(session)
    xid = str(time.time_ns())[:18]
    manifest_params = {
        'type': 'standard', 'manifestVersion': 'v2',
        'viewableId': int(video_id), 'profiles': PROFILES,
        'flavor': 'PRE_FETCH', 'drmType': 'widevine', 'drmVersion': 25,
        'usePsshBox': True, 'isBranching': False, 'useHttpsStreams': True,
        'supportsUnequalizedDownloadables': True, 'imageSubtitleHeight': 1080,
        'uiVersion': '', 'uiPlatform': 'SHAKTI' if BRIDGE_BACKEND != 'tv' else 'tv_ui',
        'clientVersion': '',
        # Genuinely Android this time — the *session itself* is Android-
        # identified via WIDEVINE_KEYX, so these params are now consistent
        # with the actual CDM (unlike the earlier RSA+android-params
        # experiment, which failed because the session was still Chrome).
        'platform': 'android', 'osVersion': '11', 'osName': 'android',
        'supportsPreReleasePin': True, 'supportsWatermark': True,
        'showAllSubDubTracks': False,
        'videoOutputInfo': [{
            'type': 'DigitalVideoOutputDescriptor', 'outputType': 'unknown',
            'supportedHdcpVersions': [], 'isHdcpEngaged': False,
        }],
        'titleSpecificData': {str(video_id): {'unletterboxed': True}},
        'preferAssistiveAudio': False, 'isUIAutoPlay': False, 'isNonMember': False,
        'desiredVmaf': 'plus_lts', 'desiredSegmentVmaf': 'plus_lts',
        'requestSegmentVmaf': False, 'supportsPartialHydration': False,
        'contentPlaygraph': ['start'], 'supportsAdBreakHydration': False,
        'liveMetadataFormat': 'INDEXED_SEGMENT_TEMPLATE', 'useBetterTextUrls': True,
        'profileGroups': [{'name': 'default', 'profiles': PROFILES}],
        'licenseType': 'standard', 'xid': xid,
    }

    if BRIDGE_BACKEND == 'tv':
        # manifest/license are routes real clients DO carry userauthdata on
        # (unlike config/mintcookies/ping, confirmed to reject it outright).
        # NETFLIXID here previously got MSL 205032 (entity mismatch), and
        # dropping userauthdata entirely got ACCOUNT_NON_MEMBER instead of an
        # error - progress, but not a member session. Trying EMAIL_PASSWORD
        # now (see _bridge_inner_header_tv_auth): real Android Netflix
        # installs on this account confirm password sign-in is a genuinely
        # supported first-class credential, and it's never been tried against
        # this TV-class entity before (only against Cadmium, the wrong
        # device class, where it got 205007).
        nf_payload = {
            'version': 2, 'common': dict(TV_PBO_COMMON), 'url': '/manifest',
            'languages': ['en-CA'], 'params': manifest_params,
        }
        result = _bridge_start_exchange(
            session, purpose='manifest', nf_payload=nf_payload,
            endpoint=TV_MANIFEST_ENDPOINT,
            url_params='?ab_ui_ver=darwin&nrdapp_version=2025.2.3.0',
            send_headers=_tv_http_headers('manifest', session.esn),
            header_builder=_bridge_inner_header_tv_auth)
    else:
        nf_payload = {
            'version': 2, 'url': 'licensedManifest',
            'id': int(time.time() * 100000000),
            'languages': ['en-US'],
            'params': manifest_params,
            'echo': '',
        }
        result = _bridge_start_exchange(
            session, purpose='manifest', nf_payload=nf_payload,
            endpoint=HANDSHAKE_ENDPOINT,
            url_params='?reqAttempt=1&reqName=prefetch/licensedManifest')
    _bridge_pending[result['opId']]['video_id'] = video_id
    return result


def bridge_license_start(video_id: int, challenge_body: bytes):
    """Step 3 (license): mirrors fetch_license()'s RSA equivalent."""
    license_url = _license_urls.get(str(video_id), '')
    _lic_params = parse_qs(urlparse(license_url).query)
    drm_ctx_id = _lic_params.get('drmContextId', [None])[0]
    sid = str(drm_ctx_id) if drm_ctx_id else f'drmsid-{video_id}'
    challenge_b64 = base64.standard_b64encode(challenge_body).decode('utf-8')

    xid = str(time.time_ns())[:18]
    cad_token = _cad_tokens.get(str(video_id), '')
    session = get_bridge_session()

    if BRIDGE_BACKEND == 'tv':
        # Cadmium's LICENSE_ENDPOINT is a fixed "router" - the manifest's
        # extracted license_url is just an internal routing value inside the
        # encrypted payload, not the actual HTTP target. TV_MANIFEST_ENDPOINT
        # doesn't fit that router pattern (no dedicated TV license-router
        # endpoint is confirmed anywhere), so here license_url IS the physical
        # HTTP target - POST directly to whatever Netflix's own manifest
        # response told us, rather than guessing a hardcoded endpoint.
        if not license_url:
            raise MSLError('No license_url from a prior TV manifest fetch - run manifest first')
        nf_payload = {
            'version': 2, 'common': dict(TV_PBO_COMMON), 'url': '/license',
            'languages': ['en-CA'],
            'params': [{
                'drmSessionId': sid, 'clientTime': int(time.time()),
                'challengeBase64': challenge_b64, 'xid': xid,
                'clientVersion': '', 'platform': 'android',
                'osVersion': '11', 'osName': 'android',
            }],
        }
        result = _bridge_start_exchange(
            session, purpose='license', nf_payload=nf_payload,
            endpoint=license_url, url_params='',
            send_headers=_tv_http_headers('license', session.esn),
            header_builder=_bridge_inner_header_tv_auth)
    else:
        nf_payload = {
            'version': 2, 'url': license_url,
            'id': int(time.time() * 100000000),
            'languages': ['en-US'],
            'params': [{
                'drmSessionId': sid, 'clientTime': int(time.time()),
                'challengeBase64': challenge_b64, 'xid': xid,
                'clientVersion': '', 'platform': 'android',
                'osVersion': '11', 'osName': 'android',
            }],
            'echo': 'drmSessionId',
        }
        if cad_token:
            nf_payload['common'] = {'cadToken': cad_token}
        params = ('?reqAttempt=1&reqName=license'
                  '&clienttype=akira&uiversion=&browsername=android'
                  '&browserversion=&osname=android&osversion=11')
        result = _bridge_start_exchange(
            session, purpose='license', nf_payload=nf_payload,
            endpoint=LICENSE_ENDPOINT, url_params=params)
    _bridge_pending[result['opId']]['video_id'] = video_id
    return result


def bridge_tv_login():
    """TV backend step: run the CLCS login flow (plain HTTPS, no client crypto
    needed) so the bridge's HTTP session carries an authenticated account's
    cookies. Call bridge_tv_mintcookies_start() next to actually pull a
    useridtoken bound to the WIDEVINE_KEYX mastertoken out of Netflix."""
    session = get_bridge_session()
    if not session.is_ready():
        raise MSLError('Bridge session not established — run /msl/keyx/start+finish first')
    membership = _tv_clcs_login(session)
    cookies = session.http.cookies.get_dict()
    logged_in = membership == 'CURRENT_MEMBER' and 'NetflixId' in cookies and 'SecureNetflixId' in cookies
    return {'membershipStatus': membership, 'loggedIn': logged_in}


def bridge_tv_config_start():
    """TV backend step, run BEFORE bridge_tv_mintcookies_start(): a 'config'
    MSL message to a separate PBO config endpoint. The reference implementation
    always does this before getPartnerToken - skipping it produced a real-device
    result of getPartnerToken/playapi-AUTHENTICATION_SERVICE_ERROR:
    UNABLE_TO_TALK_TO_AUTHENTICATION_SERVICE (a backend error, not an MSL one),
    consistent with this priming call being required first.

    The reference implementation sends a flat {"method": "config", "params": {}}
    application_data, but its MSL_TV.send_message() override runs everything
    through normalize_application_data() first, which auto-wraps that into the
    same full PBO envelope every other call uses (version/common/url/languages/
    params, with url derived from "method": "config" -> "/config"). We weren't
    replicating that wrapping - sending the flat shape produced an HTTP 400
    (rejected before ever reaching MSL/app-level processing, unlike the other
    calls' errors which were all HTTP 200 with an app-level error inside)."""
    session = get_bridge_session()
    nf_payload = {
        'version': 2, 'common': dict(TV_PBO_COMMON), 'url': '/config',
        'languages': ['en-CA'], 'params': {},
    }
    return _bridge_start_exchange(
        session, purpose='tv_config', nf_payload=nf_payload,
        endpoint=TV_CONFIG_ENDPOINT, url_params='',
        send_headers=_tv_http_headers('config', session.esn),
        header_builder=_bridge_inner_header_tv)


def bridge_tv_mintcookies_start():
    """TV backend step: an MSL message carrying no userauthdata at all - real
    TV clients tie it to the account purely via cookies (set by
    bridge_tv_login, same HTTP session) rather than any MSL user-auth scheme.

    Route is '/getPartnerToken', not '/mintCookies' - confirmed against the
    reference tool: '/mintCookies' is only used ONCE, right after the
    handshake and BEFORE login, and *that* call's useridtoken (if any) shows
    up in the decrypted PAYLOAD, not the header. The reliable POST-login
    useridtoken refresh real TV clients rely on is a getPartnerToken/ping loop
    whose decrypted HEADER carries 'useridtoken' - which is exactly what
    bridge_exchange_finish already checks for generically. First real-device
    test against '/mintCookies' completed with no MSL error but no token
    either, consistent with this being the wrong route rather than a auth
    failure."""
    session = get_bridge_session()
    _bridge_identity_snapshot(session, 'pre-getPartnerToken')
    _bridge_identity_verdict(session)
    nf_payload = {
        'version': 2, 'common': dict(TV_PBO_COMMON), 'url': '/getPartnerToken',
        'languages': ['en-CA'], 'params': {},
    }
    return _bridge_start_exchange(
        session, purpose='tv_mintcookies', nf_payload=nf_payload,
        endpoint=TV_HANDSHAKE_ENDPOINT, url_params='',
        send_headers=_tv_http_headers('getPartnerToken', session.esn),
        header_builder=_bridge_inner_header_tv)


def bridge_tv_ping_start():
    """Cheap follow-up test: the reference client's post-login sequence is
    getPartnerToken -> ping -> getPartnerToken, not a single call - if
    getPartnerToken alone is the wrong one to carry a useridtoken for this
    account (e.g. it's specifically an ISP/partner-billing token, unrelated to
    general session auth), '/ping' is worth checking before building out a
    bigger TV-backend manifest/license path."""
    session = get_bridge_session()
    nf_payload = {
        'version': 2, 'common': dict(TV_PBO_COMMON), 'url': '/ping',
        'languages': ['en-CA'], 'params': {},
    }
    return _bridge_start_exchange(
        session, purpose='tv_ping', nf_payload=nf_payload,
        endpoint=TV_HANDSHAKE_ENDPOINT, url_params='',
        send_headers=_tv_http_headers('ping', session.esn),
        header_builder=_bridge_inner_header_tv)


def bridge_exchange_send(op_id, header_envelope, header_signature,
                          payload_envelope, payload_signature):
    """
    Step 4: assemble the real MSL envelope from client-encrypted+signed
    pieces, POST to Netflix, and hand back whatever the client needs to
    decrypt locally.

    header_envelope / payload_envelope are the EXACT JSON strings the client
    built and signed (see BridgeSession docstring above) — not raw ciphertext.
    """
    op = _bridge_pending.get(op_id)
    if not op:
        raise MSLError(f'Unknown or expired bridge exchange: {op_id}')

    session = get_bridge_session()
    outer_header = json.dumps({
        'mastertoken': session.mastertoken,
        'headerdata': base64.standard_b64encode(
            header_envelope.encode('utf-8')).decode(),
        'signature': header_signature,
    })
    outer_payload = json.dumps({
        'payload': base64.standard_b64encode(
            payload_envelope.encode('utf-8')).decode(),
        'signature': payload_signature,
    })

    resp = session.http.post(
        op['endpoint'] + op['url_params'],
        data=outer_header + outer_payload, headers=op.get('send_headers', BRIDGE_HTTP_HEADERS),
        timeout=30,
        # Some Netflix hosts' cert chains don't validate on this dev machine
        # (api-global.netflix.com, androidtv.prod.cloud.netflix.com) while
        # others do (nrdp25.prod.ftl.netflix.com, nrdp.prod.cloud.netflix.com) -
        # an environment trust-store gap, not a security concern for this
        # local diagnostic bridge. The MSL payload itself stays encrypted/
        # signed regardless of TLS verification.
        verify=False)
    print(f'[MSL-bridge] exchange HTTP {resp.status_code} ({len(resp.content)} bytes)', flush=True)
    if not resp.ok:
        print(f'[MSL-bridge] exchange error body: {resp.text[:1000]}', flush=True)
    resp.raise_for_status()

    parts = _parse_msl_response(resp.text)
    _check_msl_error(parts[0])

    resp_hd_raw = parts[0].get('headerdata', '')
    hd_probe = json.loads(base64.standard_b64decode(resp_hd_raw))

    out = {'opId': op_id, 'chunks': []}
    if 'ciphertext' in hd_probe:
        out['headerCiphertext'] = hd_probe['ciphertext']
        out['headerIv'] = hd_probe['iv']
        op['header_encrypted'] = True
    else:
        op['header_encrypted'] = False
        op['plain_header'] = hd_probe

    for part in parts:
        if 'payload' not in part:
            continue
        env = json.loads(base64.standard_b64decode(part['payload']))
        out['chunks'].append({'ciphertext': env['ciphertext'], 'iv': env['iv']})

    return out


def bridge_exchange_finish(op_id, header_plaintext_b64, chunk_plaintexts_b64):
    """
    Step 5: reassemble Netflix's decrypted response (mirrors _decrypt_chunks'
    post-processing, minus the decrypt itself — the client already did that
    via MediaDrm), persist session token updates, and return the final
    manifest/license.
    """
    op = _bridge_pending.pop(op_id, None)
    if not op:
        raise MSLError(f'Unknown or expired bridge exchange: {op_id}')

    session = get_bridge_session()

    # The client decrypted with AES/CBC/NoPadding, so what it hands back still has the
    # PKCS7 padding Netflix's own response ciphertext carries (same reason MSLCrypto.decrypt
    # unpads for the RSA path) - strip it here before treating the bytes as JSON.
    if op.get('header_encrypted'):
        resp_hd = json.loads(Padding.unpad(base64.standard_b64decode(header_plaintext_b64), 16))
    else:
        resp_hd = op.get('plain_header', {})

    if 'useridtoken' in resp_hd:
        session.user_id_token = resp_hd['useridtoken']
        session._save()
    if 'mastertoken' in resp_hd and resp_hd['mastertoken'] != session.mastertoken:
        session.set_mastertoken(resp_hd['mastertoken'])
        session._save()

    decrypted = ''
    for chunk_b64 in chunk_plaintexts_b64:
        pt = json.loads(Padding.unpad(base64.standard_b64decode(chunk_b64), 16))
        data = pt.get('data')
        if pt.get('compressionalgo') == 'GZIP':
            data = zlib.decompress(
                base64.standard_b64decode(data), 16 + zlib.MAX_WBITS).decode('utf-8')
        else:
            data = base64.standard_b64decode(data).decode('utf-8')
        decrypted += data
    raw_result = json.loads(decrypted) if decrypted else {}

    purpose = op['purpose']
    video_id = op.get('video_id')

    if purpose == 'tv_config':
        print(f'[MSL-bridge] tv_config decrypted payload: {json.dumps(raw_result)[:1500]}', flush=True)
        return {'ok': not raw_result.get('error'), 'result': raw_result}

    if purpose in ('tv_mintcookies', 'tv_ping'):
        # The useridtoken (if Netflix returned one) was already pulled out of
        # resp_hd above - that's the actual goal of this call, the decrypted
        # payload body itself (if any) isn't meaningful otherwise.
        print(f'[MSL-bridge] {purpose} decrypted header: {json.dumps(resp_hd)[:2000]}', flush=True)
        print(f'[MSL-bridge] {purpose} decrypted payload: {json.dumps(raw_result)[:2000]}', flush=True)
        return {'gotUserIdToken': bool(session.user_id_token), 'result': raw_result}

    if purpose == 'manifest':
        if BRIDGE_BACKEND == 'tv':
            # Response schema for the TV/nrdjs manifest endpoint is unconfirmed -
            # log it so a schema mismatch (e.g. a different key than 'links' for
            # the license URL) is diagnosable from one test instead of another
            # blind round trip.
            print(f'[MSL-bridge] tv manifest decrypted payload (top-level keys): '
                  f'{list(raw_result.keys())}', flush=True)
            print(f'[MSL-bridge] tv manifest decrypted payload: {json.dumps(raw_result)[:3000]}', flush=True)
        manifest = raw_result.get('result', raw_result)
        if isinstance(manifest, list):
            manifest = manifest[0] if manifest else {}
        if manifest.get('error'):
            err = manifest['error']
            raise MSLError(f"{err.get('code', 'UNKNOWN')} [{err.get('displayCode', '')}]: "
                            f"{err.get('detail', err.get('errorDisplayMessage', str(err)))[:200]}")
        links = manifest.get('links', {})
        lic_url = (links.get('ldl', {}).get('href', '')
                   or links.get('license', {}).get('href', ''))
        _license_urls[str(video_id)] = lic_url
        cad_token = raw_result.get('common', {}).get('cadToken', '')
        if cad_token:
            _cad_tokens[str(video_id)] = cad_token
        mpd_xml = convert_to_dash(manifest)
        MANIFEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        # Bridge-specific cache file — see bridge_manifest_start() for why this must
        # never share a filename with the RSA path's manifest_{id}.json.
        cache_suffix = '_bridge_tv' if BRIDGE_BACKEND == 'tv' else '_bridge'
        (MANIFEST_CACHE_DIR / f'manifest_{video_id}{cache_suffix}.json').write_text(
            json.dumps({'manifest': manifest, 'license_url': lic_url, 'cad_token': cad_token}),
            encoding='utf-8')
        return {'manifest': mpd_xml}

    if purpose == 'license':
        if BRIDGE_BACKEND == 'tv':
            print(f'[MSL-bridge] tv license decrypted payload: {json.dumps(raw_result)[:2000]}', flush=True)
        new_cad = raw_result.get('common', {}).get('cadToken', '')
        if new_cad:
            _cad_tokens[str(video_id)] = new_cad
        result = raw_result.get('result', raw_result)
        if isinstance(result, list) and result:
            lic_b64 = result[0].get('licenseResponseBase64', '')
            if lic_b64:
                return {'license': lic_b64}
        raise MSLError(f'Unexpected license response: {raw_result}')

    raise MSLError(f'Unknown bridge purpose: {purpose}')


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

def _rewrite_mpd_urls(mpd_bytes: bytes, proxy_base: str, vid: str = '') -> bytes:
    """Inject dashif:Laurl so ExoPlayer discovers the license URL from the MPD.

    CDN BaseURLs are left pointing at Netflix's own nflxvideo.net servers —
    ExoPlayer fetches media segments directly, no proxying needed for that part.
    """
    text = mpd_bytes.decode('utf-8')

    # Inject dashif:Laurl so ExoPlayer discovers the license URL from the MPD
    # (ExoPlayer 2.18+ reads this automatically — avoids depending on yauiclient
    #  parsing the inputstream.adaptive.license_key property)
    if vid:
        laurl = (
            f'<dashif:Laurl xmlns:dashif="urn:mpeg:dash:schema:mpd:2011:dashif">'
            f'{proxy_base}/license?vid={vid}'
            f'</dashif:Laurl>'
        )
        # Insert inside every Widevine ContentProtection that has a cenc:pssh child
        text = text.replace('</cenc:pssh></ContentProtection>',
                            f'</cenc:pssh>{laurl}</ContentProtection>')

    return text.encode('utf-8')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f'[MSL] {self.address_string()} - {fmt % args}', flush=True)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.end_headers()

    def do_GET(self):
        print(f'[MSL] GET {self.path} from {self.client_address[0]}', flush=True)
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = parsed.path

        if path == '/ping':
            self._text(200, 'ok')

        elif path in ('/manifest', '/get_manifest'):
            vid = (qs.get('vid') or qs.get('videoid') or [None])[0]
            if not vid:
                self._text(400, 'Missing vid')
                return
            try:
                mpd, lic_url = fetch_manifest(int(vid))
                # Proxy all CDN URLs through this server so Android devices
                # don't need direct access to ISP-peered Netflix CDN servers.
                client_host = self.headers.get('Host', f'{_local_ip()}:{self.server.server_address[1]}')
                mpd = _rewrite_mpd_urls(mpd, f'http://{client_host}', vid=vid)
                self._bytes(200, mpd, 'application/dash+xml')
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self._text(500, str(exc))

        elif path == '/cdn':
            # Proxy a Netflix CDN URL — used so Android devices reach media through this server
            from urllib.parse import unquote
            target = (qs.get('url') or [None])[0]
            if not target:
                self._text(400, 'Missing url')
                return
            try:
                range_hdr = self.headers.get('Range', '')
                fwd_headers = {
                    'User-Agent': HTTP_HEADERS['User-Agent'],
                    # Prevent CDN from returning gzip-encoded body. If the CDN
                    # gzips and requests decompresses, the forwarded Content-Length
                    # would be the compressed size while the body is larger →
                    # ExoPlayer reads Content-Length bytes and gets EOFException.
                    'Accept-Encoding': 'identity',
                }
                if range_hdr:
                    fwd_headers['Range'] = range_hdr
                r = requests.get(target, headers=fwd_headers, stream=True, timeout=30)
                self.send_response(r.status_code)
                for h in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges'):
                    if h in r.headers:
                        self.send_header(h, r.headers[h])
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                for chunk in r.iter_content(65536):
                    self.wfile.write(chunk)
            except Exception as exc:
                print(f'[MSL] /cdn error: {exc}', flush=True)
                self._text(502, str(exc))

        elif path == '/info':
            ip = _local_ip()
            port = self.server.server_address[1]
            self._bytes(200,
                        json.dumps({'host': ip, 'port': port}).encode(),
                        'application/json')

        else:
            self._text(404, 'Not found')

    def do_POST(self):
        print(f'[MSL] POST {self.path} from {self.client_address[0]} content-type={self.headers.get("content-type","?")} content-length={self.headers.get("content-length","?")}', flush=True)
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = parsed.path

        if path in ('/license', '/get_license'):
            vid = (qs.get('vid') or qs.get('videoid') or [None])[0]
            length = int(self.headers.get('content-length', 0))
            body = self.rfile.read(length)
            print(f'[MSL] POST /license vid={vid} body_len={length} content-type={self.headers.get("content-type", "?")}', flush=True)
            if not vid:
                self._text(400, 'Missing vid')
                return
            try:
                lic_resp = fetch_license(int(vid), body)
                print(f'[MSL] License OK: {len(lic_resp)} bytes', flush=True)
                self._bytes(200, lic_resp, 'application/octet-stream')
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self._text(500, str(exc))

        elif path == '/msl/keyx/start':
            self._bridge_call(lambda body: bridge_keyx_start())

        elif path == '/msl/keyx/finish':
            self._bridge_call(lambda body: bridge_keyx_finish(body['keyRequest']))

        elif path == '/msl/tv/login':
            self._bridge_call(lambda body: bridge_tv_login())

        elif path == '/msl/tv/config/start':
            self._bridge_call(lambda body: bridge_tv_config_start())

        elif path == '/msl/tv/mintcookies/start':
            self._bridge_call(lambda body: bridge_tv_mintcookies_start())

        elif path == '/msl/tv/ping/start':
            self._bridge_call(lambda body: bridge_tv_ping_start())

        elif path == '/msl/manifest/start':
            self._bridge_call(lambda body: bridge_manifest_start(int(body['videoId'])))

        elif path == '/msl/license/start':
            self._bridge_call(lambda body: bridge_license_start(
                int(body['videoId']), base64.standard_b64decode(body['challengeBase64'])))

        elif path == '/msl/exchange/send':
            self._bridge_call(lambda body: bridge_exchange_send(
                body['opId'], body['headerEnvelope'], body['headerSignature'],
                body['payloadEnvelope'], body['payloadSignature']))

        elif path == '/msl/exchange/finish':
            self._bridge_call(lambda body: bridge_exchange_finish(
                body['opId'], body.get('headerPlaintext'), body['chunkPlaintexts']))

        else:
            self._text(404, 'Not found')

    def _bridge_call(self, fn):
        """Read a JSON body (if any), run a bridge step, and reply with JSON —
        shared error handling for all /msl/... endpoints."""
        length = int(self.headers.get('content-length', 0) or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            body = json.loads(raw) if raw else {}
            result = fn(body)
            self._json(200, result)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self._json(500, {'error': str(exc)})

    def _text(self, code, text):
        data = text.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _bytes(self, code, data, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._bytes(code, json.dumps(obj).encode('utf-8'), 'application/json')


def _local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='Netflix MSL service for kodi.proxy')
    parser.add_argument('--port', type=int, default=8088)
    parser.add_argument('--host', default='0.0.0.0')
    args = parser.parse_args()

    ADDON_DATA.mkdir(parents=True, exist_ok=True)

    ip = _local_ip()
    print(f'[MSL] Starting on {args.host}:{args.port}  (LAN IP: {ip})')

    # Write server info for default.py
    SERVER_INFO_FILE.write_text(
        json.dumps({'host': ip, 'port': args.port}), encoding='utf-8')

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f'[MSL] Ready — manifest: http://{ip}:{args.port}/manifest?vid=VIDEO_ID')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SERVER_INFO_FILE.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
