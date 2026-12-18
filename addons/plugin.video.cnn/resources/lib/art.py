"""media.cnn.com artwork urls, resized and served as WebP (smaller than JPEG; NextPVR's SkiaSharp
decodes it). media.cnn.com answers 403 to resized-image requests without a User-Agent, so the
client fetching these must send one.
"""


def path(url, width=480, height=270):
    if not url.startswith('https://media.cnn.com/'):
        return url
    return '{}?c=16x9&q=h_{},w_{},c_fill/f_webp'.format(url.split('?', 1)[0], height, width)
