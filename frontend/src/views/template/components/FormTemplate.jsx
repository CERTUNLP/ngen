import React, { useEffect, useMemo, useState } from "react";
import { Button, Card, Col, Form, Row } from "react-bootstrap";
import { postStringIdentifier } from "../../../api/services/stringIdentifier";
import SelectComponent from "../../../components/Select/SelectComponent";
import setAlert from "../../../utils/setAlert";
import { useTranslation } from "react-i18next";
import CrudButton from "components/Button/CrudButton";

const FormTemplate = (props) => {
  const lifeCicle = useMemo(
    () => [
      { value: "manual", label: "Manual" },
      { value: "auto", label: "Auto" },
      { value: "auto_open", label: "auto_open" },
      { value: "auto_close", label: "auto_close" }
    ],
    []
  );

  const [showErrorMessage, setShowErrorMessage] = useState(false);
  const { t } = useTranslation();
  const [selectPriority, setSelectPriority] = useState();
  const [selectTlp, setSelectTlp] = useState();
  const [selectTaxonomy, setSelectTaxonomy] = useState();
  const [selectFeed, setSelectFeed] = useState();
  const [selectState, setSelectState] = useState();
  const [selectLifeCicle, setSelectLifeCicle] = useState();

  useEffect(() => {
    if (props.tlp.length > 0) {
      props.tlp.forEach((item) => {
        if (item.value === props.body.case_tlp) {
          setSelectTlp({ label: item.label, value: item.value });
        }
      });
    }
    if (props.taxonomy.length > 0) {
      props.taxonomy.forEach((item) => {
        if (item.value === props.body.event_taxonomy) {
          setSelectTaxonomy({ label: item.label, value: item.value });
        }
      });
    }
    if (props.feeds.length > 0) {
      props.feeds.forEach((item) => {
        if (item.value === props.body.event_feed) {
          setSelectFeed({ label: item.label, value: item.value });
        }
      });
    }
    if (props.priorities.length > 0) {
      props.priorities.forEach((item) => {
        if (item.value === props.body.case_priority) {
          setSelectPriority({ label: item.label, value: item.value });
        }
      });
    }
    if (props.states.length > 0) {
      props.states.forEach((item) => {
        if (item.value === props.body.case_state) {
          setSelectState({ label: item.label, value: item.value });
        }
      });
    }
    if (lifeCicle.length > 0) {
      lifeCicle.forEach((item) => {
        if (item.value === props.body.case_lifecycle) {
          setSelectLifeCicle({ label: item.label, value: item.value });
        }
      });
    }
  }, [
    props.priorities,
    props.states,
    props.tlp,
    props.taxonomy,
    props.feeds,
    lifeCicle,
    props.body.event_feed,
    props.body.event_taxonomy,
    props.body.case_lifecycle,
    props.body.case_state,
    props.body.case_tlp,
    props.body.case_priority
  ]);

  const completeFieldStringIdentifier = (event) => {
    if (event.target.value !== "") {
      postStringIdentifier(event.target.value)
        .then((response) => {
          setShowErrorMessage(response.data.artifact_type === "OTHER");
        })
        .catch((error) => {
          if (error.response?.status === 403) {
            // the identification was refused, not the address
            setShowErrorMessage(false);
            setAlert(t("error.stringidentifier.forbidden"), "error");
          } else {
            console.log(error);
          }
        })
        .finally(() => { });
    }

    if (event.target.value === "") {
      setShowErrorMessage(false);
    }
    props.setBody({ ...props.body, [event.target.name]: event.target.value });
  };

  const completeField1 = (nameField, event, setOption) => {
    if (event) {
      props.setBody({
        ...props.body,
        [nameField]: event.value
      });
    } else {
      props.setBody({
        ...props.body,
        [nameField]: ""
      });
    }
    setOption(event);
  };

  return (
    <React.Fragment>
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.event_given")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <Form>
            <Row>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.taxonomy_one")}
                  options={props.taxonomy}
                  value={selectTaxonomy}
                  nameField="event_taxonomy"
                  onChange={completeField1}
                  placeholder={t("ngen.taxonomy.one.select")}
                  setOption={setSelectTaxonomy}
                  required={true}
                />
              </Col>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.feed.information")}
                  options={props.feeds}
                  value={selectFeed}
                  nameField="event_feed"
                  onChange={completeField1}
                  placeholder={t("ngen.feed.information.select")}
                  setOption={setSelectFeed}
                  required={true}
                />
              </Col>
            </Row>
          </Form>
        </Card.Body>
      </Card>
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.affectedResources")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <Form.Label>
            {t("cidr.domain.email")}
            <b style={{ color: "red" }}>*</b>
          </Form.Label>
          <Row>
            <Col sm={12} lg={6}>
              <Form.Group controlId="formGridAddress1">
                <Form.Control
                  placeholder={t("ngen.enter.ipv4.ipv6.domain.email")}
                  maxLength="255"
                  value={props.body.address_value}
                  onChange={(e) => completeFieldStringIdentifier(e)}
                  isInvalid={showErrorMessage}
                  name="address_value"
                />
                {showErrorMessage ? <div className="invalid-feedback"> {t("error.ipv4.ipv6.domain")}</div> : ""}
              </Form.Group>
            </Col>
          </Row>
        </Card.Body>
      </Card>
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.case.create")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <Form>
            <Row>
              <Col sm={12} lg={3}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.lifecycle_one")}
                  options={lifeCicle}
                  value={selectLifeCicle}
                  nameField="case_lifecycle"
                  onChange={completeField1}
                  placeholder={t("ngen.lifecycle.select")}
                  setOption={setSelectLifeCicle}
                  required={true}
                />
              </Col>
              <Col sm={12} lg={3}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.state_one")}
                  options={props.states}
                  value={selectState}
                  nameField="case_state"
                  onChange={completeField1}
                  placeholder={t("ngen.state.select")}
                  setOption={setSelectState}
                  required={true}
                />
              </Col>
              <Col sm={12} lg={3}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.tlp")}
                  options={props.tlp}
                  value={selectTlp}
                  nameField="case_tlp"
                  onChange={completeField1}
                  placeholder={t("ngen.template.empty_tlp_desc")}
                  setOption={setSelectTlp}
                />
              </Col>
              <Col sm={12} lg={3}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.priority_one")}
                  options={props.priorities}
                  value={selectPriority}
                  nameField="case_priority"
                  onChange={completeField1}
                  placeholder={t("ngen.template.empty_priority_desc")}
                  setOption={setSelectPriority}
                />
              </Col>
            </Row>
          </Form>
        </Card.Body>
      </Card>
      {props.body.event_taxonomy !== "-1" &&
        props.body.event_feed !== "-1" &&
        props.body.address_value !== "" &&
        props.body.case_state !== "-1" &&
        !showErrorMessage ? (
        <Button variant="primary" onClick={props.createTemplate}>
          {t("button.save")}
        </Button>
      ) : (
        <Button variant="primary" disabled>
          {t("button.save")}
        </Button>
      )}

      <CrudButton type="cancel" />
    </React.Fragment>
  );
};

export default FormTemplate;
