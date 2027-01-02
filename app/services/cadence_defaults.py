"""Shared follow-up defaults for dispatch and the unconfigured rules page."""
from dataclasses import asdict, dataclass

CADENCE_SETTING_KEY = "followup_dual_counter_v1"
CONTACT_STEP_HOURS = 24
COMPANY_SWITCH_MIN_HOURS = 48
DEFAULT_PRIORITIES = ("A", "B", "C")


@dataclass(frozen=True)
class FollowUpCadence:
    enabled: bool = False
    contact_step_hours: int = CONTACT_STEP_HOURS
    company_switch_min_hours: int = COMPANY_SWITCH_MIN_HOURS
    template_id: int | None = None
    priorities: tuple[str, ...] = DEFAULT_PRIORITIES

    def as_dict(self) -> dict:
        return asdict(self)
