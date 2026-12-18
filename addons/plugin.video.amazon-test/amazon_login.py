#!/usr/bin/env python3
"""
Standalone Amazon Prime Video login for kodi.proxy / plugin.video.amazon-test.
Creates accounts.lst without requiring Kodi.

Usage:
    python addons/plugin.video.amazon-test/amazon_login.py

Requires:
    pip install mechanicalsoup requests
    pip install amazoncaptcha   # optional, enables captcha auto-solving
"""
import getpass
import json
import os
import re
import sys
import time
from base64 import b64encode, b16encode, urlsafe_b64encode
from hashlib import sha256
from urllib.parse import parse_qs, urlencode, urlparse
from uuid import uuid4

import mechanicalsoup
import requests

# ── Path setup ──────────────────────────────────────────────────────────────────
# Script lives at addons/plugin.video.amazon-test/amazon_login.py
# kodi.proxy root is two levels up; addon_data sits there alongside addons/
_ADDON_DIR = os.path.dirname(os.path.realpath(__file__))
_KODI_ROOT = os.path.dirname(os.path.dirname(_ADDON_DIR))
CONFIG_PATH = os.path.join(_KODI_ROOT, 'addon_data', 'plugin.video.amazon-test', 'config')

# ── Constants from plugin.video.amazon-test/resources/lib/common.py ─────────────
DTID_ANDROID = 'A43PXU4ZN2AL1'
HEADERS_ANDROID = {
    'Accept-Charset': 'utf-8',
    'User-Agent': 'Dalvik/2.1.0 (Linux; U; Android 11; SHIELD Android TV RQ1A.210105.003)',
    'X-Requested-With': 'com.amazon.avod.thirdpartyclient',
    'x-gasc-enabled': 'true',
}
MFA_KEYWORDS = [
    'auth-mfa-form', 'ap_dcq_form', 'ap_captcha_img_label', 'claimspicker',
    'fwcim-form', 'auth-captcha-image-container', 'validateCaptcha',
    'pollingForm', 'auth-select-device-form', 'verifyOtp',
]

# Keys persisted to accounts.lst (must match users.py def_keys)
ACCOUNT_KEYS = {'name', 'atvurl', 'baseurl', 'pv', 'mid', 'cookie', 'token', 'deviceid', 'sidomain', 'lang'}

AREAS = [
    {
        'label': 'US (amazon.com)', 'locale': 'us', 'lang': 'en_US',
        'atvurl': 'https://atv-ps.amazon.com', 'baseurl': 'https://www.amazon.com',
        'mid': 'ATVPDKIKX0DER', 'pv': False, 'sidomain': 'amazon.com',
    },
    {
        'label': 'UK (amazon.co.uk)', 'locale': 'uk', 'lang': 'en_US',
        'atvurl': 'https://atv-ps-eu.amazon.co.uk', 'baseurl': 'https://www.amazon.co.uk',
        'mid': 'A1F83G8C2ARO7P', 'pv': False, 'sidomain': 'amazon.co.uk',
    },
    {
        'label': 'DE (amazon.de)', 'locale': 'de', 'lang': 'de_DE',
        'atvurl': 'https://atv-ps-eu.amazon.de', 'baseurl': 'https://www.amazon.de',
        'mid': 'A1PA6795UKMFR9', 'pv': False, 'sidomain': 'amazon.de',
    },
    {
        'label': 'JP (amazon.co.jp)', 'locale': 'jp', 'lang': 'ja_JP',
        'atvurl': 'https://atv-ps-fe.amazon.co.jp', 'baseurl': 'https://www.amazon.co.jp',
        'mid': 'A1VC38T7YXB528', 'pv': False, 'sidomain': 'amazon.co.jp',
    },
    {
        'label': 'PrimeVideo (global)', 'locale': 'us', 'lang': 'en_US',
        'atvurl': 'https://atv-ps-eu.primevideo.com', 'baseurl': 'https://www.primevideo.com',
        'mid': 'A3K6Y4MI8GDYMT', 'pv': True, 'sidomain': 'amazon.com',
    },
]


# ── Config file helpers (mirrors configs.py without xbmcvfs) ────────────────────

