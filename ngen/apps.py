from django.apps import AppConfig
from django.contrib.admin.apps import AdminConfig


class NgenConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ngen"

    def ready(self):
        from . import signals  # noqa: F401


class NgenAdminConfig(AdminConfig):
    default_site = "ngen.admin_site.NgenAdminSite"
