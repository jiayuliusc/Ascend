"""Pathwise LinkedIn module: find USC alumni in a dream role and extract their career history."""
from .client import BudgetExceeded, MockSocialFetchClient, SocialFetchClient, SocialFetchError, make_client
from .config import Config, ConfigError, provider_status
from .errors import RetrievalError
from .pipeline import SearchOptions, estimate_credits, find_usc_alumni, preflight, raise_for_status

__all__ = ["find_usc_alumni", "SearchOptions", "estimate_credits", "preflight", "provider_status", "raise_for_status",
           "make_client", "Config", "ConfigError", "RetrievalError", "SocialFetchClient", "MockSocialFetchClient",
           "SocialFetchError", "BudgetExceeded"]
