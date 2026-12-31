"""AULA F75 (ANSI 80-key + knob) LED matrix, physical layout, effects, and themes.

Verified against live hardware keymap read (command 0x83, 520-byte report):
- 80 ANSI keys mapped in column-major order across indices 0..89
- Index 53 = Fn (0D 00 00 00), Index 59 = RCtrl (00 10 00 00), Index 70 = RShift (00 20 00 00)
- Index 75/76 (ISO extra positions) and 84 (special) are omitted from ANSI layout
"""

from __future__ import annotations

from typing import Any

# Index -> ANSI key name (length 90, matching live 0x83 base keymap read)
LED_ORDER: list[str | None] = [
    "Esc", "`", "Tab", "Caps", "LShift", "LCtrl", None,       # 0..6
    "1", "Q", "A", "Z", "LWin",                               # 7..11
    "F1", "2", "W", "S", "X", "LAlt",                         # 12..17
    "F2", "3", "E", "D", "C", None,                           # 18..23
    "F3", "4", "R", "F", "V", None,                           # 24..29
    "F4", "5", "T", "G", "B", "Space",                        # 30..35
    "F5", "6", "Y", "H", "N", None,                           # 36..41
    "F6", "7", "U", "J", "M", None,                           # 42..47
    "F7", "8", "I", "K", ",", "Fn",                           # 48..53
    "F8", "9", "O", "L", ".", "RCtrl",                        # 54..59
    "F9", "0", "P", ";", "/", None,                           # 60..65
    "F10", "-", "[", "'", "RShift", None,                     # 66..71
    "F11", "=", "]", None, None, "Left",                      # 72..77
    "F12", "Backspace", "\\", "Enter", "Up", "Down", None,    # 78..84
    "Del", "PgUp", "PgDn", "End", "Right",                    # 85..89
]

# Physical 6-row ANSI layout: (key_name, width_in_1u_units). Empty name = gap.
ROWS: list[list[tuple[str, float]]] = [
    [
        ("Esc", 1.0), ("", 0.5),
        ("F1", 1.0), ("F2", 1.0), ("F3", 1.0), ("F4", 1.0), ("", 0.25),
        ("F5", 1.0), ("F6", 1.0), ("F7", 1.0), ("F8", 1.0), ("", 0.25),
        ("F9", 1.0), ("F10", 1.0), ("F11", 1.0), ("F12", 1.0), ("", 0.25),
        ("Knob", 1.0),
    ],
    [
        ("`", 1.0), ("1", 1.0), ("2", 1.0), ("3", 1.0), ("4", 1.0), ("5", 1.0),
        ("6", 1.0), ("7", 1.0), ("8", 1.0), ("9", 1.0), ("0", 1.0),
        ("-", 1.0), ("=", 1.0), ("Backspace", 2.0), ("", 0.25), ("Del", 1.0),
    ],
    [
        ("Tab", 1.5), ("Q", 1.0), ("W", 1.0), ("E", 1.0), ("R", 1.0), ("T", 1.0),
        ("Y", 1.0), ("U", 1.0), ("I", 1.0), ("O", 1.0), ("P", 1.0),
        ("[", 1.0), ("]", 1.0), ("\\", 1.5), ("", 0.25), ("PgUp", 1.0),
    ],
    [
        ("Caps", 1.75), ("A", 1.0), ("S", 1.0), ("D", 1.0), ("F", 1.0), ("G", 1.0),
        ("H", 1.0), ("J", 1.0), ("K", 1.0), ("L", 1.0), (";", 1.0), ("'", 1.0),
        ("Enter", 2.25), ("", 0.25), ("PgDn", 1.0),
    ],
    [
        ("LShift", 2.25), ("Z", 1.0), ("X", 1.0), ("C", 1.0), ("V", 1.0), ("B", 1.0),
        ("N", 1.0), ("M", 1.0), (",", 1.0), (".", 1.0), ("/", 1.0), ("RShift", 1.75),
        ("", 0.25), ("Up", 1.0), ("", 0.0), ("End", 1.0),
    ],
    [
        ("LCtrl", 1.25), ("LWin", 1.25), ("LAlt", 1.25), ("Space", 6.25),
        ("Fn", 1.25), ("RCtrl", 1.25), ("", 0.75),
        ("Left", 1.0), ("Down", 1.0), ("Right", 1.0),
    ],
]

