import { useState } from "react";

import Badge from "../components/Badge";
import { SegmentedControl, Select } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import RunLink from "../components/RunLink";
import Time from "../components/Time";
import { useDetectionsFeed } from "../hooks/useCatalog";
import { detectionTitle } from "../lib/detectionTitle";
import { useFilters } from "../lib/filters";
import { plural } from "../lib/format";
import { severityTone } from "../lib/runStatus";

// The known detector set (EVENTS.md's detection.raised.detector enum) —
// drift is listed there but has no implementation yet, so it will simply
// never match anything, same as any other detector with zero detections.
const DETECTOR_OPTIONS = ["loop", "budget", "thrash", "drift"];
const SEVERITY_OPTIONS = [
  { value: "", label: "All" },
  { value: "critical", label: "Critical" },
  { value: "warn", label: "Warning" },
  { value: "info", label: "Info" },
];
const FEED_LIMIT = 100;

// Fleet-wide detection feed, GET /v1/detections — distinct from the
// Overview's mini-widget: this page's whole job is incident review, so it
// needs more rows and real filters.
export default function IncidentsPage() {
  const { project } = useFilters();
  const [detector, setDetector] = useState("");
  const [severity, setSeverity] = useState("");
  const { data, isError, error } = useDetectionsFeed({
    project: project || undefined,
    detector: detector || undefined,
    severity: severity || undefined,
    limit: FEED_LIMIT,
  });
  const detections = data?.detections ?? [];
  const filtered = detector !== "" || severity !== "";

  return (
    <div className="page">
      <PageHead
        title="Incidents"
        sub={
          data &&
          `${detections.length === FEED_LIMIT ? "Newest " : ""}${plural(detections.length, "incident")}`
        }
      >
        <Select label="Detector" value={detector} onChange={setDetector}>
          <option value="">All detectors</option>
          {DETECTOR_OPTIONS.map((option) => (
            <option key={option} value={option}>
              {detectionTitle(option)}
            </option>
          ))}
        </Select>
        <SegmentedControl
          label="Severity"
          value={severity}
          onChange={setSeverity}
          options={SEVERITY_OPTIONS}
        />
      </PageHead>

      {isError ? (
        <LoadError what="incidents" error={error} />
      ) : !data ? (
        <Loading what="incidents" />
      ) : (
        <div className="card">
          {detections.length === 0 ? (
            <div className="empty-state">
              {filtered
                ? "No incidents match these filters."
                : "No incidents. Every event is checked for loops, overspending and thrashing as it arrives."}
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>Incident</th>
                    <th>Severity</th>
                    <th>Run</th>
                    <th className="table__num">Evidence</th>
                    <th className="table__num">Raised</th>
                  </tr>
                </thead>
                <tbody>
                  {detections.map((detection) => (
                    <tr key={detection.detection_id}>
                      <td className="table__main">{detectionTitle(detection.detector)}</td>
                      <td>
                        <Badge tone={severityTone(detection.severity)}>{detection.severity}</Badge>
                      </td>
                      <td>
                        <RunLink runId={detection.run_id} />
                      </td>
                      <td className="table__num">{plural(detection.evidence.length, "event")}</td>
                      <td className="table__num">
                        <Time iso={detection.raised_at} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
