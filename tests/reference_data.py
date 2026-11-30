"""Explicit historical data for regressions whose assertions quote patch 26.21.

Current-pack coverage and parity remain tested by test_runtime_data_pack and the
data builder; these exact historical numbers must not follow a mutable pointer.
"""
import json
from pathlib import Path
from tools.live.source_cards import SourceReader

ROOT=Path(__file__).resolve().parents[1]
PACK=ROOT/'data/runtime/runs/f4dd79eac0151f9f1874a7a7'

def historical_reader():
    return SourceReader(ROOT,runtime_directory=PACK)

def historical_items():
    return json.loads((PACK/'item-sets.json').read_text('utf8'))
