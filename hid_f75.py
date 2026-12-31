"""Zero-dependency Windows HID protocol driver for the wired AULA F75 (258A:010C).

Safety guarantees:
- Only communicates with verified ANSI AULA F75 identity (`03 00 00 00 00 cd`).
- Reads retry up to 4 times and strictly validate the `5A A5` trailer before any write.
- Automatically saves `backup_initial.json` before the first hardware write.
- Read-modify-write preserves every unrelated byte in config/palette/per-key banks.
- Enforces >= 48 ms gap between live stream frames (0x08) to avoid starving key scanning.
- Opens the HID handle on demand so other software is never blocked when idle.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import sys
import time
from pathlib import Path
from typing import Any, Protocol

from keymap import (
    COLOR_CAPABLE_EFFECTS,
    EFFECT_MAP,
    KEY_TO_LED,
    KNOB_MODES,
    OS_MODES,
    SIDE_LIGHT_MODES,
    SLEEP_OPTIONS,
)

VENDOR_ID = 0x258A
PRODUCT_ID = 0x010C
REPORT_ID = 0x06
HEADER_LEN = 8
PAYLOAD_LEN = 512
REPORT_LEN = HEADER_LEN + PAYLOAD_LEN  # 520

CMD_READ_IDENTITY = 0x82
CMD_WRITE_CONFIG = 0x04
CMD_READ_CONFIG = 0x84
CMD_WRITE_PER_KEY = 0x06
CMD_READ_PER_KEY = 0x86
CMD_STREAM = 0x08
CMD_WRITE_PALETTE = 0x0A
CMD_READ_PALETTE = 0x8A

IDENTITY_LEN = 6
CONFIG_LEN = 128
PALETTE_LEN = 512
PER_KEY_SLOTS = 126
PER_KEY_LEN = PER_KEY_SLOTS * 3  # 378

EXPECTED_IDENTITY = bytes([0x03, 0x00, 0x00, 0x00, 0x00, 0xCD])
MAGIC = b"\x5a\xa5"

MIN_STREAM_GAP_MS = 48.0
DEFAULT_BACKUP_PATH = Path(__file__).resolve().parent / "backup_initial.json"

READ_WAIT_S = 0.030
WRITE_WAIT_S = 0.070
CONFIG_SETTLE_S = 0.400
READ_ATTEMPTS = 4


class ProtocolError(RuntimeError):
    """Raised when device identity, framing, signature, or parameters fail validation."""


class HidTransport(Protocol):
    """Minimal transport interface for injecting mocks in unit tests."""

    def exchange_feature(self, packet: bytes) -> bytes: ...

    def write_feature(self, packet: bytes) -> None: ...


# --------------------------------------------------------------------------- #
# Pure protocol helpers (unit-testable without hardware)
# --------------------------------------------------------------------------- #


def build_packet(
    cmd: int,
    target: int,
    length: int,
    payload: bytes | None = None,
) -> bytes:
    """Build a 520-byte HID feature report for the wired AULA F75."""
    if not (0 <= length <= PAYLOAD_LEN):
        raise ProtocolError(f"Payload length out of range: {length}")
    pkt = bytearray(REPORT_LEN)
    pkt[0] = REPORT_ID
    pkt[1] = cmd & 0xFF
    pkt[2] = target & 0xFF
    pkt[3] = 0x00
    pkt[4] = 0x01  # total chunks
    pkt[5] = 0x00  # chunk index
    pkt[6] = length & 0xFF
    pkt[7] = (length >> 8) & 0xFF
    if payload is not None:
        if len(payload) > length:
            raise ProtocolError(f"Payload ({len(payload)}B) exceeds header length ({length}B)")
        pkt[HEADER_LEN : HEADER_LEN + len(payload)] = payload
    return bytes(pkt)


def validate_identity(ident: bytes) -> None:
    if ident != EXPECTED_IDENTITY:
        raise ProtocolError(
            f"Unexpected device identity {ident.hex(' ')} "
            f"(expected {EXPECTED_IDENTITY.hex(' ')} for ANSI AULA F75). Refusing to write."
        )


def validate_config(cfg: bytes) -> None:
    if len(cfg) != CONFIG_LEN:
        raise ProtocolError(f"Config length must be {CONFIG_LEN}, got {len(cfg)}")
    if cfg[126:128] != MAGIC:
        raise ProtocolError(f"Config signature 5A A5 missing (got {cfg[126:128].hex(' ')})")


def validate_palette(pal: bytes) -> None:
    if len(pal) != PALETTE_LEN:
        raise ProtocolError(f"Palette length must be {PALETTE_LEN}, got {len(pal)}")
    if pal[506:508] != MAGIC:
        raise ProtocolError(f"Palette signature 5A A5 missing at 506..507 (got {pal[506:508].hex(' ')})")


def _clamp_byte(v: int) -> int:
    return max(0, min(255, int(v)))


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Parse '#rrggbb' or 'rrggbb' into an (r, g, b) tuple."""
    s = value.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Invalid hex color {value!r}; expected 6 hex digits like #00ccff")
    try:
        n = int(s, 16)
    except ValueError as exc:
        raise ValueError(f"Invalid hex color {value!r}") from exc
    return ((n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{_clamp_byte(rgb[0]):02x}{_clamp_byte(rgb[1]):02x}{_clamp_byte(rgb[2]):02x}"


def encode_static_planar(
    rgb_map: dict[int, tuple[int, int, int]],
    base: bytes | None = None,
) -> bytes:
    """Encode per-key RGB into 378B planar layout: R[126] + G[126] + B[126]."""
    if base is not None:
        if len(base) != PER_KEY_LEN:
            raise ProtocolError(f"Base per-key bank must be {PER_KEY_LEN}B, got {len(base)}B")
        buf = bytearray(base)
    else:
        buf = bytearray(PER_KEY_LEN)

    for idx, rgb in rgb_map.items():
        if not (0 <= idx < PER_KEY_SLOTS):
            raise ProtocolError(f"LED index out of bounds: {idx}")
        buf[idx] = _clamp_byte(rgb[0])
        buf[PER_KEY_SLOTS + idx] = _clamp_byte(rgb[1])
        buf[2 * PER_KEY_SLOTS + idx] = _clamp_byte(rgb[2])
    return bytes(buf)


def decode_static_planar(raw: bytes) -> dict[int, tuple[int, int, int]]:
    """Decode 378B planar per-key bank into {led_index: (r, g, b)} for known ANSI keys."""
    if len(raw) != PER_KEY_LEN:
        raise ProtocolError(f"Per-key bank must be {PER_KEY_LEN}B, got {len(raw)}B")
    return {
        idx: (raw[idx], raw[PER_KEY_SLOTS + idx], raw[2 * PER_KEY_SLOTS + idx])
        for idx in KEY_TO_LED.values()
    }


def encode_stream_interleaved(rgb_map: dict[int, tuple[int, int, int]]) -> bytes:
    """Encode live stream frame (cmd 0x08) into 378B interleaved RGB[126*3]."""
    buf = bytearray(PER_KEY_LEN)
    for idx, rgb in rgb_map.items():
        if not (0 <= idx < PER_KEY_SLOTS):
            raise ProtocolError(f"LED index out of bounds: {idx}")
        base = idx * 3
        buf[base] = _clamp_byte(rgb[0])
        buf[base + 1] = _clamp_byte(rgb[1])
        buf[base + 2] = _clamp_byte(rgb[2])
    return bytes(buf)


def patch_config_lighting(
    cfg: bytes,
    effect: int,
    brightness: int | None = None,
    speed: int | None = None,
    colorful: bool | None = None,
) -> bytes:
    """Return a modified 128-byte config block while preserving all unrelated bytes."""
    validate_config(cfg)
    if effect not in EFFECT_MAP:
        raise ProtocolError(f"Unsupported effect ID: {effect}")
    if brightness is not None and not (0 <= brightness <= 9):
        raise ProtocolError(f"Brightness must be 0..9, got {brightness}")
    if speed is not None and not (0 <= speed <= 4):
        raise ProtocolError(f"Speed must be 0..4, got {speed}")

    out = bytearray(cfg)
    out[9] = 1 if effect == 21 else 0
    out[10] = effect

    if effect == 21:
        # Per-key mode requires bytes [9, 10, 11, 59] = [0x01, 0x15, 0x20, 0x47]
        # so the firmware does not blank the keyboard.
        out[11] = 0x20
        out[59] = 0x47
    elif 1 <= effect <= 18:
        off = 56 + 2 * effect
        if brightness is not None:
            out[off] = brightness
        cur_sc = out[off + 1]
        hi = cur_sc & 0xF0
        lo = cur_sc & 0x0F
        if effect != 1 and speed is not None:
            hi = (speed & 0x0F) << 4
        if effect in COLOR_CAPABLE_EFFECTS and colorful is not None:
            lo = 7 if colorful else 0
        out[off + 1] = hi | lo

    return bytes(out)


def patch_config_side_light(cfg: bytes, mode: int) -> bytes:
    validate_config(cfg)
    if mode not in (0, 1, 2, 3):
        raise ProtocolError(f"Side light mode must be 0..3, got {mode}")
    out = bytearray(cfg)
    out[18] = mode
    return bytes(out)


def patch_config_sleep(cfg: bytes, seconds: int) -> bytes:
    validate_config(cfg)
    if seconds not in SLEEP_OPTIONS:
        raise ProtocolError(f"Sleep seconds must be one of {SLEEP_OPTIONS}, got {seconds}")
    out = bytearray(cfg)
    out[24] = seconds // 30
    return bytes(out)


def patch_palette_color(pal: bytes, effect: int, rgb: tuple[int, int, int]) -> bytes:
    """Set color slot 0 for a color-capable effect (1..18) in the 512B palette bank."""
    validate_palette(pal)
    if not (1 <= effect <= 18) or effect not in COLOR_CAPABLE_EFFECTS:
        raise ProtocolError(f"Effect {effect} does not support a customizable palette color")
    out = bytearray(pal)
    off = 21 * effect
    out[off] = _clamp_byte(rgb[0])
    out[off + 1] = _clamp_byte(rgb[1])
    out[off + 2] = _clamp_byte(rgb[2])
    return bytes(out)


def clamp_stream_gap_ms(fps: int) -> float:
    """Clamp requested FPS to 1..20 and guarantee frame gap >= 48.0 ms."""
    clamped_fps = max(1, min(20, int(fps)))
    return max(MIN_STREAM_GAP_MS, 1000.0 / clamped_fps)


def decode_config_summary(cfg: bytes, pal: bytes | None = None) -> dict[str, Any]:
    validate_config(cfg)
    eff = cfg[10]
    info: dict[str, Any] = {
        "effect": eff,
        "effect_name_zh": EFFECT_MAP.get(eff, {}).get("name_zh", f"未知({eff})"),
        "effect_name_en": EFFECT_MAP.get(eff, {}).get("name_en", f"unknown({eff})"),
        "special_flag": cfg[9],
        "brightness": 0,
        "speed": 0,
        "colorful": False,
        "color_hex": "#ff0000",
        "win_lock": bool(cfg[15]),
        "side_light_mode": cfg[18],
        "side_light_name_zh": next((m["name_zh"] for m in SIDE_LIGHT_MODES if m["id"] == cfg[18]), str(cfg[18])),
        "sleep_seconds": cfg[24] * 30,
        "knob_mode": cfg[26],
        "knob_mode_zh": KNOB_MODES.get(cfg[26], str(cfg[26])),
        "os_mode": cfg[27],
        "os_mode_zh": OS_MODES.get(cfg[27], str(cfg[27])),
    }
    if 1 <= eff <= 18:
        off = 56 + 2 * eff
        info["brightness"] = cfg[off]
        sc = cfg[off + 1]
        info["speed"] = (sc >> 4) & 0x0F
        info["colorful"] = (sc & 0x0F) == 7
        if pal is not None and len(pal) == PALETTE_LEN:
            poff = 21 * eff
            info["color_hex"] = rgb_to_hex((pal[poff], pal[poff + 1], pal[poff + 2]))
    return info


# --------------------------------------------------------------------------- #
# Windows stdlib HID transport (setupapi.dll + hid.dll + kernel32.dll)
# --------------------------------------------------------------------------- #


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("InterfaceClassGuid", _GUID),
        ("Flags", wt.DWORD),
        ("Reserved", ctypes.POINTER(wt.ULONG)),
    ]


class _HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wt.USHORT),
        ("UsagePage", wt.USHORT),
        ("InputReportByteLength", wt.USHORT),
        ("OutputReportByteLength", wt.USHORT),
        ("FeatureReportByteLength", wt.USHORT),
        ("Reserved", wt.USHORT * 17),
        ("NumberLinkCollectionNodes", wt.USHORT),
        ("NumberInputButtonCaps", wt.USHORT),
        ("NumberInputValueCaps", wt.USHORT),
        ("NumberInputDataIndices", wt.USHORT),
        ("NumberOutputButtonCaps", wt.USHORT),
        ("NumberOutputValueCaps", wt.USHORT),
        ("NumberOutputDataIndices", wt.USHORT),
        ("NumberFeatureButtonCaps", wt.USHORT),
        ("NumberFeatureValueCaps", wt.USHORT),
        ("NumberFeatureDataIndices", wt.USHORT),
    ]


