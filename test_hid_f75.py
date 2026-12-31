"""Unit tests for AULA F75 protocol helpers and controller logic."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hid_f75 import (  # noqa: E402
    AulaF75Controller,
    CMD_READ_CONFIG,
    CMD_READ_IDENTITY,
    CMD_READ_PALETTE,
    CMD_READ_PER_KEY,
    CMD_STREAM,
    CMD_WRITE_CONFIG,
    CMD_WRITE_PALETTE,
    CMD_WRITE_PER_KEY,
    CONFIG_LEN,
    EXPECTED_IDENTITY,
    HEADER_LEN,
    MIN_STREAM_GAP_MS,
    PALETTE_LEN,
    PER_KEY_LEN,
    PER_KEY_SLOTS,
    ProtocolError,
    REPORT_ID,
    REPORT_LEN,
    build_packet,
    clamp_stream_gap_ms,
    decode_static_planar,
    encode_static_planar,
    encode_stream_interleaved,
    parse_hex_color,
    patch_config_lighting,
    patch_config_side_light,
    patch_config_sleep,
    patch_palette_color,
    validate_config,
    validate_identity,
    validate_palette,
)
from keymap import KEY_TO_LED, build_layout, get_theme_colors  # noqa: E402


def _make_sample_config() -> bytes:
    cfg = bytearray(CONFIG_LEN)
    cfg[0] = 0x00
    cfg[9] = 1
    cfg[10] = 18
    cfg[11] = 0x20
    cfg[18] = 0
    cfg[24] = 2
    cfg[26] = 0
    cfg[27] = 0
    cfg[56 + 2 * 18] = 9
    cfg[56 + 2 * 18 + 1] = 0x37
    cfg[59] = 0x47
    cfg[77] = 0xAB  # unrelated marker byte to confirm preservation
    cfg[126:128] = b"\x5a\xa5"
    return bytes(cfg)


def _make_sample_palette() -> bytes:
    pal = bytearray(PALETTE_LEN)
    pal[21:24] = bytes([255, 0, 0])
    pal[506:508] = b"\x5a\xa5"
    pal[509] = 0x10
    return bytes(pal)


class MockTransport:
    def __init__(self, ident: bytes = EXPECTED_IDENTITY) -> None:
        self.ident = ident
        self.cfg = bytearray(_make_sample_config())
        self.pal = bytearray(_make_sample_palette())
        self.pkey = bytearray(PER_KEY_LEN)
        self.writes: list[bytes] = []
        self.streams: list[bytes] = []
        self.last_cmd: int | None = None
        self.last_target: int = 0

    def exchange_feature(self, packet: bytes) -> bytes:
        cmd = packet[1]
        target = packet[2]
        resp = bytearray(REPORT_LEN)
        resp[0] = REPORT_ID
        resp[1] = cmd
        resp[2] = target
        resp[4] = 1
        if cmd == CMD_READ_IDENTITY:
            resp[6] = len(self.ident)
            resp[HEADER_LEN : HEADER_LEN + len(self.ident)] = self.ident
        elif cmd == CMD_READ_CONFIG:
            resp[6] = CONFIG_LEN
            resp[HEADER_LEN : HEADER_LEN + CONFIG_LEN] = self.cfg
        elif cmd == CMD_READ_PALETTE:
            resp[6:8] = (PALETTE_LEN).to_bytes(2, "little")
            resp[HEADER_LEN : HEADER_LEN + PALETTE_LEN] = self.pal
        elif cmd == CMD_READ_PER_KEY:
            resp[6:8] = (PER_KEY_LEN).to_bytes(2, "little")
            resp[HEADER_LEN : HEADER_LEN + PER_KEY_LEN] = self.pkey
        return bytes(resp)

    def write_feature(self, packet: bytes) -> None:
        cmd = packet[1]
        length = packet[6] | (packet[7] << 8)
        payload = packet[HEADER_LEN : HEADER_LEN + length]
        self.writes.append(packet)
        if cmd == CMD_WRITE_CONFIG:
            self.cfg = bytearray(payload)
        elif cmd == CMD_WRITE_PALETTE:
            self.pal = bytearray(payload)
        elif cmd == CMD_WRITE_PER_KEY:
            self.pkey = bytearray(payload)
        elif cmd == CMD_STREAM:
            self.streams.append(payload)


class TestKeymap(unittest.TestCase):
    def test_ansi_80_keys_and_critical_roles(self) -> None:
        layout = build_layout()
        self.assertEqual(len(layout["keys"]), 80)
        self.assertIsNotNone(layout["knob"])
        self.assertEqual(KEY_TO_LED["Esc"], 0)
        self.assertEqual(KEY_TO_LED["`"], 1)
        self.assertEqual(KEY_TO_LED["Fn"], 53)
        self.assertEqual(KEY_TO_LED["RCtrl"], 59)
        self.assertEqual(KEY_TO_LED["RShift"], 70)
        self.assertEqual(KEY_TO_LED["Right"], 89)
        self.assertEqual(len(set(KEY_TO_LED.values())), 80)

    def test_themes_cover_80_keys(self) -> None:
        for name in ("white_office", "cyber_neon", "wasd_gaming", "all_off"):
            colors = get_theme_colors(name)
            self.assertEqual(len(colors), 80)


class TestProtocolHelpers(unittest.TestCase):
    def test_packet_headers(self) -> None:
        cases = [
            (CMD_READ_IDENTITY, 1, 6),
            (CMD_READ_CONFIG, 0, CONFIG_LEN),
            (CMD_WRITE_CONFIG, 0, CONFIG_LEN),
            (CMD_READ_PALETTE, 0, PALETTE_LEN),
            (CMD_WRITE_PALETTE, 0, PALETTE_LEN),
            (CMD_READ_PER_KEY, 0, PER_KEY_LEN),
            (CMD_WRITE_PER_KEY, 0, PER_KEY_LEN),
            (CMD_STREAM, 0, PER_KEY_LEN),
        ]
        for cmd, target, length in cases:
            pkt = build_packet(cmd, target, length)
            self.assertEqual(len(pkt), REPORT_LEN)
            self.assertEqual(pkt[0], REPORT_ID)
            self.assertEqual(pkt[1], cmd)
            self.assertEqual(pkt[2], target)
            self.assertEqual(pkt[4], 1)
            self.assertEqual(pkt[5], 0)
            self.assertEqual(pkt[6] | (pkt[7] << 8), length)

    def test_validations_reject_bad_data(self) -> None:
        with self.assertRaises(ProtocolError):
            validate_identity(b"\x01\x02\x03\x04\x05\x06")
        with self.assertRaises(ProtocolError):
            validate_config(bytes(CONFIG_LEN))
        with self.assertRaises(ProtocolError):
            validate_palette(bytes(PALETTE_LEN))
        cfg = _make_sample_config()
        with self.assertRaises(ProtocolError):
            patch_config_lighting(cfg, effect=99)
        with self.assertRaises(ProtocolError):
            patch_config_lighting(cfg, effect=1, brightness=10)
        with self.assertRaises(ProtocolError):
            patch_config_lighting(cfg, effect=2, speed=5)
        with self.assertRaises(ProtocolError):
            patch_config_sleep(cfg, 45)
        with self.assertRaises(ProtocolError):
            patch_config_side_light(cfg, 4)

    def test_patch_config_preserves_unrelated_bytes(self) -> None:
        cfg = _make_sample_config()
        patched = patch_config_lighting(cfg, effect=18, brightness=7)
        self.assertEqual(patched[56 + 2 * 18], 7)
        self.assertEqual(patched[77], 0xAB)
        self.assertEqual(patched[126:128], b"\x5a\xa5")

        per_key_cfg = patch_config_lighting(cfg, effect=21)
        self.assertEqual(per_key_cfg[9], 1)
        self.assertEqual(per_key_cfg[10], 21)
        self.assertEqual(per_key_cfg[11], 0x20)
        self.assertEqual(per_key_cfg[59], 0x47)

        solid_cfg = patch_config_lighting(cfg, effect=1, brightness=5, speed=4, colorful=False)
        self.assertEqual(solid_cfg[9], 0)
        self.assertEqual(solid_cfg[10], 1)
        self.assertEqual(solid_cfg[58], 5)
        self.assertEqual(solid_cfg[59] & 0x0F, 0)
        # Solid effect ignores speed override
        self.assertEqual(solid_cfg[59] & 0xF0, cfg[59] & 0xF0)

    def test_patch_palette_preserves_trailer(self) -> None:
        pal = _make_sample_palette()
        updated = patch_palette_color(pal, effect=1, rgb=(10, 20, 30))
        self.assertEqual(updated[21:24], bytes([10, 20, 30]))
        self.assertEqual(updated[506:508], b"\x5a\xa5")
        self.assertEqual(updated[509], 0x10)
        with self.assertRaises(ProtocolError):
            patch_palette_color(pal, effect=3, rgb=(1, 2, 3))

    def test_planar_and_interleaved_encodings(self) -> None:
        rgb_map = {
            0: (255, 1, 2),
            1: (10, 20, 30),
            89: (100, 150, 200),
        }
        planar = encode_static_planar(rgb_map)
        self.assertEqual(len(planar), PER_KEY_LEN)
        self.assertEqual(planar[0], 255)
        self.assertEqual(planar[PER_KEY_SLOTS + 0], 1)
        self.assertEqual(planar[2 * PER_KEY_SLOTS + 0], 2)
        self.assertEqual(planar[1], 10)
        self.assertEqual(planar[PER_KEY_SLOTS + 1], 20)
        self.assertEqual(planar[2 * PER_KEY_SLOTS + 1], 30)
        self.assertEqual(planar[89], 100)
        decoded = decode_static_planar(planar)
        self.assertEqual(decoded[0], (255, 1, 2))
        self.assertEqual(decoded[89], (100, 150, 200))

        interleaved = encode_stream_interleaved(rgb_map)
        self.assertEqual(len(interleaved), PER_KEY_LEN)
        self.assertEqual(interleaved[0:3], bytes([255, 1, 2]))
        self.assertEqual(interleaved[3:6], bytes([10, 20, 30]))
        self.assertEqual(interleaved[89 * 3 : 89 * 3 + 3], bytes([100, 150, 200]))

    def test_fps_clamp_enforces_floor(self) -> None:
        self.assertGreaterEqual(clamp_stream_gap_ms(120), MIN_STREAM_GAP_MS)
        self.assertGreaterEqual(clamp_stream_gap_ms(60), MIN_STREAM_GAP_MS)
        self.assertGreaterEqual(clamp_stream_gap_ms(20), MIN_STREAM_GAP_MS)
        self.assertEqual(clamp_stream_gap_ms(1), 1000.0)
        self.assertEqual(parse_hex_color("#00ccff"), (0, 204, 255))


class TestControllerWithMock(unittest.TestCase):
    def test_identity_guard_blocks_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mock = MockTransport(ident=b"\x01\x01\x01\x01\x01\x01")
            ctrl = AulaF75Controller(
                transport=mock,
                backup_path=Path(td) / "backup.json",
                sleep_fn=lambda _: None,
            )
            with self.assertRaises(ProtocolError):
                ctrl.set_lighting(effect=0)
            self.assertEqual(len(mock.writes), 0)

    def test_backup_write_restore_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bpath = Path(td) / "backup.json"
            mock = MockTransport()
            original_cfg = bytes(mock.cfg)
            original_pal = bytes(mock.pal)
            ctrl = AulaF75Controller(
                transport=mock,
                backup_path=bpath,
                sleep_fn=lambda _: None,
            )
            res = ctrl.set_lighting(effect=1, brightness=5, color_rgb=(12, 34, 56))
            self.assertTrue(bpath.exists())
            saved = json.loads(bpath.read_text(encoding="utf-8"))
            self.assertEqual(bytes.fromhex(saved["config"]), original_cfg)
            self.assertTrue(res["readback_verified"])
            self.assertEqual(res["effect"], 1)
            self.assertEqual(res["brightness"], 5)
            self.assertEqual(res["color_hex"], "#0c2238")

            ctrl.set_side_light(3)
            self.assertEqual(mock.cfg[18], 3)

            ctrl.set_sleep_seconds(300)
            self.assertEqual(mock.cfg[24], 10)

            restored = ctrl.restore_backup()
            self.assertTrue(restored["readback_verified"])
            self.assertEqual(bytes(mock.cfg), original_cfg)
            self.assertEqual(bytes(mock.pal), original_pal)

    def test_stream_frame_pacing(self) -> None:
        sleeps: list[float] = []
        clock = [10.0]

        def fake_clock() -> float:
            return clock[0]

        def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            clock[0] += dt

        with tempfile.TemporaryDirectory() as td:
            mock = MockTransport()
            ctrl = AulaF75Controller(
                transport=mock,
                backup_path=Path(td) / "backup.json",
                sleep_fn=fake_sleep,
                clock_fn=fake_clock,
            )
            ctrl.set_stream_fps(999)
            ctrl.stream_frame({0: (255, 0, 0)})
            clock[0] += 0.010  # only 10ms elapsed
            ctrl.stream_frame({0: (0, 255, 0)})
            self.assertEqual(len(mock.streams), 2)
            self.assertGreaterEqual(sleeps[-1], (MIN_STREAM_GAP_MS - 10.5) / 1000.0)


if __name__ == "__main__":
    unittest.main()
