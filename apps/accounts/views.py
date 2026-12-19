from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.audit.service import audit

from .models import User
from .roles import Perm
from .serializers import LoginResponseSerializer, LoginSerializer, UserSerializer


class LoginView(TokenObtainPairView):
    """Sign in. Every attempt is audited; the password is never logged."""

    serializer_class = LoginSerializer
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    @extend_schema(responses={200: LoginResponseSerializer}, auth=[])
    def post(self, request, *args, **kwargs):
        email = str(request.data.get("email", ""))[:254].lower()
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except Exception:
            audit("LOGIN_FAILED", actor_label=email or "unknown", outcome="FAILED", target_type="user", target_id=email)
            raise
        user: User = serializer.user
        audit("LOGIN", actor=user, target_type="user", target_id=str(user.pk))
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class RefreshView(TokenRefreshView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    @extend_schema(auth=[])
    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except TokenError:
            return Response({"detail": "Your session ended. Sign in again.", "code": "token_not_valid"}, status=401)


class MeView(APIView):
    required_permissions = {"GET": Perm.VIEW}

    @extend_schema(responses=UserSerializer)
    def get(self, request):
        return Response(UserSerializer(request.user).data)


class LogoutView(APIView):
    """Records the sign-out. Tokens are short-lived; the console drops them."""

    required_permissions = {"POST": Perm.VIEW}

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        audit("LOGOUT", actor=request.user, target_type="user", target_id=str(request.user.pk))
        return Response(status=status.HTTP_204_NO_CONTENT)