KEY_TO_LED: dict[str, int] = {
    name: idx for idx, name in enumerate(LED_ORDER) if name is not None
}

COLOR_CAPABLE_EFFECTS: frozenset[int] = frozenset(
    {1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 18}
)

# Hardware effect IDs 0, 1..18, 21
EFFECTS: list[dict[str, Any]] = [
    {"id": 0, "name_zh": "关闭灯光", "name_en": "Lights off", "brightness": False, "speed": False, "color": False},
    {"id": 1, "name_zh": "常亮单色", "name_en": "Solid color", "brightness": True, "speed": False, "color": True},
    {"id": 2, "name_zh": "呼吸模式", "name_en": "Breathing", "brightness": True, "speed": True, "color": True},
    {"id": 3, "name_zh": "七彩呼吸", "name_en": "Rainbow", "brightness": True, "speed": True, "color": False},
    {"id": 4, "name_zh": "一触即发", "name_en": "Flash away", "brightness": True, "speed": True, "color": True},
    {"id": 5, "name_zh": "雨中漫步", "name_en": "Raindrops", "brightness": True, "speed": True, "color": True},
    {"id": 6, "name_zh": "光谱流光", "name_en": "Color wheel", "brightness": True, "speed": True, "color": True},
    {"id": 7, "name_zh": "按键涟漪", "name_en": "Ripple", "brightness": True, "speed": True, "color": True},
    {"id": 8, "name_zh": "繁星点点", "name_en": "Stars", "brightness": True, "speed": True, "color": True},
    {"id": 9, "name_zh": "踏雪无痕", "name_en": "Fade", "brightness": True, "speed": True, "color": True},
    {"id": 10, "name_zh": "贪吃蛇", "name_en": "Snake", "brightness": True, "speed": True, "color": True},
    {"id": 11, "name_zh": "川流不息", "name_en": "Neon", "brightness": True, "speed": True, "color": True},
    {"id": 12, "name_zh": "单点亮", "name_en": "Reaction", "brightness": True, "speed": True, "color": True},
    {"id": 13, "name_zh": "正弦光波", "name_en": "Sine wave", "brightness": True, "speed": True, "color": True},
    {"id": 14, "name_zh": "扫描光带", "name_en": "Scanning", "brightness": True, "speed": True, "color": True},
    {"id": 15, "name_zh": "旋转风车", "name_en": "Windmill", "brightness": True, "speed": True, "color": False},
    {"id": 16, "name_zh": "七彩瀑布", "name_en": "Waterfall", "brightness": True, "speed": True, "color": False},
    {"id": 17, "name_zh": "花开富贵", "name_en": "Blossom", "brightness": True, "speed": True, "color": False},
    {"id": 18, "name_zh": "随波逐流", "name_en": "Storm", "brightness": True, "speed": True, "color": True},
    {"id": 21, "name_zh": "自定义单键", "name_en": "Custom colors", "brightness": False, "speed": False, "color": False},
]

EFFECT_MAP: dict[int, dict[str, Any]] = {e["id"]: e for e in EFFECTS}

SIDE_LIGHT_MODES: list[dict[str, Any]] = [
    {"id": 0, "name_zh": "关闭"},
    {"id": 1, "name_zh": "流光"},
    {"id": 2, "name_zh": "呼吸"},
    {"id": 3, "name_zh": "常亮"},
]

SLEEP_OPTIONS: list[int] = [0, 60, 90, 120, 180, 240, 300, 600, 900, 1200]

KNOB_MODES: dict[int, str] = {0: "办公/音量模式", 1: "灯光调节模式"}
OS_MODES: dict[int, str] = {0: "Windows", 1: "Android", 2: "Mac"}


