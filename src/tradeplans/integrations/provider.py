"""Notification provider contracts and email submission helper."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from tradeplans import conf


class EmailDeliveryError(RuntimeError):
    """An email could not be submitted, or its submission outcome is unknown."""


@dataclass(frozen=True)
class Message:
    subject: str
    body: str


class Provider(ABC):
    """Implementations submit one plain-text message or raise EmailDeliveryError."""

    @abstractmethod
    def send(self, message: Message) -> None:
        """Submit a message through the concrete transport."""


def send_email(subject: str, body: str, provider: Provider | None = None) -> None:
    """Submit a plain-text event email. The caller owns retry and audit policy."""
    if not isinstance(subject, str) or not subject.strip() or "\r" in subject or "\n" in subject:
        raise EmailDeliveryError("Email subject must be a nonempty single line")
    if not isinstance(body, str):
        raise EmailDeliveryError("Email body must be text")
    prefix = conf.EMAIL_SUBJECT_PREFIX
    if not subject.startswith(prefix):
        subject = f"{prefix} {subject}"
    if provider is None:
        from .gmail import gmail_provider
        provider = gmail_provider()
    provider.send(Message(subject, body))


# Preserve legacy imports without importing the concrete transport eagerly.
def __getattr__(name: str):
    if name in ("Gmail", "gmail_provider"):
        from . import gmail
        return getattr(gmail, name)
    raise AttributeError(name)
