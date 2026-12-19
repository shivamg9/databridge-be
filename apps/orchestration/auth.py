"""Service-token authentication for the internal API. Used only by databridge-jobs.

The token is compared in constant time and never logged. User JWTs are not accepted here, and the
service token is not accepted on the public API (it is not a user).
"""

import hmac
from dataclasses import dataclass

from django.conf import settings
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission


@dataclass(frozen=True)
class ServicePrincipal:
    name: str
    role: str = "SERVICE"
    origin: str = "jobs"
    is_authenticated: bool = True


class ServiceTokenAuthentication(BaseAuthentication):
    keyword = b"bearer"

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts:
            return None
        if parts[0].lower() != self.keyword or len(parts) != 2:
            raise AuthenticationFailed("Invalid service token header.")
        expected = settings.INTERNAL_SERVICE_TOKEN.encode()
        if not hmac.compare_digest(parts[1], expected):
            raise AuthenticationFailed("Invalid service token.")
        return ServicePrincipal(name=settings.INTERNAL_SERVICE_NAME), None

    def authenticate_header(self, request):
        return 'Bearer realm="internal"'


class IsService(BasePermission):
    message = "This endpoint is for the jobs engine only."

    def has_permission(self, request, view) -> bool:
        return isinstance(request.user, ServicePrincipal)
