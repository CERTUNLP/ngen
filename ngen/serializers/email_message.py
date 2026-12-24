from ngen import models
from rest_framework import serializers


class EmailMessageListSerializer(serializers.ModelSerializer):
    attachment_count = serializers.SerializerMethodField()
    recipient_count = serializers.SerializerMethodField()
    # Whether last_error is set, independently of the send status: inbound
    # processing errors (e.g. a lost attachment) live on SENT messages.
    has_error = serializers.SerializerMethodField()

    class Meta:
        model = models.EmailMessage
        fields = [
            "id",
            "created",
            "modified",
            "root_message_id",
            "parent_message_id",
            "message_id",
            "references",
            "senders",
            "recipients",
            "bcc_recipients",
            "subject",
            "date",
            "status",
            "template",
            "attachments",
            "size",
            "retried",
            "retry_count",
            "attachment_count",
            "recipient_count",
            "has_error",
        ]

        # The files of a message are placed by ngen (an export, an inbound
        # mail): a path taken from the api would be read by the worker as is
        # The status is moved by the queue alone: each of its actions asks for
        # a permission of its own, which writing the field would walk around
        read_only_fields = ["attachments", "size", "retried", "retry_count", "status"]

    def get_has_error(self, obj):
        return bool(obj.last_error)

    def get_attachment_count(self, obj):
        return len(obj.attachments or [])

    def get_recipient_count(self, obj):
        return len(obj.recipients or [])


class EmailMessageSerializer(EmailMessageListSerializer):
    class Meta(EmailMessageListSerializer.Meta):
        fields = EmailMessageListSerializer.Meta.fields + [
            "body",
            "body_html",
            "last_error",
        ]
        read_only_fields = EmailMessageListSerializer.Meta.read_only_fields + [
            "last_error"
        ]
