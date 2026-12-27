"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, WS_URL } from "@/lib/api";
import {
  MOCK_AMBULANCES,
  MOCK_ASSIGNMENTS,
  MOCK_HOSPITALS,
  MOCK_INCIDENT,
} from "@/lib/mocks";
import type {
  Ambulance,
  Assignment,
  HazardAnalyzeResponse,
  Hospital,
  Incident,
  LiveEvent,
  OverrideAuditResponse,
  Priority,
} from "@/lib/types";

const CommandMap = dynamic(() => import("./CommandMap"), {
  ssr: false,
  loading: () => <div className="map-container" style={{ padding: "16px" }}>Loading map...</div>,
});

function priorityBadgeClass(priority: Priority): string {
  if (priority === "RED") return "badge badge-red";
  if (priority === "YELLOW") return "badge badge-amber";
  if (priority === "GREEN") return "badge badge-green";
  return "badge badge-dark";
}

function hospitalBadgeClass(status: Hospital["status"]): string {
  if (status === "ACCEPT") return "badge badge-green";
  if (status === "DIVERT") return "badge badge-amber";
  return "badge badge-red pulse-badge";
}

export default function CommandPage() {
  const [incident, setIncident] = useState<Incident | null>(null);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [ambulances, setAmbulances] = useState<Ambulance[]>([]);
  const [assignments, setAssignments] = useState<Assignment[]>([]);

  const [dataSource, setDataSource] = useState<"loading" | "mock" | "live">("loading");
  const [wsStatus, setWsStatus] = useState<"disconnected" | "connected">("disconnected");
  const [lastEvent, setLastEvent] = useState<string>("Connecting to backend...");
  const [busy, setBusy] = useState(false);
  const [audit, setAudit] = useState<OverrideAuditResponse | null>(null);
  const [hazardResult, setHazardResult] = useState<HazardAnalyzeResponse | null>(null);
  const [selectedHazards, setSelectedHazards] = useState<string[]>([]);
  const [hazardBusy, setHazardBusy] = useState(false);
  const [hazardMsg, setHazardMsg] = useState<string | null>(null);

  const selectedIncidentIdRef = useRef<string>("");
  const reqSeqRef = useRef(0);
  const photoInputRef = useRef<HTMLInputElement | null>(null);

  const refreshAll = useCallback(async (preferredIncidentId?: string) => {
    const seq = ++reqSeqRef.current;
    try {
      const [incList, hospList, ambList] = await Promise.all([
        api.getIncidents(),
        api.getHospitals(),
        api.getAmbulances(),
      ]);
      if (seq !== reqSeqRef.current) return;
      setHospitals(hospList);
      setAmbulances(ambList);
      try {
        const auditRes = await api.getOverrideAudit();
        if (seq === reqSeqRef.current) setAudit(auditRes);
      } catch {
        if (seq === reqSeqRef.current) setAudit(null);
      }
      if (incList.length > 0) {
        setIncidents(incList);
        const preferred = preferredIncidentId ?? selectedIncidentIdRef.current;
        const target =
          incList.find((i) => i.id === preferred) ??
          incList.find((i) => i.status !== "RESOLVED") ??
          incList[0];
        selectedIncidentIdRef.current = target.id;
        const bundle = await api.getIncident(target.id);
        if (seq !== reqSeqRef.current) return;
        setIncident(bundle.incident);
        setAssignments(bundle.assignments);
      } else {
        selectedIncidentIdRef.current = "";
        setIncidents([]);
        setIncident(null);
        setAssignments([]);
        setLastEvent("No incidents yet");
      }
      setDataSource("live");
    } catch (err) {
      if (seq !== reqSeqRef.current) return;
      if (err instanceof ApiError) {
        setLastEvent(
          err.status === 401 ? "Sign-in required (AUTH_ENABLED=true)." : err.message,
        );
        return;
      }
      selectedIncidentIdRef.current = MOCK_INCIDENT.id;
      setIncidents([MOCK_INCIDENT]);
      setIncident(MOCK_INCIDENT);
      setHospitals(MOCK_HOSPITALS);
      setAmbulances(MOCK_AMBULANCES);
      setAssignments(MOCK_ASSIGNMENTS);
      setAudit(null);
      setLastEvent("Backend unreachable — showing simulated mock data");
      setDataSource("mock");
    }
  }, []);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let debounceTimer: number | null = null;
    let retryMs = 1500;
    const connect = () => {
      if (closed) return;
      try {
        ws = new WebSocket(WS_URL);
        ws.onopen = () => {
          retryMs = 1500;
          if (!closed) setWsStatus("connected");
        };
        ws.onclose = () => {
          if (!closed) {
            setWsStatus("disconnected");
            reconnectTimer = window.setTimeout(connect, retryMs);
            retryMs = Math.min(10000, retryMs * 2);
          }
        };
        ws.onerror = () => {
          if (!closed) setWsStatus("disconnected");
        };
        ws.onmessage = (evt) => {
          try {
            const parsed = JSON.parse(String(evt.data)) as LiveEvent;
            setLastEvent(`${parsed.type} (${parsed.incident_id ?? "system"})`);
            if (parsed.type !== "CONNECTED") {
              if (debounceTimer) window.clearTimeout(debounceTimer);
              debounceTimer = window.setTimeout(
                () => void refreshAll(selectedIncidentIdRef.current),
                200,
              );
            }
          } catch {
            // Ignore malformed frame safely.
          }
        };
      } catch {
        setWsStatus("disconnected");
      }
    };
    connect();
    return () => {
      closed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (debounceTimer) window.clearTimeout(debounceTimer);
      ws?.close();
    };
  }, [refreshAll]);

  const handleSelectIncident = async (id: string) => {
    selectedIncidentIdRef.current = id;
    setHazardResult(null);
    setSelectedHazards([]);
    setHazardMsg(null);
    if (photoInputRef.current) photoInputRef.current.value = "";
    if (dataSource === "mock") {
      const found = incidents.find((i) => i.id === id);
      if (found) setIncident(found);
      return;
    }
    try {
      const bundle = await api.getIncident(id);
      if (selectedIncidentIdRef.current !== id) return;
      setIncident(bundle.incident);
      setAssignments(bundle.assignments);
    } catch (err) {
      if (err instanceof ApiError) {
        setLastEvent(`Could not load ${id}: ${err.message}`);
      }
    }
  };

  const handleReoptimize = async () => {
    if (!incident) return;
    setBusy(true);
    try {
      const res = await api.optimizeIncident(incident.id);
      setIncident(res.incident);
      setAssignments(res.assignments);
      setLastEvent(`PLAN_UPDATED (rerouted: ${res.rerouted_victims.length})`);
      setDataSource("live");
    } catch (err) {
      setLastEvent(
        err instanceof ApiError
          ? `Re-optimize failed: ${err.message}`
          : "Backend unreachable — could not re-optimize",
      );
    } finally {
      setBusy(false);
    }
  };

  const victimById = new Map((incident?.victims ?? []).map((v) => [v.id, v]));
  const hospitalById = new Map(hospitals.map((h) => [h.id, h]));
  const ambulanceById = new Map(ambulances.map((a) => [a.id, a]));

  const redCount = incident
    ? incident.victims.filter((v) => v.priority === "RED").length
    : 0;
  const unstableCount = incident
    ? incident.victims.filter((v) => v.unstable).length
    : 0;
  const unknownHospitals = hospitals.filter((h) => h.status === "UNKNOWN").length;
  const freeBaysTotal = hospitals.reduce(
    (sum, h) =>
      sum + (h.status === "DIVERT" || h.status === "UNKNOWN" ? 0 : h.free_resus_bays),
    0,
  );
  const routeLockedCount = assignments.filter((a) => a.route_locked).length;
  const blackVictims = incident
    ? incident.victims.filter((v) => v.priority === "BLACK")
    : [];

  const handlePhotoUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      setHazardMsg("Image exceeds 5 MB limit — please use a smaller photo.");
      e.target.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => {
      setHazardMsg("Could not read image file — inspect and confirm manually.");
      if (photoInputRef.current) photoInputRef.current.value = "";
    };
    reader.onload = async () => {
      if (typeof reader.result !== "string") return;
      setHazardBusy(true);
      setHazardMsg(null);
      try {
        const res = await api.analyzePhotoHazards(reader.result);
        setHazardResult(res);
        setSelectedHazards(res.hazards.map((h) => h.hazard));
      } catch (err) {
        setHazardResult(null);
        setSelectedHazards([]);
        setHazardMsg(
          err instanceof ApiError
            ? `Photo check failed: ${err.message}`
            : "Photo hazard service unreachable — inspect and confirm manually.",
        );
      } finally {
        setHazardBusy(false);
        if (photoInputRef.current) photoInputRef.current.value = "";
      }
    };
    reader.readAsDataURL(file);
  };

  const handleConfirmHazards = async () => {
    if (!incident || selectedHazards.length === 0) return;
    setHazardBusy(true);
    setHazardMsg(null);
    try {
      const res = await api.confirmIncidentHazards(incident.id, selectedHazards);
      setIncident(res.incident);
      const alertRule = (res as { fire_alert_rule?: string | null }).fire_alert_rule;
      setHazardMsg(
        `Confirmed scene hazards on ${incident.id}: ${selectedHazards.join(", ")}.` +
          (alertRule ? ` Fire alert rule triggered (${alertRule}).` : ""),
      );
    } catch (err) {
      setHazardMsg(
        err instanceof ApiError
          ? `Could not confirm hazards: ${err.message}`
          : "Could not confirm hazards (backend unreachable).",
      );
    } finally {
      setHazardBusy(false);
    }
  };

  return (
    <section className="stack">
      <div className="row-between">
        <div>
          <h1 className="page-title">Command Map</h1>
          <p className="page-sub" style={{ marginBottom: 0 }}>
            Live dispatcher view · All ambulance &amp; hospital capacity data is{" "}
            <strong>SIMULATED</strong>.
          </p>
        </div>
        <div className="row">
          <span
            className={`badge ${
              dataSource === "live"
                ? "badge-green"
                : dataSource === "mock"
                  ? "badge-amber"
                  : "badge-slate"
            }`}
          >
            {dataSource === "live"
              ? "LIVE API"
              : dataSource === "mock"
                ? "MOCK DATA"
                : "LOADING"}
          </span>
          <span className={`badge ${wsStatus === "connected" ? "badge-green" : "badge-slate"}`}>
            WS: {wsStatus}
          </span>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleReoptimize}
            disabled={busy || !incident || dataSource !== "live"}
          >
            {busy ? "Optimizing..." : "Re-optimize"}
          </button>
        </div>
      </div>

      {dataSource === "loading" ? (
        <div className="alert alert-info">Connecting to backend...</div>
      ) : incident ? (
        <div className="alert alert-info row-between">
          <span>
            <strong>Incident {incident.id}:</strong> {incident.victim_count} victims (reports:{" "}
            {incident.report_count}
            {incident.count_conflict ? " · COUNT CONFLICT — kept max, never summed" : ""}) ·
            Last event: {lastEvent}
          </span>
          {incidents.length > 1 && (
            <select
              className="select"
              style={{ width: "auto" }}
              value={incident.id}
              onChange={(e) => void handleSelectIncident(e.target.value)}
              aria-label="Select incident"
            >
              {incidents.map((inc) => (
                <option key={inc.id} value={inc.id}>
                  {inc.id} ({inc.victim_count} victims)
                </option>
              ))}
            </select>
          )}
        </div>
      ) : (
        <div className="card row-between">
          <div>
            <strong>No incidents yet</strong>
            <div className="muted">
              The live backend is connected and has no active incidents.
            </div>
          </div>
          <Link href="/caller" className="btn btn-primary">
            Report an incident
          </Link>
        </div>
      )}

      <div className="kpi-grid" aria-label="Live dispatch summary">
        <div className="kpi-card accent-blue">
          <div className="kpi-value tabular-nums">{incident?.victim_count ?? 0}</div>
          <div className="kpi-label">Victims</div>
        </div>
        <div className="kpi-card accent-red">
          <div className="kpi-value tabular-nums">
            {redCount} / {unstableCount}
          </div>
          <div className="kpi-label">RED / Unstable</div>
        </div>
        <div className="kpi-card accent-green">
          <div className="kpi-value tabular-nums">{freeBaysTotal}</div>
          <div className="kpi-label">Free Resus Bays (Sim)</div>
        </div>
        <div className="kpi-card accent-amber">
          <div className="kpi-value tabular-nums">{unknownHospitals}</div>
          <div className="kpi-label">Unknown Hospitals</div>
        </div>
        <div className="kpi-card accent-blue">
          <div className="kpi-value tabular-nums">{routeLockedCount}</div>
          <div className="kpi-label">Route Locked (&lt;5m)</div>
        </div>
      </div>

      <CommandMap
        incident={incident}
        hospitals={hospitals}
        ambulances={ambulances}
        assignments={assignments}
      />

      <div className="card">
        <h2 style={{ margin: "0 0 10px", fontSize: "17px" }}>
          Assignments ({assignments.length})
        </h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Victim</th>
                <th>Priority</th>
                <th>Ambulance</th>
                <th>Hospital</th>
                <th>ETA Breakdown (min)</th>
                <th>Status</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {assignments.map((a) => {
                const victim = victimById.get(a.victim_id);
                const hosp = hospitalById.get(a.hospital_id);
                const amb = ambulanceById.get(a.ambulance_id);
                return (
                  <tr key={a.victim_id}>
                    <td>
                      <strong>{a.victim_id}</strong>
                      {victim?.unstable && (
                        <div>
                          <span className="badge badge-red">UNSTABLE</span>
                        </div>
                      )}
                    </td>
                    <td>
                      {victim ? (
                        <div className="stack" style={{ gap: "4px" }}>
                          <span className={priorityBadgeClass(victim.priority)}>
                            {victim.priority}
                          </span>
                          {victim.provisional && (
                            <span className="badge badge-slate">PROVISIONAL</span>
                          )}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>
                      <strong>{a.ambulance_id}</strong> ({amb?.type ?? "?"})
                      <div className="muted">Trip #{a.trip_number}</div>
                    </td>
                    <td>
                      <strong>{a.hospital_id}</strong>
                      {(a.call_hospital || hosp?.status === "UNKNOWN") && (
                        <div>
                          <span className="badge badge-red pulse-badge">
                            CALL HOSPITAL
                          </span>
                        </div>
                      )}
                      {hosp && (
                        <div className="muted">
                          {hosp.designated ? "PM-RAHAT · " : ""}
                          CT {hosp.ct_available ? "UP" : "DOWN"}
                        </div>
                      )}
                    </td>
                    <td>
                      <strong>{a.total_min.toFixed(1)}m</strong>
                      <div className="muted">
                        scene {a.eta_scene_min} + load {a.loading_min} + drive{" "}
                        {a.drive_min} + q {a.queue_min}
                      </div>
                    </td>
                    <td>
                      <span className="badge badge-blue">{a.status}</span>
                      {a.route_locked && (
                        <div>
                          <span className="badge badge-dark">ROUTE LOCKED (&lt;5m)</span>
                        </div>
                      )}
                    </td>
                    <td className="muted">{a.reason}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {blackVictims.length > 0 && (
          <div className="alert alert-warn" style={{ marginTop: "10px" }}>
            <strong>Unassigned / BLACK ({blackVictims.length}):</strong>{" "}
            {blackVictims.map((v) => v.id).join(", ")} — no transport dispatched per adult
            START triage (Hard Rule 4).
          </div>
        )}
      </div>

      <div className="card">
        <h2 style={{ margin: "0 0 10px", fontSize: "17px" }}>
          Hospitals (SIMULATED live status)
        </h2>
        <div className="grid-3">
          {hospitals.map((h) => (
            <div key={h.id} className="card" style={{ marginTop: 0 }}>
              <div className="row-between">
                <strong>{h.id}</strong>
                <span className={hospitalBadgeClass(h.status)}>
                  {h.status === "UNKNOWN" ? "UNKNOWN · call hospital" : h.status}
                </span>
              </div>
              <div className="muted" style={{ margin: "4px 0 8px" }}>
                {h.name}
              </div>
              <div className="row">
                <span className="badge badge-slate">Bays: {h.free_resus_bays}</span>
                <span className={`badge ${h.ct_available ? "badge-green" : "badge-red"}`}>
                  CT: {h.ct_available ? "UP" : "DOWN"}
                </span>
                <span
                  className={`badge ${
                    (h.er_load ?? "GREEN") === "GREEN"
                      ? "badge-green"
                      : h.er_load === "AMBER"
                        ? "badge-amber"
                        : "badge-red"
                  }`}
                >
                  ER: {h.er_load ?? "GREEN"}
                </span>
                {h.designated && <span className="badge badge-blue">PM-RAHAT</span>}
              </div>
              <div className="muted" style={{ marginTop: "6px" }}>
                Caps: {h.capabilities.join(", ")}
                {h.neuro_mode ? ` · Neuro: ${h.neuro_mode}` : ""}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <h2 style={{ margin: "0 0 8px", fontSize: "17px" }}>
          Scene Photo Hazard Check (Non-Diagnostic)
        </h2>
        <p className="muted" style={{ marginTop: 0 }}>
          Checks only <strong>fire, smoke, rollover, trapped</strong>. Never diagnoses
          injuries or sets triage priority; images are discarded immediately after analysis
          and require dispatcher confirmation.
        </p>
        <div className="row">
          <input
            ref={photoInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            aria-label="Upload crash scene photo for non-diagnostic hazard check"
            disabled={hazardBusy || dataSource !== "live"}
            onChange={handlePhotoUpload}
          />
          {hazardBusy && <span className="badge badge-blue">Analyzing...</span>}
          {hazardResult?.media_deleted && (
            <span className="badge badge-green">Media deleted</span>
          )}
        </div>
        {hazardResult && (
          <div className="stack" style={{ marginTop: "10px" }}>
            <div className="muted">
              Provider: <strong>{hazardResult.provider ?? "manual fallback"}</strong>
              {hazardResult.warnings.length > 0 ? ` · ${hazardResult.warnings[0]}` : ""}
            </div>
            <div className="row">
              {["fire", "smoke", "rollover", "trapped"].map((hz) => {
                const match = hazardResult.hazards.find((h) => h.hazard === hz);
                const active = selectedHazards.includes(hz);
                return (
                  <button
                    key={hz}
                    type="button"
                    className={`btn btn-chip ${active ? "active" : ""}`}
                    onClick={() =>
                      setSelectedHazards((prev) =>
                        prev.includes(hz) ? prev.filter((x) => x !== hz) : [...prev, hz],
                      )
                    }
                  >
                    {hz}
                    {match ? ` (${Math.round(match.confidence * 100)}%)` : ""}
                  </button>
                );
              })}
            </div>
            <div>
              <button
                type="button"
                className="btn btn-primary"
                disabled={
                  hazardBusy ||
                  dataSource !== "live" ||
                  !incident ||
                  selectedHazards.length === 0
                }
                onClick={() => void handleConfirmHazards()}
              >
                Confirm Selected Hazards
              </button>
            </div>
          </div>
        )}
        {hazardMsg && (
          <div className="alert alert-info" style={{ marginTop: "10px" }}>
            {hazardMsg}
          </div>
        )}
      </div>

      <div className="card">
        <h2 style={{ margin: "0 0 8px", fontSize: "17px" }}>
          112 Override Audit Log (Anti-Dumping Oversight)
        </h2>
        <p className="muted" style={{ marginTop: 0 }}>
          Every `ER LOAD RED`, `CT DOWN`, `NO NEURO`, `UNKNOWN`, and shift heartbeat is
          appended immutably (never overwritten).
        </p>
        {audit && Object.keys(audit.summary_by_hospital).length > 0 ? (
          <div className="grid-3">
            {Object.entries(audit.summary_by_hospital).map(([hid, counts]) => (
              <div key={hid} className="card" style={{ marginTop: 0, background: "#f8fafc" }}>
                <strong>{hid}</strong>
                <div className="row" style={{ marginTop: "6px" }}>
                  {Object.entries(counts).map(([action, count]) => (
                    <span key={action} className="badge badge-slate">
                      {action}: {count}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="muted">
            {dataSource === "live"
              ? "No fault or surge overrides recorded yet."
              : "Live backend offline — audit counts appear automatically when API connects."}
          </div>
        )}
      </div>
    </section>
  );
}
