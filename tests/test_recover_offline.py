from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tools.recover_offline import recover


def test_recovery_requires_unique_disconnected_idle_top_pet():
    ports = [SimpleNamespace(device="COM5", vid=0x303A, pid=0x1001)]
    offline = dict(build="input-fix-20261024a", host=0, rssi=0, uplink_queue=0, presses=1, releases=1)
    connect = MagicMock()
    assert not recover(ports * 2, connect)
    connect.assert_not_called()
    writes = []

    class Board:
        @property
        def rts(self):
            return False

        @rts.setter
        def rts(self, value):
            writes.append(value)

    connect.return_value.__enter__.return_value = Board()
    for change in [dict(host=1), dict(rssi="-36"), dict(build="other"), dict(presses=2), dict(uplink_queue=1)]:
        samples = iter([offline, {**offline, **change}])
        assert not recover(ports, connect, lambda _: (next(samples), [], ""))
    assert writes == []
    with patch("tools.recover_offline.time.sleep"):
        assert recover(ports, connect, lambda _: (offline, [], ""))
    assert writes == [True, False]
