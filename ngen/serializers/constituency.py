from rest_framework import serializers
from rest_framework.reverse import reverse

from ngen import models
from ngen.serializers.common.mixins import AuditSerializerMixin


class NetworkSerializer(AuditSerializerMixin):
    children = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="network-detail"
    )
    parent = serializers.HyperlinkedRelatedField(
        many=False, read_only=True, view_name="network-detail"
    )

    class Meta:
        model = models.Network
        fields = "__all__"


class NetworkAdminNetworkSerializer(NetworkSerializer):
    # The tree of networks is shared: the parent of a network of theirs is
    # usually the network of everybody, and a child may belong to another
    # contact. Only the ones they can read are told, as with merged events
    children = serializers.SerializerMethodField()
    parent = serializers.SerializerMethodField()
    # The audit log is an endpoint of the analysts
    history = None

    class Meta(NetworkSerializer.Meta):
        extra_kwargs = {
            "url": {"view_name": "networkadminnetwork-detail"},
            "contacts": {"view_name": "networkadmincontact-detail"},
            "network_entity": {"view_name": "networkadminnetworkentity-detail"},
        }

    def own_networks(self, queryset):
        return queryset.filter(
            pk__in=models.Network.objects.of_user(self.context["request"].user)
        )

    def link(self, network):
        return reverse(
            "networkadminnetwork-detail",
            args=[network.pk],
            request=self.context.get("request"),
        )

    def get_parent(self, obj):
        if obj.parent_id is None:
            return None
        parent = self.own_networks(
            models.Network.objects.filter(pk=obj.parent_id)
        ).first()
        return self.link(parent) if parent else None

    def get_children(self, obj):
        return [
            self.link(network)
            for network in self.own_networks(obj.children.all()).order_by("id")
        ]


class NetworkEntitySerializer(AuditSerializerMixin):
    networks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="network-detail"
    )

    class Meta:
        model = models.NetworkEntity
        fields = "__all__"
        read_only_fields = ["slug"]


class NetworkAdminNetworkEntitySerializer(NetworkEntitySerializer):
    networks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="networkadminnetwork-detail"
    )
    # The audit log is an endpoint of the analysts
    history = None

    class Meta(NetworkEntitySerializer.Meta):
        extra_kwargs = {
            "url": {"view_name": "networkadminnetworkentity-detail"},
        }


class NetworkEntitySerializerReduced(serializers.HyperlinkedModelSerializer):
    networks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="network-detail"
    )

    class Meta:
        model = models.NetworkEntity
        fields = ["url", "name", "slug", "active", "networks", "events"]


class NetworkAdminNetworkEntitySerializerReduced(NetworkEntitySerializerReduced):
    """
    An entity of the dashboard as a network admin sees it: the links point to
    the network admin endpoints, and the networks are the ones the presenter
    prefetched, theirs only.
    """

    networks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="networkadminnetwork-detail"
    )

    class Meta(NetworkEntitySerializerReduced.Meta):
        extra_kwargs = {
            "url": {"view_name": "networkadminnetworkentity-detail"},
        }


class ContactSerializer(AuditSerializerMixin):

    class Meta:
        model = models.Contact
        fields = [
            "url",
            "history",
            "created",
            "modified",
            "name",
            "username",
            "public_key",
            "type",
            "role",
            "priority",
            "users",
            "networks",
            "last_check",
        ]


class NetworkAdminContactSerializer(ContactSerializer):
    # Only the networks of the user, prefetched by the view: a contact may
    # also belong to networks of others
    networks = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="networkadminnetwork-detail"
    )

    class Meta(ContactSerializer.Meta):
        # Without the users, and without the links to the audit log and to
        # the checks of the contact, endpoints of the analysts
        fields = [
            f
            for f in ContactSerializer.Meta.fields
            if f not in ["users", "history", "last_check"]
        ]
        extra_kwargs = {
            "url": {"view_name": "networkadmincontact-detail"},
        }


class EntityMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = models.NetworkEntity
        fields = ["url", "name"]


class ContactMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = models.Contact
        fields = ["url", "name", "username", "role"]


class ContactCheckValidationSerializer(serializers.Serializer):
    confirmed = serializers.BooleanField()
    notes = serializers.CharField(allow_blank=True, required=False)


class ContactCheckSerializer(AuditSerializerMixin):
    class Meta:
        model = models.ContactCheck
        fields = [
            "url",
            "history",
            "created",
            "modified",
            "contact",
            "confirmed",
            "is_valid",
            "is_pending",
            "notes",
            "uuid",
            "accessed_at",
        ]
