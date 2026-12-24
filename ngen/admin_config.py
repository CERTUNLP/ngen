"""
The configuration of the admin application of django, with the site of
ngen.admin_site. Apart from ngen.apps, which holds the configuration of ngen
itself and has to stay the only one there.
"""

from django.contrib.admin.apps import AdminConfig


class NgenAdminConfig(AdminConfig):
    default_site = "ngen.admin_site.NgenAdminSite"
