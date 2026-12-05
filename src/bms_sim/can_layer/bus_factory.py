"""Creates python-can bus objects from configuration.

Design intent (hardware abstraction): every node and every test gets its bus from
here, so moving from the virtual bus (SIL) to a real adapter or HIL rig is a config
change, not a code change.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import can
import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "config" / "can_config.yaml"


@dataclass(frozen=True)
class CanConfig:
    interface: str = "virtual"
    channel: str = "bms_vbus"
    bitrate: int = 500_000
    receive_own_messages: bool = False


def load_can_config(path: Path | str = DEFAULT_CONFIG) -> CanConfig:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return CanConfig(**data)


def create_bus(config: CanConfig | None = None, can_filters: list[dict] | None = None) -> can.BusABC:
    """Open one node's connection to the bus.

    can_filters example: [{"can_id": 0x100, "can_mask": 0x7FF}]
    A frame is accepted when (frame_id & can_mask) == (can_id & can_mask).
    """
    config = config or load_can_config()
    return can.Bus(
        interface=config.interface,
        channel=config.channel,
        bitrate=config.bitrate,
        receive_own_messages=config.receive_own_messages,
        can_filters=can_filters,
    )
