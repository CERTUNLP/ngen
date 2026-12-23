import React, { useEffect, useRef, useState } from "react";
import { Button, Card, Col, Form, Row } from "react-bootstrap";
import CrudButton from "components/Button/CrudButton";
import SelectComponent from "components/Select/SelectComponent";
import { postArtifact } from "api/services/artifact";
import { postStringIdentifier } from "api/services/stringIdentifier";
import { getEvent, patchEvent, putEvent, simulateEvent } from "api/services/events";
import Alert from "components/Alert/Alert";
import setAlert from "utils/setAlert";
import { getMinifiedState } from "api/services/states";
import ModalCreateCase from "views/case/ModalCreateCase";
import ModalReadCase from "views/case/ModalReadCase";
import ModalListCase from "views/case/ModalListCase";
import CreateArtifactModal from "views/artifact/CreateArtifactModal";
import CreateTagModal from "views/tag/components/CreateTagModal";
import SelectTag from "components/Select/SelectTag";
import SelectArtifact from "components/Select/SelectArtifact";
import { getCase } from "api/services/cases";
import SmallCaseTable from "views/case/components/SmallCaseTable";
import EvidenceCard from "components/UploadFiles/EvidenceCard";
import PermissionCheck from "components/Auth/PermissionCheck";
import SmallTodoTable from "./SmallTodoTable";
import TlpComponent from "views/tanstackquery/TlpComponent";
import TaxonomyComponent from "views/tanstackquery/TaxonomyComponent";
import FeedComponent from "views/tanstackquery/FeedComponent";
import PriorityComponent from "views/tanstackquery/PriorityComponent";
import StateComponent from "views/tanstackquery/StateComponent";
import { getEvidence } from "api/services/evidences";
import { useTranslation } from "react-i18next";
// import { postTag } from "api/services/tags";
import Modal from "react-bootstrap/Modal";

