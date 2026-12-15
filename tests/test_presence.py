import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tekmar_tn4 import (
    DevicePresence,
    PresenceChange,
    PresenceEvent,
    PresenceSnapshot,
    PresenceStats,
    Tn4Path,
)

from tekmar_tn4_dashboard.frame_log import FrameLog
from tekmar_tn4_dashboard.presence import PresenceView


class PresenceTests(unittest.IsolatedAsyncioTestCase):
    def test_alias_rx_and_snapshot_replace_without_creating_peers(self) -> None:
        view = PresenceView()
        item = DevicePresence(Tn4Path(1, 2, 3), frozenset((1, 2)), 4)
        stats = PresenceStats(124, 1, 1, 14, 0, 0, 0, True)
        view.prior = {"2:02:03": 100.0}
        view.apply(PresenceSnapshot(stats, (item,)), 200.0)
        self.assertEqual(len(view.records()), 1)
        self.assertEqual(view.records()[0]["prior_address_at"], 100.0)
        self.assertEqual(view.records()[0]["last_heard_at"], 190.0)
        view.heard("2:02:03", 201.0)
        self.assertEqual(view.records()[0]["last_heard_at"], 201.0)
        view.apply(PresenceEvent(PresenceChange.RETURNED, 2, 4, item), 601.0)
        self.assertEqual(view.records()[0]["change"], "returned")
        view.apply(PresenceSnapshot(stats, ()), 602.0)
        self.assertEqual(view.records(), [])
        self.assertTrue(view.prior)

    async def test_archive_history_excludes_targets_preexisting_echo_and_current_run(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.sqlite"
            async with FrameLog(path) as log:
                for seq, (direction, echo, key) in enumerate(
                    (
                        ("rx", False, "1:02:03"),
                        ("tx", False, "1:02:04"),
                        ("rx", True, "1:02:05"),
                        ("rx_invalid", False, "1:02:06"),
                        ("rx", False, "1:02:03"),
                        ("rx", False, "1:02:04"),
                    ),
                    1,
                ):
                    log.offer(
                        {
                            "layer": "tn4",
                            "direction": direction,
                            "at": 0.5 if seq == 5 else float(seq),
                            "seq": seq,
                            "port": 1,
                            "endpoints": {"from": [key]},
                            "wire_hex": "ca0506018f0100009e35",
                            "local_echo": echo,
                        },
                        4,
                        local_alerts=False,
                    )
                self.assertEqual(await log.previous_sources(), {})
            async with FrameLog(path, read_only=True) as replay:
                self.assertEqual(
                    await replay.previous_sources(), {"1:02:03": 0.5, "1:02:04": 6.0}
                )
