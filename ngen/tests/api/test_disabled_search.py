from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from ngen.tests.api.api_test_case_with_login import APITestCaseWithLogin


@override_settings(ELASTIC_ENABLED=False)
class DisabledSearchTestCase(APITestCaseWithLogin):
    """
    Without Elasticsearch the search endpoints answer that the feature is off
    instead of failing: CustomModelPermissions needs a queryset the view
    does not have, which was a 500 for every user
    """

    fixtures = ["tests/priority.json", "tests/user.json"]

    def test_the_search_is_reported_as_disabled(self):
        for method in ["get", "post"]:
            with self.subTest(method=method):
                response = getattr(self.client, method)("/api/search/case/")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
                self.assertIn("disabled", response.data["detail"])

    def test_it_still_asks_for_credentials(self):
        response = APITestCase.client_class().get("/api/search/case/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
