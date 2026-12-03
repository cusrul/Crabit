import unittest

from tools import crabit_debug, crabit_sdk_verify


class ProofTest(unittest.TestCase):
    nonce = b"12345678"
    build = "a" * 32
    stages = (
        f"step=arm result=ok app=timer build={build} pages=1",
        "step=enter result=ok pages=2 launch=TIMER",
        "step=input result=ok action=ok pages=2",
        "step=update result=ok samples=4 changes=3 first=11111111 last=22222222",
        "step=exit result=ok pages=1",
        "step=root result=ok pages=1 digest=33333333 match=0",
        f"step=done result=ok app=timer build={build} elapsed=1700",
    )

    def parse(self, stages, nonce=None, *, dashboard=False):
        prefix = b"CRABIT:SDK:PROOF " + (nonce or self.nonce) + b" "

        class Connection:
            pending = bytearray(b"".join(prefix + line.encode() + b"\n" for line in stages))

            @property
            def in_waiting(self):
                return len(self.pending)

            def read(self, size):
                data = self.pending[:size]
                del self.pending[:size]
                return data

        return crabit_sdk_verify.read_proof(
            crabit_debug.Reader(Connection()), self.nonce, "timer", self.build, dashboard=dashboard
        )

    def test_complete_ordered_proof(self):
        proof = self.parse(self.stages)
        self.assertEqual(len(proof), 7)
        self.assertEqual(proof[-1]["build"], self.build)
        self.assertEqual(proof[-2]["match"], "0")
        self.assertIsNone(crabit_sdk_verify.memory_samples(proof))

    def test_paired_memory_samples(self):
        before = " ui_free=7000 ui_largest=6800 rtos_free=5000 rtos_min=4800 stack_min=900"
        after = " ui_free=7000 ui_largest=6800 rtos_free=5000 rtos_min=4700 stack_min=850"
        stages = list(self.stages)
        stages[0] += before
        stages[-2] += after
        samples = crabit_sdk_verify.memory_samples(self.parse(stages))
        self.assertEqual(samples["before"]["stack_min"], 900)
        self.assertEqual(samples["after"]["rtos_min"], 4700)
        self.assertNotIn("ui_session_min", samples)

        stages[-2] += " ui_min=6000"
        samples = crabit_sdk_verify.memory_samples(self.parse(stages))
        self.assertEqual(samples["ui_session_min"], 6000)

        for invalid in (
            "",
            after.replace(" ui_free=7000", ""),
            after.replace("stack_min=850", "stack_min=901"),
            after.replace("rtos_min=4700", "rtos_min=4801"),
            after.replace("rtos_free=5000", "rtos_free=4600"),
            after.replace("ui_largest=6800", "ui_largest=7001"),
            after.replace("ui_free=7000", "ui_free=4294967296"),
            after + " ui_min=7001",
            after + " ui_min=-1",
            " ui_min=6000",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                stages[-2] = self.stages[-2] + invalid
                self.parse(stages)
        stages[0] += " ui_min=6000"
        stages[-2] = self.stages[-2] + after + " ui_min=6000"
        with self.assertRaisesRegex(ValueError, "failed at arm"):
            self.parse(stages)

    def test_proof_rejects_wrong_build_wrong_order_and_static_output(self):
        for index, replacement in (
            (0, self.stages[0].replace(self.build, "b" * 32)),
            (1, self.stages[2]),
            (3, self.stages[3].replace("changes=3", "changes=0")),
            (4, self.stages[4] + " pages=2"),
            (6, self.stages[6].replace("result=ok", "result=fail")),
        ):
            with self.subTest(step=index), self.assertRaises(ValueError):
                stages = list(self.stages)
                stages[index] = replacement
                self.parse(stages)

    def dashboard_stages(self):
        return [
            self.stages[0],
            "step=enter result=ok pages=2 launch=DASHBOARD",
            "step=frame result=ok digest=12345678",
            "step=accel result=ok status=2 age=50 seq=2 at=100 x=-25 y=0 z=9807",
            "step=pressure result=ok status=2 age=100 seq=3 at=50 pa=101240",
            "step=temperature result=ok status=2 age=100 seq=3 at=50 mc=25750",
            *self.stages[4:],
        ]

    def test_early_cleanup_exposes_same_session_reason_but_still_fails(self):
        stages = self.dashboard_stages()
        early_exit = stages[:2] + stages[-3:-1]
        terminal = f"step=done result=fail app=timer build={self.build} elapsed=6100 reason=timeout"
        with self.assertRaisesRegex(ValueError, "failed at frame: .*firmware reason=timeout"):
            self.parse(early_exit + [terminal], dashboard=True)
        for invalid in (
            terminal.replace(self.build, "b" * 32),
            terminal.replace("result=fail", "result=ok"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError) as error:
                self.parse(early_exit + [invalid], dashboard=True)
            self.assertNotIn("firmware reason", str(error.exception))

    def test_dashboard_units_and_unavailable_values(self):
        stages = self.dashboard_stages()
        samples = crabit_sdk_verify.dashboard_samples(self.parse(stages, dashboard=True))
        self.assertEqual(samples["accel"]["x_m_s2"], -0.025)
        self.assertEqual(samples["pressure"]["pressure_pa"], 101240)
        self.assertEqual(samples["temperature"]["temp_c"], 25.75)
        stages[5] = "step=temperature result=ok status=1 age=0 seq=0 at=0 mc=na"
        samples = crabit_sdk_verify.dashboard_samples(self.parse(stages, dashboard=True))
        self.assertEqual(samples["temperature"]["status"], "no_sample")
        self.assertIsNone(samples["temperature"]["temp_c"])
        self.assertIsNone(samples["temperature"]["age_ms"])

    def test_dashboard_fails_closed_on_bad_metadata_or_mode(self):
        with self.assertRaises(ValueError):
            self.parse(self.stages, dashboard=True)
        for change in ("age=1501 seq=2", "age=50 seq=0", "age=50 seq=4294967296"):
            stages = self.dashboard_stages()
            stages[3] = stages[3].replace("age=50 seq=2", change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                crabit_sdk_verify.dashboard_samples(self.parse(stages, dashboard=True))
