from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.roles import Perm

from .serializers import SettingChangeSerializer, SettingSerializer
from .service import UnknownSetting, all_settings, change_setting


class SettingListView(APIView):
    required_permissions = {"GET": Perm.VIEW}

    @extend_schema(responses=SettingSerializer(many=True))
    def get(self, request):
        return Response(SettingSerializer(all_settings(), many=True).data)


class SettingDetailView(APIView):
    required_permissions = {"GET": Perm.VIEW, "PATCH": Perm.SETTINGS_EDIT}

    def _find(self, key):
        for s in all_settings():
            if s["key"] == key:
                return s
        raise Http404

    @extend_schema(responses=SettingSerializer)
    def get(self, request, key: str):
        return Response(SettingSerializer(self._find(key)).data)

    @extend_schema(request=SettingChangeSerializer, responses=SettingSerializer)
    def patch(self, request, key: str):
        body = SettingChangeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            change_setting(key, body.validated_data["value"], user=request.user, reason=body.validated_data["reason"])
        except UnknownSetting as exc:
            raise Http404 from exc
        except ValueError as exc:
            raise ValidationError({"value": [str(exc)]}) from exc
        return Response(SettingSerializer(self._find(key)).data)
