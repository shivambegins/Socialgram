"""Brevo's transactional HTTPS API for Django email, including password resets."""
from anymail.backends.brevo import EmailBackend
from anymail.exceptions import AnymailError
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from requests import RequestException


class DeliveryError(Exception):
    """Safe to log. Never include the message, recipient or API response body."""


class BrevoBackend(EmailBackend):
    def send_messages(self, email_messages):
        if not self.api_key:
            raise DeliveryError('BREVO_API_KEY is missing')
        try:
            validate_email(settings.BREVO_SENDER_EMAIL)
        except ValidationError:
            raise DeliveryError('BREVO_SENDER_EMAIL is missing or invalid') from None

        try:
            return super().send_messages(email_messages)
        except (AnymailError, RequestException) as exc:
            status = getattr(exc, 'status_code', None) or getattr(
                getattr(exc, 'response', None), 'status_code', None
            )
            reason = f'HTTP {status}' if isinstance(status, int) else 'transport or response error'
            raise DeliveryError(f'Brevo {reason}') from None
