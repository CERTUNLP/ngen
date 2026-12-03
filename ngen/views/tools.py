import time
import random
import django_filters
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.urls import reverse
from django.views.generic import TemplateView
from PIL import Image
from rest_framework import filters, permissions, status, viewsets, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser
from constance import config
from celery.result import AsyncResult
from drf_spectacular.utils import extend_schema

from ngen import models, serializers
from ngen.filters import NgenSearchFilter
from ngen.utils import get_settings
from ngen.permissions import (
    CustomApiViewPermission,
    CustomMethodApiViewPermission,
    CustomModelPermissions,
)
from django.conf import settings
from ngen.tasks import whois_lookup, export_events_for_email_task, internal_address_info


class DisabledView(APIView):
    """View for disabled endpoints"""

    permission_classes = [CustomModelPermissions]

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        return response


class HealthView(APIView):
    """Liveness endpoint used by the frontend connection indicator"""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    schema = None

    def get(self, request):
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class ContentTypeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ContentType.objects.all()
    serializer_class = serializers.ContentTypeSerializer
    permission_classes = [CustomModelPermissions]


class AuditFilter(django_filters.FilterSet):
    content_type__model = django_filters.CharFilter(method="filter_by_model")
    object_id = django_filters.CharFilter()
    action = django_filters.ChoiceFilter(
        choices=[(0, "Create"), (1, "Update"), (2, "Delete")],
    )
    actor__username = django_filters.CharFilter(lookup_expr="icontains")
    timestamp_after = django_filters.DateTimeFilter(
        field_name="timestamp", lookup_expr="gte"
    )
    timestamp_before = django_filters.DateTimeFilter(
        field_name="timestamp", lookup_expr="lte"
    )

    class Meta:
        model = LogEntry
        fields = ["object_id", "action", "actor__username", "timestamp_after", "timestamp_before"]

    THROUGH_MODELS = {
        "event": {
            "todotask": ("event_id", "fk"),
            "evidence": ("content_type", "gfk"),
            "artifactrelation": ("content_type", "gfk"),
            "taggedobject": ("content_type", "gfk"),
        },
        "case": {
            "evidence": ("content_type", "gfk"),
            "artifactrelation": ("content_type", "gfk"),
            "taggedobject": ("content_type", "gfk"),
        },
    }

    def filter_by_model(self, queryset, name, value):
        from django.db.models import Q, Subquery

        q = Q(content_type__model=value)
        object_id = self.data.get("object_id")

        if object_id and value in self.THROUGH_MODELS:
            parent_ct = ContentType.objects.get(model=value)
            for through_model, (field, rel_type) in self.THROUGH_MODELS[value].items():
                ct = ContentType.objects.get(model=through_model)
                th_cls = ct.model_class()
                if rel_type == "fk":
                    sub = th_cls.objects.filter(
                        **{field: object_id}
                    ).values("pk")
                else:  # gfk
                    sub = th_cls.objects.filter(
                        content_type=parent_ct,
                        object_id=object_id,
                    ).values("pk")
                q |= Q(content_type=ct, object_id__in=Subquery(sub))

        return queryset.filter(q)


class AuditViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LogEntry.objects.select_related("content_type", "actor").all()
    serializer_class = serializers.AuditSerializer
    permission_classes = [CustomModelPermissions]
    filter_backends = [
        django_filters.rest_framework.DjangoFilterBackend,
        NgenSearchFilter,
        filters.OrderingFilter,
    ]
    filterset_class = AuditFilter
    search_fields = ["object_repr", "changes"]
    ordering_fields = ["timestamp", "action"]
    ordering = ["-timestamp"]