def write_config(filename, value):
    os.makedirs(CONFIG_PATH, exist_ok=True)
    path = os.path.join(CONFIG_PATH, filename)
    if value == '':
        if os.path.exists(path):
            os.remove(path)
    else:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(str(value))


def read_config(filename, default=''):
    path = os.path.join(CONFIG_PATH, filename)
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()
    return default


# ── Browser helpers ──────────────────────────────────────────────────────────────

def parse_html(br):
    soup = br.get_current_page()
    return soup.__unicode__(), soup


def _select_form(br):
    try:
        br.select_form('form[name="signIn"]')
    except mechanicalsoup.LinkNotFoundError:
        try:
            br.select_form()
        except Exception:
            pass


# ── Captcha solver ───────────────────────────────────────────────────────────────

def solve_captcha(img_url):
    """Try amazoncaptcha auto-solver, fall back to manual terminal entry."""
    try:
        from amazoncaptcha import AmazonCaptcha
        captcha = AmazonCaptcha.fromlink(img_url)
        result = captcha.solve()
        if result and result != 'Not solved':
            print(f'  [captcha auto-solved: {result}]')
            return result
    except ImportError:
        pass
    print(f'  Captcha image: {img_url}')
    return input('  Enter captcha text: ').strip()


# ── Amazon device data (mirrors deviceData() in login.py) ───────────────────────

def device_data(user):
    return {
        'domain': 'DeviceLegacy',
        'device_type': DTID_ANDROID,
        'device_serial': user['deviceid'],
        'app_name': 'com.amazon.avod.thirdpartyclient',
        'app_version': '296016847',
        'device_model': 'mdarcy/nvidia/SHIELD Android TV',
        'os_version': 'NVIDIA/mdarcy/mdarcy:11/RQ1A.210105.003/7094531_2971.7725:user/release-keys',
    }


# ── MFA handler (terminal equivalent of MFACheck() in login.py) ─────────────────

