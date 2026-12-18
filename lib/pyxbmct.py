"""Stub for pyxbmct - allows login.py to be imported in kodi.proxy environment.
getToken() doesn't use any GUI; these stubs exist only so class definitions succeed."""

ALIGN_CENTER = 0x00000002
ALIGN_LEFT = 0x00000001
ALIGN_CENTER_Y = 0x00000200
ACTION_NAV_BACK = 92


class AddonDialogWindow:
    def __init__(self, *a, **kw): pass
    def setGeometry(self, *a, **kw): pass
    def placeControl(self, *a, **kw): pass
    def connect(self, *a, **kw): pass
    def doModal(self): pass
    def close(self): pass
    def getAddonDir(self): return ''


class Image:
    def __init__(self, *a, **kw): pass


class TextBox:
    def __init__(self, *a, **kw): pass
    def setText(self, *a, **kw): pass


class FadeLabel:
    def __init__(self, *a, **kw): pass
    def addLabel(self, *a, **kw): pass


class Edit:
    def __init__(self, *a, **kw): pass
    def setText(self, *a, **kw): pass
    def setEnabled(self, *a, **kw): pass
    def getText(self): return ''


class Button:
    def __init__(self, *a, **kw): pass


class Label:
    def __init__(self, *a, **kw): pass


class Slider:
    def __init__(self, *a, **kw): pass
    def setPercent(self, *a, **kw): pass
    def getPercent(self): return 0.0
