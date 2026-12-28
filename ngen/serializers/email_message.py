from ngen import models
from rest_framework import serializers


class EmailMessageListSerializer(serializers.ModelSerializer):
    attachment_count = serializers.SerializerMethodField()
    recipient_count = serializers.SerializerMethodField()
    # Whether last_error is set, independently of the send status: inbound
    # processing errors (e.g. a lost attachment) live on SENT messages.
    has_error = serializers.SerializerMethodField()
    # Received instead of sent by ngen: it can be read, never sent again
    is_inbound = serializers.SerializerMethodField()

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
            "is_inbound",
        ]

        # A message is a record of the mail system: what ngen sent, what it
        # received and how it went. Nothing in it is written through the api,
        # the queue actions are what moves it
        read_only_fields = fields

    def get_is_inbound(self, obj):
        return obj.is_inbound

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
        read_only_fields = fields
