from unittest import skipIf

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import resolve
from rest_framework import status
from rest_framework.test import APIClient

from ngen import views
from ngen.tests.api.api_test_case_with_login import APITestCaseWithLogin


@override_settings(ROOT_URLCONF="ngen.tests.api.urls_disabled_search")
class DisabledSearchTestCase(APITestCaseWithLogin):
    """
    Without Elasticsearch the search endpoints answer that the feature is off
    instead of failing: CustomModelPermissions needs a queryset the view
    does not have, which was a 500 for every user.

    The routes come from a urlconf of their own: project.urls reads the
    environment when it is imported, so whether the suite runs with
    Elasticsearch or not, these requests reach the disabled view.
    """

    fixtures = ["tests/priority.json", "tests/user.json"]

    def test_the_search_is_reported_as_disabled(self):
        for method in ["get", "post", "put", "patch", "delete", "options", "trace"]:
            with self.subTest(method=method):
                response = getattr(self.client, method)("/api/search/case/")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
                self.assertIn("disabled", response.data["detail"])
        response = self.client.head("/api/search/case/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_it_still_asks_for_credentials(self):
        response = APIClient().get("/api/search/case/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


@skipIf(settings.ELASTIC_ENABLED, "the search is served here")
class DisabledSearchRouteTestCase(SimpleTestCase):
    """
    Where the suite runs without Elasticsearch, as CI does, the project's own
    routes send the search to the disabled view: it is the last pattern, and
    only there when the search is off.
    """

    def test_the_project_routes_the_search_to_the_disabled_view(self):
        for path in ("/api/search/case/", "/api/search/case/1/"):
            with self.subTest(path=path):
                self.assertIs(resolve(path).func.cls, views.DisabledView)
