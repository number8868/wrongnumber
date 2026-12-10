"""wrongnumber: find SQL that runs fine and returns the wrong number."""

from .engine import RULES, check
from .feedback import feedback
from .findings import Finding, Report
from .schema import Schema

__all__ = ["RULES", "Finding", "Report", "Schema", "check", "feedback"]
__version__ = "0.1.0"
