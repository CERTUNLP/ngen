/**
 * A case read through the network admin API: its url says so. Such a case is
 * solved through its own endpoint and tells in `solved` whether it already is,
 * because a network admin can neither edit the case nor read the states.
 */
const isNetworkAdminCase = (caseItem) => Boolean(caseItem?.url?.includes("/networkadmin/"));

export { isNetworkAdminCase };
