import { currentUserHasPermissions, userIsStaff } from "utils/permissions";

/**
 * The dashboard api tells its events and cases to whoever is not staff and
 * may not list every event as to a network admin: only their share, with the
 * links of the network admin api (DashboardView._get_presenter). The links of
 * the dashboard follow the same rule, so they lead where the data came from.
 * A superuser holds every permission.
 */
const dashboardBasePath = () => (userIsStaff() || currentUserHasPermissions(["view_event"]) ? "" : "/networkadmin");

/**
 * Closing a case is a PATCH to the url of the case, so the permission it asks
 * for is the one of that endpoint, not the one of the route the table lives in.
 */
const closeCasePermission = (caseItem) => (caseItem?.url?.includes("/networkadmin/") ? "change_case_network_admin" : "change_case");

export { dashboardBasePath, closeCasePermission };
