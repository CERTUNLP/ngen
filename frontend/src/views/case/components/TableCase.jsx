import React, { useEffect, useState } from "react";
import { Alert, Button, Form, Modal, Row, Spinner, Table } from "react-bootstrap";
import CrudButton from "components/Button/CrudButton";
import { deleteCase, markCaseEventsSolved, patchCaseState, unmarkCaseEventsSolved } from "api/services/cases";
import ModalConfirm from "components/Modal/ModalConfirm";
import Ordering from "components/Ordering/Ordering";
import LetterFormat from "components/LetterFormat";
import DateShowField from "components/Field/DateShowField";
import TagContainer from "components/Badges/TagContainer";
import ListDomain from "./ListDomain";
import { useTranslation } from "react-i18next";
import UuidField from "components/Field/UuidField";
import TlpComponent from "../../tanstackquery/TlpComponent";
import PriorityComponent from "../../tanstackquery/PriorityComponent";
import StateComponent from "../../tanstackquery/StateComponent";
import EventComponent from "views/tanstackquery/EventComponent";
import TaxonomyComponent from "views/tanstackquery/TaxonomyComponent";
import { getState } from "api/services/states";
import apiInstance from "api/api";
import setAlert from "utils/setAlert";
import { SolvedEventsBadge } from "components/Badges/SolvedBadge";
import { caseSolvedAction } from "utils/solvedMark";