def mfa_check(br, email):
    """Handle one MFA step and return br ready for submit, or None to abort."""
    response, soup = parse_html(br)
    _select_form(br)

    if 'auth-mfa-form' in response:
        msg_div = soup.find('form', attrs={'id': 'auth-mfa-form'})
        if msg_div and msg_div.p:
            print('\n' + msg_div.p.get_text(strip=True))
        alert = soup.find('div', attrs={'class': 'a-alert-content'})
        if alert:
            print(alert.get_text(strip=True))
        code = input('OTP code: ').strip()
        if not code:
            return None
        br['otpCode'] = code

    elif 'ap_dcq_form' in response:
        dcq = soup.find('div', attrs={'id': 'ap_dcq1a_pagelet'})
        questions, qids = [], []
        if dcq:
            for q in dcq.findAll('div', attrs={'class': 'dcq_question'}):
                if q.span and q.span.label:
                    label = q.span.label.get_text(strip=True)
                    questions.append(label)
                    qids.append(q.input['id'])
        if not questions:
            print('DCQ form but no questions found — cannot proceed.')
            return None
        if len(questions) > 1:
            for i, q in enumerate(questions):
                print(f'  {i}: {q}')
            sel = int(input('Select question: ').strip())
        else:
            sel = 0
        answer = input(f'{questions[sel]}: ').strip()
        if not answer:
            return None
        br[qids[sel]] = answer

    elif 'ap_captcha_img_label' in response or 'auth-captcha-image-container' in response:
        if 'ap_captcha_img_label' in response:
            img_div = soup.find('div', attrs={'id': 'ap_captcha_img'})
        else:
            img_div = soup.find('div', attrs={'id': 'auth-captcha-image-container'})
        img_url = img_div.img.get('src') if img_div and img_div.img else None
        cap = solve_captcha(img_url) if img_url else input('Captcha text: ').strip()
        pwd = getpass.getpass('Password: ')
        if not cap or not pwd:
            return None
        br.get_current_form().set_input({'email': email, 'password': pwd, 'guess': cap})

    elif 'claimspicker' in response:
        msg_form = soup.find('form', attrs={'name': 'claimspicker'})
        title_div = msg_form.find('div', attrs={'class': 'a-row a-spacing-small'}) if msg_form else None
        title = title_div.get_text(strip=True) if title_div else 'Choose verification method'
        quest = msg_form.find('label', attrs={'class': 'a-form-label'}) if msg_form else None
        if quest:
            choices = []
            for c in soup.findAll('div', attrs={'data-a-input-name': 'option'}):
                choices.append((c.span.get_text(strip=True), c.input['name'], c.input['value']))
            print(f'\n{title}')
            for i, (lbl, _, _) in enumerate(choices):
                print(f'  {i}: {lbl}')
            try:
                sel = int(input('Select: ').strip())
            except ValueError:
                return None
            if sel < 0 or sel >= len(choices):
                return None
            br.get_current_form().set_radio({choices[sel][1]: choices[sel][2]})
        else:
            hint_div = msg_form.find(lambda tag: tag.name == 'div' and tag.get('class') == ['a-row']) if msg_form else None
            hint = hint_div.get_text(strip=True) if hint_div else ''
            print(f'\n{title}\n{hint}')
            input('[Press Enter to continue]')

    elif 'auth-select-device-form' in response:
        sd_form = soup.find('form', attrs={'id': 'auth-select-device-form'})
        hint = sd_form.parent.p.get_text(strip=True) if sd_form and sd_form.parent and sd_form.parent.p else 'Select device'
        choices = []
        if sd_form:
            for c in sd_form.findAll('label'):
                if c.span and c.input:
                    choices.append((c.span.get_text(strip=True), c.input['name'], c.input['value']))
        print(f'\n{hint}')
        for i, (lbl, _, _) in enumerate(choices):
            print(f'  {i}: {lbl}')
        try:
            sel = int(input('Select device: ').strip())
        except ValueError:
            return None
        if sel < 0 or sel >= len(choices):
            return None
        br.get_current_form().set_radio({choices[sel][1]: choices[sel][2]})

    elif 'verifyOtp' in response:
        try:
            br.select_form('form[id="verification-code-form"]')
        except mechanicalsoup.LinkNotFoundError:
            pass
        msgs = [m.get_text() for m in soup.find_all('span', attrs={'class': 'transaction-approval-word-break'})]
        invalid = [m.get_text() for m in soup.find_all('div', attrs={'id': 'invalid-otp-code-message'})]
        all_msgs = msgs[1:] + invalid
        if msgs:
            print(f'\nAction: {msgs[0]}')
        if all_msgs:
            print('\n'.join(all_msgs))
        code = input('OTP code: ').strip()
        if not code:
            return None
        br['otpCode'] = code

    elif 'fwcim-form' in response:
        code_label = soup.find('div', attrs={'class': 'a-row a-spacing-micro cvf-widget-input-code-label'})
        if code_label:
            print('\n' + code_label.get_text(strip=True))
            code = input('Enter code: ').strip()
            if not code:
                return None
            br['code'] = code
        elif soup.find('img', attrs={'alt': 'captcha'}):
            img_url = soup.find('img', attrs={'alt': 'captcha'})['src']
            cap = solve_captcha(img_url)
            if not cap:
                return None
            submit = soup.find('input', value='verifyCaptcha')
            if submit:
                br.get_current_form().choose_submit(submit)
            br.get_current_form().set_input({'cvf_captcha_input': cap})
        elif soup.find('div', attrs={'id': 'auth-error-message-box'}):
            try:
                br.select_form('form[id="ap_login_form"]')
            except mechanicalsoup.LinkNotFoundError:
                _select_form(br)
            br['email'] = email
            return br
        else:
            print('Unhandled fwcim-form variant — cannot proceed automatically.')
            return None

    elif 'validateCaptcha' in response:
        img = soup.find('img', attrs={'alt': 'captcha'}) or soup.find('img')
        if img:
            cap = solve_captcha(img['src'])
            if cap:
                br.get_current_form().set_input({'field-keywords': cap})

    elif 'pollingForm' in response and 'verifyOtp' not in response:
        msg_span = soup.find('span', attrs={'class': 'transaction-approval-word-break'})
        print('\n' + (msg_span.get_text(strip=True) if msg_span else 'Waiting for device approval...'))
        rows_div = soup.find('div', attrs={'id': re.compile('.*channelDetails.*')})
        if rows_div:
            for row in rows_div.find_all('div', attrs={'class': 'a-row'}):
                text = re.sub(r'\s{2,}', ': ', row.get_text()).strip()
                if text:
                    print(f'  {text}')
        print('Approve on your device then press Enter, or wait up to 60 seconds...')

        poll_url = br.get_url()
        form_id = 'pollingForm'
        deadline = time.time() + 60
        approved = False
        while time.time() < deadline:
            time.sleep(5)
            print('.', end='', flush=True)
            try:
                br.select_form(f'form[id="{form_id}"]')
                br.submit_selected()
            except Exception:
                break
            response, soup = parse_html(br)
            stat_input = soup.find('input', attrs={'name': 'transactionApprovalStatus'})
            if not stat_input:
                break
            stat = stat_input['value']
            if stat in ('TransactionCompleted', 'TransactionCompletionTimeout'):
                parsed = urlparse(poll_url)
                ret_url = parse_qs(parsed.query).get('openid.return_to', [None])[0]
                if ret_url:
                    br.open(ret_url)
                approved = True
                break
            elif stat in ('TransactionExpired', 'TransactionResponded'):
                form_id = 'resend-approval-form'
            else:
                try:
                    br.open(poll_url)
                except Exception:
                    break
        print()
        if not approved:
            print('Polling timed out or was cancelled.')
            return None
        return br

    return br


