from auditlog.registry import auditlog
from django.apps import apps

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
# itself. The log only hides half of a masked value, so a credential (the
# config of an analyzer, the api key of a user) is left out as a whole; the
# password hash is masked, which keeps the "password changed" entry
AUDIT_EXCLUDED_FIELDS = {
    "analyzer": ["config"],
}

# What the api hides of the entries, model by model: the ones written before
# the exclusion above still hold the values
AUDIT_HIDDEN_FIELDS = {
    "analyzer": ["config"],
    "user": ["password", "api_key"],
}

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

from ngen.models.tag import TaggedObject

auditlog.register(TaggedObject)
