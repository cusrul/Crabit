import struct
import unittest

from tools import crabit_boot_record as record


def payload(size=32, msp=0x20010000, reset=None):
    reset = reset if reset is not None else record.APP_BASE + 9
    return struct.pack("<II", msp, reset) + b"\x5a" * (size - 8)


class BootRecordTest(unittest.TestCase):
    def test_crc_matches_the_standard_mpeg2_vector(self):
        self.assertEqual(record.stm32_crc32(b"123456789"), 0x0376E6E7)
        self.assertEqual(
            record.application_crc(b"123456789"), record.stm32_crc32(b"123456789\xff\xff\xff")
        )

    def test_record_round_trip_and_page_padding(self):
        image = payload()
        encoded = record.encode(image)
        self.assertEqual(len(encoded), 32)
        fields = record.decode(encoded)
        self.assertEqual(fields["app_bytes"], len(image))
        self.assertEqual(fields["app_crc"], record.application_crc(image))
        self.assertEqual(fields["initial_msp"], 0x20010000)
        self.assertEqual(fields["reset_vector"], record.APP_BASE + 9)
        self.assertEqual(record.verify(image, encoded), fields)
        page = record.commit_page(encoded)
        self.assertEqual(len(page), record.PAGE_BYTES)
        self.assertEqual(page[:32], encoded)
        self.assertEqual(page[32:], b"\xff" * (record.PAGE_BYTES - 32))

    def test_every_record_field_change_is_rejected(self):
        encoded = record.encode(payload())
        for offset, value in (
            (0, 0),
            (4, 2),
            (8, 7),
            (12, 0),
            (16, 0x20000000),
            (20, record.APP_BASE + 8),
            (24, 0),
            (28, 0),
        ):
            changed = bytearray(encoded)
            changed[offset : offset + 4] = struct.pack("<I", value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                record.decode(changed)

    def test_payload_must_match_the_record(self):
        image = payload()
        encoded = record.encode(image)
        for changed in (image + b"x", image[:-1], image[:9] + b"\xfe" + image[10:]):
            with self.subTest(length=len(changed)):
                with self.assertRaises(ValueError):
                    record.verify(changed, encoded)

    def test_invalid_vectors_and_oversize_payloads_are_rejected(self):
        for image in (
            b"",
            b"\x00" * 8,
            payload(msp=0x20010008),
            payload(reset=record.APP_BASE + 8),
            payload(reset=record.APP_BASE + 40),
            payload(size=record.APP_END - record.APP_BASE + 1),
        ):
            with (
                self.subTest(length=len(image), msp=image[:4].hex()),
                self.assertRaises(ValueError),
            ):
                record.encode(image)

    def test_decode_rejects_truncated_records(self):
        with self.assertRaisesRegex(ValueError, "truncated"):
            record.decode(b"\x00" * 31)


if __name__ == "__main__":
    unittest.main()