# ── Device registration (mirrors registerDevice() in login.py) ───────────────────

def register_device(url, user, verifier, clientid):
    parsed = parse_qs(urlparse(url).query)
    auth_code = parsed['openid.oa2.authorization_code'][0]
    domain = user['sidomain']

    payload = {
        'auth_data': {
            'client_id': clientid,
            'authorization_code': auth_code,
            'code_verifier': verifier.decode(),
            'code_algorithm': 'SHA-256',
            'client_domain': 'DeviceLegacy',
        },
        'registration_data': device_data(user),
        'requested_token_type': ['bearer', 'website_cookies'],
        'requested_extensions': ['device_info', 'customer_info'],
        'cookies': {'domain': '.' + domain, 'website_cookies': []},
    }

    headers = dict(HEADERS_ANDROID)
    headers.update({
        'x-amzn-identity-auth-domain': f'api.{domain}',
        'x-amzn-requestid': uuid4().hex,
        'Content-Type': 'application/json',
    })
    resp = requests.post(f'https://api.{domain}/auth/register', headers=headers, data=json.dumps(payload))
    result = resp.json()

    if 'error' in result.get('response', {}):
        print(f"Device registration failed: {result['response']['error'].get('message', result)}")
        return None

    success = result['response']['success']
    bearer = success['tokens']['bearer']
    customer = success['extensions']['customer_info']
    user['name'] = customer.get('given_name', customer.get('name', 'Amazon User'))
    user['token'] = {
        'access': bearer['access_token'],
        'refresh': bearer['refresh_token'],
        'expires': int(time.time()) + int(bearer['expires_in']),
    }
    user['cookie'] = {
        (c['Name'] + '-av' if c['Name'].endswith('-main') and user['pv'] else c['Name']): c['Value']
        for c in success['tokens']['website_cookies']
    }
    return user


# ── Account persistence ──────────────────────────────────────────────────────────

def save_account(user):
    try:
        users = json.loads(read_config('accounts.lst', '[]'))
    except Exception:
        users = []

    # Replace any existing entry with the same name
    users = [u for u in users if u.get('name') != user['name']]
    users.append({k: v for k, v in user.items() if k in ACCOUNT_KEYS})

    write_config('accounts.lst', json.dumps(users, indent=2, sort_keys=True))
    write_config('login_acc', user['name'])
    print(f'Saved to: {CONFIG_PATH}')


# ── Main login flow (mirrors LogIn() PKCE branch in login.py) ───────────────────

