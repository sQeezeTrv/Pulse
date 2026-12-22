"""Numeric enums shared with libobs without importing pylibobs.

Values mirror OBS_ALIGN_* from obs-defs.h and obs_bounds_type from obs.h.
"""

from enum import IntEnum, IntFlag


class Alignment(IntFlag):
    CENTER = 0
    LEFT = 1 << 0
    RIGHT = 1 << 1
    TOP = 1 << 2
    BOTTOM = 1 << 3


class BoundsType(IntEnum):
    NONE = 0
    STRETCH = 1
    SCALE_INNER = 2
    SCALE_OUTER = 3
    SCALE_TO_WIDTH = 4
    SCALE_TO_HEIGHT = 5
    MAX_ONLY = 6
