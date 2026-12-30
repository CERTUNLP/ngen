import React from "react";
import { Navigate } from "react-router-dom";
import { useSelector } from "react-redux";

const PermissionGuard = ({ permissions = [], children }) => {
  const account = useSelector((state) => state.account);
  const { isLoggedIn, user } = account;
  const userPermissions = user?.permissions || [];
  const isSuperAdmin = user?.is_superuser || false;

  if (!isLoggedIn) {
    return <Navigate to="/login" />;
  }

  // Like the menu and the buttons: only a superuser passes without the
  // permissions; the api refuses a staff user without them anyway
  const hasPermission = permissions.every((perm) => userPermissions.includes(perm));

  if (!isSuperAdmin && !hasPermission) {
    return <Navigate to="/unauthorized" />;
  }

  return children;
};

export default PermissionGuard;
