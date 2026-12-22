"""Compatibility entry point for the board_purpose.py v0.1 prototype.

The classifier now lives in pcb_place.purpose with its rules in
purpose_rules.json; this module keeps `from board_purpose import classify`
working for the prototype's tests. Use run_purpose.py for the full command.
"""
from pcb_place.purpose import classify

__all__ = ["classify"]
