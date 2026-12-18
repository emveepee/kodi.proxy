#!/usr/bin/env python
# -*- coding: utf-8 -*-
from sys import argv
from urllib.parse import urlsplit

if urlsplit(argv[0]).path == '/login':
    from amazon_login import login
    login()
else:
    from resources.lib.startup import EntryPoint
    EntryPoint(argv)
