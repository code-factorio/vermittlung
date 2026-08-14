"""Source adapters. The only source-specific code in the system."""

from vermittlung.adapters.ci import CIAdapter
from vermittlung.adapters.github import GitHubAdapter
from vermittlung.adapters.jira import JiraAdapter
from vermittlung.adapters.linear import LinearAdapter
from vermittlung.adapters.protocol import Adapter
from vermittlung.models import IncomingObservation

__all__ = [
    "Adapter",
    "CIAdapter",
    "GitHubAdapter",
    "IncomingObservation",
    "JiraAdapter",
    "LinearAdapter",
]
