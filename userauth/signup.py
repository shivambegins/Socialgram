import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .mail import DeliveryError
from .models import PendingSignup, Profile

CODE_TTL = timedelta(minutes=10)
SIGNUP_TTL = timedelta(hours=1)
MAX_ATTEMPTS = 5
RESEND_SECONDS = 60
SIGNUP_SESSION_KEY = 'pending_signup'
logger = logging.getLogger(__name__)


class SignupError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _valid_signup(username, email, password):
    if not all(isinstance(value, str) for value in (username, email, password)):
        raise SignupError('Enter a username, email address, and password.')
    username, email = username.strip(), email.strip().lower()
    try:
        User._meta.get_field('username').clean(username, None)
        validate_email(email)
    except ValidationError:
        raise SignupError('Enter a valid username and email address.') from None
    if not 3 <= len(username) <= 100 or not 6 <= len(password) <= 128 or len(email) > 254:
        raise SignupError('Use 3 to 100 characters for the username and 6 to 128 for the password.')
    if User.objects.filter(username=username).exists():
        raise SignupError('This username is already in use.')
    return username, email


def _email_code(email, remote_ip):
    # Apply limits across form and API requests, including failed mail attempts.
    ip_key = 'signup:ip:' + salted_hmac('signup-ip', remote_ip or 'unknown').hexdigest()
    if not cache.add(ip_key, 1, 600):
        try:
            if cache.incr(ip_key) > 12:
                raise SignupError('Too many signup requests. Try again in a few minutes.', 429)
        except ValueError:
            cache.add(ip_key, 1, 600)
    email_key = 'signup:email:' + salted_hmac('signup-email', email).hexdigest()
    if not cache.add(email_key, 1, RESEND_SECONDS):
        raise SignupError('Wait one minute before requesting another code.', 429)
    code = f'{secrets.randbelow(1_000_000):06d}'
    try:
        sent = send_mail(
            'Verify your Socialgram email',
            f'Your Socialgram verification code is {code}. It expires in 10 minutes.\n\n'
            'If you did not request an account, you can ignore this email.',
            settings.DEFAULT_FROM_EMAIL,
            [email],
        )
        if sent != 1:
            raise DeliveryError('provider returned no accepted messages')
    except DeliveryError as exc:
        logger.warning('Signup verification email failed: %s', exc)
        raise SignupError('We could not send the code. Wait one minute and try again.', 503) from None
    return make_password(code)


def begin_signup(username, email, password, remote_ip):
    username, email = _valid_signup(username, email, password)
    code_hash = _email_code(email, remote_ip)
    now = timezone.now()
    PendingSignup.objects.filter(expires_at__lte=now).delete()
    return PendingSignup.objects.create(
        username=username, email=email, password_hash=make_password(password),
        code_hash=code_hash, code_expires_at=now + CODE_TTL, expires_at=now + SIGNUP_TTL,
    )


def signup_ticket(pending):
    # Sign the random ID and bind the ticket to the current signing key.
    return signing.dumps(str(pending.pk), salt='socialgram.signup')


def pending_signup(ticket):
    if isinstance(ticket, str) and len(ticket) <= 256:
        try:
            key = signing.loads(ticket, salt='socialgram.signup', max_age=SIGNUP_TTL)
            pending = PendingSignup.objects.filter(pk=key, expires_at__gt=timezone.now()).first()
            if pending:
                return pending
        except (signing.BadSignature, ValidationError):
            pass
    raise SignupError('This signup session expired. Start signup again.', 410)


def resend_signup(ticket, remote_ip):
    pending = pending_signup(ticket)
    code_hash = _email_code(pending.email, remote_ip)
    now = timezone.now()
    if not PendingSignup.objects.filter(pk=pending.pk, expires_at__gt=now).update(
        code_hash=code_hash, code_expires_at=now + CODE_TTL, attempts=0,
    ):
        raise SignupError('This signup session expired. Start signup again.', 410)


def finish_signup(ticket, code):
    pending = pending_signup(ticket)
    if pending.code_expires_at <= timezone.now() or pending.attempts >= MAX_ATTEMPTS:
        raise SignupError('Request a new code to continue.')
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdecimal():
        raise SignupError('Enter the six-digit code from your email.')

    current = PendingSignup.objects.filter(
        pk=pending.pk, code_hash=pending.code_hash, attempts__lt=MAX_ATTEMPTS,
        expires_at__gt=timezone.now(), code_expires_at__gt=timezone.now(),
    )
    if not check_password(code, pending.code_hash):
        current.update(attempts=F('attempts') + 1)
        raise SignupError('That code does not match. Try again or request a new code.')

    try:
        with transaction.atomic():
            # Consume the challenge before creating the account, atomically with both writes.
            if not current.delete()[0]:
                raise SignupError('This code is no longer active. Request a new code.')
            user = User.objects.create(username=pending.username, email=pending.email,
                                       password=pending.password_hash)
            Profile.objects.create(user=user, id_user=user.pk)
    except IntegrityError:
        raise SignupError('This username is already in use. Start signup again.') from None
    return user