class WinHidTransport:
    """Pure-stdlib Windows HID feature-report transport targeting 258A:010C (520B)."""

    def __init__(self, vid: int = VENDOR_ID, pid: int = PRODUCT_ID) -> None:
        if sys.platform != "win32":
            raise ProtocolError("WinHidTransport only supports Windows.")
        self.vid = vid
        self.pid = pid
        self._needle = f"vid_{vid:04x}&pid_{pid:04x}"
        self._setupapi = ctypes.windll.setupapi
        self._hid = ctypes.windll.hid
        self._kernel32 = ctypes.windll.kernel32
        self._configure_signatures()
        self._path: str | None = None
        self._handle: int | None = None

    def _configure_signatures(self) -> None:
        self._setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
        self._setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
        self._setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            wt.DWORD,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
        ]
        self._setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
            ctypes.c_void_p,
        ]
        self._kernel32.CreateFileW.restype = ctypes.c_void_p
        self._kernel32.CreateFileW.argtypes = [
            wt.LPCWSTR,
            wt.DWORD,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
            wt.DWORD,
            ctypes.c_void_p,
        ]
        self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._hid.HidD_GetPreparsedData.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        self._hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        self._hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        self._hid.HidD_SetFeature.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
        self._hid.HidD_GetFeature.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]

    def find_path(self) -> str:
        invalid = ctypes.c_void_p(-1).value
        g = _GUID()
        self._hid.HidD_GetHidGuid(ctypes.byref(g))
        # DIGCF_PRESENT (0x02) | DIGCF_DEVICEINTERFACE (0x10)
        hdev = self._setupapi.SetupDiGetClassDevsW(ctypes.byref(g), None, None, 0x12)
        if not hdev or hdev == invalid:
            raise ProtocolError("SetupDiGetClassDevsW failed while enumerating HID devices.")
        try:
            cb_detail = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            idx = 0
            while True:
                did = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
                if not self._setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(g), idx, ctypes.byref(did)):
                    break
                idx += 1
                req = wt.DWORD(0)
                self._setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), None, 0, ctypes.byref(req), None)
                if req.value == 0:
                    continue
                buf = ctypes.create_string_buffer(req.value)
                ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = cb_detail
                if not self._setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), buf, req.value, None, None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                if self._needle not in path.lower():
                    continue
                h = self._kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)
                if not h or h == invalid:
                    continue
                try:
                    ppd = ctypes.c_void_p()
                    caps = _HIDP_CAPS()
                    if self._hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                        try:
                            self._hid.HidP_GetCaps(ppd, ctypes.byref(caps))
                        finally:
                            self._hid.HidD_FreePreparsedData(ppd)
                    if caps.FeatureReportByteLength == REPORT_LEN:
                        return path
                finally:
                    self._kernel32.CloseHandle(h)
        finally:
            self._setupapi.SetupDiDestroyDeviceInfoList(hdev)
        raise ProtocolError(
            "未检测到有线连接的狼蛛 AULA F75（VID:258A PID:010C, 520B Feature Report）。"
            "请确认已使用 USB 数据线直连电脑。"
        )

    def open_persistent(self) -> None:
        if self._handle is not None:
            return
        invalid = ctypes.c_void_p(-1).value
        path = self.find_path()
        h = self._kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)
        if not h or h == invalid:
            err = ctypes.GetLastError()
            raise ProtocolError(f"Failed to open HID device (WinError {err}).")
        self._path = path
        self._handle = h

    def close(self) -> None:
        if self._handle is not None:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None

    def _with_handle(self):
        class _Ctx:
            def __init__(ctx_self, outer: WinHidTransport) -> None:
                ctx_self.outer = outer
                ctx_self.temp = False
                ctx_self.h: int = 0

            def __enter__(ctx_self) -> int:
                if ctx_self.outer._handle is not None:
                    ctx_self.h = ctx_self.outer._handle
                    return ctx_self.h
                invalid = ctypes.c_void_p(-1).value
                path = ctx_self.outer.find_path()
                h = ctx_self.outer._kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)
                if not h or h == invalid:
                    err = ctypes.GetLastError()
                    raise ProtocolError(f"Failed to open HID device (WinError {err}).")
                ctx_self.outer._path = path
                ctx_self.h = h
                ctx_self.temp = True
                return h

            def __exit__(ctx_self, *_: Any) -> None:
                if ctx_self.temp and ctx_self.h:
                    ctx_self.outer._kernel32.CloseHandle(ctx_self.h)

        return _Ctx(self)

    def write_feature(self, packet: bytes) -> None:
        if len(packet) != REPORT_LEN:
            raise ProtocolError(f"Feature report must be {REPORT_LEN}B, got {len(packet)}B")
        with self._with_handle() as h:
            sbuf = (ctypes.c_ubyte * REPORT_LEN)(*packet)
            ok = self._hid.HidD_SetFeature(h, sbuf, REPORT_LEN)
            if not ok:
                err = ctypes.GetLastError()
                raise ProtocolError(f"HidD_SetFeature failed (WinError {err}).")

    def exchange_feature(self, packet: bytes) -> bytes:
        if len(packet) != REPORT_LEN:
            raise ProtocolError(f"Feature report must be {REPORT_LEN}B, got {len(packet)}B")
        with self._with_handle() as h:
            sbuf = (ctypes.c_ubyte * REPORT_LEN)(*packet)
            if not self._hid.HidD_SetFeature(h, sbuf, REPORT_LEN):
                err = ctypes.GetLastError()
                raise ProtocolError(f"HidD_SetFeature failed (WinError {err}).")
            time.sleep(READ_WAIT_S)
            rbuf = (ctypes.c_ubyte * REPORT_LEN)()
            rbuf[0] = REPORT_ID
            if not self._hid.HidD_GetFeature(h, rbuf, REPORT_LEN):
                err = ctypes.GetLastError()
                raise ProtocolError(f"HidD_GetFeature failed (WinError {err}).")
            return bytes(rbuf)