def login():
    # Region
    print('Select Amazon region:')
    for i, area in enumerate(AREAS):
        print(f'  {i}: {area["label"]}')
    try:
        sel = int(input('Region [0]: ').strip() or '0')
    except ValueError:
        sel = 0
    user = {k: v for k, v in AREAS[sel].items() if k != 'label'}
    user['deviceid'] = uuid4().hex.lower()

    # Credentials
    email = input('Amazon email: ').strip()
    password = getpass.getpass('Password: ')
    if not email or not password:
        print('Email and password are required.')
        return False

    # PKCE params
    clientid = b16encode(user['deviceid'].encode() + b'#A1MPSLFC7L5AFK').decode().lower()
    verifier = urlsafe_b64encode(os.urandom(32)).rstrip(b'=')
    challenge = urlsafe_b64encode(sha256(verifier).digest()).rstrip(b'=')
    frc = b64encode(os.urandom(313)).decode('ascii')
    map_md = {
        'device_registration_data': {'software_version': '130050002'},
        'app_identifier': {
            'package': 'com.amazon.avod.thirdpartyclient',
            'SHA-256': ['2f19adeb284eb36f7f07786152b9a1d14b21653203ad0b04ebbf9c73ab6d7625'],
            'app_version': '351003955',
            'app_version_name': '3.0.351.3955',
            'app_sms_hash': 'e0kK4QFSWp0',
            'map_version': 'MAPAndroidLib-1.3.14913.0',
        },
        'app_info': {
            'auto_pv': 0, 'auto_pv_with_smsretriever': 0,
            'smartlock_supported': 0, 'permission_runtime_grant': 0,
        },
    }
    init_cookies = {
        'frc': frc,
        'map-md': b64encode(json.dumps(map_md).encode()).decode(),
        'sid': '',
    }

    # Browser
    cj = requests.cookies.RequestsCookieJar()
    br = mechanicalsoup.StatefulBrowser(soup_config={'features': 'html.parser'})
    br.set_cookiejar(cj)
    br.set_verbose(0)
    br.session.headers.update(HEADERS_ANDROID)

    # Open Amazon sign-in page (use sidomain so PrimeVideo also goes to amazon.com auth)
    signin_home = 'https://www.' + user['sidomain']
    print(f'Connecting to {signin_home}...')
    br.open(signin_home)

    # Clear any validateCaptcha challenge on homepage
    response, soup = parse_html(br)
    while 'validateCaptcha' in response:
        br = mfa_check(br, email)
        if br is None:
            return False
        if br.get_current_form() is not None:
            br.submit_selected()
        response, soup = parse_html(br)

    # Find sign-in link
    sign_in_found = False
    for link_attrs in [{'class': 'nav-show-sign-in'}, {'data-nav-ref': 'nav_ya_signin'}]:
        try:
            br.follow_link(attrs=link_attrs)
            sign_in_found = True
            break
        except mechanicalsoup.LinkNotFoundError:
            pass
    if not sign_in_found:
        print('Could not find sign-in link — Amazon may have changed their page layout.')
        return False

    # Inject PKCE query params into the sign-in URL
    up = urlparse(br.get_url())
    query = {k: v[0] for k, v in parse_qs(up.query).items()}
    ret_to = urlparse(query.get('openid.return_to', ''))
    ret_to = ret_to._replace(netloc=up.netloc, path='/ap/maplanding', query='')
    query['openid.assoc_handle'] = f'amzn_piv_android_v2_{user["locale"]}'
    query['openid.return_to'] = ret_to.geturl()
    query.update({
        'openid.oa2.response_type': 'code',
        'openid.oa2.code_challenge_method': 'S256',
        'openid.oa2.code_challenge': challenge.decode(),
        'pageId': 'amzn_dv_ios_blue',
        'openid.ns.oa2': 'http://www.amazon.com/ap/ext/oauth/2',
        'openid.oa2.client_id': f'device:{clientid}',
        'openid.ns.pape': 'http://specs.openid.net/extensions/pape/1.0',
        'openid.oa2.scope': 'device_auth_access',
        'openid.mode': 'checkid_setup',
        'openid.identity': 'http://specs.openid.net/auth/2.0/identifier_select',
        'openid.ns': 'http://specs.openid.net/auth/2.0',
        'accountStatusPolicy': 'P1',
        'openid.claimed_id': 'http://specs.openid.net/auth/2.0/identifier_select',
        'language': user['lang'],
        'disableLoginPrepopulate': 0,
        'openid.pape.max_auth_age': 0,
    })
    up = up._replace(query=urlencode(query))
    lang_tag = user['lang'].replace('_', '-')
    lang_short = user['lang'].split('_')[0]
    br.session.headers.update({
        'upgrade-insecure-requests': '1',
        'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9',
        'x-requested-with': 'com.amazon.avod.thirdpartyclient',
        'sec-fetch-site': 'none',
        'sec-fetch-mode': 'navigate',
        'sec-fetch-user': '?1',
        'sec-fetch-dest': 'document',
        'accept-language': f'{lang_tag},{lang_short};q=0.9,en-US;q=0.8,en;q=0.7',
        'host': up.netloc,
    })
    br.session.cookies.update(init_cookies)
    br.open(up.geturl())

    # Clear any validateCaptcha before the sign-in form
    response, soup = parse_html(br)
    while 'validateCaptcha' in response:
        br = mfa_check(br, email)
        if br is None:
            return False
        if br.get_current_form() is not None:
            br.submit_selected()
        response, soup = parse_html(br)

    # Fill sign-in form
    try:
        br.select_form('form[name="signIn"]')
    except mechanicalsoup.LinkNotFoundError:
        print('Could not find the sign-in form.')
        return False

    br.get_current_form().set_input({'email': email, 'password': password})
    try:
        br.get_current_form().set_checkbox({'rememberMe': True})
    except Exception:
        pass
    print('Submitting credentials...')
    br.submit_selected()
    response, soup = parse_html(br)

    # MFA loop
    while any(kw in response for kw in MFA_KEYWORDS):
        br = mfa_check(br, email)
        if br is None:
            print('MFA step cancelled or failed.')
            return False
        if br.get_current_form() is not None:
            br.submit_selected()
        response, soup = parse_html(br)

    # Account fixup (phone number prompt Amazon sometimes shows post-login)
    if 'accountFixup' in response:
        skip = br.find_link(id='ap-account-fixup-phone-skip-link')
        if skip:
            br.follow_link(skip)
        response, soup = parse_html(br)

    # Check outcome
    final_url = br.get_url()
    if (final_url.endswith('?ref_=av_auth_return_redir')
            or 'action=sign-out' in response
            or 'openid.oa2.authorization_code' in final_url):

        if 'openid.oa2.authorization_code' in final_url:
            print('Registering device with Amazon...')
            user = register_device(final_url, user, verifier, clientid)
            if not user:
                return False
        else:
            # Raw HTML sign-in (older flow)
            try:
                name = re.search(r"config\.customerName[\x27,]+([^\x27]+)", response).group(1)
            except AttributeError:
                name_span = soup.find('span', attrs={'data-automation-id': 'nav-active-profile-name'})
                name = name_span.get_text(strip=True) if name_span else 'Amazon User'
            user['name'] = name
            user['cookie'] = cj.get_dict()

        suggested = user['name']
        custom = input(f'Account display name [{suggested}]: ').strip()
        user['name'] = custom or suggested

        save_account(user)
        print(f'\nSuccess — logged in as: {user["name"]}')
        return True

    # Error handling
    if 'message_error' in response:
        msg = soup.find('div', attrs={'id': 'message_error'})
        print(f'Login error: {msg.get_text(strip=True) if msg else "Unknown"}')
    elif 'message_warning' in response:
        msg = soup.find('div', attrs={'id': 'message_warning'})
        print(f'Login warning: {msg.get_text(strip=True) if msg else "Unknown"}')
    elif 'auth-error-message-box' in response:
        msg = soup.find('div', attrs={'id': 'auth-error-message-box'})
        if msg and msg.div:
            h4 = msg.div.find('h4')
            body = msg.div.find('div')
            print(f'Auth error: {h4.get_text(strip=True) if h4 else ""} — {body.get_text(strip=True) if body else ""}')
    elif 'error-slot' in response:
        title = soup.find('div', attrs={'class': 'ap_error_page_title'})
        content = soup.find('div', attrs={'class': 'ap_error_page_message'})
        print(f'Error: {title.get_text(strip=True) if title else ""} — {content.get_text(strip=True) if content else ""}')
    else:
        print('Login failed: unexpected page state after credential submission.')

    return False


if __name__ == '__main__':
    success = login()
    sys.exit(0 if success else 1)
