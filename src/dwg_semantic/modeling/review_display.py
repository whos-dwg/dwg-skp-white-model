"""Read review display configuration."""
from __future__ import annotations

from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import _read


DISPLAY_FILE = 'review-display.json'


def read_display(path):
    value = _read(Path(path))
    if (not isinstance(value, dict) or value.get('schema') != 'dwg-review-display-v1'
        or set(value) - {'schema', 'title', 'caption'}
        or any(not isinstance(value[key], str) or not value[key].strip()
               for key in ('title', 'caption') if key in value)):
        raise WorkflowError('預覽設定只接受 dwg-review-display-v1 的 title／caption 文字；結構化物理證據需完整 review。')
    return value
