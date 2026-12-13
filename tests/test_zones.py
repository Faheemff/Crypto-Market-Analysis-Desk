"""Discount/premium range and UTC killzone boundaries."""
from datetime import datetime, timezone

from core.smc.structure import StructureSnapshot, SwingPoint, Trend
from core.smc.zones import in_killzone, range_position


def test_equilibrium_and_discount_premium() -> None:
    snapshot = StructureSnapshot(Trend.RANGING, (), (), SwingPoint(2, 3, 110, "high"), SwingPoint(1, 2, 90, "low"))
    assert range_position(99, snapshot).discount
    assert range_position(100, snapshot).fraction == 0.5
    assert not range_position(100, snapshot).discount and not range_position(100, snapshot).premium
    assert range_position(101, snapshot).premium


def test_killzones_are_utc_half_open_and_can_be_disabled() -> None:
    inside = int(datetime(2026, 12, 13, 7, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end = int(datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert in_killzone(inside, ["07:00-10:00"])
    assert not in_killzone(end, ["07:00-10:00"])
    assert in_killzone(end, [], enabled=False)
