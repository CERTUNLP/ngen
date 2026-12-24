from comment.models import Comment
from constance import config
from django.contrib.contenttypes.models import ContentType
from django.utils.translation import gettext
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from ngen import models
from ngen.serializers.common.fields import (
    GenericRelationField,
    NewTagListSerializerField,
    SlugOrHyperlinkedRelatedField,
    TaxonomySlugOrHyperlinkedRelatedField,
)
from ngen.serializers.common.mixins import (
    AuditSerializerMixin,
    MergeSerializerMixin,
    EvidenceSerializerMixin,
    ArtifactSerializerMixin,
    TagSerializerMixin,
)


def network_admin_detail_link(obj, request=None):
    """
    Link to the network admin endpoint of an object (event, case, evidence...),
    the only one a network admin may follow.
    """
    if obj is None:
        return None
    view_name = f"networkadmin{obj.__class__.__name__.lower()}-detail"
    return serializers.HyperlinkedIdentityField(view_name=view_name).get_url(
        obj=obj, view_name=view_name, request=request, format=None
    )


def network_admin_detail_links(objs, request=None):
    return [network_admin_detail_link(obj, request) for obj in objs]


class EventSerializer(
    TagSerializerMixin,
    MergeSerializerMixin,
    EvidenceSerializerMixin,
    ArtifactSerializerMixin,
    AuditSerializerMixin,
):
    feed = SlugOrHyperlinkedRelatedField(
        slug_field="slug", queryset=models.Feed.objects.all(), view_name="feed-detail"
    )
    tlp = SlugOrHyperlinkedRelatedField(
        slug_field="slug", queryset=models.Tlp.objects.all(), view_name="tlp-detail"
    )
    priority = SlugOrHyperlinkedRelatedField(
        slug_field="slug",
        queryset=models.Priority.objects.all(),
        view_name="priority-detail",
    )
    taxonomy = TaxonomySlugOrHyperlinkedRelatedField(
        slug_field="slug",
        queryset=models.Taxonomy.objects.all(),
        view_name="taxonomy-detail",
    )
    evidence = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="evidence-detail"
    )
    children = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="event-detail"
    )
    todos = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="todo-detail"
    )
    reporter = serializers.HyperlinkedRelatedField(
        default=serializers.CreateOnlyDefault(serializers.CurrentUserDefault()),
        queryset=models.User.objects.all(),
        view_name="user-detail",
    )
    case = serializers.HyperlinkedRelatedField(
        view_name="case-detail",
        queryset=models.Case.objects.all(),
        allow_null=True,
        required=False,
    )
    solved_marks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="solvedmark-detail"
    )
    solved_date = serializers.DateTimeField(read_only=True)
    solved_recurrences = serializers.IntegerField(read_only=True)
    solved_by = serializers.SerializerMethodField()
    # network = serializers.HyperlinkedRelatedField(
    #     many=False,
    #     read_only=True,
    #     view_name='network-detail'
    # )
    comments = serializers.SerializerMethodField()

    class Meta:
        model = models.Event
        fields = (
            "url",
            "history",
            "artifacts",
            "feed",
            "tlp",
            "priority",
            "taxonomy",
            "evidence",
            "children",
            "todos",
            "reporter",
            "comments",
            "created",
            "modified",
            "cidr",
            "domain",
            "address_value",
            "date",
            "evidence_file_path",
            "notes",
            "uuid",
            "parent",
            "case",
            "tasks",
            "blocked",
            "merged",
            "network",
            "initial_taxonomy_slug",
            "solved_marks",
            "solved_date",
            "solved_recurrences",
            "solved_by",
            "tags",
            "avoid_auto_merge",
        )

    def get_comments(self, obj):
        comments_qs = Comment.objects.filter_parents_by_object(obj)
        return GenericRelationField(read_only=True).generic_detail_links(
            comments_qs, self.context.get("request")
        )

    def get_solved_by(self, obj):
        """
        Who marked the event as solved: the user, or the contact when the
        mark names no user.
        """
        if not obj.pk or not obj.solved_date:
            return None
        # all() and not first(): it uses the marks the view prefetched. The
        # oldest one, which is the one that gives the event its date
        marks = sorted(obj.solved_marks.all(), key=lambda mark: (mark.created, mark.pk))
        for mark in marks[:1]:
            if mark.user:
                return mark.user.username
            if mark.contact:
                return mark.contact.name
            return mark.contact_info
        return None

    @staticmethod
    def blocked_fields() -> list:
        """
        Returns a list of blocked fields for the EventSerializer.
        The blocked fields are defined in the config.BLOCKED_FIELDS_EVENT setting.
        If the setting is not defined, an empty list is returned.
        """
        if not config.BLOCKED_FIELDS_EVENT:
            return []
        return config.BLOCKED_FIELDS_EVENT.split(",")

    @staticmethod
    def not_allowed_fields():
        return ["taxonomy", "feed", "network"]

    def get_extra_kwargs(self):
        extra_kwargs = super().get_extra_kwargs()
        extra_kwargs["date"] = {"allow_null": True, "required": False}
        action = self.context["view"].action
        if action in ["update", "partial_update", "retrieve"]:
            if self.instance and self.instance.is_parent():
                for field in self.instance._meta.fields:
                    if field.name in self.not_allowed_fields():
                        kwargs = extra_kwargs.get(field.name, {})
                        kwargs["read_only"] = True
                        extra_kwargs[field.name] = kwargs

        return extra_kwargs

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if not self.instance:
            return attrs

        if not (self.instance.merged or self.instance.is_parent()):
            return attrs

        # Iterating over the attributes to check if they are allowed
        for attr in list(attrs):
            if attr not in self.not_allowed_fields():
                continue

            # If the attribute is not allowed, we check if it's being modified
            if (
                config.BLOCKED_FIELDS_EXCEPTION
                and getattr(self.instance, attr, None) != attrs[attr]
            ):
                raise ValidationError(
                    {
                        attr: gettext("%s of merged events can't be modified")
                        % self.not_allowed_fields()
                    }
                )
            # Remove the attribute from the attrs if it's not allowed
            attrs.pop(attr)

        return attrs


