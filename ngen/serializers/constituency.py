from rest_framework import serializers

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
    children = serializers.HyperlinkedRelatedField(
        many=True, read_only=True, view_name="networkadminnetwork-detail"
    )
    parent = serializers.HyperlinkedRelatedField(
        many=False, read_only=True, view_name="networkadminnetwork-detail"
    )

    class Meta(NetworkSerializer.Meta):
        extra_kwargs = {
            "url": {"view_name": "networkadminnetwork-detail"},
            "contacts": {"view_name": "networkadmincontact-detail"},
            "network_entity": {"view_name": "networkadminnetworkentity-detail"},
        }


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
    class Meta(ContactSerializer.Meta):
        fields = [f for f in ContactSerializer.Meta.fields if f not in ["users"]]
        extra_kwargs = {
            "url": {"view_name": "networkadmincontact-detail"},
        }


class NetworkEntityNameSerializer(serializers.ModelSerializer):
    class Meta:
        model = models.NetworkEntity
        fields = ["id", "name", "active"]
        read_only_fields = fields


class EntityMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = models.NetworkEntity
        fields = ["url", "name"]


class ContactNetworksItemSerializer(serializers.ModelSerializer):
    """
    One network as the contact lookup reports it: enough to decide what an
    address belongs to, without the links and the audit trail of the full
    network api. The entity comes with its own `active` flag: ngen matches
    addresses to networks regardless of it, so the caller decides what an
    inactive entity means.
    """

    network_entity = NetworkEntityNameSerializer(read_only=True)

    class Meta:
        model = models.Network
        fields = ["id", "cidr", "domain", "type", "network_entity"]
        read_only_fields = fields


class ContactNetworksQuerySerializer(serializers.Serializer):
    """
    The query of the contact lookup: an email, trimmed and well formed, no
    longer than the username of a contact can be. Should the parameter come
    more than once, the last one counts.
    """

    email = serializers.EmailField(
        max_length=models.Contact._meta.get_field("username").max_length
    )


class ContactNetworksSerializer(serializers.ModelSerializer):
    """
    A contact looked up by email together with its active networks, for
    systems that authorize their own users with what ngen knows about them.

    The contact comes with the networks already filtered and attached as
    `active_networks` by the view; the users and keys a contact may carry are
    not part of the answer.
    """

    priority = serializers.CharField(
        source="priority.name", read_only=True, default=None
    )
    # The name of a priority is whatever the installation calls it; its
    # severity is the number ngen itself compares
    priority_severity = serializers.IntegerField(
        source="priority.severity", read_only=True, default=None, allow_null=True
    )
    networks = ContactNetworksItemSerializer(
        many=True, read_only=True, source="active_networks"
    )

    class Meta:
        model = models.Contact
        fields = [
            "id",
            "name",
            "username",
            "type",
            "role",
            "priority",
            "priority_severity",
            "networks",
        ]
        read_only_fields = ["id", "name", "username", "type", "role"]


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
