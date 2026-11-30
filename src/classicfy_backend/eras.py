"""Shared Python indices for the three isEraColdStart array positions."""

from types import MappingProxyType
from typing import Mapping

from classicfy_backend.schemas.catalog import EraGroup

ERA_COLD_START_INDEX: Mapping[EraGroup, int] = MappingProxyType({
    "baroque": 0,
    "classical_transition": 1,
    "romantic_impressionist": 2,
})
