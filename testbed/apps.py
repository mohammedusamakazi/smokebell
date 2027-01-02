"""Which app this test environment runs. Set SMOKEBELL_APP to change it."""

from __future__ import annotations

import os

from testbed.clinic import Clinic
from testbed.office import Office
from testbed.world import World

WORLDS: dict[str, type[World]] = {"docchase": Office, "claimmend": Clinic}


def world() -> type[World]:
    return WORLDS[os.environ.get("SMOKEBELL_APP", "docchase")]
