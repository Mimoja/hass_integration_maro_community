"""Exceptions of the MARO REST API client."""

from __future__ import annotations


class MaroError(Exception):
    """Base error of the MARO REST API."""


class MaroConnectionError(MaroError):
    """The machine cannot be reached or answered unexpectedly."""


class MaroUnreachableError(MaroConnectionError):
    """The machine does not answer at all, e.g. because it is switched off."""


class MaroCertificateError(MaroError):
    """The machine's certificate is invalid or not the trusted one."""


class MaroAuthError(MaroError):
    """The API token was rejected."""


class MaroBusyError(MaroError):
    """The machine is busy and does not accept the request."""


class MaroNotFoundError(MaroError):
    """The requested resource, e.g. a profile, does not exist."""
