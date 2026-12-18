"""Static CNN / Adobe / Bolt identifiers.

The Adobe software statement and service appIds come from the CNN Android APK (v26.21.0) and the
cnn.com page config. The channel map is refreshed from cnn.com/videos/live (see channels.py); the
values here are the fallback.
"""

ADOBE_REQUESTOR = 'CNN'
ADOBE_DCR = 'https://api.auth.adobe.com'
ADOBE_V2 = 'https://sp.auth.adobe.com/api/v2'
ADOBE_REDIRECT = 'adobepass://android.app'
ADOBE_DOMAIN = 'cnn.com'
# Provider is preselected on the session so the user can sign in directly at Adobe's authenticate URL;
# cnn.com/activate fails in its own JS even for valid codes.
ADOBE_MVPD = 'Rogers'
ADOBE_LOGIN_RETURN = 'https://www.cnn.com/videos/live'

# Adobe Pass DCR software statement compiled into the CNN Android app
SOFTWARE_STATEMENT = (
    'eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJiODQ2NGUzNi01MTNkLTQ0OTEtOTc1NS02MTU5NGZhZDkxMGMiLCJuYmYiOjE3NjI4MTM2'
    'ODQsImlzcyI6ImF1dGguYWRvYmUuY29tIiwiaWF0IjoxNzYyODEzNjg0fQ.'
    'mky-leiMWyK4les8tIJKsDhUhMwucFFlX7fysOfvnpjFLIToWyrjY2kfz__vvem5HVqLlFtYLfKua_EJdRCOGiEi6zVxZW7L2qdM'
    'eh262wqfGLh-DAqKzqwFbefuGOQQHf1b9JIQDChNKvqz1StVFtu9KrWi7OL6OYUcPj07-iiaO8z2gB1vxrsXX5oA2-CsZ3KSmghR'
    'nBY1q4FrGPTRktem8SSy1tNB7S8gWATWQyrOqnuCv2D6LUJ1jL5qkUCp3paYtUEAwXQAwNDpkfg0bANemnBHKd4WCQh23lAhyscO'
    'xdha-C5DeUfGpUnlLxSsSzHhY6vopFZB_vzmUXF4fg'
)

ADOBE_DEVICE_INFO = {
    'primaryHardwareType': 'Mobile',
    'model': 'Pixel 7',
    'manufacturer': 'Google',
    'osName': 'Android',
    'osVersion': '14',
    'browserName': 'Native',
    'connectionType': 'WiFi',
    'applicationId': 'com.cnn.mobile.android.phone',
}

# Bolt (WBD playback) - mirrors the cnn.com web player, which is the flow verified in the HAR
BOLT_HOST = 'https://default.any-any.prd.api.bolt.cnn.com'
BOLT_APP_VERSION = '4.72.2'
BOLT_APP_ID = (
    'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJuZXR3b3JrIjoiY25uIiwicHJvZHVjdCI6ImNubiIsInBsYXRmb3JtIjoid2Vi'
    'LXRvcDIiLCJhcHBJZCI6ImNubi1jbm4td2ViLXRvcDItOWowYnI2In0.TbUdtroeG7T1gfSTUfdobssbI8vPsAX6tFEX5KI8hcA'
)
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/130.0.0.0 Safari/537.36')

SITE = 'https://www.cnn.com'
# fallback live channel art
LOGO_IMAGE = ('https://media.cnn.com/api/v1/images/stellar/prod/'
              'cnn-horizon-cnn-1920x1080-tiles-0808-20251014152758834.png')
LIVE_PATH = '/videos/live'
CHANNELS_TTL = 24 * 3600

# slug -> (title, Adobe/TOP mediaId, Bolt editId, image)
CHANNELS = {
    'cnn': ('CNN', 'livedee0fd3a7f81d264969c7f6f911079c3bd715cd1', '2b8da9d4-f838-5ab7-87ef-be29d1fceb40', LOGO_IMAGE),
    'cnn-i': ('CNN International', 'live4d61573b7a0615fa6cfeca73f1df9560efc93803', '29e834c6-0a32-536a-a815-de67b879eddb', LOGO_IMAGE),
    'hln': ('HLN', 'livecd0ee653fc42a51546445d02a6c38769c47ab454', '97936a20-6c8f-55ee-b942-aac242e07554', LOGO_IMAGE),
}
