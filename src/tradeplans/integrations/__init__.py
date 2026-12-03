"""External notification providers."""
from .provider import EmailDeliveryError, Message, Provider, send_email
from .gmail import Gmail, gmail_provider
