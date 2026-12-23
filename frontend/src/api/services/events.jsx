import apiInstance from "../api";
import { COMPONENT_URL, PAGE } from "../../config/constant";
import setAlert from "../../utils/setAlert";
import i18next from "i18next";
import { summarizeDeletion } from "../../utils/bulkDeleteEvents";

const getEvents = (currentPage, filters, order, asNetworkAdmin) => {
  //el parametro es para completar la url con el numero de pagina
  let component = asNetworkAdmin ? COMPONENT_URL.networkadminEvent : COMPONENT_URL.event;
  if (!filters.includes("parent__isnull")) {
    filters += "parent__isnull=true&";
  }
  return apiInstance.get(component + PAGE + currentPage + "&ordering=" + order + "&" + filters);
};

const postEvent = (formData) => {
  //el parametro es para completar la url con el numero de pagina
  let messageSuccess = i18next.t("ngen.create.event.success");
  let messageError = i18next.t("ngen.create.event.error");

  return apiInstance
    .post(COMPONENT_URL.event, formData)
    .then((response) => {
      setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      setAlert(messageError, "error", "event");
      return Promise.reject(error);
    });
};

const putEvent = (url, formData) => {
  //el parametro es para completar la url con el numero de pagina
  let messageSuccess = i18next.t("ngen.edit.event.success");
  let messageError = i18next.t("ngen.edit.event.error");
  return apiInstance
    .put(url, formData)
    .then((response) => {
      setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      console.log(error.response.data._detail);
      if (error.response.data._detail.includes("already exists")) {
        messageError += `. ${i18next.t("ngen.edit.event.error.file")}`;
        setAlert(messageError, "error", "event");
      }
      return Promise.reject(error);
    });
};

const patchEvent = (url, formData) => {
  //el parametro es para completar la url con el numero de pagina
  let messageSuccess = i18next.t("ngen.edit.event.success");
  let messageError = i18next.t("ngen.edit.event.error");

  return apiInstance
    .patch(url, formData)
    .then((response) => {
      setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      console.log("error", error);
      if (error.response?.data) {
        for (let key in error.response.data) {
          let keystr = key === "__all__" || key === "detail" ? "" : `${key}: `;
          messageError += `. ${keystr}${error.response.data[key]}`;
        }
      }
      setAlert(messageError, "error", "event");
      return Promise.reject(error);
    });
};

const getEvent = (url) => {
  //el parametro es para completar la url con el numero de pagina
  return apiInstance.get(url);
};

// Events merged directly into the given one, from the listing of the API that event was read from
// (the regular one or the one of the network admins), going through all its pages
const getEventChildren = async (parentUrl) => {
  const match = String(parentUrl).match(/^(.*\/)(\d+)\/?$/);
  if (!match) throw new Error(`Not the URL of an event: ${parentUrl}`);
  const [, listUrl, id] = match;
  const children = [];
  let page = 1;
  let response;
  do {
    response = await apiInstance.get(`${listUrl}?parent=${id}&page_size=100&page=${page}`);
    children.push(...response.data.results);
    page += 1;
  } while (response.data.next);
  return children;
};

const deleteEvent = (url) => {
  let messageSuccess = i18next.t("ngen.delete.event.success");
  let messageError = i18next.t("ngen.delete.event.error");
  return apiInstance
    .delete(url)
    .then((response) => {
      setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      setAlert(messageError, "error", "event");
      return Promise.reject(error);
    });
};

const deleteEvents = (urls, cascadeByUrl = {}) => {
  // Bulk delete: one request per event, a single summary alert at the end.
  // cascadeByUrl: what each event takes with it, as given by getDeletionScope.
  // Resolves to the summary, whose failedUrls are the selected events that could not be deleted.
  return Promise.allSettled(urls.map((url) => apiInstance.delete(url))).then((results) => {
    const summary = summarizeDeletion(urls, results, cascadeByUrl);
    const { deleted, failed, merged } = summary;
    const mergedMsg = merged > 0 ? ` ${i18next.t("ngen.delete.events.merged_deleted", { count: merged })}` : "";
    if (failed === 0) {
      setAlert(i18next.t("ngen.delete.events.success", { count: deleted }) + mergedMsg, "success", "event");
    } else {
      setAlert(i18next.t("ngen.delete.events.error", { failed, total: deleted + failed }) + mergedMsg, "error", "event");
    }
    return summary;
  });
};

const mergeEvent = (urlParent, urlChildren) => {
  return patchEvent(urlChildren, { parent: urlParent });
};

const getAllEvents = (currentPage = 1, results = [], limit = 100) => {
  return apiInstance
    .get(COMPONENT_URL.event, { params: { page: currentPage } }) //, page_size: limit
    .then((response) => {
      let res = [...results, ...response.data.results];
      if (response.data.next !== null) {
        return getAllEvents(++currentPage, res, limit);
      } else {
        res.sort((p, q) => {
          return p.slug > q.slug ? 1 : -1;
        });
        return res;
      }
    })
    .catch((error) => {
      return Promise.reject(error);
    });
};

const getListEvents = (list) => {
  const listEvents = [];
  list.forEach(function (url) {
    apiInstance
      .get(url)
      .then((response) => {
        listEvents.push(response.data);
      })
      .catch((error) => {
        return Promise.reject(error);
      });
  });
  return list;
};

const getQueryEvent = async () => {
  const response = await getAllEvents();

  // Transform the response into a dictionary
  const dicEvents = {};
  response.forEach((event) => {
    dicEvents[event.url] = event;
  });

  // Return the transformed dictionary (this will be cached)
  return dicEvents;
};

const markSolved = (uuid) => {
  // Example path: /api/event/marksolved/<UUID>
  //el parametro es para completar la url con el numero de pagina
  let messageSuccess = i18next.t("ngen.edit.event.success");
  let messageError = i18next.t("ngen.edit.event.error");

  return apiInstance
    .post(`${COMPONENT_URL.event}marksolved/${uuid}/`)
    .then((response) => {
      setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      setAlert(messageError, "error", "event");
      return Promise.reject(error);
    });
};

const simulateEvent = (formData) => {
  let messageSuccess = i18next.t("ngen.event.simulate.event.success");
  let messageError = i18next.t("ngen.event.simulate.event.error");

  return apiInstance
    .post(`${COMPONENT_URL.event}simulate/`, formData)
    .then((response) => {
      // setAlert(messageSuccess, "success", "event");
      return response;
    })
    .catch((error) => {
      setAlert(messageError, "error", "event");
      return Promise.reject(error);
    });
};

export { getEvents, postEvent, putEvent, deleteEvent, deleteEvents, mergeEvent, getEvent, getEventChildren, getAllEvents, getListEvents, patchEvent, markSolved, getQueryEvent, simulateEvent };