# --------------------------------------------------------------------------- #
# High-level controller with identity guard, backups, verification, & pacing
# --------------------------------------------------------------------------- #


class AulaF75Controller:
    """High-level safe controller for the wired ANSI AULA F75 keyboard."""

    def __init__(
        self,
        transport: HidTransport | None = None,
        backup_path: Path = DEFAULT_BACKUP_PATH,
        sleep_fn=time.sleep,
        clock_fn=time.monotonic,
    ) -> None:
        self.transport: HidTransport = transport if transport is not None else WinHidTransport()
        self.backup_path = Path(backup_path)
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._last_stream_ts: float = 0.0
        self._min_stream_gap_s: float = MIN_STREAM_GAP_MS / 1000.0
        self._identity_verified = False

    def _read_bank_raw(self, cmd: int, target: int, length: int) -> bytes:
        req = build_packet(cmd, target, length)
        resp = self.transport.exchange_feature(req)
        if len(resp) < HEADER_LEN + length:
            raise ProtocolError(f"Short HID response: {len(resp)}B")
        if resp[0] != REPORT_ID or resp[1] != cmd or resp[2] != target:
            raise ProtocolError(
                f"Unexpected response header {resp[:8].hex(' ')} for cmd=0x{cmd:02x} target={target}"
            )
        return resp[HEADER_LEN : HEADER_LEN + length]

    def read_identity(self) -> bytes:
        last_err: Exception | None = None
        for attempt in range(READ_ATTEMPTS):
            if attempt > 0:
                self._sleep(READ_WAIT_S)
            try:
                ident = self._read_bank_raw(CMD_READ_IDENTITY, 1, IDENTITY_LEN)
                return ident
            except ProtocolError as exc:
                last_err = exc
        raise ProtocolError(f"Failed to read device identity after {READ_ATTEMPTS} attempts: {last_err}")

    def verify_identity(self) -> bytes:
        ident = self.read_identity()
        validate_identity(ident)
        self._identity_verified = True
        return ident

    def read_config(self) -> bytes:
        last_err: Exception | None = None
        for attempt in range(READ_ATTEMPTS):
            if attempt > 0:
                self._sleep(READ_WAIT_S)
            try:
                cfg = self._read_bank_raw(CMD_READ_CONFIG, 0, CONFIG_LEN)
                validate_config(cfg)
                return cfg
            except ProtocolError as exc:
                last_err = exc
        raise ProtocolError(f"Failed to read valid config block: {last_err}")

    def read_palette(self) -> bytes:
        last_err: Exception | None = None
        for attempt in range(READ_ATTEMPTS):
            if attempt > 0:
                self._sleep(READ_WAIT_S)
            try:
                pal = self._read_bank_raw(CMD_READ_PALETTE, 0, PALETTE_LEN)
                validate_palette(pal)
                return pal
            except ProtocolError as exc:
                last_err = exc
        raise ProtocolError(f"Failed to read valid palette bank: {last_err}")

    def read_per_key(self) -> bytes:
        last_err: Exception | None = None
        for attempt in range(READ_ATTEMPTS):
            if attempt > 0:
                self._sleep(READ_WAIT_S)
            try:
                return self._read_bank_raw(CMD_READ_PER_KEY, 0, PER_KEY_LEN)
            except ProtocolError as exc:
                last_err = exc
        raise ProtocolError(f"Failed to read per-key bank: {last_err}")

    def ensure_backup(self) -> Path:
        """Create initial hardware backup once before any write."""
        if self.backup_path.exists():
            return self.backup_path
        ident = self.verify_identity()
        cfg = self.read_config()
        pal = self.read_palette()
        pkey = self.read_per_key()
        data = {
            "device": "AULA F75 (ANSI Wired 258A:010C)",
            "identity": ident.hex(),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "config": cfg.hex(),
            "palette": pal.hex(),
            "per_key": pkey.hex(),
        }
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return self.backup_path

    def _guard_write(self) -> None:
        if not self._identity_verified:
            self.verify_identity()
        self.ensure_backup()

    def _write_config_verified(self, new_cfg: bytes) -> bytes:
        validate_config(new_cfg)
        self.transport.write_feature(build_packet(CMD_WRITE_CONFIG, 0, CONFIG_LEN, new_cfg))
        self._sleep(WRITE_WAIT_S)
        readback = self.read_config()
        if readback != new_cfg:
            raise ProtocolError("Config readback mismatch after write.")
        return readback

    def _write_palette_verified(self, new_pal: bytes) -> bytes:
        validate_palette(new_pal)
        self.transport.write_feature(build_packet(CMD_WRITE_PALETTE, 0, PALETTE_LEN, new_pal))
        self._sleep(WRITE_WAIT_S)
        readback = self.read_palette()
        if readback != new_pal:
            raise ProtocolError("Palette readback mismatch after write.")
        return readback

    def _write_per_key_verified(self, new_pkey: bytes) -> bytes:
        if len(new_pkey) != PER_KEY_LEN:
            raise ProtocolError(f"Per-key bank must be {PER_KEY_LEN}B, got {len(new_pkey)}B")
        self.transport.write_feature(build_packet(CMD_WRITE_PER_KEY, 0, PER_KEY_LEN, new_pkey))
        self._sleep(WRITE_WAIT_S)
        readback = self.read_per_key()
        if readback != new_pkey:
            raise ProtocolError("Per-key readback mismatch after write.")
        return readback

    def read_status(self) -> dict[str, Any]:
        ident = self.verify_identity()
        cfg = self.read_config()
        pal = self.read_palette()
        pkey = self.read_per_key()
        summary = decode_config_summary(cfg, pal)
        summary["connected"] = True
        summary["identity"] = ident.hex(" ")
        summary["has_backup"] = self.backup_path.exists()
        summary["per_key"] = {
            str(led): rgb_to_hex(rgb) for led, rgb in decode_static_planar(pkey).items()
        }
        return summary

    def set_lighting(
        self,
        effect: int,
        brightness: int | None = None,
        speed: int | None = None,
        colorful: bool | None = None,
        color_rgb: tuple[int, int, int] | None = None,
    ) -> dict[str, Any]:
        self._guard_write()
        pal = self.read_palette()
        if color_rgb is not None and 1 <= effect <= 18 and effect in COLOR_CAPABLE_EFFECTS:
            new_pal = patch_palette_color(pal, effect, color_rgb)
            if new_pal != pal:
                pal = self._write_palette_verified(new_pal)
            if colorful is None:
                colorful = False

        cfg = self.read_config()
        new_cfg = patch_config_lighting(
            cfg,
            effect=effect,
            brightness=brightness,
            speed=speed,
            colorful=colorful,
        )
        cfg = self._write_config_verified(new_cfg)
        result = decode_config_summary(cfg, pal)
        result["readback_verified"] = True
        return result

    def set_per_key(
        self,
        rgb_map: dict[int, tuple[int, int, int]],
        activate: bool = True,
    ) -> dict[str, Any]:
        self._guard_write()
        cur_pkey = self.read_per_key()
        new_pkey = encode_static_planar(rgb_map, base=cur_pkey)
        pkey = self._write_per_key_verified(new_pkey)
        cfg = self.read_config()
        if activate:
            new_cfg = patch_config_lighting(cfg, effect=21)
            cfg = self._write_config_verified(new_cfg)
        pal = self.read_palette()
        result = decode_config_summary(cfg, pal)
        result["per_key"] = {
            str(led): rgb_to_hex(rgb) for led, rgb in decode_static_planar(pkey).items()
        }
        result["readback_verified"] = True
        return result

    def set_side_light(self, mode: int) -> dict[str, Any]:
        self._guard_write()
        cfg = self.read_config()
        new_cfg = patch_config_side_light(cfg, mode)
        cfg = self._write_config_verified(new_cfg)
        pal = self.read_palette()
        result = decode_config_summary(cfg, pal)
        result["readback_verified"] = True
        return result

    def set_sleep_seconds(self, seconds: int) -> dict[str, Any]:
        self._guard_write()
        cfg = self.read_config()
        new_cfg = patch_config_sleep(cfg, seconds)
        cfg = self._write_config_verified(new_cfg)
        pal = self.read_palette()
        result = decode_config_summary(cfg, pal)
        result["readback_verified"] = True
        return result

    def enter_stream_mode(self) -> None:
        """Switch keyboard into per-key mode and wait for firmware repaint settle."""
        self._guard_write()
        cfg = self.read_config()
        new_cfg = patch_config_lighting(cfg, effect=21)
        if new_cfg != cfg:
            self._write_config_verified(new_cfg)
            self._sleep(CONFIG_SETTLE_S)
        self._last_stream_ts = 0.0

    def set_stream_fps(self, fps: int) -> float:
        gap_ms = clamp_stream_gap_ms(fps)
        self._min_stream_gap_s = gap_ms / 1000.0
        return gap_ms

    def stream_frame(self, rgb_map: dict[int, tuple[int, int, int]]) -> None:
        """Send one volatile interleaved RGB frame (cmd 0x08), honoring >= 48ms gap."""
        now = self._clock()
        elapsed = now - self._last_stream_ts
        if self._last_stream_ts > 0 and elapsed < self._min_stream_gap_s:
            self._sleep(self._min_stream_gap_s - elapsed)
        payload = encode_stream_interleaved(rgb_map)
        self.transport.write_feature(build_packet(CMD_STREAM, 0, PER_KEY_LEN, payload))
        self._last_stream_ts = self._clock()

    def restore_backup(self, backup_path: Path | None = None) -> dict[str, Any]:
        path = Path(backup_path) if backup_path is not None else self.backup_path
        if not path.exists():
            raise ProtocolError(f"Backup file not found: {path}")
        self.verify_identity()
        data = json.loads(path.read_text(encoding="utf-8"))
        cfg = bytes.fromhex(data["config"])
        pal = bytes.fromhex(data["palette"])
        pkey = bytes.fromhex(data["per_key"])
        validate_config(cfg)
        validate_palette(pal)
        if len(pkey) != PER_KEY_LEN:
            raise ProtocolError(f"Invalid backup per-key bank length: {len(pkey)}")

        self._write_per_key_verified(pkey)
        self._write_palette_verified(pal)
        self._write_config_verified(cfg)
        result = decode_config_summary(cfg, pal)
        result["restored_from"] = str(path)
        result["readback_verified"] = True
        return result