class NetworkAdminEventLinksMixin:
    """
    The parent and children of an event as a network admin may see them. A
    merge may cross networks: the parent or a child of a visible event can
    belong to the network of another contact, and a link to it would only
    tell its identifier and answer 404. Only the ones they can read are told.
    The serializer declares parent and children as SerializerMethodFields.
    """

    def own_events(self, queryset):
        return queryset.filter(
            network__contacts__users=self.context["request"].user
        ).distinct()

    def get_parent(self, obj):
        if obj.parent_id is None:
            return None
        parent = self.own_events(models.Event.objects.filter(pk=obj.parent_id)).first()
        return network_admin_detail_link(parent, self.context["request"])

    def get_children(self, obj):
        return network_admin_detail_links(
            self.own_events(obj.children.all()), self.context["request"]
        )


class NetworkAdminEventSerializer(NetworkAdminEventLinksMixin, EventSerializer):
    evidence = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="networkadminevidence-detail"
    )
    # Declared here because the links of the parent serializer point to the
    # endpoints of the analysts, which a network admin cannot follow
    case = serializers.HyperlinkedRelatedField(
        read_only=True, view_name="networkadmincase-detail"
    )
    network = serializers.HyperlinkedRelatedField(
        read_only=True, view_name="networkadminnetwork-detail"
    )
    parent = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()

    class Meta(EventSerializer.Meta):
        fields = [
            f
            for f in EventSerializer.Meta.fields
            if f
            not in [
                "history",
                "reporter",
                "comments",
                "todos",
                "tasks",
                # Who marked the event is a user or a contact, and the marks
                # are links to an endpoint of the analysts
                "solved_marks",
                "solved_by",
            ]
        ]
        extra_kwargs = {
            "url": {"view_name": "networkadminevent-detail"},
        }


class EventSerializerReduced(
    TagSerializerMixin, EvidenceSerializerMixin, AuditSerializerMixin
):
    solved_date = serializers.DateTimeField(read_only=True)

    @staticmethod
    def blocked_fields():
        if not config.BLOCKED_FIELDS_EVENT:
            return []
        return config.BLOCKED_FIELDS_EVENT.split(",")

    class Meta:
        model = models.Event
        fields = [
            "url",
            "uuid",
            "created",
            "modified",
            "feed",
            "tlp",
            "priority",
            "taxonomy",
            "cidr",
            "domain",
            "address_value",
            "date",
            "reporter",
            "parent",
            "children",
            "merged",
            "blocked",
            "case",
            "network",
            "initial_taxonomy_slug",
            "solved_date",
            "tags",
        ]


class NetworkAdminEventSerializerReduced(
    NetworkAdminEventLinksMixin, EventSerializerReduced
):
    """
    An event of the dashboard as a network admin sees it: without the
    reporter, with links to the network admin endpoints, and without the
    parent and children of other networks, as in the detail.
    """

    case = serializers.HyperlinkedRelatedField(
        read_only=True, view_name="networkadmincase-detail"
    )
    network = serializers.HyperlinkedRelatedField(
        read_only=True, view_name="networkadminnetwork-detail"
    )
    parent = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()

    class Meta(EventSerializerReduced.Meta):
        fields = [f for f in EventSerializerReduced.Meta.fields if f != "reporter"]
        extra_kwargs = {
            "url": {"view_name": "networkadminevent-detail"},
        }


