import React, { useState } from "react";
import { deleteEvidence, getEvidence } from "../../api/services/evidences";
import { Button, Card } from "react-bootstrap";
import ModalConfirm from "../Modal/ModalConfirm";
import Alert from "../Alert/Alert";
import DateShowField from "../Field/DateShowField";
import { useTranslation } from "react-i18next";

// Función para obtener el ícono de acuerdo al tipo de archivo
const getFileIcon = (mimeType, fileType) => {
  const type = mimeType || fileType;
  if (type) {
    if (type.includes("pdf")) {
      return "fas fa-file-pdf";
    } else if (type.includes("spreadsheet") || type.includes("excel")) {
      return "fas fa-file-excel";
    } else if (type.includes("word") || type.includes("document")) {
      return "fas fa-file-word";
    } else if (type.includes("text")) {
      return "fas fa-file-alt";
    }
  }

  return "fas fa-file";
};

const ViewFiles = (props) => {
  const [modalDelete, setModalDelete] = useState(false);
  const [name, setName] = useState("");
  const [showAlert, setShowAlert] = useState(false);

  const deleteFile = (name) => {
    setModalDelete(true);
    setName(name);
  };

  const resetShowAlert = () => {
    setShowAlert(false);
  };

  const removeCase = (file) => {
    if (file.url) {
      deleteEvidence(file.url)
        .then((response) => {
          props.setUpdateCase(response);
        })
        .catch((error) => {
          console.log(error);
        })
        .finally(() => {
          setModalDelete(false);
        });
    } else {
      setModalDelete(false);
      props.removeFile(props.index);
    }
  };

  // The api sends the file as a download, so following its link leaves the
  // page where it is: no tab is opened, and there is nothing for a popup
  // blocker to stop
  const download = (href) => {
    const anchor = document.createElement("a");
    anchor.href = href;
    anchor.rel = "noopener noreferrer";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  };

  // A signed link expires: the file is asked for with a fresh one, so a page
  // left open for longer still gets it. Without an answer from the api the
  // link the card already has is tried
  const openFile = (event) => {
    const link = event.currentTarget;
    const evidenceUrl = link.dataset.evidence;
    if (!evidenceUrl) {
      return;
    }
    event.preventDefault();
    const known = link.href;
    getEvidence(evidenceUrl)
      .then((response) => response.data.file || known)
      .catch(() => known)
      .then(download);
  };

  const fileIcon = getFileIcon(props.file?.mime, props.file?.type);

  const { t } = useTranslation();

  if (props.file === undefined) {
    return <></>;
  }

  return (
    <>
      <ModalConfirm
        type="delete"
        component="Evidence"
        name={`evidence file: ${name}`}
        showModal={modalDelete}
        onHide={() => setModalDelete(false)}
        ifConfirm={() => removeCase(props.file)}
      />
      <Alert showAlert={showAlert} resetShowAlert={resetShowAlert} />
      <Card className="file-card">
        <Card.Body>
          <div className="file-info">
            <a
              href={props.file?.file || "#"}
              data-evidence={props.file?.url}
              onClick={openFile}
              target="_blank"
              rel="noopener noreferrer"
              className={`file-details ${props.file?.url ? "" : "disabled"}`}
            >
              <i className={`${fileIcon} file-icon`}></i>
              <div>
                <p className="file-name">
                  {props.file?.original_filename
                    ? props.file?.original_filename.slice(0, 20) + "... "
                    : "" || props.file?.name
                      ? props.file?.name.slice(0, 20) + "... "
                      : ""}
                </p>
                <p className="file-meta">Mime: {props.file?.mime || props.file?.type}</p>
                <p className="file-meta">
                  {t("w.size")}: {props.file?.size} Bytes
                </p>
                <div className="file-meta">
                  {t("date.creation")}:&nbsp;
                  {props.file?.created
                    ? <DateShowField value={props?.file?.created} />
                    : t("ngen.not.created.in.system")}
                </div>
              </div>
            </a>
            {props.disableDelete ? (
              ""
            ) : (
              <Button
                size="sm"
                className="btn-icon btn-rounded delete-button"
                variant="outline-danger"
                title={"Eliminar evidencia " + props.index}
                onClick={() => deleteFile(props.file?.original_filename || props.file?.name)}
              >
                <i className="fas fa-trash-alt" />
              </Button>
            )}
          </div>
        </Card.Body>
      </Card>
    </>
  );
};

export default ViewFiles;
