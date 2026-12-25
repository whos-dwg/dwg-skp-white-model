"""Resolve the rules and time of a bound sync observation."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache

from dwg_semantic.core.live_plan_contract import LiveRepairError
from dwg_semantic.recognition.rules import default_rules_path


def _fail(message):raise LiveRepairError(message)


class SourceGeometrySyncError(LiveRepairError):
    def __init__(self, message, source_entity_ids):
        super().__init__(message)
        self.source_entity_ids = source_entity_ids


def _state_time(state):
    try:return datetime.fromisoformat(state.get('observed_at_utc','1970-01-01T00:00:00+00:00').replace('Z','+00:00')).astimezone(timezone.utc)
    except (ValueError,TypeError):_fail('構件來源修訂基線時間無效。')


@lru_cache(maxsize=1)
def _rules():
    return json.loads(default_rules_path().read_text(encoding='utf-8'))
