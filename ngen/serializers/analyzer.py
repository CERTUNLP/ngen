from rest_framework import serializers

from ngen import models
from ngen.analyzers.registry import get_config_schema, ANALYZER_TYPE_CHOICES
from ngen.serializers.common.mixins import AuditSerializerMixin

SENSITIVE_MASK = "******"
# Where the credentials of an analyzer are sent
CONNECTION_FIELDS = ("host", "port", "ssl")


def sensitive_fields(analyzer_type):
    schema = get_config_schema().get(analyzer_type, {})
    return [field for field, meta in schema.items() if meta.get("sensitive")]


class AnalyzerSerializer(AuditSerializerMixin):
    type = serializers.ChoiceField(choices=ANALYZER_TYPE_CHOICES)
    config = serializers.JSONField(default=dict)

    class Meta:
        model = models.Analyzer
        fields = "__all__"

    def to_representation(self, instance):
        # A credential of the analyzer is written, never read back: the form
        # shows the mask and sends it back untouched to keep the stored value
        data = super().to_representation(instance)
        config = dict(data.get("config") or {})
        for field in sensitive_fields(instance.type):
            if config.get(field):
                config[field] = SENSITIVE_MASK
        data["config"] = config
        return data

    def validate(self, attrs):
        analyzer_type = attrs.get("type") or (
            self.instance.type if self.instance else None
        )
        if (
            self.instance is not None
            and analyzer_type != self.instance.type
            and "config" not in attrs
        ):
            # The stored config belongs to the old type: kept, it would be
            # read back through the schema of the new one, which may not
            # mark the same fields as sensitive
            raise serializers.ValidationError(
                {"config": "Enter the config of the new type."}
            )
        # A partial update without config is checked against the stored one
        config = attrs.get("config", self.instance.config if self.instance else {})
        if not isinstance(config, dict):
            raise serializers.ValidationError({"config": "Must be an object."})

        if "config" in attrs:
            # The mask stands for the stored value of the same analyzer type;
            # with another type there is nothing it can stand for
            stored = (
                self.instance.config or {}
                if self.instance is not None and self.instance.type == analyzer_type
                else None
            )
            # nor for a credential that would now travel somewhere else:
            # pointing the analyzer at another host is a way of reading it
            moved = stored is not None and any(
                str(config.get(field) or "") != str(stored.get(field) or "")
                for field in CONNECTION_FIELDS
            )
            for field in sensitive_fields(analyzer_type):
                if config.get(field) != SENSITIVE_MASK:
                    continue
                if stored is None or moved:
                    raise serializers.ValidationError(
                        {"config": {field: "Enter the credential again."}}
                    )
                config[field] = stored.get(field, "")
            attrs["config"] = config

        schema = get_config_schema().get(analyzer_type, {})

        errors = {}
        for field, meta in schema.items():
            if meta.get("required") and not config.get(field):
                errors[field] = f"'{field}' is required for {analyzer_type} analyzer."
        if errors:
            raise serializers.ValidationError({"config": errors})

        return attrs


class AnalyzerMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = models.Analyzer
        fields = ["url", "name", "type", "enabled"]
