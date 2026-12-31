from django.http import Http404
from django.shortcuts import get_object_or_404
import django_filters
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Subquery, OuterRef, Value
from django.utils.translation import gettext_lazy
from rest_framework import filters, viewsets, status, mixins
from rest_framework.decorators import action
from rest_framework.response import Response

from ngen import models, serializers
from ngen.filters import (
    EventFilter,
    CaseFilter,
    CaseTemplateFilter,
    NetworkAdminCaseFilter,
    NetworkAdminEventFilter,
    NgenSearchFilter,
)
from ngen.tasks import create_cases_for_matching_events
from ngen.tasks import retest_event_kintun
from ngen.views.communication_channel import BaseCommunicationChannelsViewSet
from ngen.permissions import (
    CustomApiViewPermission,
    CustomMethodApiViewPermission,
    CustomModelPermissions,
    ActionPermission,
)


class EvidenceViewSet(viewsets.ModelViewSet):
    queryset = models.Evidence.objects.all()
    serializer_class = serializers.EvidenceSerializer
    permission_classes = [CustomModelPermissions]
    http_method_names = ["get", "post", "head", "options", "delete"]


class NetworkAdminEvidenceViewSet(EvidenceViewSet):
    serializer_class = serializers.NetworkAdminEvidenceSerializer
    permission_classes = [CustomMethodApiViewPermission]
    required_permissions = {
        "GET": ["ngen.view_evidence_network_admin"],
        "HEAD": ["ngen.view_evidence_network_admin"],
        "POST": ["ngen.add_evidence_network_admin"],
        "DELETE": ["ngen.delete_evidence_network_admin"],
    }

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        # Obtener el content type del modelo relacionado (Network en este caso)
        event_ct = ContentType.objects.get(model="event")
        case_ct = ContentType.objects.get(model="case")
        events = models.Event.objects.filter(network__contacts__users=user).values_list(
            "id", flat=True
        )
        cases = models.Case.objects.filter(
            events__network__contacts__users=user
        ).values_list("id", flat=True)
        return (
            queryset.filter(content_type=event_ct, object_id__in=events)
            | queryset.filter(content_type=case_ct, object_id__in=cases)
        ).distinct()


