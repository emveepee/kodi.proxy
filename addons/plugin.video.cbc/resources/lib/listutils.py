"""List sorting and alphabetic bucketing utilities."""
from itertools import groupby

BUCKET_THRESHOLD = 50
_TARGET_SIZE = 60
_MIN_FLUSH = 30


def sort_key(item):
    label = item.get('label', '') or ''
    for article in ('the ', 'a ', 'an ', 'le ', 'la ', 'les ', "l'", 'un ', 'une '):
        if label.lower().startswith(article):
            label = label[len(article):]
            break
    return label.lower()


def should_sort(items, path):
    if path.startswith('section/'):
        return False
    if any(item.get('playable') for item in items):
        return False
    return True


def _first_letter(pair):
    k = sort_key(pair[0])
    return k[0].upper() if k else '#'


def make_buckets(pairs, target_size=_TARGET_SIZE, min_flush=_MIN_FLUSH):
    """Split sorted (n, p) pairs into buckets with clean non-overlapping letter boundaries.

    Flushes the current bucket at a letter boundary once it reaches target_size,
    provided it already has at least min_flush items (avoids tiny single-letter buckets).
    Returns list of (label, pairs) tuples.
    """
    if not pairs:
        return []

    letter_groups = [(letter, list(group)) for letter, group in groupby(pairs, key=_first_letter)]

    buckets = []
    cur_letters = []
    cur_items = []

    for letter, items in letter_groups:
        if cur_items and len(cur_items) + len(items) > target_size and len(cur_items) >= min_flush:
            label = cur_letters[0] if len(cur_letters) == 1 else f'{cur_letters[0]} – {cur_letters[-1]}'
            buckets.append((label, cur_items))
            cur_letters = [letter]
            cur_items = list(items)
        else:
            cur_letters.append(letter)
            cur_items.extend(items)

    if cur_items:
        label = cur_letters[0] if len(cur_letters) == 1 else f'{cur_letters[0]} – {cur_letters[-1]}'
        buckets.append((label, cur_items))

    return buckets
