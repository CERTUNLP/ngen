import { currentUserHasPermissions } from "utils/permissions";

/**
 * Whoever may list a resource only as a network admin reaches it through
 * the network admin views: the prefix of the links to events or cases.
 */
const networkAdminPath = (resource) =>
  !currentUserHasPermissions([`view_${resource}`]) && currentUserHasPermissions([`view_${resource}_network_admin`]) ? "/networkadmin" : "";

/**
 * Closing a case is a PATCH to the url of the case, so the permission it asks
 * for is the one of that endpoint, not the one of the route the table lives in.
 */
const closeCasePermission = (caseItem) => (caseItem?.url?.includes("/networkadmin/") ? "change_case_network_admin" : "change_case");

export { networkAdminPath, closeCasePermission };