class EventViewSet(BaseCommunicationChannelsViewSet):
    queryset = models.Event.objects.all()
    filter_backends = [
        NgenSearchFilter,
        django_filters.rest_framework.DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = [
        "taxonomy__name",
        "feed__name",
        "address_value",
        "cidr",
        "domain",
        "uuid",
        "tags__name",
    ]
    filterset_class = EventFilter
    ordering_fields = [
        "id",
        "date",
        "priority",
        "reporter",
        "tlp",
        "taxonomy",
        "feed",
        "created",
        "modified",
        "tags__name",
    ]
    serializer_class = serializers.EventSerializer
    permission_classes = [CustomModelPermissions]

    # Mapeo de permisos por acción
    action_permissions = {
        "mark_solved": "ngen.can_mark_event_as_solved",
        "unmark_solved": "ngen.can_mark_event_as_solved",
        "retest_event": "ngen.can_retest_event",
        "simulate_event": "ngen.add_event",  # use create event permission for simulate action
        "import_playbook_tasks": "ngen.add_todotask",
    }
    # True in the network admin API: the solved mark actions reach only the
    # events of the networks of the user, whatever their permissions
    solved_mark_as_network_admin = False

    @action(
        methods=["POST"],
        detail=True,
        url_path="importplaybooktasks",
        url_name="import_playbook_tasks",
        permission_classes=[ActionPermission],
    )
    def import_playbook_tasks(self, request, pk=None):
        """
        Assigns the tasks of the playbooks of the taxonomy that the event does
        not have yet `/event/<pk>/importplaybooktasks/`. Playbooks only reach an
        event when it is created or when its taxonomy changes, so this is how a
        playbook written afterwards gets to the events already open.
        """
        event = self.get_object()
        imported = event.import_playbook_tasks()

        return Response({"imported": imported}, status=status.HTTP_200_OK)

    def get_queryset(self):
        return models.Event.with_solved_recurrences(
            super().get_queryset()
        ).prefetch_related("solved_marks__user", "solved_marks__contact")

    def solved_mark_event(self, request, uuid, marking):
        """
        The event of a solved mark action, locked, or the response that
        refuses it: only the events the user may mark (every event for whoever
        may edit them, the ones of their networks for a network admin). In
        the network admin API, the events of the networks of the user and no
        other, also for whoever may edit events or is a superuser. A merged
        event is not marked, the event it was merged into stands for it, but
        the mark it still holds may be taken away.
        """
        event = get_object_or_404(models.Event.objects.select_for_update(), uuid=uuid)
        solvable = models.Event.solvable_by(
            request.user, as_network_admin=self.solved_mark_as_network_admin
        )
        if not solvable.filter(pk=event.pk).exists():
            return None, Response(
                {"detail": gettext_lazy("User is not a contact of the network")},
                status=status.HTTP_403_FORBIDDEN,
            )
        if marking:
            try:
                event.check_solved_mark_holder()
            except DjangoValidationError as error:
                return None, Response(
                    {"detail": error.messages[0]}, status=status.HTTP_400_BAD_REQUEST
                )
        return event, None

    @action(
        detail=False,
        methods=["post"],
        url_path="marksolved/(?P<uuid>[a-f0-9-]+)",
        url_name="mark_solved",
        permission_classes=[ActionPermission],
    )
    @transaction.atomic
    def mark_solved(self, request, uuid=None):
        """
        Marks an event as solved `/event/marksolved/<UUID>/`. The mark lives
        on the event and stands for the events merged into it.
        """
        event, refusal = self.solved_mark_event(request, uuid, marking=True)
        if refusal:
            return refusal

        marked = event.mark_as_solved(
            user=request.user, contact=event.solved_by_contact(request.user)
        )

        return Response(
            {
                "detail": (
                    gettext_lazy("Event marked as solved")
                    if marked
                    else gettext_lazy("Event already marked as solved")
                ),
                "solved_date": event.solved_date,
            },
            status=status.HTTP_200_OK,
        )

    @action(
        detail=False,
        methods=["post"],
        url_path="unmarksolved/(?P<uuid>[a-f0-9-]+)",
        url_name="unmark_solved",
        permission_classes=[ActionPermission],
    )
    @transaction.atomic
    def unmark_solved(self, request, uuid=None):
        """
        Takes the solved mark from an event `/event/unmarksolved/<UUID>/`.
        """
        event, refusal = self.solved_mark_event(request, uuid, marking=False)
        if refusal:
            return refusal

        unmarked = event.unmark_as_solved()

        return Response(
            {
                "detail": (
                    gettext_lazy("Event no longer marked as solved")
                    if unmarked
                    else gettext_lazy("Event was not marked as solved")
                ),
                "solved_date": event.solved_date,
            },
            status=status.HTTP_200_OK,
        )

    @action(
        methods=["POST"],
        detail=True,
        url_path="retest",
        url_name="retest",
        permission_classes=[ActionPermission],
    )
    def retest_event(self, request, pk=None):
        """
        Retests events with selected analyzer mapping `/event/<pk>/retest/`.
        """
        event = self.get_object()
        analyzer_mapping_ref = request.data.get("analyzer_mapping")

        analyzer_mapping_id = None
        if analyzer_mapping_ref:
            if isinstance(analyzer_mapping_ref, int):
                analyzer_mapping_id = analyzer_mapping_ref
            elif isinstance(analyzer_mapping_ref, str):
                # Accept either an id string ("12") or mapping URL (".../analyzermapping/12/").
                parts = [p for p in analyzer_mapping_ref.rstrip("/").split("/") if p]
                last_part = parts[-1] if parts else ""
                if last_part.isdigit():
                    analyzer_mapping_id = int(last_part)

            if analyzer_mapping_id is None:
                return Response(
                    {"message": gettext_lazy("Invalid analyzer mapping reference")},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if models.EventAnalysis.objects.filter(
            event=event, result="in_progress"
        ).exists():
            return Response(
                {
                    "message": gettext_lazy(
                        "A retest is already in progress for this event."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        retest_event_kintun.delay(
            event_id=event.id,
            analyzer_mapping_id=analyzer_mapping_id,
        )
        return Response(
            {"message": gettext_lazy(f"Task retest event for {event.pk} launched")},
            status=status.HTTP_200_OK,
        )

    @action(
        methods=["POST"],
        detail=False,
        url_path="simulate",
        url_name="simulate",
        permission_classes=[ActionPermission],
    )
    def simulate_event(self, request):
        """
        Simulates event creation. Returns the network, contact, taxonomy, casetemplate, merged event.
        """
        # 1. Usamos el serializer para validar los datos que entran (IP, taxonomía, etc.)
        serializer = serializers.EventSerializer(
            data=request.data, context={"request": request, "view": self}
        )
        serializer.is_valid(raise_exception=True)

        # 2. Filtrar solo los campos que existen en el modelo Event
        # Esto evita el AttributeError con 'artifacts' y otros campos calculados
        model_fields = [f.name for f in models.Event._meta.get_fields()]
        # También incluimos los campos que terminan en _id para las FK
        event_data = {
            k: v
            for k, v in serializer.validated_data.items()
            if k in model_fields or k.endswith("_id")
        }

        # eliminamos campos que puedan causar problemas al crear la instancia:
        event_data.pop("artifacts", None)
        # 2. Creamos la instancia EN MEMORIA (sin .save())
        # Esto permite que los métodos del modelo funcionen pero no afecta la DB
        event = models.Event(**event_data)
        if not event.reporter:
            event.reporter = request.user

        # Determinar si es un evento nuevo o uno existente (para simular ambos casos)
        # si el evento ya existe (tiene uuid o url), se simula como si se estuviera editando
        uuid = request.data.get("uuid", None)
        is_new = request.data.get("url", uuid) is None

        # 3. Ejecutamos manualmente la lógica de los hooks
        # Nota: Como no llamamos a save(), los @hook no se disparan solos

        # A. Ver a qué red se asignaría
        potential_network = event.get_network()
        data = event.get_affected_contacts_extended() or [{}]
        # affected_contacts = list(data.values()) if data else []
        affected_contacts = next(
            iter(data[0].values() if isinstance(data[0], dict) else [data[0]]),
            [],
        )

        # B. Ver si se mergearía con alguien
        potential_merge_parent = event.get_merge_target()
        if (
            potential_merge_parent
            and not is_new
            and potential_merge_parent.uuid == uuid
        ):
            # Si el evento ya existe y el potencial merge parent es él mismo, no aplicaría merge
            potential_merge_parent = None

        # C. Ver si aplicaría un Template (si no hay merge)
        # los templates solo se aplican a eventos nuevos, no a eventos existentes editados
        potential_template = event.get_case_template() if is_new else None

        # Serialización de los objetos
        serializer_context = {"request": request, "view": self}

        # Serialización de los objetos con el contexto necesario
        network_data = (
            serializers.NetworkSerializer(
                potential_network, context=serializer_context
            ).data
            if potential_network
            else None
        )
        contacts_data = (
            serializers.ContactSerializer(
                affected_contacts, many=True, context=serializer_context
            ).data
            if affected_contacts
            else []
        )
        merge_parent_data = (
            serializers.EventSerializer(
                potential_merge_parent, context=serializer_context
            ).data
            if potential_merge_parent
            else None
        )
        template_data = (
            serializers.CaseTemplateSerializer(
                potential_template, context=serializer_context
            ).data
            if potential_template
            else None
        )

        applies_merge = (
            is_new and potential_merge_parent is not None and not event.avoid_auto_merge
        )

        return Response(
            {
                "network": network_data,
                "affected_contacts": contacts_data,
                "parent_to_merge": merge_parent_data,
                "template": template_data,
                "applies_merge": applies_merge,
                "applies_template": not applies_merge
                and potential_template is not None,
                "simulated_event_data": serializers.EventSerializer(
                    event, context=serializer_context
                ).data,
            },
            status=status.HTTP_200_OK,
        )


class WithoutCommunicationChannels:
    """
    The nested routes of the communication channels are not for a network
    admin: a channel names the reporter and internal addresses the network
    admin serializers leave out. Without the mapping of the action the
    router does not register the routes.
    """

    communication_channels = None
    communication_channels_detail = None


class NetworkAdminEventViewSet(WithoutCommunicationChannels, EventViewSet):
    serializer_class = serializers.NetworkAdminEventSerializer
    solved_mark_as_network_admin = True
    filterset_class = NetworkAdminEventFilter
    # Not by the reporter, whom their serializer leaves out
    ordering_fields = [f for f in EventViewSet.ordering_fields if f != "reporter"]
    permission_classes = [CustomMethodApiViewPermission]
    required_permissions = {
        "GET": ["ngen.view_event_network_admin"],
        "HEAD": ["ngen.view_event_network_admin"],
        "POST": ["ngen.add_event_network_admin"],
        "PUT": ["ngen.change_event_network_admin"],
        "PATCH": ["ngen.change_event_network_admin"],
        "DELETE": ["ngen.delete_event_network_admin"],
    }

    def get_queryset(self):
        # Not super(): the recurrences of a network admin are only the ones
        # of their networks, as the children their serializer tells
        user = self.request.user
        queryset = models.Event.objects.filter(network__contacts__users=user)
        return models.Event.with_solved_recurrences(queryset.distinct(), user=user)


class CaseViewSet(BaseCommunicationChannelsViewSet):
    queryset = models.Case.objects.all()
    filter_backends = [
        NgenSearchFilter,
        django_filters.rest_framework.DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = ["events__cidr", "events__domain", "name", "uuid"]
    filterset_class = CaseFilter
    ordering_fields = [
        "id",
        "date",
        "created",
        "modified",
        "attend_date",
        "solve_date",
        "priority",
        "state",
        "casetemplate_creator",
        "user_creator",
        "assigned",
    ]
    serializer_class = serializers.CaseSerializer
    permission_classes = [CustomModelPermissions]

    action_permissions = {
        "mark_solved": "ngen.can_mark_event_as_solved",
        "unmark_solved": "ngen.can_mark_event_as_solved",
    }
    # True in the network admin API: the solved mark actions reach only the
    # events of the networks of the user, whatever their permissions
    solved_mark_as_network_admin = False

    def get_queryset(self):
        return models.Case.with_solved_events(super().get_queryset())

    def solved_mark_case(self, pk):
        """
        The case of a solved mark action, locked. The answer tells how many
        events the case holds, so it is only for whoever may know that the
        case exists: here, whoever lists every case or may mark one of its
        events; in the network admin API, whoever holds an event of their
        networks in it, which are the cases that API lists. Anyone else gets
        the 404 of a case that does not exist.
        """
        case = get_object_or_404(models.Case.objects.select_for_update(), pk=pk)
        user = self.request.user
        if self.solved_mark_as_network_admin:
            known = case.events.filter(network__contacts__users=user).exists()
        else:
            known = (
                user.has_perm("ngen.view_case") or case.solvable_events(user).exists()
            )
        if not known:
            raise Http404
        return case

    @action(
        methods=["POST"],
        detail=True,
        url_path="marksolved",
        url_name="mark_solved",
        permission_classes=[ActionPermission],
    )
    @transaction.atomic
    def mark_solved(self, request, pk=None):
        """
        Marks as solved the events of the case the user may mark
        `/case/<pk>/marksolved/`: all of them for whoever may edit events,
        the ones of their networks for a network admin and for anyone in the
        network admin API. The rest are left alone and counted in `skipped`.
        The case itself is not modified.
        """
        case = self.solved_mark_case(pk)
        return Response(
            case.mark_events_as_solved(
                request.user, as_network_admin=self.solved_mark_as_network_admin
            )
        )

    @action(
        methods=["POST"],
        detail=True,
        url_path="unmarksolved",
        url_name="unmark_solved",
        permission_classes=[ActionPermission],
    )
    @transaction.atomic
    def unmark_solved(self, request, pk=None):
        """
        Takes the solved mark from the events of the case the user may mark
        `/case/<pk>/unmarksolved/`.
        """
        case = self.solved_mark_case(pk)
        return Response(
            case.unmark_events_as_solved(
                request.user, as_network_admin=self.solved_mark_as_network_admin
            )
        )


class NetworkAdminCaseViewSet(WithoutCommunicationChannels, CaseViewSet):
    serializer_class = serializers.NetworkAdminCaseSerializer
    solved_mark_as_network_admin = True
    # Not by the addresses of the events: in a case shared with another
    # network a hit would reveal an address that is not theirs
    search_fields = ["name", "uuid"]
    filterset_class = NetworkAdminCaseFilter
    # Nor by the analysts or the template, which their serializer leaves out
    ordering_fields = [
        f
        for f in CaseViewSet.ordering_fields
        if f not in ("assigned", "user_creator", "casetemplate_creator")
    ]
    permission_classes = [CustomMethodApiViewPermission]
    required_permissions = {
        "GET": ["ngen.view_case_network_admin"],
        "HEAD": ["ngen.view_case_network_admin"],
        "POST": ["ngen.add_case_network_admin"],
        "PUT": ["ngen.change_case_network_admin"],
        "PATCH": ["ngen.change_case_network_admin"],
        "DELETE": ["ngen.delete_case_network_admin"],
    }

    def get_queryset(self):
        # Not super(): what a network admin is told of a case is counted
        # over the events of their networks
        user = self.request.user
        queryset = models.Case.objects.filter(events__network__contacts__users=user)
        return models.Case.with_solved_events(queryset.distinct(), user=user)


class CaseTemplateViewSet(viewsets.ModelViewSet):
    queryset = models.CaseTemplate.objects.all()
    filter_backends = [
        NgenSearchFilter,
        django_filters.rest_framework.DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = [
        "cidr",
        "domain",
        "address_value",
        "event_taxonomy__name",
        "event_feed__name",
        "case_state__name",
    ]
    filterset_class = CaseTemplateFilter
    ordering_fields = [
        "id",
        "created",
        "modified",
        "cidr",
        "domain",
        "priority",
        "event_taxonomy",
        "event_feed",
        "case_lifecycle",
        "case_tlp",
        "case_state",
        "case_tlp__name",
        "case_state__name",
        "event_taxonomy__name",
        "event_feed__name",
        "matching_events_without_case_count",
        "active",
    ]
    serializer_class = serializers.CaseTemplateSerializer
    permission_classes = [CustomModelPermissions]

    def get_queryset(self):
        queryset = super().get_queryset()
        # Ugly but necessary to order by a subquery? Can be moved to a custom manager?
        ordering = self.request.query_params.get("ordering", "")
        if "matching_events_without_case_count" in ordering:
            subquery = (
                models.Event.objects.children_of_cidr_or_domain(
                    cidr=OuterRef("cidr"), domain=OuterRef("domain")
                )
                .filter(
                    case=None,
                    taxonomy=OuterRef("event_taxonomy"),
                    feed=OuterRef("event_feed"),
                )
                .annotate(
                    dummy_group_by=Value(
                        1
                    )  # dummy group by to count all events and avoid group by
                )
                .values("dummy_group_by")
                .order_by()
                .annotate(total=Count("id"))  # remove order by to avoid group by
                .values("total")[:1]
            )
            queryset = queryset.annotate(
                matching_events_without_case_count=Subquery(subquery)
            )
        return queryset

    @action(
        methods=["POST"],
        detail=True,
        url_path="create-cases",
        url_name="create_cases",
        permission_classes=[CustomModelPermissions],
    )
    def create_cases(self, request, pk=None):
        """
        Process matching events without parent/case to this template `/template/<pk>/process-events/`.
        """
        template = self.get_object()
        create_cases_for_matching_events.delay(template.pk)
        return Response(
            {"message": gettext_lazy("Task create cases for matching events launched")},
            status=status.HTTP_200_OK,
        )


class CaseMinifiedViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    queryset = models.Case.objects.all()
    serializer_class = serializers.CaseMinifiedSerializer
    pagination_class = None
    permission_classes = [CustomApiViewPermission]
    required_permissions = ["ngen.view_minified_case"]


class SolvedMarkViewSet(viewsets.ModelViewSet):
    queryset = models.SolvedMark.objects.all()
    serializer_class = serializers.SolvedMarkSerializer
    permission_classes = [CustomModelPermissions]
