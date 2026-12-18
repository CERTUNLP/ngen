import React from "react";
import PropTypes from "prop-types";
import { Button } from "react-bootstrap";
import { Link, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import PermissionCheck from "components/Auth/PermissionCheck";
import { routePermissions } from "utils/permissions";

const CrudButton = ({
  type,
  name,
  onClick,
  disabled = false,
  to,
  state,
  permissions,
  checkPermRoute,
  text = "",
  optionalPermissions,
  title
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();

  if (checkPermRoute) {
    // Find the permissions for the route
    permissions = routePermissions(to);
    // If the route not exist, component will not be rendered
    if (permissions === false) {
      return null;
    }
  }

  const button = {
    create: {
      class: text ? "text-capitalize" : "text-capitalize",
      variant: "outline-primary",
      title: t("crud.add") + " " + name,
      icon: "fa fa-plus",
      text: text ? text : t("crud.add") + " " + name
    },
    read: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-primary",
      title: t("crud.detail"),
      icon: "fas fa-search-plus",
      text: text ? text : ""
    },
    edit: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-warning",
      title: t("crud.edit"),
      icon: "fa fa-edit",
      text: text ? text : ""
    },
    delete: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-danger",
      title: t("crud.delete"),
      icon: "fas fa-trash-alt",
      text: text ? text : ""
    },
    download: {
      class: text ? "text-capitalize" : "text-capitalize",
      variant: "outline-danger",
      title: t("crud.download") + " " + name,
      icon: "fa fa-download",
      text: text ? text : t("crud.download") + " " + name
    },
    plus: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-primary",
      title: t("crud.add"),
      icon: "fa fa-plus",
      text: text ? text : ""
    },
    check: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-primary",
      title: t("crud.check"),
      icon: "fa fa-check",
      text: text ? text : ""
    },
    solve: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-success",
      title: t("ngen.event.solved.mark"),
      icon: "fa fa-check",
      text: text ? text : ""
    },
    unsolve: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-secondary",
      title: t("ngen.event.solved.unmark"),
      icon: "fas fa-undo",
      text: text ? text : ""
    },
    save: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-primary",
      title: t("crud.save"),
      icon: "fa fa-save",
      text: text ? text : ""
    },
    cancel: {
      class: text ? "text-capitalize" : "text-capitalize",
      variant: "primary",
      title: t("button.cancel"),
      icon: "",
      onClick: () => navigate(-1),
      text: text ? text : t("button.cancel")
    },
    copy: {
      class: text ? "text-capitalize" : "btn-icon btn-rounded",
      variant: "outline-secondary",
      title: t("crud.copy"),
      icon: "fas fa-copy",
      text: text ? text : ""
    },
    goto: {
      class: "btn-icon",
      variant: "outline-primary border-transparent",
      title: `${t("crud.goto")} ${t("crud.detail")} - ${text}`,
      icon: " 	fas fa-arrow-right",
      text: "",
    },
  };

  let component = (
    <Button
      className={button[type].class + " " + (disabled ? "btn-secondary disabled" : "")}
      variant={!disabled ? button[type].variant : ""}
      title={title || button[type].title}
      aria-label={button[type].text ? undefined : title || button[type].title}
      disabled={disabled}
      onClick={button[type].onClick ? button[type].onClick : onClick}
    >
      { button[type].icon ? <i className={button[type].icon} /> : "" }
      {" " + button[type].text}
    </Button>
  );

  if (to && !disabled) {
    component = (
      <Link to={to} state={state}>
        {component}
      </Link>
    );
  }

  return (
    <PermissionCheck permissions={permissions} optionalPermissions={optionalPermissions}>
      {component}
    </PermissionCheck>
  );
};

CrudButton.propTypes = {
  type: PropTypes.string.isRequired,
  name: PropTypes.string,
  onClick: PropTypes.func,
  disabled: PropTypes.oneOfType([PropTypes.bool, PropTypes.string, PropTypes.object]),
  to: PropTypes.string,
  state: PropTypes.oneOfType([PropTypes.object, PropTypes.string]),
  permissions: PropTypes.oneOfType([PropTypes.string, PropTypes.arrayOf(PropTypes.string)]),
  checkPermRoute: PropTypes.bool,
  text: PropTypes.string,
  optionalPermissions: PropTypes.oneOfType([PropTypes.string, PropTypes.arrayOf(PropTypes.string)]),
  title: PropTypes.string
};

export default CrudButton;