class ConstanceViewSet(viewsets.ModelViewSet):
    serializer_class = serializers.ConstanceSerializer
    permission_classes = [CustomMethodApiViewPermission]
    required_permissions = {
        "GET": ["constance.view_constance"],
        "HEAD": ["constance.view_constance"],
        "POST": ["constance.add_constance"],
        "PUT": ["constance.change_constance"],
        "PATCH": ["constance.change_constance"],
        "DELETE": ["constance.delete_constance"],
    }
    lookup_field = "key"
    lookup_value_regex = "[A-Za-z_][A-Za-z0-9_]*"

    def get_queryset(self):
        """GET - List all instances"""
        return get_settings()

    def create(self, request):
        """POST - Add new"""
        return Response(
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
            data={
                "message": "POST method is not allowed. Use PATCH or PUT method instead to /path/<key> endpoint."
            },
        )

    def retrieve(self, request, key=None):
        """GET - Show <key>"""
        result = next((item for item in get_settings() if item["key"] == key), None)
        if result is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND, data={"message": "Key not found."}
            )
        return Response(result)

    def partial_update(self, request, key=None):
        """PATCH - Update <key>"""
        data = request.data.copy()
        data["key"] = key
        items = get_settings()
        item = [item for item in items if item["key"] == key]
        if not item:
            return Response(
                status=status.HTTP_404_NOT_FOUND, data={"message": "Key not found."}
            )
        if not item[0]["editable"]:
            return Response(
                status=status.HTTP_405_METHOD_NOT_ALLOWED,
                data={"message": "Key is not editable."},
            )
        serializer = serializers.ConstanceSerializer(data=data)
        if serializer.is_valid():
            if key is None:
                return Response(
                    status=status.HTTP_400_BAD_REQUEST,
                    data={"message": "Key not provided."},
                )
            serializer.create(serializer.validated_data)
            return Response(status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def update(self, request, key=None):
        """PUT - Update <key>"""
        return self.partial_update(request, key)

    def destroy(self, request, key=None):
        """DETELE - Delete <key>"""
        return Response(
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
            data={"message": "DELETE method is not allowed."},
        )


class ExportEventsViewSet(viewsets.ViewSet):
    """
    Public viewset to export events in different formats. Runs a celery task to generate the export file.

    Required request data:
        - email (str): The email address to send the exported events to.
    """

    # TODO: change to configurable permissions via constance or disable the endpoint
    permission_classes = [permissions.AllowAny]
    # It sends an email without asking for credentials, so it cannot be free
    throttle_scope = "export"

    @extend_schema(
        request=serializers.ExportEventsSerializer,  # lo que Swagger mostrará como body
        responses={
            202: serializers.ExportEventsSerializer
        },  # lo que Swagger mostrará como respuesta
        description="Inicia la exportación de eventos y envía el archivo por correo electrónico.",
        summary="Exportar eventos por correo electrónico",
    )
    def create(self, request):
        email = request.data.get("email")
        if not email:
            return Response(
                {"message": "Email is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # add random delay to avoid email enumeration attacks
        time.sleep(random.randint(1000, 5000) / 1000)
        # check if email is valid
        contact = models.Contact.objects.filter(username=email).first()
        if contact:
            export_events_for_email_task.delay(email)
        return Response(
            {
                "message": "Task to export cases launched. The exported file will be sent to the provided email address once ready."
            },
            status=status.HTTP_202_ACCEPTED,
        )


class SettingsViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = serializers.ConstanceSerializer
    permission_classes = [permissions.AllowAny]
    pagination_class = None
    lookup_field = "key"
    lookup_value_regex = "[A-Za-z_][A-Za-z0-9_]*"
    valid_keys = [
        "NGEN_LANG",
        "NGEN_LANG_EXTERNAL",
        "PAGE_SIZE",
        "JWT_ACCESS_TOKEN_LIFETIME",
        "JWT_REFRESH_TOKEN_LIFETIME",
        "OIDC_ENABLED",
        "ALLOW_SIGNUP",
    ]

    def get_queryset(self):
        """GET - List all instances"""
        return [item for item in get_settings() if item["key"] in self.valid_keys]

    def retrieve(self, request, key=None):
        """GET - Show <key>"""
        result = next(
            (item for item in self.get_queryset() if item["key"] == key), None
        )
        if result is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND, data={"message": "Key not found."}
            )
        return Response(result)


class StringIdentifierViewSet(viewsets.ViewSet):
    serializer_class = serializers.StringIdentifierSerializer
    permission_classes = [CustomMethodApiViewPermission]
    required_permissions = {
        "GET": ["ngen.view_stringidentifier"],
        "HEAD": ["ngen.view_stringidentifier"],
        "POST": ["ngen.use_stringidentifier"],
    }

    def create(self, request, *args, **kwargs):
        serializer = serializers.StringIdentifierSerializer(data=request.data)

        serializer.is_valid(raise_exception=True)
        string_identifier = serializer.save()

        return Response(string_identifier, status=status.HTTP_201_CREATED)

    def list(self, request, format=None):
        return Response(
            serializers.StringIdentifierSerializer().list(), status=status.HTTP_200_OK
        )


class UserAuditsListView(viewsets.ModelViewSet):
    serializer_class = serializers.AuditSerializer
    permission_classes = [CustomModelPermissions]

    def get_queryset(self):
        user_pk = self.kwargs.get("pk")
        content_type = ContentType.objects.get_for_model(models.User)
        return LogEntry.objects.filter(content_type=content_type, object_id=user_pk)


class TeamLogoFileUploadView(APIView):
    parser_classes = (MultiPartParser,)
    permission_classes = [CustomApiViewPermission]
    required_permissions = ["ngen.change_constance"]

    MAX_LOGO_SIZE = 2 * 1024 * 1024
    MAX_LOGO_PIXELS = settings.LOGO_MAX_PIXELS
    LOGO_FORMATS = settings.LOGO_FORMATS

    def put(self, request, format=None):
        file_obj = request.data.get("file")
        if file_obj is None or not hasattr(file_obj, "chunks"):
            return Response(
                {"detail": "A file is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        if file_obj.size > self.MAX_LOGO_SIZE:
            return Response(
                {"detail": "The logo must be smaller than 2 MB."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Only a raster image is accepted: the file is served inline as the
        # team logo, and an svg carries scripts. Decoded whole: a truncated
        # file fails here, not in the handler that makes the thumbnail
        try:
            image = Image.open(file_obj)
            width, height = image.size
            if width * height > self.MAX_LOGO_PIXELS:
                raise ValueError("too many pixels")
            image.load()
        except Exception:
            return Response(
                {"detail": "The logo must be an image of a reasonable size."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if image.format not in self.LOGO_FORMATS:
            return Response(
                {"detail": "The logo must be a png, jpeg, gif or webp image."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        file_obj.seek(0)

        with open(settings.LOGO_PATH, "wb+") as file:
            for chunk in file_obj.chunks():
                file.write(chunk)

        config.TEAM_LOGO = settings.LOGO_PATH

        return Response(status=204)


class WhoisLookupView(APIView):
    """
    Inicia la tarea de búsqueda WHOIS y devuelve el ID de la tarea.
    """

    permission_classes = [CustomApiViewPermission]
    required_permissions = ["ngen.can_do_whois"]
    serializer_class = serializers.WhoisLookupSerializer

    def post(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)

        ip_or_domain = serializer.validated_data["ip_or_domain"]
        scope = serializer.validated_data.get("scope", None)

        # can_do_whois reads what ngen knows; asking whois, rdap and the
        # security.txt of the outside takes can_do_whois_full
        if not (
            request.user.is_superuser or request.user.has_perm("ngen.can_do_whois_full")
        ):
            if scope not in (None, "internal"):
                raise PermissionDenied(
                    "Looking outside of ngen takes the full lookup permission."
                )
            scope = "internal"

        task = whois_lookup.delay(ip_or_domain, scope=scope)
        # Whoever queued it is the one who reads the result
        cache.set(lookup_task_key(task.id), request.user.pk, LOOKUP_TASK_TTL)

        return Response(
            {
                "task_id": task.id,
                "url": request.build_absolute_uri(
                    reverse("task_status", args=[task.id])
                ),
            },
            status=status.HTTP_202_ACCEPTED,
        )


class AddressInfoView(APIView):
    """
    Busca información de dirección IP o dominio.
    """

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = serializers.AddressInfoSerializer

    def post(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        ip_or_domain = serializer.validated_data["ip_or_domain"]

        with_contacts = serializer.validated_data[
            "with_contacts"
        ] and request.user.has_perm("ngen.view_contact")
        with_networks = serializer.validated_data[
            "with_networks"
        ] and request.user.has_perm("ngen.view_network")
        with_entity = serializer.validated_data[
            "with_entity"
        ] and request.user.has_perm("ngen.view_entity")
        with_events = serializer.validated_data[
            "with_events"
        ] and request.user.has_perm("ngen.view_event")
        with_cases = serializer.validated_data["with_cases"] and request.user.has_perm(
            "ngen.view_case"
        )

        data = internal_address_info(
            ip_or_domain,
            with_contacts=with_contacts,
            with_networks=with_networks,
            with_entity=with_entity,
            with_events=with_events,
        )
        return Response(data, status=status.HTTP_200_OK)


# For how long the result of a lookup is readable by whoever queued it
LOOKUP_TASK_TTL = 60 * 60


def lookup_task_key(task_id):
    return f"lookup-task:{task_id}"


class TaskStatusView(APIView):
    """
    The state and result of a task, by id: a staff member reads any task,
    whoever queued a lookup reads that one.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, task_id):
        user = request.user
        if not (
            user.is_staff
            or user.is_superuser
            or cache.get(lookup_task_key(task_id)) == user.pk
        ):
            raise PermissionDenied()
        task_result = AsyncResult(task_id)

        if task_result.state == "PENDING":
            return Response({"status": "PENDING"}, status=status.HTTP_200_OK)
        elif task_result.state != "FAILURE":
            return Response(
                {
                    "status": task_result.state,
                    "result": task_result.result,
                },
                status=status.HTTP_200_OK,
            )
        else:
            # Error al ejecutar la tarea
            return Response(
                {
                    "status": task_result.state,
                    "error": str(task_result.result),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class VersionView(APIView):
    """
    View to return about the version of the application.
    """

    permission_classes = [CustomApiViewPermission]
    required_permissions = ["ngen.view_about_page"]

    def get(self, request):
        version = settings.APP_VERSION_TAG
        commit = settings.APP_COMMIT
        branch = settings.APP_BRANCH
        build_file = settings.APP_BUILD_FILE
        mode = "development" if settings.DEBUG else "production"

        from ngen.models.email_message import EmailMessage as EmailMessageModel
        from django.utils import timezone
        from constance import config as constance_config

        today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        email_queue = {
            "pending": EmailMessageModel.objects.filter(
                status=EmailMessageModel.Status.PENDING
            ).count(),
            "sent_today": EmailMessageModel.objects.filter(
                status=EmailMessageModel.Status.SENT, date__gte=today
            ).count(),
            "sent_total": EmailMessageModel.objects.filter(
                status=EmailMessageModel.Status.SENT
            ).count(),
            "failed": EmailMessageModel.objects.filter(
                status=EmailMessageModel.Status.FAILED
            ).count(),
            "total": EmailMessageModel.objects.count(),
            "auto_send": constance_config.EMAIL_AUTO_SEND,
        }

        return Response(
            {
                "version": version,
                "commit": commit,
                "branch": branch,
                "build_file": build_file,
                "environment": mode,
                "email_queue": email_queue,
            },
            status=status.HTTP_200_OK,
        )