const FormEvent = (props) => {
  // Lets the save button of the form flush the pending playbook todos too
  const todosRef = useRef(null);
  const [date, setDate] = useState(
    props.body.date
      ? props.body.date.substring(0, 16)
      : props.body.date === null
        ? ""
        : getCurrentDateTime()
  );
  const [artifactsValueLabel, setArtifactsValueLabel] = useState([]);
  const [modalCreate, setModalCreate] = useState(false);
  const [typeArtifact, setTypeArtifact] = useState("0");
  const [value, setValue] = useState("");
  const [tagsValueLabel, setTagsValueLabel] = useState([]);
  const [modalCreateTag, setModalCreateTag] = useState(false);
  const [colorTag, setColorTag] = useState("#00ffff");
  const [valueTag, setValueTag] = useState("");
  const [showAlert, setShowAlert] = useState(false);
  const [showErrorMessage, setShowErrorMessage] = useState(false);
  const [simulationResult, setSimulationResult] = useState({});
  const [showSimulationResultMergeModal, setShowSimulationResultMergeModal] = useState(false);
  const [showSimulationResultTemplateModal, setShowSimulationResultTemplateModal] = useState(false);
  const [showNotesPreview, setShowNotesPreview] = useState(false);

  //modal create case
  const [showModalCase, setShowModalCase] = useState(false);
  const [showModalListCase, setShowModalListCase] = useState(false);

  const [priorityFilter, setPriorityFilter] = useState("");
  const [tlpFilter, setTlpFilter] = useState("");
  const [stateFilter, setStateFilter] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [wordToSearch, setWordToSearch] = useState("");

  const [selectedCases, setSelectedCases] = useState([]);

  const caseItem = {
    lifecycle: "", //required
    priority: "", //required
    tlp: "", //required
    state: "", //required
    date: null, //required
    name: "",
    parent: null,
    assigned: null,
    attend_date: null, //imprime la hora actual +3horas
    solve_date: null,
    evidence: []
  };
  const [selectPriority, setSelectPriority] = useState();
  const [selectTlp, setSelectTlp] = useState();
  const [selectTaxonomy, setSelectTaxonomy] = useState();
  const [selectFeed, setSelectFeed] = useState();
  const [selectCase, setSelectCase] = useState("");
  const [states, setStates] = useState([]); //multiselect
  const [allStates, setAllStates] = useState({}); //multiselect
  const [caseTable, setCaseTable] = useState(undefined);

  const [modalShowCase, setModalShowCase] = useState(false);
  const [caseToLink, setCaseToLink] = useState({});
  const [caseSelectedFromTheList, setCaseSelectedFromTheList] = useState({});
  const [tableDetail, setTableDetail] = useState(false);

  const { t } = useTranslation();

  useEffect(() => {
    // Función para obtener los datos de todas las evidencias
    const fetchAllEvidences = async () => {
      try {
        // Esperar a que todas las promesas de getEvidence se resuelvan
        const responses = await Promise.all(props.body.evidence.map((url) => getEvidence(url)));
        // Extraer los datos de las respuestas
        const data = responses.map((response) => response.data);
        // Actualizar el estado con los datos de todas las evidencias
        props.evidence.forEach((evidence) => {
          if (evidence.url === undefined) {
            data.push(evidence);
          }
        });

        props.setEvidence(data);
      } catch (error) {
        console.error("Error fetching evidence data:", error);
      }
    };

    // Llamar a la función para obtener los datos de las evidencias
    fetchAllEvidences();
  }, [props.body.evidence]);

  useEffect(() => {
    getMinifiedState()
      .then((response) => {
        let list = [];
        let dicState = {};
        response.forEach((stateItem) => {
          list.push({ value: stateItem.url, label: stateItem.name });
          dicState[stateItem.url] = stateItem.name;
        });
        setAllStates(dicState);
        setStates(list);
      })
      .catch((error) => {
        console.log(error);
      });
  }, []);



  useEffect(() => {
    if (props.body.case) {
      getCase(props.body.case)
        .then((response) => {
          setCaseTable(response.data);
        })
        .catch((error) => {
          console.log(error);
        });
    }
  }, [props.body.case]);


  useEffect(() => {
    if (
      Object.keys(props.priorityNames).length !== 0 &&
      Object.keys(props.tlpNames).length !== 0 &&
      Object.keys(allStates).length !== 0 &&
      Object.keys(props.userNames).length !== 0 &&
      caseTable !== undefined
    ) {
      setCaseToLink({
        value: caseTable.url,
        name: caseTable.name,
        date: caseTable.date,
        priority: props.priorityNames[caseTable.priority],
        tlp: caseTable.tlp ? props.tlpNames[caseTable.tlp].name : "",
        state: allStates[caseTable.state],
        user: props.userNames[caseTable.user_creator]
      });
    }

    if (props.tlp.length > 0) {
      props.tlp.forEach((item) => {
        if (item.value === props.body.tlp) {
          setSelectTlp({ label: item.label, value: item.value });
        }
      });
    }
    if (props.taxonomy.length > 0) {
      props.taxonomy.forEach((item) => {
        if (item.value === props.body.taxonomy) {
          setSelectTaxonomy({ label: item.label, value: item.value });
        }
      });
    }
    if (props.feeds.length > 0) {
      props.feeds.forEach((item) => {
        if (item.value === props.body.feed) {
          setSelectFeed({ label: item.label, value: item.value });
        }
      });
    }
    if (props.priorities.length > 0) {
      props.priorities.forEach((item) => {
        if (item.value === props.body.priority) {
          setSelectPriority({ label: item.label, value: item.value });
        }
      });
    }
  }, [props.priorityNames, props.tlpNames, props.userNames, allStates, caseTable]);

  useEffect(() => {
    let listDefaultArtifact = props.listArtifact
      .filter((elemento) => props.body.artifacts.includes(elemento.value))
      .map((elemento) => ({
        value: elemento.value,
        label: elemento.label
      }));

    setArtifactsValueLabel(listDefaultArtifact);
  }, [props.body.artifacts, props.listArtifact]);

  useEffect(() => {
    let listDefaultTag = props.listTag
      .filter((elemento) => props.body.tags.includes(elemento.name))
      .map((elemento) => ({
        name: elemento.name,
        slug: elemento.slug,
        color: elemento.color,
        value: elemento.name,
        label: elemento.name
      }));

    setTagsValueLabel(listDefaultTag);
  }, [props.body.tags, props.listTag]);

  useEffect(() => {
    simulate();
  }, [props.body.tlp, props.body.taxonomy, props.body.feed, props.body.priority, props.body.avoid_auto_merge]);

  const simulate = () => {
    if (filledFields()) {
      setSimulationResult({});
      // copio props.body, saco reporter, date y parent como claves y envio a simulateevent
      let body = { ...props.body };
      delete body.reporter;
      delete body.date;
      delete body.parent;
      simulateEvent(body)
        .then((response) => {
          setSimulationResult(response.data);
          // setShowSimulationResult(true);
        })
        .catch((error) => {
          console.log(error);
        });
    }
  };

  const completeFieldStringIdentifier = (event) => {
    setShowErrorMessage(true);
    if (event.target.value !== "") {
      props.body.address_value = event.target.value;
      postStringIdentifier(event.target.value)
      .then((response) => {
          let error = response.data.artifact_type === "OTHER" || response.data.artifact_type === "EMAIL";
          setShowErrorMessage(error);
          if (!error) {
            simulate();
          }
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
        .finally(() => {});
    }

    if (event.target.value === "") {
      setShowErrorMessage(false); //para que no aparesca en rojo si esta esta el input vacio en el formulario
    }
    props.setBody({ ...props.body, [event.target.name]: event.target.value });
  };

  const completeField = (event) => {
    props.setBody({
      ...props.body,
      [event.target.name]: event.target.value
    });
  };

  const selectArtifact = (event) => {
    props.setBody({
      ...props.body,
      ["artifacts"]: event.map((e) => {
        return e.value;
      })
    });
  };

  const selectTag = (event) => {
    props.setBody({
      ...props.body,
      ["tags"]: event.map((e) => {
        return e.name;
      })
    });
  };

  const modalCaseDetail = (url, name, date, priority, tlp, state, user) => {
    localStorage.setItem("case", url);
    setModalShowCase(true);
    setShowModalListCase(false);
    localStorage.setItem("navigation", false);
    localStorage.setItem("button return", false);
    setCaseSelectedFromTheList({
      value: url,
      name: name,
      date: date,
      priority: priority,
      tlp: tlp,
      state: state,
      user: user
    });
  };

  const handleClickRadio = (event, url, name, date, priority, tlp, state, user) => {
    const selectedId = event.target.id;
    if (selectedCases) {
      // Si es radio button, solo debe haber uno seleccionado
      setSelectedCases([selectedId]);
    } else {
      // Si es checkbox, permitir selección múltiple
      setSelectedCases((prevSelected) =>
        prevSelected.includes(selectedId) ? prevSelected.filter((id) => id !== selectedId) : [...prevSelected, selectedId]
      );
    }
    setCaseSelectedFromTheList({
      value: url,
      name: name,
      date: date,
      priority: priority,
      tlp: tlp,
      state: state,
      user: user
    });
  };

  const resetShowAlert = () => {
    setShowAlert(false);
  };

  const createArtifact = () => {
    //postArtifact(typeArtifact, Math.floor(value)) por que use un Math.floor(value) no me acuerdo
    postArtifact(typeArtifact, value)
      .then((response) => {
        props.setContactsCreated(response); //
        setModalCreate(false); //
        setTypeArtifact("-1");
        setValue("");
      })
      .catch((error) => {
        console.log(error);
      })
      .finally(() => {
        setModalCreate(false);
      });
  };

  const createTag = (data) => {
    props.updateTags(data?.url);
    if (data) {
      props.setBody({
        ...props.body,
        tags: [...props.body.tags, data.name]
      });
    }
    setModalCreateTag(false);
  };

  const modalCase = () => {
    //setId
    setShowModalCase(true);
  };

  const modalListCase = () => {
    setShowModalListCase(true);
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

  const returnToListOfCases = () => {
    setShowModalListCase(true);
    setModalShowCase(false);
  };

  const linkCaseToEvent = () => {
    completeField1("case", caseSelectedFromTheList, setSelectCase);
    setCaseToLink(caseSelectedFromTheList);
    setShowModalListCase(false);
    setModalShowCase(false);
    setCurrentPage(1);
    setTlpFilter("");
    setPriorityFilter("");
    setStateFilter("");
    setWordToSearch("");
  };

  function getCurrentDateTime() {
    const now = new Date();
    const year = now.getUTCFullYear();
    const month = (now.getUTCMonth() + 1).toString().padStart(2, "0");
    const day = now.getUTCDate().toString().padStart(2, "0");
    const hours = now.getUTCHours().toString().padStart(2, "0");
    const minutes = now.getUTCMinutes().toString().padStart(2, "0");
    return `${year}-${month}-${day}T${hours}:${minutes}`;
  }

  function closeModal() {
    setShowModalListCase(false);
    setCurrentPage(1);
    setTlpFilter("");
    setPriorityFilter("");
    setStateFilter("");
    setWordToSearch("");
  }

  const filledFields = () => {
    return props.body.tlp !== "" && props.body.taxonomy !== "" && props.body.feed !== "" && props.body.priority !== "" && props.body.address_value !== "";
  }

  const tableCaseDetail = (url, name, date, priority, tlp, state, user) => {
    localStorage.setItem("case", url);
    setModalShowCase(true);
    setTableDetail(true);
    localStorage.setItem("navigation", false);
    localStorage.setItem("button return", false);
    setCaseToLink({
      value: url,
      name: name,
      date: date,
      priority: priority,
      tlp: tlp,
      state: state,
      user: user
    });
  };

  const closeModalDetail = () => {
    setModalShowCase(false);
    setTableDetail(false);
  };
  const deleteCaseFromForm = () => {
    setCaseToLink({});
    setSelectedCases([]);
    setCaseTable(undefined);
    props.setBody({ ...props.body, case: "" });
  };

  const saveEventAndTodos = () => {
    // The todos are their own resource: they are saved first so that saving the
    // event never leaves the edits of the card silently behind
    Promise.resolve(todosRef.current?.savePending()).finally(() => props.createEvent());
  };

  return (
    <div>
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("menu.principal")}</Card.Title>
        </Card.Header>
        <Alert showAlert={showAlert} resetShowAlert={resetShowAlert} />
        <Card.Body>
          <Form>
            <Row>
              <Col sm={12} lg={4}>
                <Form.Group controlId="formGridAddress1">
                  <Form.Label>
                    {t("date.one")}
                    <i className="text-muted ms-1" style={{ fontSize: "0.85rem" }}>({t("date.optional")})</i>
                  </Form.Label>
                  <Form.Control
                    type="datetime-local"
                    maxLength="150"
                    value={date}
                    isInvalid={date && new Date(date) > new Date(getCurrentDateTime())}
                    onChange={(e) => {
                      const val = e.target.value;
                      completeField({ target: { name: "date", value: val || null } });
                      setDate(val);
                    }}
                    name="date"
                  />
                  {date && new Date(date) > new Date(getCurrentDateTime()) ? <div className="invalid-feedback">{t("date.invalid")}</div> : ""}
                </Form.Group>
              </Col>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.tlp")}
                  options={props.tlp}
                  value={selectTlp}
                  nameField="tlp"
                  onChange={completeField1}
                  placeholder={t("ngen.tlp.select")}
                  setOption={setSelectTlp}
                  required={true}
                />
              </Col>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.taxonomy_one")}
                  options={props.taxonomy}
                  value={selectTaxonomy}
                  nameField="taxonomy"
                  onChange={completeField1}
                  placeholder={t("ngen.taxonomy.one.select")}
                  setOption={setSelectTaxonomy}
                  required={true}
                />
              </Col>
            </Row>
            <Row>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.feed.information")}
                  options={props.feeds}
                  value={selectFeed}
                  nameField="feed"
                  onChange={completeField1}
                  placeholder={t("ngen.feed.information.select")}
                  setOption={setSelectFeed}
                  required={true}
                  disabled={props.body.children.length > 0 && props.body.children.length > 0 ? true : false}
                />
              </Col>
              <Col sm={12} lg={4}>
                <SelectComponent
                  controlId="exampleForm.ControlSelect1"
                  label={t("ngen.priority_other")}
                  options={props.priorities}
                  value={selectPriority}
                  nameField="priority"
                  onChange={completeField1}
                  placeholder={t("ngen.priority.select")}
                  setOption={setSelectPriority}
                  required={true}
                />
              </Col>
            </Row>
            <Form.Group controlId="formGridNotes">
              <div className="d-flex align-items-center gap-2">
                <Form.Label className="mb-0">{t("notes")}</Form.Label>
                <Button
                  variant="outline-secondary"
                  size="sm"
                  disabled={!props.body.notes}
                  onClick={() => setShowNotesPreview(true)}
                >
                  <i className="fas fa-eye me-1" />
                  {t("w.preview")}
                </Button>
              </div>
              <Form.Control
                as="textarea"
                placeholder={t("ngen.notes.placeholder")}
                value={props.body.notes || ""}
                onChange={(e) => completeField(e)}
                name="notes"
                className="mt-1"
              />
              <span style={{ color: "gray", fontSize: "0.8em" }}>{t("w.text.as.html")}</span>
            </Form.Group>
            <p />
          </Form>
        </Card.Body>
      </Card>
      {props.disableCardArtifacts ? (
        ""
      ) : (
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
                    maxLength="150"
                    value={props.body.address_value}
                    disabled={props.body.children.length > 0 && props.body.children.length > 0 ? true : false}
                    onChange={(e) => completeFieldStringIdentifier(e)}
                    isInvalid={showErrorMessage}
                    name="address_value"
                  />
                  {showErrorMessage ? <div className="invalid-feedback"> {t("error.ipv4.ipv6.domain.email")}</div> : ""}
                </Form.Group>
              </Col>
            </Row>
          </Card.Body>
        </Card>
      )}
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.tag_other")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <Form>
            <Form.Group controlId="formGridAddress1">
              <Row>
                <Col sm={12} lg={9}>
                  <SelectTag value={tagsValueLabel} onChange={selectTag} options={props.listTag} />
                </Col>
                <Col sm={12} lg={3}>
                  <CrudButton type="create" name={t("ngen.tag_one")} onClick={() => setModalCreateTag(true)} />
                </Col>
              </Row>
            </Form.Group>
          </Form>
        </Card.Body>
      </Card>
      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.artifact_other")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <Form>
            <Form.Group controlId="formGridAddress1">
              <Row>
                <Col sm={12} lg={9}>
                  <SelectArtifact
                    value={artifactsValueLabel}
                    onChange={selectArtifact}
                    options={props.listArtifact}
                  />
                </Col>
                <Col sm={12} lg={3}>
                  <CrudButton type="create" name={t("ngen.artifact_one")} onClick={() => setModalCreate(true)} />
                </Col>
              </Row>
            </Form.Group>
          </Form>
        </Card.Body>
      </Card>
      {props.disableCardCase ? (
        ""
      ) : (
        <SmallCaseTable
          readCase={caseToLink.value}
          modalCaseDetail={tableCaseDetail}
          modalCase={modalCase}
          modalListCase={modalListCase}
          deleteCaseFromForm={deleteCaseFromForm}
          disableCreateButton={() => { return caseTable !== undefined }}
          disableLinkButton={() => { return caseTable !== undefined }}
        />
      )}

      {props.disableCardEvidence ? (
        ""
      ) : (
        // A network admin reads the evidence and does not add or delete it:
        // in their views the card has no upload or delete controls
        <EvidenceCard
          evidences={props.evidence}
          setEvidences={props.setEvidence}
          setUpdateCase={props.setUpdateEvidence}
          updateCase={props.updateEvidence}
          disableDragAndDrop={Boolean(props.asNetworkAdmin)}
          disableDelete={Boolean(props.asNetworkAdmin)}
        />
      )}

      {/* Only on edition, an event being created has no todos yet. Network
          admins are left out, as they are on the event detail */}
      {!props.asNetworkAdmin && (
        <PermissionCheck permissions={["view_todotask"]}>
          <SmallTodoTable ref={todosRef} eventId={props.eventId} />
        </PermissionCheck>
      )}

      <Card>
        <Card.Header>
          <Card.Title as="h5">{t("ngen.event.simulation.card.title")}</Card.Title>
        </Card.Header>
        <Card.Body>
          <div className="simulation-container">
            {/* checkbox avoid merge event */}
            <Form.Group className="mb-3">
              <Form.Check
                type="checkbox"
                id="avoid-auto-merge"
                label={t("ngen.event.avoid_auto_merge")}
                checked={props.body.avoid_auto_merge}
                onChange={(e) => {
                  props.setBody({
                    ...props.body,
                    avoid_auto_merge: e.target.checked
                  });
                }}
              />
            </Form.Group>
            {!filledFields() || showErrorMessage ? (
              // CASO 1: Campos incompletos
              <div className="alert alert-info">
                <strong>{t("ngen.event.simulation.incomplete_fields_warning")}</strong>
              </div>
            ) : (
              // CASO 2: Campos completos - Mostrar tipo de ejecución
              <div className="simulation-actions">
                {simulationResult?.applies_merge ? (
                  <div className="alert alert-warning" onClick={() => setShowSimulationResultMergeModal(true)} style={{cursor: 'pointer'}}>
                    <strong>{t("ngen.event.simulation.will_merge_title")}</strong>
                  </div>
                ) : (
                  <div className="alert alert-secondary">
                    <strong>{t("ngen.event.simulation.will_not_merge")}</strong>
                  </div>
                )}
                {simulationResult?.applies_template ? (
                  simulationResult.applies_merge ? (
                    <div className="alert alert-info" onClick={() => setShowSimulationResultMergeModal(true)} style={{cursor: 'pointer'}}>
                      <strong>{t("ngen.event.simulation.matches_template_but_merges")}</strong>
                    </div>
                  ) : (
                  <div className="alert alert-primary" onClick={() => setShowSimulationResultTemplateModal(true)} style={{cursor: 'pointer'}}>
                    <strong>{t("ngen.event.simulation.will_use_template_title")}</strong>
                  </div>
                )):(
                  <div className="alert alert-secondary">
                    <strong>{t("ngen.event.simulation.does_not_match_template")}</strong>
                  </div>
                )}
              </div>
            )}
          </div>
        </Card.Body>
      </Card>

      <ModalCreateCase
        showModalCase={showModalCase}
        setShowModalCase={setShowModalCase}
        caseItem={caseItem}
        states={states}
        setCaseToLink={setCaseToLink}
        setSelectCase={setSelectCase}
        selectCase={selectCase}
        completeField1={completeField1}
        stateNames={allStates}
      />

      <ModalListCase
        stateNames={allStates}
        showModalListCase={showModalListCase}
        modalCaseDetail={modalCaseDetail}
        closeModal={closeModal}
        selectedCases={selectedCases}
        priorityNames={props.priorityNames}
        tlpNames={props.tlpNames}
        userNames={props.userNames}
        handleClickRadio={handleClickRadio}
        linkCaseToEvent={linkCaseToEvent}
        completeField1={completeField1}
        caseToLink={caseToLink}
        setSelectCase={setSelectCase}
        selectCase={selectCase}
        setShowModalListCase={setShowModalListCase}
        priorities={props.priorities}
        tlp={props.tlp}
        allStates={states}
        priorityFilter={priorityFilter}
        setPriorityFilter={setPriorityFilter}
        tlpFilter={tlpFilter}
        setTlpFilter={setTlpFilter}
        stateFilter={stateFilter}
        setStateFilter={setStateFilter}
        currentPage={currentPage}
        setCurrentPage={setCurrentPage}
        wordToSearch={wordToSearch}
        setWordToSearch={setWordToSearch}
        asNetworkAdmin={props.asNetworkAdmin}
      />

      <ModalReadCase
        modalShowCase={modalShowCase}
        tableDetail={tableDetail}
        closeModalDetail={closeModalDetail}
        returnToListOfCases={returnToListOfCases}
        linkCaseToEvent={linkCaseToEvent}
      />

      <CreateTagModal
        show={modalCreateTag}
        onHide={() => setModalCreateTag(false)}
        value={valueTag}
        setValue={setValueTag}
        colorTag={colorTag}
        setColorTag={setColorTag}
        createTag={createTag}
      />

      <CreateArtifactModal
        show={modalCreate}
        onHide={() => setModalCreate(false)}
        value={value}
        setValue={setValue}
        typeArtifact={typeArtifact}
        setTypeArtifact={setTypeArtifact}
        createArtifact={createArtifact}
      />

      {/* TODO: Replace this with single event modal */}
      <Modal show={showSimulationResultMergeModal} onHide={() => setShowSimulationResultMergeModal(false)}>
        <Modal.Header closeButton>
          <Modal.Title>{t("ngen.event.simulation.merge_modal_title")}</Modal.Title>
        </Modal.Header>
        <Modal.Body>
          <p>{t("ngen.event.simulation.merge_modal_message")}</p>
          
          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.uuid")}:</strong> 
            <span>{simulationResult?.simulated_event_data?.uuid}</span>
          </div>
          
          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("date.one")}:</strong> 
            <span>{simulationResult?.simulated_event_data?.date}</span>
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.tlp")}:</strong> 
            <TlpComponent tlp={simulationResult?.simulated_event_data?.tlp} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.taxonomy_one")}:</strong> 
            <TaxonomyComponent taxonomy={simulationResult?.simulated_event_data?.taxonomy} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.feed")}:</strong> 
            <FeedComponent feed={simulationResult?.simulated_event_data?.feed} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.priority_one")}:</strong> 
            <PriorityComponent priority={simulationResult?.simulated_event_data?.priority} />
          </div>

          <div className="d-flex align-items-center">
            <strong className="me-2">{t("notes")}:</strong> 
            <span>{simulationResult?.simulated_event_data?.notes}</span>
          </div>
        </Modal.Body>
        <Modal.Footer>
          <Button variant="secondary" onClick={() => setShowSimulationResultMergeModal(false)}>
            {t("button.close")}
          </Button>
        </Modal.Footer>
      </Modal>

      {/* TODO: Replace this with single templatecase modal */}
      <Modal show={showSimulationResultTemplateModal} onHide={() => setShowSimulationResultTemplateModal(false)}>
        <Modal.Header closeButton>
          <Modal.Title>{t("ngen.event.simulation.template_modal_title")}</Modal.Title>
        </Modal.Header>
        <Modal.Body>
          <p>{t("ngen.event.simulation.template_modal_message")}</p>
          

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.addressvalue")}:</strong> 
            <span>{simulationResult?.template?.address_value}</span>
          </div>
          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.taxonomy_one")}:</strong> 
            <TaxonomyComponent taxonomy={simulationResult?.template?.event_taxonomy} />
          </div>
          
          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.feed")}:</strong> 
            <FeedComponent feed={simulationResult?.template?.event_feed} />
          </div>
          

          <hr />

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.tlp")}:</strong> 
            <TlpComponent tlp={simulationResult?.template?.case_tlp} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.state_one")}:</strong> 
            <StateComponent state={simulationResult?.template?.case_state} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.priority_one")}:</strong> 
            <PriorityComponent priority={simulationResult?.template?.priority} />
          </div>

          <div className="d-flex align-items-center mb-1">
            <strong className="me-2">{t("ngen.lifecycle_one")}:</strong> 
            <span>{simulationResult?.template?.case_lifecycle}</span>
          </div>
        </Modal.Body>
        <Modal.Footer>
          <Button variant="secondary" onClick={() => setShowSimulationResultTemplateModal(false)}>
            {t("button.close")}
          </Button>
        </Modal.Footer>
      </Modal>

      <div className="button-container">
        {filledFields() && !showErrorMessage ? (
          <Button variant="success" onClick={saveEventAndTodos}>
            {t("button.save")}
          </Button>
        ):(<Button variant="secondary" disabled>{t("button.save")}</Button>)
        }
        <CrudButton type="cancel" />
      </div>

      <Modal size="lg" show={showNotesPreview} onHide={() => setShowNotesPreview(false)} centered>
        <Modal.Header closeButton>
          <Modal.Title>{t("notes")} — {t("w.preview")}</Modal.Title>
        </Modal.Header>
        <Modal.Body style={{ backgroundColor: "var(--bs-body-bg)", padding: "2rem" }}>
          <div dangerouslySetInnerHTML={{ __html: props.body.notes || "" }} />
        </Modal.Body>
        <Modal.Footer>
          <Button variant="secondary" onClick={() => setShowNotesPreview(false)}>
            {t("w.close")}
          </Button>
        </Modal.Footer>
      </Modal>

    </div>
  );
};

export default FormEvent;