class CaseSerializer(
    TagSerializerMixin,
    MergeSerializerMixin,
    EvidenceSerializerMixin,
    ArtifactSerializerMixin,
    AuditSerializerMixin,
):
    events = serializers.HyperlinkedRelatedField(
        many=True, queryset=models.Event.objects.all(), view_name="event-detail"
    )
    children = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="case-detail"
    )
    evidence = serializers.SerializerMethodField(read_only=True)
    evidence_events = serializers.SerializerMethodField(read_only=True)
    comments = serializers.SerializerMethodField()
    user_creator = serializers.HyperlinkedRelatedField(
        default=serializers.CreateOnlyDefault(serializers.CurrentUserDefault()),
        queryset=models.User.objects.all(),
        view_name="user-detail",
    )
    state = SlugOrHyperlinkedRelatedField(
        slug_field="slug", queryset=models.State.objects.all(), view_name="state-detail"
    )
    events_solved = serializers.SerializerMethodField()
    events_total = serializers.SerializerMethodField()

    class Meta:
        model = models.Case
        fields = (
            "url",
            "history",
            "artifacts",
            "events",
            "children",
            "evidence",
            "evidence_events",
            "comments",
            "user_creator",
            "state",
            "created",
            "modified",
            "date",
            "name",
            "attend_date",
            "solve_date",
            "report_message_id",
            "raw",
            "uuid",
            "lifecycle",
            "notification_count",
            "parent",
            "priority",
            "tlp",
            "casetemplate_creator",
            "assigned",
            "blocked",
            "merged",
            "tags",
            "events_solved",
            "events_total",
        )
        read_only_fields = [
            "attend_date",
            "solve_date",
            "report_message_id",
            "raw",
            "created_by",
            "notification_count",
            "blocked",
        ]

    def solved_events_user(self):
        """
        Whose events are counted: every event of the case.
        """
        return None

    def get_events_solved(self, obj):
        return obj.solved_events_summary(self.solved_events_user())[0]

    def get_events_total(self, obj):
        return obj.solved_events_summary(self.solved_events_user())[1]

    def get_evidence(self, obj):
        return GenericRelationField(read_only=True).generic_detail_links(
            obj.evidence_case, self.context.get("request")
        )

    def get_evidence_events(self, obj):
        return GenericRelationField(read_only=True).generic_detail_links(
            obj.evidence_events, self.context.get("request")
        )

    @staticmethod
    def blocked_fields():
        """
        Returns a list of blocked fields for the CaseSerializer.
        The blocked fields are defined in the config.BLOCKED_FIELDS_CASE setting.
        If the setting is not defined, an empty list is returned.
        """
        if not config.BLOCKED_FIELDS_CASE:
            return []
        return config.BLOCKED_FIELDS_CASE.split(",")

    def get_comments(self, obj):
        comments_qs = Comment.objects.filter_parents_by_object(obj)
        return GenericRelationField(read_only=True).generic_detail_links(
            comments_qs, self.context.get("request")
        )

    def create(self, validated_data):
        """
        Create a case and add the events to the case.
        This function must be refactored to avoid the use of _temp_events for events and should be similar to the
        artifact relation usage.
        The problem is that the events/artifacts are not created yet and the case needs to be created first.
        This problem may be solved at the model level and here should be only data validation. Same with parent
        mixin ArtifactSerializerMixin.
        """
        # the model takes care of the events saving this relation
        # should do the same with the artifacts and the serializer mixin can be removed
        validated_data["_temp_events"] = validated_data.pop("events", None)
        case = super().create(validated_data)
        return case

    def update(self, instance, validated_data):
        """
        Update a case and sync the events collection.
        Unlinks events removed from the list and links newly added ones.
        """
        events = validated_data.pop("events", None)
        request = self.context.get("request")
        is_put = request and request.method == "PUT"

        case = super().update(instance, validated_data)

        if events is not None:
            new_event_ids = {e.id for e in events}
            for event in instance.events.exclude(id__in=new_event_ids):
                event.case = None
                event.save()
            for event in events:
                if event.case_id != case.pk:
                    event.case = case
                    event.save()
        elif is_put:
            for event in instance.events.all():
                event.case = None
                event.save()

        return case


