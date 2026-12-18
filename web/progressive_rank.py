"""Compatibility imports for older local previews."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.pipeline.progressive_rank import EPS, rank_at, spans, split_line
