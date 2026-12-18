"""STACKTV (Corus "Global Stream App", web distribution) identifiers, as used by stacktv.ca."""

API = 'https://global.corusappservices.com'
CONTENT = 'https://globalcontent.corusappservices.com/api'
APP = {'platform_id': 'web', 'application_id': 'c5f5177c-defa-11e9-818a-423bc265bdc4',
       'distribution_id': '703a5288-defb-11e9-8ff2-423bc265bdc4'}
APP_VERSION = '1.0.8'

# TV-provider link (stacktv.ca "Link Provider", authenticator adobepassv2, Adobe requestor globaltv)
PROVIDER = 'Rogers'
LINK_REDIRECT = 'https://www.stacktv.ca/'   # NOT link-provider-redirect: that page completes the link for the browser's own device
LINK_DOMAIN = 'account.stacktv.ca'
ADOBE_RESOURCES = ['globaltv', 'slice', 'historyca', 'showcaseca', 'ytv', 'disneyen', 'wnetwork', 'adultswimca',
                   'natgeoca', 'lifetimeca', 'homenetwork', 'flavournetwork', 'dtour', 'treehousetvcanada',
                   'cartoonnetwork']

ORIGIN = 'https://www.stacktv.ca'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/141.0.0.0 Safari/537.36')

CATALOG_TTL = 3600
