import { currentUserHasPermissions, userIsStaff } from "utils/permissions";

/**
 * What each section of the dashboard asks for to be told without limits,
 * the same as the `unscoped_permissions` of its view in the api
 * (ngen/views/dashboards): all of them, or being staff or a superuser.
 * Only the events and the cases have links today; the feeds and the entities
 * are here so that the table is the one of the api.
 */
const DASHBOARD_UNSCOPED_PERMISSIONS = {
  events: ["view_event"],
  feeds: ["view_event"],
  cases: ["view_case"],
  entities: ["view_networkentity", "view_network", "view_event"]
};

/**
 * The api tells each section of the dashboard on its own: everything, with
 * the links of the analyst api, to whoever is staff or holds the permissions
 * of that section; their share, with the links of the network admin api, to
 * everybody else. The links of a section follow the same rule, so they lead
 * where its data came from. A superuser holds every permission.
 */
const dashboardBasePath = (section) => {
  const required = DASHBOARD_UNSCOPED_PERMISSIONS[section];
  // a section the api does not have is nobody's to see without limits
  if (!required) {
    return "/networkadmin";
  }
  return userIsStaff() || currentUserHasPermissions(required) ? "" : "/networkadmin";
};

/**
 * Closing a case is a PATCH to the url of the case, so the permission it asks
 * for is the one of that endpoint, not the one of the route the table lives in.
 */
const closeCasePermission = (caseItem) => (caseItem?.url?.includes("/networkadmin/") ? "change_case_network_admin" : "change_case");

export { dashboardBasePath, closeCasePermission };
