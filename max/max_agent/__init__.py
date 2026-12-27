"""Standalone Max Master Agent package (Aarav Malik · Aurotrone)."""

from max_agent.agent import MaxAgent
from max_agent.boundaries import check_hard_boundaries, check_prompt_edit_risk, classify_risk
from max_agent.providers import DynamicProviderManager
from max_agent.self_model import SelfInspector

__all__ = [
    "MaxAgent",
    "SelfInspector",
    "DynamicProviderManager",
    "check_hard_boundaries",
    "check_prompt_edit_risk",
    "classify_risk",
]
