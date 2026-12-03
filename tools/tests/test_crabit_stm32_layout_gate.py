from dataclasses import replace
import hashlib
import unittest

from tools import crabit_stm32_layout_gate as gate


class LayoutGateTests(unittest.TestCase):
    def setUp(self):
        self.device = gate.Device("synthetic-watch", "STM32L432", "rom-epoch-1")
        start, end = gate.READ_RANGES[0]
        self.resident = gate.Read(self.device, start, b"R" * (end - start))
        self.pin = gate.Enrollment(
            self.device.serial,
            self.device.chip_id,
            gate.Layout.A7,
            self.sha(self.resident.data),
            "",
        )
        self.identity = gate.Read(self.device, gate.IDENTITY, gate._a7_identity_page(self.pin))
        self.pin = replace(self.pin, identity_sha256=self.sha(self.identity.data))
        self.reads = (self.resident, self.identity)
        self.commit = (gate.COMMIT, gate.APP)

    @staticmethod
    def sha(data):
        return hashlib.sha256(data).hexdigest()

    def steps(self, program_end, erase_end):
        return (
            gate.Step("invalidate", self.commit, self.commit),
            gate.Step("app", (gate.APP, erase_end), (gate.APP, program_end)),
            gate.Step("commit", self.commit, self.commit),
        )

    def legacy(self):
        identity = replace(self.identity, data=b"\xff" * gate.PAGE)
        pin = replace(self.pin, layout=gate.Layout.V1, identity_sha256=self.sha(identity.data))
        return pin, (self.resident, identity)

    def test_both_real_artifact_geometries_with_simulated_rom(self):
        for size, end, erase in (
            (213944, 0x08038BB8, 0x08039000),
            (204240, 0x080365D0, 0x08036800),
        ):
            with self.subTest(size=size):
                gate.admit(
                    self.pin, self.device, self.reads, gate.Layout.A7, size, self.steps(end, erase)
                )

    def test_v1_plan_refused_on_a7_even_if_it_fits(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            gate.admit(
                self.pin,
                self.device,
                self.reads,
                gate.Layout.V1,
                8,
                self.steps(gate.APP + 8, gate.APP + gate.PAGE),
            )

    def test_legacy_even_when_proven_cannot_touch_page117_or_later(self):
        pin, reads = self.legacy()
        steps = self.steps(gate.IDENTITY, gate.IDENTITY)
        gate.admit(pin, self.device, reads, gate.Layout.V1, gate.APP_CAPACITY - 1, steps)
        for size in (gate.APP_CAPACITY + 1, gate.APP_CAPACITY + gate.PAGE + 1, 227328):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "guarded partition"):
                gate.admit(pin, self.device, reads, gate.Layout.V1, size, steps)
        with self.assertRaisesRegex(ValueError, "does not match"):
            gate.admit(pin, self.device, reads, gate.Layout.A7, gate.APP_CAPACITY, steps)

    def test_rejects_unknown_or_unavailable_enrollment_and_page(self):
        for pin, reads in (
            (None, self.reads),
            (self.pin, ()),
            (self.pin, (self.resident,)),
            (self.pin, (self.resident, replace(self.identity, data=b"\xff" * gate.PAGE))),
            (self.pin, (self.resident, replace(self.identity, data=b""))),
            (replace(self.pin, identity_sha256="invalid"), self.reads),
        ):
            with self.subTest(pin=pin, lengths=[len(r.data) for r in reads]):
                with self.assertRaisesRegex(ValueError, "unknown installed layout"):
                    gate.identify(pin, self.device, reads)

    def test_refuses_changed_or_mixed_device_and_stale_session(self):
        for device in (
            replace(self.device, serial="other"),
            replace(self.device, chip_id="other"),
            replace(self.device, session="rom-epoch-2"),
            replace(self.device, mode="cdc"),
        ):
            with (
                self.subTest(device=device),
                self.assertRaisesRegex(ValueError, "unknown installed"),
            ):
                gate.identify(self.pin, device, self.reads)
        with self.assertRaisesRegex(ValueError, "unknown installed"):
            gate.identify(
                self.pin,
                self.device,
                (
                    self.resident,
                    replace(self.identity, device=replace(self.device, session="stale")),
                ),
            )

    def test_refuses_wrong_read_range_and_resident(self):
        for reads in (
            self.reads[::-1],
            (self.resident, replace(self.identity, address=gate.IDENTITY + gate.PAGE)),
            (replace(self.resident, data=b"Z" * len(self.resident.data)), self.identity),
        ):
            with self.assertRaisesRegex(ValueError, "unknown installed"):
                gate.identify(self.pin, self.device, reads)

    def test_a7_identity_validation_independent_of_external_hash(self):
        for data in (
            bytes(gate.PAGE),
            b"\xff" * gate.PAGE,
            self.identity.data[:-1] + b"\x00",
            gate._a7_identity_page(replace(self.pin, serial="other")),
            gate._a7_identity_page(replace(self.pin, resident_sha256="0" * 64)),
        ):
            matching_pin = replace(self.pin, identity_sha256=self.sha(data))
            with self.assertRaisesRegex(ValueError, "invalid A7 identity"):
                gate.identify(
                    matching_pin, self.device, (self.resident, replace(self.identity, data=data))
                )
        with self.assertRaisesRegex(ValueError, "contradicts"):
            gate.identify(replace(self.pin, layout=gate.Layout.V1), self.device, self.reads)

    def test_backend_expansion_partial_and_reordered_steps(self):
        first, app, final = self.steps(gate.IDENTITY, gate.IDENTITY)
        for steps in (
            (first, app),
            (app, first, final),
            (first, app, app, final),
            (first, app, replace(final, erase=(gate.BASE, gate.APP))),
            (first, replace(app, erase=(gate.APP, gate.IDENTITY + gate.PAGE)), final),
            (first, replace(app, program=(gate.APP, gate.IDENTITY + 8)), final),
        ):
            with self.assertRaisesRegex(ValueError, "effective write operations"):
                gate.admit(
                    self.pin, self.device, self.reads, gate.Layout.A7, gate.APP_CAPACITY, steps
                )


if __name__ == "__main__":
    unittest.main()
