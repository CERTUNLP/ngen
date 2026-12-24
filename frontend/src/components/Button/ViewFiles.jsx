import React, { useState } from "react";
import { deleteEvidence, downloadEvidence } from "../../api/services/evidences";
import { Button, Card } from "react-bootstrap";
import ModalConfirm from "../Modal/ModalConfirm";
import Alert from "../Alert/Alert";
import DateShowField from "../Field/DateShowField";
import { useTranslation } from "react-i18next";
import setAlert from "../../utils/setAlert";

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
  const [downloading, setDownloading] = useState(false);
  const { t } = useTranslation();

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

  // The name the file is saved under: the one it was uploaded with, or the
  // one it has in the link, always without any folder
  const filenameOf = (evidence) => {
    const plain = (value) => {
      const name = (value || "").split(/[\\/]/).pop().trim();
      return name === "." || name === ".." ? "" : name;
    };
    let stored = (evidence.file || "").split("?")[0];
    try {
      stored = decodeURIComponent(stored);
    } catch {
      // kept as it came
    }
    return plain(evidence.original_filename) || plain(stored) || "evidence";
  };

  // Hands the browser a file it already has: a download of the page itself,
  // which opens no tab and navigates nowhere
  const save = (blob, filename) => {
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = href;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    // not at once: some browsers are still reading it
    setTimeout(() => URL.revokeObjectURL(href), 40000);
  };

  // The file is fetched by the page and then saved: no tab is opened, so a
  // popup blocker has nothing to stop, and if the api refuses or fails the
  // page stays where it is and says so
  const openFile = (event) => {
    event.preventDefault();
    const file = props.file;
    if (!file?.url || downloading) {
      return;
    }
    setDownloading(true);
    downloadEvidence(file)
      .then(({ evidence, blob }) => {
        save(blob, filenameOf(evidence));
      })
      .catch(() => {
        setAlert(t("ngen.evidences.download.error"), "error", "evidence");
      })
      .finally(() => {
        setDownloading(false);
      });
  };

  const fileIcon = getFileIcon(props.file?.mime, props.file?.type);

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
              onClick={openFile}
              aria-busy={downloading}
              className={`file-details ${props.file?.url ? "" : "disabled"}`}
            >
              <i className={`${downloading ? "fas fa-spinner fa-spin" : fileIcon} file-icon`}></i>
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
