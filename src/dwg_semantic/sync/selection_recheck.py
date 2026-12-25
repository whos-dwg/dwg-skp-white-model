"""Recheck a CAD selection against the bound plan."""
from __future__ import annotations

from datetime import datetime

from dwg_semantic.geometry.openings.selection_openings import _selection_errors
from dwg_semantic.intake.cad_selection import (
    _error,
    require_fresh_selection,
    selection_geometry_signature,
)
from dwg_semantic.sync.live_cad_geometry import live_regions


def validate_current_selection(plan,current_selection):
    observation=plan.get('source',{}).get('sync_selection')
    if observation is not None:
        if current_selection is None:raise _error('套用同步計畫前，必須重新讀取目前 CAD 選取。')
        require_fresh_selection(current_selection)
        _selection_errors(current_selection,{'intake':plan['source']['manifest']})
        try:
            original_time=datetime.fromisoformat(observation['selection_snapshot']['observed_at_utc'].replace('Z','+00:00'))
            current_time=datetime.fromisoformat(current_selection['observed_at_utc'].replace('Z','+00:00'))
            if original_time.tzinfo is None or current_time<=original_time:
                raise ValueError('not a later observation')
        except (KeyError,TypeError,ValueError,AttributeError):
            raise _error('套用同步計畫必須使用規劃後重新讀取的 CAD 選取，不能重用原快照。')
        if selection_geometry_signature(current_selection)!=observation.get('geometry_signature'):
            raise _error('CAD 完整選取在規劃後已改變；請重新規劃。')
    revision=plan.get('source',{}).get('live_cad_revision')
    if revision is None:return
    if current_selection is None:raise _error('套用 CAD 改後輪廓前，必須重新讀取目前 CAD 選取。')
    require_fresh_selection(current_selection)
    manifest=plan['source']['manifest']
    if revision.get('kind')=='wall_system':
        from dwg_semantic.sync.live_wall_system import prepare_wall_system
        current=prepare_wall_system({'intake':manifest},current_selection,revision['scope'])['revision']
        if current['geometry_signature']!=revision['geometry_signature'] or current['footprint']!=revision['footprint']:
            raise _error('CAD 牆系／門洞／參考選取在規劃後已改變；請重新規劃。')
        return
    current=live_regions({'intake':manifest},current_selection)[0]['live_cad_revision']
    if (current['geometry_signature']!=revision['geometry_signature'] or
        current['source_entity_id']!=revision['source_entity_id'] or
        current['footprint']!=revision['footprint']):
        raise _error('CAD 輪廓／圖層／選取在規劃後已改變；請重新規劃。')
