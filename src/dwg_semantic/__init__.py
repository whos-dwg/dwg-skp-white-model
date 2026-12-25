"""Reusable semantic classification rules for normalized DWG extraction JSON."""

from dwg_semantic.recognition.classifier import classify_document
from dwg_semantic.recognition.rules import default_rules_path, load_rules

__all__ = ["classify_document", "default_rules_path", "load_rules"]
