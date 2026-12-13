import unittest

from host_service.subtitle import (
    MASK_BYTES,
    build_response_ui_event,
    build_subtitle_event,
    encode_rgb565_runs,
    encode_zero_literal_rle,
    render_speech_bubble_rgb565,
    render_subtitle_mask,
)


class SubtitleTests(unittest.TestCase):
    def test_solid_bubble_splits_runs_at_uint16_limit(self):
        import struct

        pixel = struct.pack("<H", 0xF800)
        self.assertEqual(
            encode_rgb565_runs(pixel * (480 * 140)),
            struct.pack("<HHHH", 65535, 0xF800, 1665, 0xF800),
        )
        self.assertEqual(encode_rgb565_runs(b""), b"")
        with self.assertRaises(ValueError):
            encode_rgb565_runs(b"x")

    def test_hardware_subtitle_mask_round_trips_through_rle(self):
        import base64

        mask = render_subtitle_mask("这是电脑端生成的真实回复字幕。")
        event = build_subtitle_event("这是电脑端生成的真实回复字幕。")
        encoded = base64.b64decode(event["data"])
        decoded = bytearray()
        offset = 0
        while offset < len(encoded):
            header = encoded[offset]
            offset += 1
            count = (header & 0x7F) + 1
            if header & 0x80:
                decoded.extend(b"\0" * count)
            else:
                decoded.extend(encoded[offset:offset + count])
                offset += count

        self.assertEqual(len(mask), MASK_BYTES)
        self.assertEqual(bytes(decoded), mask)
        self.assertLess(len(encode_zero_literal_rle(mask)), len(mask))

    def test_response_ui_contains_complete_board_ready_bubble(self):
        import base64
        import struct

        rgb = render_speech_bubble_rgb565("回答表情和字幕应当一起出现。")
        event = build_response_ui_event(
            "回答表情和字幕应当一起出现。", "HAPPY", 12
        )
        encoded = base64.b64decode(event["data"])
        decoded = bytearray()
        for offset in range(0, len(encoded), 4):
            count, color = struct.unpack_from("<HH", encoded, offset)
            decoded.extend(struct.pack("<H", color) * count)
        self.assertEqual(bytes(decoded), rgb)
        self.assertEqual(event["emotion"], "HAPPY")
        self.assertEqual(event["sequence"], 12)
        self.assertLess(len(encoded), 32 * 1024)


if __name__ == "__main__":
    unittest.main()
