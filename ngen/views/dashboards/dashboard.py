from rest_framework.response import Response
from rest_framework.views import APIView

from ngen.views.dashboards.dashboard_presenter import (
    DashboardPresenter,
    NetworkAdminDashboardPresenter,
)
from ngen.permissions import CustomApiViewPermission


class DashboardView(APIView):
    """
    Parent APIView for the dashboard. Initializes the presenter and validates dates.
    """

    permission_classes = [CustomApiViewPermission]
    required_permissions = ["ngen.view_dashboard"]
    # What lifts the scope of the view: the permissions to list everything it
    # tells. Each view names its own, since holding one of them (the events)
    # says nothing about the rest (the cases, the entities and their networks)
    unscoped_permissions = ["ngen.view_event"]

    def __init__(self):
        self.dashboard_presenter = None

    def _get_presenter(self, request):
        """
        Get the presenter. Users who cannot list everything the view tells
        get a scoped presenter that filters data to their associated
        contacts/networks, as a network admin does.
        """
        user = request.user
        if (
            user.is_superuser
            or user.is_staff
            or all(user.has_perm(perm) for perm in self.unscoped_permissions)
        ):
            return DashboardPresenter(request)
        return NetworkAdminDashboardPresenter(request)

    def get(self, request):
        """
        Parent GET method to initialize presenter and validate dates.
        """
        try:
            self.dashboard_presenter = self._get_presenter(request)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=400)

        if not self.dashboard_presenter.is_date_range_valid():
            return Response(
                {"error": "Invalid date range. 'date_from' must be before 'date_to'"},
                status=400,
            )

        return Response(status=200)
