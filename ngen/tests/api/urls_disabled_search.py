"""
The routes of a test of the disabled search: project.urls decides at import
time, from the environment, whether the search is served or disabled, so a
test cannot switch it with override_settings. The disabled route goes in
front of the routes of the project, so it answers whether the suite runs
with Elasticsearch or not.
"""

from django.urls import re_path

from ngen import views
from project.urls import urlpatterns as project_urlpatterns

urlpatterns = [
    re_path(r"^api/search", views.DisabledView.as_view(), name="disabled_view"),
] + project_urlpatterns
