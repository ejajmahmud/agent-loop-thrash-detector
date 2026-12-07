"""Agent Loop Thrash Detector for coding-agent execution harnesses."""
from .core import (
    AgentLoopThrashDetector,
    AgentStepRecord,
    ThrashEvent,
    ThrashReport,
    normalize_error_signature,
)

__version__ = "0.1.0"
__all__ = [
    "AgentLoopThrashDetector",
    "AgentStepRecord",
    "ThrashEvent",
    "ThrashReport",
    "normalize_error_signature",
]