class NetworkAdminCaseSerializer(CaseSerializer):
    """
    A case as a network admin sees it: only the events of their networks,
    and every link pointing to the network admin endpoints, which are the
    ones they are allowed to follow.
    """

    # The events of other networks are left out, together with their
    # evidence: the network admin cannot read them, so links would only
    # break the case view. Computed here, not by patching what the parent
    # built for every event of the case
    events = serializers.SerializerMethodField()
    evidence_events = serializers.SerializerMethodField()
    # Same for the cases merged with this one: only those with an event of
    # theirs can be read, the others would be identifiers of cases they must
    # not know about
    children = serializers.SerializerMethodField()
    parent = serializers.SerializerMethodField()

    class Meta(CaseSerializer.Meta):
        # Without the analysts, and without the template that opened the
        # case: links to the endpoints of the analysts, which a network admin
        # cannot follow
        fields = [
            f
            for f in CaseSerializer.Meta.fields
            if f
            not in [
                "history",
                "user_creator",
                "comments",
                "assigned",
                "casetemplate_creator",
            ]
        ]
        extra_kwargs = {
            "url": {"view_name": "networkadmincase-detail"},
        }

    def own_events(self, case):
        return case.events.filter(
            network__contacts__users=self.context["request"].user
        ).distinct()

    def solved_events_user(self):
        """
        Only the events of the networks of the user are counted.
        """
        return self.context["request"].user

    def own_cases(self, queryset):
        return queryset.filter(
            events__network__contacts__users=self.context["request"].user
        ).distinct()

    def get_parent(self, obj):
        if obj.parent_id is None:
            return None
        parent = self.own_cases(models.Case.objects.filter(pk=obj.parent_id)).first()
        return network_admin_detail_link(parent, self.context["request"])

    def get_children(self, obj):
        return network_admin_detail_links(
            self.own_cases(obj.children.all()), self.context["request"]
        )

    def get_events(self, obj):
        return network_admin_detail_links(self.own_events(obj), self.context["request"])

    def get_evidence_events(self, obj):
        evidence = models.Evidence.objects.filter(
            content_type=ContentType.objects.get_for_model(models.Event),
            object_id__in=self.own_events(obj).values_list("id", flat=True),
        )
        return network_admin_detail_links(evidence, self.context["request"])

    def get_evidence(self, obj):
        return network_admin_detail_links(
            obj.evidence_case, self.context.get("request")
        )


class CaseSerializerReduced(
    TagSerializerMixin,
    MergeSerializerMixin,
    EvidenceSerializerMixin,
    AuditSerializerMixin,
):

    @staticmethod
    def blocked_fields():
        """
        Returns a list of blocked fields for the CaseSerializerReduced.
        The blocked fields are defined in the config.BLOCKED_FIELDS_CASE setting.
        If the setting is not defined, an empty list is returned.
        """
        if not config.BLOCKED_FIELDS_CASE:
            return []
        return config.BLOCKED_FIELDS_CASE.split(",")

    class Meta:
        model = models.Case
        fields = [
            "url",
            "uuid",
            "created",
            "modified",
            "tlp",
            "priority",
            "date",
            "attend_date",
            "solve_date",
            "lifecycle",
            "state",
            "assigned",
            "tags",
        ]


class CaseSerializerReducedWithEventsCount(CaseSerializerReduced):
    events_count = serializers.SerializerMethodField()

    class Meta(CaseSerializerReduced.Meta):
        fields = CaseSerializerReduced.Meta.fields + ["events_count"]

    def get_events_count(self, obj):
        # A presenter may have counted them already, within a scope of its own
        counted = getattr(obj, "events_count", None)
        return counted if counted is not None else obj.events.count()


class NetworkAdminCaseSerializerReducedWithEventsCount(
    CaseSerializerReducedWithEventsCount
):
    """
    A case of the dashboard as a network admin sees it: without the analyst
    it is assigned to, linking to the network admin endpoint.
    """

    class Meta(CaseSerializerReducedWithEventsCount.Meta):
        fields = [
            f
            for f in CaseSerializerReducedWithEventsCount.Meta.fields
            if f != "assigned"
        ]
        extra_kwargs = {
            "url": {"view_name": "networkadmincase-detail"},
        }


class CaseTemplateSerializer(AuditSerializerMixin):
    matching_events_without_case_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = models.CaseTemplate
        fields = "__all__"


class EvidenceSerializer(AuditSerializerMixin):
    related = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = models.Evidence
        exclude = ["content_type", "object_id"]

    def get_related(self, obj):
        return GenericRelationField(read_only=True).generic_detail_link(
            obj.content_object, self.context.get("request")
        )


class NetworkAdminEvidenceSerializer(EvidenceSerializer):
    related = serializers.SerializerMethodField(read_only=True)

    class Meta(EvidenceSerializer.Meta):
        extra_kwargs = {
            "url": {"view_name": "networkadminevidence-detail"},
        }

    def get_related(self, obj):
        return network_admin_detail_link(
            obj.content_object, self.context.get("request")
        )


class CaseMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = models.Case
        fields = ["url", "uuid", "name"]


class SolvedMarkSerializer(AuditSerializerMixin):
    class Meta:
        model = models.SolvedMark
        fields = "__all__"


class ExportEventsSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)
