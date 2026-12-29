import json

from auditlog.registry import auditlog
from django.apps import apps
from django.contrib.auth.models import Group

from .tag import *  # noqa: F401
from .administration import *  # noqa: F401
from .announcement import *  # noqa: F401
from .artifact import *  # noqa: F401
from .auth import *  # noqa: F401
from .case import *  # noqa: F401
from .common import *  # noqa: F401
from .common.mixins import *  # noqa: F401
from .communication_channel import *  # noqa: F401
from .constituency import *  # noqa: F401
from .email_message import *  # noqa: F401
from .message import *  # noqa: F401
from .state import *  # noqa: F401
from .taxonomy import *  # noqa: F401
from .common.permission import *  # noqa: F401
from .analyzer import *  # noqa: F401
from .analyzer_mapping import *  # noqa: F401
from .event_analysis import *  # noqa: F401

# Fields whose value must not reach the audit log, which is readable with
# view_logentry, a much wider permission than the one that reads the record
# itself. A credential (the config of an analyzer, the api key of a user) is
# left out as a whole. The password hash is not, since that would leave no
# "password changed" entry: it is masked, and as the log only masks the first
# half of a value, redact_audit_changes below hides the rest before the entry
# is written (ngen.signals)
AUDIT_EXCLUDED_FIELDS = {
    "analyzer": ["config"],
}

# What is hidden of the entries, model by model: when they are written, and
# when the api reads the ones written before that still hold the values
AUDIT_HIDDEN_FIELDS = {
    "analyzer": ["config"],
    "user": ["password", "api_key"],
}
AUDIT_HIDDEN_VALUE = "********"


def redact_audit_changes(model_name, changes):
    """
    The changes of an audit entry of the given model with the values of its
    hidden fields replaced: the entry says the field changed, not to what.
    Takes and gives back what auditlog keeps, a json string in its TextField
    (auditlog 2) or a dict in its JSONField (auditlog 3).
    """
    hidden = AUDIT_HIDDEN_FIELDS.get(model_name, [])
    if not hidden or not changes:
        return changes
    original = changes
    as_text = isinstance(changes, str)
    if as_text:
        try:
            changes = json.loads(changes)
        except ValueError:
            return changes
    if not isinstance(changes, dict) or not set(hidden) & set(changes):
        return original
    for field in hidden:
        if field in changes:
            changes[field] = [AUDIT_HIDDEN_VALUE, AUDIT_HIDDEN_VALUE]
    return json.dumps(changes) if as_text else changes


for model in apps.all_models["ngen"].values():
    if issubclass(model, AuditModelMixin):
        auditlog.register(
            model, exclude_fields=AUDIT_EXCLUDED_FIELDS.get(model._meta.model_name, [])
        )

auditlog.register(
    User,
    exclude_fields=["last_login", "api_key"],
    mask_fields=["password"],
    # a grant is a change of the user as much as a flag is
    m2m_fields={"groups", "user_permissions"},
)

# What a group gives is what its members hold: a permission added to a group
# or taken from it is a grant as much as the ones logged for a user above
auditlog.register(Group, m2m_fields={"permissions"})

from ngen.models.tag import TaggedObject

auditlog.register(TaggedObject)
