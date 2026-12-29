import React, { useEffect, useState } from "react";
import { Button, Col, Form, Row } from "react-bootstrap";
import { validateContact, validateName, validateSelect } from "../../../utils/validators/contact";
import FormContactSelectUsername from "./FormContactSelectUSername";
import { getMinifiedPriority } from "../../../api/services/priorities";
import { getMinifiedUser } from "../../../api/services/users";
import SelectLabel from "../../../components/Select/SelectLabel";
import { useTranslation } from "react-i18next";
import CrudButton from "components/Button/CrudButton";

const FormCreateContact = (props) => {
  // props: name, setName, role, setRole, priority, setPriority, type, setType, contact, setContact, keypgp, setKey, ifConfirm, ifCancel,
  // original (the stored contact, when editing)
  const [validContact, setValidContact] = useState(false);
  const [prioritiesOption, setPrioritiesOption] = useState([]);
  const [userOptions, setUserOptions] = useState([]);
  const { t } = useTranslation();

  const [selectPriority, setSelectPriority] = useState("");
  const [selectRole, setSelectRole] = useState("");
  const [selectType, setSelectType] = useState("");
  const [selectUsers, setSelectUsers] = useState([]);

  useEffect(() => {
    getMinifiedPriority()
      .then((response) => {
        let listPriority = response.map((priority) => {
          return { value: priority.url, label: priority.name };
        });
        setPrioritiesOption(listPriority);
      })
      .catch((error) => {
        console.log(error);
      });

    getMinifiedUser()
      .then((response) => {
        let listUser = response.map((user) => {
          return { value: user.url, label: user.username };
        });
        setUserOptions(listUser);
      })
      .catch((error) => {
        console.log(error);
      });
  }, []);

  useEffect(() => {
    if (prioritiesOption.length > 0) {
      prioritiesOption.forEach((item) => {
        if (item.value === props.priority) {
          setSelectPriority({ label: item.label, value: item.value });
        }
      });
    }
    if (roleOptions.length > 0) {
      roleOptions.forEach((item) => {
        if (item.value === props.role) {
          setSelectRole({ label: item.label, value: item.value });
        }
      });
    }
    if (typeOptions.length > 0) {
      typeOptions.forEach((item) => {
        if (item.value === props.type) {
          setSelectType({ label: item.label, value: item.value });
        }
      });
    }
    if (userOptions.length > 0 && props.users?.length > 0) {
      const selected = userOptions.filter((item) => props.users.includes(item.value));
      setSelectUsers(selected);
    }
  }, [props]);

  const roleOptions = [
    {
      value: "technical",
      label: `${t("ngen.role.technical")}`
    },
    {
      value: "administrative",
      label: `${t("ngen.role.administrative")}`
    },
    {
      value: "abuse",
      label: `${t("ngen.role.abuse")}`
    },
    {
      value: "notifications",
      label: `${t("ngen.role.notifications")}`
    },
    {
      value: "noc",
      label: `${t("ngen.role.noc")}`
    }
  ];

  const typeOptions = [
    {
      value: "email",
      label: `${t("ngen.contact.type.email")}`
    },
    {
      value: "telegram",
      label: `${t("ngen.contact.type.telegram")}`
    },
    {
      value: "phone",
      label: `${t("ngen.contact.type.phone")}`
    },
    {
      value: "uri",
      label: `${t("ngen.contact.type.uri")}`
    }
  ];

  return (
    <React.Fragment>
      <Form>
        <Row>
          <Col sm={12} lg={4}>
            <Form.Group controlId="Form.Contact.Name">
              <Form.Label>
                {t("ngen.name_one")} <b style={{ color: "red" }}>*</b>
              </Form.Label>
              <Form.Control
                type="nombre"
                placeholder={t("ngen.name_one")}
                maxLength="100"
                value={props.name ?? ""}
                onChange={(e) => props.setName(e.target.value)}
                isInvalid={!validateName(props.name)}
              />
            </Form.Group>
          </Col>
          <Col sm={12} lg={4}>
            <SelectLabel
              set={props.setRole}
              setSelect={setSelectRole}
              options={roleOptions}
              value={selectRole ?? ""}
              placeholder={t("ngen.role_one")}
              required={true}
            />
          </Col>
          <Col sm={12} lg={4}>
            <SelectLabel
              set={props.setPriority}
              setSelect={setSelectPriority}
              options={prioritiesOption}
              value={selectPriority ?? ""}
              placeholder={t("ngen.priority_one")}
              required={true}
            />
          </Col>
        </Row>
        <Row>
          <Col lg={4}>
            <SelectLabel
              set={props.setType}
              setSelect={setSelectType}
              options={typeOptions}
              value={selectType ?? ""}
              placeholder={t("ngen.type")}
              required={true}
            />
          </Col>
          <Col lg={8}>
            <FormContactSelectUsername
              selectedType={props.type}
              contact={props.contact}
              value={props.contact ?? ""}
              setContact={props.setContact}
              setValidContact={setValidContact}
              original={props.original}
            />
          </Col>
        </Row>
        <Row>
          <Form.Group controlId="Form.Contact.Key">
            <Form.Label>{t("ngen.public.key")}</Form.Label>
            <Form.Control
              type="string"
              placeholder={t("ngen.key.placeholder")}
              value={props.keypgp ?? ""}
              maxLength="255"
              onChange={(e) => {
                props.setKey(e.target.value);
              }}
            />
          </Form.Group>
        </Row>
        <Row>
          <Col>
            <Col sm={12} lg={4}>
              <SelectLabel
                set={props.setUsers}
                setSelect={setSelectUsers}
                options={userOptions}
                value={selectUsers ?? ""}
                placeholder={t("ngen.user")}
                isMulti={true}
              />
            </Col>
          </Col>
        </Row>
        <Form.Group>
          {props.name !== "" &&
          validateName(props.name) &&
          validateSelect(props.role) &&
          validateSelect(props.priority) &&
          validateSelect(props.type) &&
          validateContact(props.contact) &&
          validContact ? (
            <>
              <Button variant="primary" onClick={props.ifConfirm}>
                {t("button.save")}
              </Button>
            </>
          ) : (
            <>
              <Button variant="primary" disabled>
                {t("button.save")}
              </Button>
            </>
          )}
          <CrudButton type="cancel" />
        </Form.Group>
      </Form>
    </React.Fragment>
  );
};

export default FormCreateContact;