const TableCase = ({
  setIfModify,
  cases,
  loading,
  setLoading,
  selectedCases,
  setSelectedCases,
  setOrder,
  order,
  priorityNames,
  stateNames,
  tlpNames,
  userNames,
  editColum,
  deleteColum,
  detailModal,
  modalCaseDetail,
  navigationRow,
  selectCase,
  handleClickRadio,
  setSelectCase,
  disableCheckbox,
  disableDate,
  disableName,
  disablePriority,
  disableTlp,
  disableNubersOfEvents,
  disableColumnTag,
  deleteColumForm,
  deleteCaseFromForm,
  disableColumOption,
  disableUuid,
  disableDateModified,
  disableEvents,
  disableCloseCase,
  basePath = ""
}) => {
  const [url, setUrl] = useState(null);
  const [modalDelete, setModalDelete] = useState(false);
  const [id, setId] = useState(null);

  //checkbox
  const [isCheckAll, setIsCheckAll] = useState(false);
  const [showFullUuid, setShowFullUuid] = useState(false);
  const [list, setList] = useState([]);
  const [showCloseCaseModal, setShowCloseCaseModal] = useState(false);
  const [closeCaseInfo, setCloseCaseInfo] = useState(null);
  const [closingCase, setClosingCase] = useState(false);
  const [solvedCases, setSolvedCases] = useState(new Set());
  // The case whose events are about to be marked or unmarked as solved, and what for
  const [solvedMarkInfo, setSolvedMarkInfo] = useState(null);
  const [changingSolvedMark, setChangingSolvedMark] = useState(false);

  const { t } = useTranslation();

  useEffect(() => {
    setList(cases);
    const stateUrlToCases = {};
    cases.forEach((c) => {
      if (c?.state) {
        if (!stateUrlToCases[c.state]) stateUrlToCases[c.state] = [];
        stateUrlToCases[c.state].push(c.url);
      }
    });
    const stateUrls = Object.keys(stateUrlToCases);
    if (!stateUrls.length) { setSolvedCases(new Set()); return; }
    let cancelled = false;
    Promise.all(stateUrls.map((url) => apiInstance.get(url).catch(() => null)))
      .then((responses) => {
        if (!cancelled) {
          const solved = new Set();
          responses.forEach((r, i) => {
            if (r?.data?.solved) {
              stateUrlToCases[stateUrls[i]].forEach((caseUrl) => solved.add(caseUrl));
            }
          });
          setSolvedCases(solved);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [cases]);

  const handleCloseCaseClick = async (caseItem) => {
    setClosingCase(true);
    try {
      const stateResponse = await getState(caseItem.state);
      const stateData = stateResponse.data;

      if (stateData.solved) {
        setAlert(t("ngen.case.close.already_closed"), "error", "case");
        return;
      }

      let targetStateUrl = null;
      for (const childUrl of (stateData.children || [])) {
        const childResponse = await getState(childUrl);
        if (childResponse.data.solved) {
          targetStateUrl = childResponse.data.url;
          break;
        }
      }

      if (!targetStateUrl) {
        setAlert(t("ngen.case.close.no_transition"), "error", "case");
        return;
      }

      setCloseCaseInfo({
        caseUrl: caseItem.url,
        eventCount: caseItem.events?.length ?? caseItem.events_count ?? 0,
        targetStateUrl
      });
      setShowCloseCaseModal(true);
    } catch (error) {
      console.error(error);
    } finally {
      setClosingCase(false);
    }
  };

  const handleSolvedMarkConfirm = () => {
    if (!solvedMarkInfo || changingSolvedMark) return;
    setChangingSolvedMark(true);
    const request = solvedMarkInfo.action === "mark" ? markCaseEventsSolved : unmarkCaseEventsSolved;
    const caseUrl = solvedMarkInfo.caseUrl;
    request(caseUrl)
      .then((response) => {
        // The counter of the row follows what the API answered: not every
        // table of cases reloads its list, and the ones that do replace it
        const { marked = 0, unmarked = 0 } = response?.data || {};
        setList((current) =>
          current.map((item) => {
            if (item.url !== caseUrl) return item;
            const solved = (item.events_solved || 0) + marked - unmarked;
            return { ...item, events_solved: Math.min(Math.max(solved, 0), item.events_total || 0) };
          })
        );
        if (setIfModify) setIfModify(response);
        setSolvedMarkInfo(null);
      })
      .catch((error) => {
        console.error(error);
      })
      .finally(() => {
        setChangingSolvedMark(false);
      });
  };

  const handleCloseCaseConfirm = () => {
    if (!closeCaseInfo || closingCase) return;
    setClosingCase(true);
    patchCaseState(closeCaseInfo.caseUrl, closeCaseInfo.targetStateUrl)
      .then((response) => {
        setIfModify(response);
        setShowCloseCaseModal(false);
        setCloseCaseInfo(null);
      })
      .catch((error) => {
        console.error(error);
        const msg = error.response?.data?.detail
          || error.response?.data?.state?.[0]
          || t("ngen.case.close.error");
        setAlert(msg, "error", "case");
      })
      .finally(() => {
        setClosingCase(false);
      });
  };

  const storageCaseUrl = (url) => {
    localStorage.removeItem("case");
    localStorage.removeItem("navigation");
    localStorage.removeItem("button return");
    localStorage.setItem("case", url);
    localStorage.setItem("navigation", navigationRow);
    localStorage.setItem("button return", navigationRow);
  };

  const handleOnClick = (url) => {
    localStorage.setItem("case", url);
    localStorage.setItem("navigation", navigationRow);
    localStorage.setItem("button return", navigationRow);
  };

  if (loading) {
    return (
      <Row className="justify-content-md-center">
        <Spinner animation="border" variant="primary" />
      </Row>
    );
  }

  //Remove Case
  const Delete = (url, id) => {
    setId(id);
    setUrl(url);
    setModalDelete(true);
  };

  const removeCase = (url) => {
    deleteCase(url)
      .then((response) => {
        setIfModify(response);
      })
      .catch((error) => {
        console.log(error);
      })
      .finally(() => {
        setModalDelete(false);
      });
  };

  //Checkbox
  const handleToggleUuidDisplay = () => {
    setShowFullUuid(!showFullUuid);
  };

  const handleSelectAll = () => {
    setIsCheckAll(!isCheckAll);
    setSelectedCases(list.filter((item) => !item.blocked).map((li) => li.url));
    if (isCheckAll) {
      setSelectedCases([]);
    }
  };
  const handleClick = (e) => {
    const { id, checked } = e.target;
    setSelectedCases([...selectedCases, id]);
    if (!checked) {
      setSelectedCases(selectedCases.filter((item) => item !== id));
    }
  };

  const letterSize = { fontSize: "1.0em" };
  return (
    <React.Fragment>
      <Table responsive hover className="text-center">
        <thead>
          <tr>
            {!disableCheckbox &&
              (selectCase ? (
                <th></th>
              ) : (
                <th>
                  <Form.Group>
                    <Form.Check
                      type="checkbox"
                      id={"selectAll"}
                      onChange={handleSelectAll}
                      checked={selectedCases.length !== 0 ? selectedCases.length === list.length : false}
                      disabled={list.length === 0}
                    />
                  </Form.Group>
                </th>
              ))}
            {!disableDate && (
              <Ordering
                field="date"
                label={t("ngen.case.management_start_date")}
                order={order}
                setOrder={setOrder}
                setLoading={setLoading}
                letterSize={letterSize}
              />
            )}
            {!disableDateModified && (
              <Ordering
                field="modified"
                label={t("ngen.date.modified")}
                order={order}
                setOrder={setOrder}
                setLoading={setLoading}
                letterSize={letterSize}
              />
            )}
            {!disableUuid && (
              <th style={{ textAlign: "center" }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "center" }}>
                  <span style={{ marginRight: "8px" }}>{t("ngen.uuid")}</span>
                  <Form.Check type="checkbox" checked={showFullUuid} onChange={handleToggleUuidDisplay} />
                </div>
              </th>
            )}
            {!disableName && <th style={letterSize}> {t("ngen.name_one")} </th>}
            {!disablePriority && (
              <Ordering
                field="priority"
                label={t("ngen.priority_one")}
                order={order}
                setOrder={setOrder}
                setLoading={setLoading}
                letterSize={letterSize}
              />
            )}
            {!disableTlp && <th style={letterSize}> {t("ngen.tlp")} </th>}
            <th style={letterSize}> {t("ngen.state_one")} </th>
            {!disableEvents && <th style={letterSize}> {t("ngen.event_other")} </th>}
            {!disableNubersOfEvents && <th style={letterSize}> {t("ngen.event.quantity")} </th>}
            <th style={letterSize}> {t("ngen.status.assigned")} </th>
            {!disableColumnTag && <th style={letterSize}>{t("ngen.tag_other")}</th>}
            {!disableColumOption && <th style={letterSize}> {t("ngen.action_one")} </th>}
          </tr>
        </thead>
        <tbody>
        
          {list.map((caseItem, index) => {
            if (!caseItem) {
              // fixes some rendering issues
              return null;
            }
            const parts = caseItem.url.split("/");
            let itemNumber = parts[parts.length - 2];

            return (
              <tr key={index}>
                {!disableCheckbox && (
                  <td>
                    {selectCase ? (
                      <Form.Group>
                        <Form.Check
                          type="checkbox"
                          id={caseItem.url} //Fecha de inicio de gestiónunfold_more	Nombre	Prioridadunfold_more	TLP	Estado	Asignado
                          onChange={(event) =>
                            handleClickRadio(
                              event,
                              caseItem.url,
                              caseItem.name,
                              caseItem.date,
                              priorityNames[caseItem.priority],
                              tlpNames[caseItem.tlp]?.name,
                              stateNames[caseItem.state],
                              userNames[caseItem.user_creator],
                              caseItem.events
                            )
                          }
                          checked={selectedCases.includes(caseItem.url)}
                        />
                      </Form.Group>
                    ) : (
                      <Form.Group>
                        <Form.Check
                          disabled={caseItem.blocked}
                          type="checkbox"
                          id={caseItem.url}
                          onChange={handleClick}
                          checked={selectedCases.includes(caseItem.url)}
                        />
                      </Form.Group>
                    )}
                  </td>
                )}
                {!disableDate && (
                  <td>
                    <DateShowField value={caseItem?.date} />
                  </td>
                )}

                {!disableDateModified && (
                  <td>
                    <DateShowField value={caseItem?.modified} />
                  </td>
                )}

                {!disableUuid && (
                  <td>
                    <UuidField value={caseItem.uuid} fulltext={showFullUuid} />
                  </td>
                )}

                {!disableName && <td>{caseItem.name || "-"}</td>}

                {!disablePriority && <td><PriorityComponent priority={caseItem?.priority}></PriorityComponent></td>}
                {!disableTlp && (
                  <td>
                    <TlpComponent tlp={caseItem?.tlp}></TlpComponent>
                  </td>
                )}
                <td>
                  <StateComponent state={caseItem?.state}></StateComponent>
                  <div>
                    <SolvedEventsBadge solved={caseItem?.events_solved} total={caseItem?.events_total} />
                  </div>
                </td>
                {!disableEvents && caseItem?.events && (
                  <td>
                    {caseItem.events.map((event, idx) => (
                      <EventComponent key={idx} event={event} />
                    ))}
                  </td>
                )}
                {!disableNubersOfEvents && <td>{caseItem.events_count}</td>}
                <td>{userNames[caseItem.assigned] || "-"}</td>

                {!disableColumnTag ? (
                  <td>
                    <TagContainer tags={caseItem.tags} />
                  </td>
                ) : (
                  ""
                )}

                <td>
                  {!disableColumOption && detailModal ? (
                    <CrudButton
                      type="read"
                      onClick={() =>
                        modalCaseDetail(
                          caseItem.url,
                          caseItem.name,
                          caseItem.name,
                          caseItem.date,
                          priorityNames[caseItem.priority],
                          tlpNames[caseItem.tlp]?.name,
                          stateNames[caseItem.state],
                          userNames[caseItem.user_creator]
                        )
                      }
                    />
                  ) : (
                    <CrudButton type="read" to={`${basePath}/cases/view/${itemNumber}`} />
                  )}
                  {!disableColumOption && editColum && (
                    <CrudButton type="edit" to={`${basePath}/cases/edit/${itemNumber}`} checkPermRoute />
                  )}
                  {!disableColumOption &&
                    deleteColum &&
                    (deleteColumForm ? (
                      <CrudButton type="delete" onClick={() => deleteCaseFromForm(caseItem.url)} permissions="delete_case" />
                    ) : (
                      <CrudButton type="delete" onClick={() => Delete(caseItem.url)} permissions="delete_case" />
                    ))}
                  {!disableCloseCase && caseSolvedAction(caseItem) === "mark" && (
                    <CrudButton
                      type="solve"
                      title={t("ngen.case.events_solved.mark")}
                      permissions="can_mark_event_as_solved"
                      disabled={changingSolvedMark}
                      onClick={() => setSolvedMarkInfo({ caseUrl: caseItem.url, action: "mark" })}
                    />
                  )}
                  {!disableCloseCase && caseSolvedAction(caseItem) === "unmark" && (
                    <CrudButton
                      type="unsolve"
                      title={t("ngen.case.events_solved.unmark")}
                      permissions="can_mark_event_as_solved"
                      disabled={changingSolvedMark}
                      onClick={() => setSolvedMarkInfo({ caseUrl: caseItem.url, action: "unmark" })}
                    />
                  )}
                  {!disableCloseCase && (
                    <Button
                      type="button"
                      className="btn-icon btn-rounded"
                      variant="outline-success"
                      title={t("ngen.case.close")}
                      aria-label={t("ngen.case.close")}
                      disabled={closingCase || solvedCases.has(caseItem.url)}
                      onClick={() => handleCloseCaseClick(caseItem)}
                    >
                      <i className="fas fa-lock" />
                    </Button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </Table>
      <ModalConfirm
        type="delete"
        component="Caso"
        name={`${t("ngen.case_one")}${id}`}
        showModal={modalDelete}
        onHide={() => setModalDelete(false)}
        ifConfirm={() => removeCase(url)}
      />
      <Modal show={showCloseCaseModal} onHide={() => setShowCloseCaseModal(false)} centered>
        <Modal.Header closeButton>
          <Modal.Title>{t("ngen.case.close")}</Modal.Title>
        </Modal.Header>
        <Modal.Body>
          {closeCaseInfo?.eventCount > 1 && (
            <Alert variant="warning">
              {t("ngen.case.close.warning", { count: closeCaseInfo.eventCount })}
            </Alert>
          )}
          <p>{t("ngen.case.close.confirm")}</p>
        </Modal.Body>
        <Modal.Footer>
          <Button variant="outline-secondary" onClick={() => setShowCloseCaseModal(false)} disabled={closingCase}>
            {t("ngen.cancel")}
          </Button>
          <Button variant="outline-danger" onClick={handleCloseCaseConfirm} disabled={closingCase}>
            {t("ngen.case.close")}
          </Button>
        </Modal.Footer>
      </Modal>
      <Modal show={solvedMarkInfo !== null} onHide={() => !changingSolvedMark && setSolvedMarkInfo(null)} centered>
        <Modal.Header closeButton={!changingSolvedMark}>
          <Modal.Title>
            {solvedMarkInfo?.action === "unmark" ? t("ngen.case.events_solved.unmark") : t("ngen.case.events_solved.mark")}
          </Modal.Title>
        </Modal.Header>
        <Modal.Body>
          <p>
            {solvedMarkInfo?.action === "unmark" ? t("ngen.case.events_solved.unmark.confirm") : t("ngen.case.events_solved.mark.confirm")}
          </p>
        </Modal.Body>
        <Modal.Footer>
          <Button variant="outline-secondary" onClick={() => setSolvedMarkInfo(null)} disabled={changingSolvedMark}>
            {t("ngen.cancel")}
          </Button>
          <Button variant="outline-success" onClick={handleSolvedMarkConfirm} disabled={changingSolvedMark}>
            {solvedMarkInfo?.action === "unmark" ? t("ngen.case.events_solved.unmark") : t("ngen.case.events_solved.mark")}
          </Button>
        </Modal.Footer>
      </Modal>
    </React.Fragment>
  );
};

export default TableCase;
