import apiInstance from "../api";
import { COMPONENT_URL } from "../../config/constant";
import setAlert from "../../utils/setAlert";

const getEvidences = () => {
  return apiInstance.get(COMPONENT_URL.evidence);
};
const getEvidence = (url) => {
  return apiInstance.get(url);
};
// The file of an evidence, as a blob. The evidence is asked for first: that
// is an ordinary call, which renews the session if it has to and brings a
// link signed just now; the file is then fetched with it. Failures are left
// to the caller to tell
const downloadEvidence = (evidenceUrl) => {
  return apiInstance.get(evidenceUrl, { avoidRaise: true }).then((evidence) => {
    return apiInstance.get(evidence.data.file, { responseType: "blob", avoidRaise: true }).then((file) => {
      return { evidence: evidence.data, blob: file.data };
    });
  });
};
const patchEvidence = (url, evidence) => {
  return apiInstance.patch(url, {
    evidence: evidence
  });
};
const deleteEvidence = (url) => {
  let messageSuccess = `La evidencia pudo eliminar correctamente`;
  //let messageError = `El evento no se pudo editar`;
  return apiInstance
    .delete(url)
    .then((response) => {
      setAlert(messageSuccess, "success", "evidence");
      return response;
    })
    .catch((error) => {
      //console.log(error.response)
      //setAlert(messageError, "error", "case");
      return Promise.reject(error);
    });
};

export { getEvidences, getEvidence, downloadEvidence, patchEvidence, deleteEvidence };
