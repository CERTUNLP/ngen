import React from "react";
import PropTypes from "prop-types";
import { Badge } from "react-bootstrap";
import { useTranslation } from "react-i18next";

const formatDate = (value) => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
};

/**
 * The solved mark of an event: when it was marked and, when detections kept
 * arriving after the mark, how many.
 */
const SolvedBadge = ({ solvedDate, recurrences = 0, solvedBy }) => {
  const { t } = useTranslation();

  if (!solvedDate) {
    return null;
  }

  const date = formatDate(solvedDate);
  const title = solvedBy ? t("ngen.event.solved.by", { date, user: solvedBy }) : t("ngen.event.solved.since", { date });

  return (
    <div className="d-flex flex-column align-items-center mt-1" style={{ gap: "2px" }}>
      <Badge bg="success" title={title}>
        <i className="fas fa-check" aria-hidden="true" /> {t("ngen.event.solved")} {date}
      </Badge>
      {recurrences > 0 && (
        <Badge bg="warning" text="dark" title={t("ngen.event.solved.recurrences.help")}>
          <i className="fas fa-redo" aria-hidden="true" /> {t("ngen.event.solved.recurrences", { count: recurrences })}
        </Badge>
      )}
    </div>
  );
};

SolvedBadge.propTypes = {
  solvedDate: PropTypes.string,
  recurrences: PropTypes.number,
  solvedBy: PropTypes.string
};

/**
 * How many of the events of a case are marked as solved.
 */
const SolvedEventsBadge = ({ solved = 0, total = 0 }) => {
  const { t } = useTranslation();

  if (!total) {
    return null;
  }

  return (
    <Badge bg={solved >= total ? "success" : solved > 0 ? "info" : "secondary"} title={t("ngen.case.events_solved.help")}>
      {t("ngen.case.events_solved", { solved, total })}
    </Badge>
  );
};

SolvedEventsBadge.propTypes = {
  solved: PropTypes.number,
  total: PropTypes.number
};

export { SolvedBadge, SolvedEventsBadge };
export default SolvedBadge;
