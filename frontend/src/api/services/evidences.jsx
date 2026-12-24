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
// link signed just now. When it is refused (a network admin reads the
// evidence of their networks through another endpoint) the link already
// known is used: the api then goes by the credentials sent with the request.
// Failures are left to the caller to tell
const downloadEvidence = (known) => {
  return apiInstance
    .get(known.url, { avoidRaise: true })
    .then(
      (response) => response.data,
      () => known
    )
    .then((evidence) => {
      const link = evidence?.file || known.file;
      if (!link) {
        return Promise.reject(new Error("The evidence has no file"));
      }
      return apiInstance.get(link, { responseType: "blob", avoidRaise: true }).then((file) => {
        return { evidence: { ...known, ...evidence, file: link }, blob: file.data };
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