def build_layout() -> dict[str, Any]:
    """Return physical key positions for rendering the 80 ANSI keys plus knob."""
    keys: list[dict[str, Any]] = []
    knob: dict[str, Any] | None = None
    max_x = 0.0
    for row_idx, row in enumerate(ROWS):
        x = 0.0
        for name, width in row:
            if name == "Knob":
                knob = {"name": "Knob", "row": row_idx, "x": round(x, 3), "w": width, "led": None}
            elif name:
                led = KEY_TO_LED.get(name)
                if led is not None:
                    keys.append({
                        "name": name,
                        "row": row_idx,
                        "x": round(x, 3),
                        "w": width,
                        "led": led,
                    })
            x += width
        if x > max_x:
            max_x = x
    return {"keys": keys, "knob": knob, "rows": len(ROWS), "width_u": round(max_x, 3)}


def _fill_all(rgb: tuple[int, int, int]) -> dict[int, tuple[int, int, int]]:
    return {led: rgb for led in KEY_TO_LED.values()}


def _build_cyber_neon() -> dict[int, tuple[int, int, int]]:
    m: dict[int, tuple[int, int, int]] = {}
    layout = build_layout()
    w = max(k["x"] + k["w"] / 2 for k in layout["keys"])
    for k in layout["keys"]:
        t = (k["x"] + k["w"] / 2) / w
        r = int(0 + (255 - 0) * t)
        g = int(235 + (30 - 235) * t)
        b = int(255 + (180 - 255) * t)
        m[k["led"]] = (r, g, b)
    return m


def _build_sakura() -> dict[int, tuple[int, int, int]]:
    m = _fill_all((255, 165, 200))
    for k in ("Esc", "Enter", "Backspace", "Space", "Up", "Down", "Left", "Right"):
        m[KEY_TO_LED[k]] = (255, 235, 242)
    for k in ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12"):
        m[KEY_TO_LED[k]] = (255, 110, 170)
    return m


def _build_wasd_gaming() -> dict[int, tuple[int, int, int]]:
    m = _fill_all((20, 45, 90))
    for k in ("W", "A", "S", "D"):
        m[KEY_TO_LED[k]] = (255, 70, 30)
    for k in ("Up", "Down", "Left", "Right"):
        m[KEY_TO_LED[k]] = (0, 220, 255)
    for k in ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0"):
        m[KEY_TO_LED[k]] = (180, 100, 255)
    for k in ("Q", "E", "R", "F", "Space", "LShift", "LCtrl"):
        m[KEY_TO_LED[k]] = (255, 200, 40)
    m[KEY_TO_LED["Esc"]] = (255, 30, 30)
    return m


def _build_forest() -> dict[int, tuple[int, int, int]]:
    m: dict[int, tuple[int, int, int]] = {}
    palette = [
        (30, 180, 100),
        (55, 205, 115),
        (90, 225, 120),
        (135, 230, 105),
        (60, 185, 130),
        (25, 145, 95),
    ]
    for k in build_layout()["keys"]:
        m[k["led"]] = palette[k["row"] % len(palette)]
    return m


THEME_DEFS: dict[str, dict[str, Any]] = {
    "white_office": {
        "name_zh": "纯净白光（办公）",
        "colors": _fill_all((245, 248, 255)),
    },
    "ice_blue": {
        "name_zh": "冰晶海蓝",
        "colors": _fill_all((40, 195, 255)),
    },
    "cyber_neon": {
        "name_zh": "赛博霓虹渐变",
        "colors": _build_cyber_neon(),
    },
    "sakura": {
        "name_zh": "樱花粉白",
        "colors": _build_sakura(),
    },
    "wasd_gaming": {
        "name_zh": "游戏 WASD 高亮",
        "colors": _build_wasd_gaming(),
    },
    "forest": {
        "name_zh": "森系薄荷绿",
        "colors": _build_forest(),
    },
    "all_off": {
        "name_zh": "全部熄灭",
        "colors": _fill_all((0, 0, 0)),
    },
}


def get_theme_colors(name: str) -> dict[int, tuple[int, int, int]]:
    if name not in THEME_DEFS:
        raise ValueError(f"Unknown theme preset: {name!r}. Valid: {', '.join(THEME_DEFS)}")
    return dict(THEME_DEFS[name]["colors"])
