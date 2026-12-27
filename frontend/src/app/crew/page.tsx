"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, WS_URL } from "@/lib/api";
import {
  INJURY_TAG_OPTIONS,
  MOCK_AMBULANCES,
  MOCK_ASSIGNMENTS,
  MOCK_HOSPITALS,
  MOCK_INCIDENT,
} from "@/lib/mocks";
import type {
  Ambulance,
  Assignment,
  AssignmentStatus,
  Hospital,
  Incident,
  Priority,
  TriageUpdateRequest,
  Victim,
} from "@/lib/types";

type TriBool = boolean | null;

const LIFECYCLE_STEPS: AssignmentStatus[] = [
  "ASSIGNED",
  "EN_ROUTE_SCENE",
  "AT_SCENE",
  "EN_ROUTE_HOSPITAL",
  "ARRIVED",
];

const QUICK_EMT_PRESETS: {
  id: string;
  label: string;
  btnClass: string;
  tags: string[];
  canWalk: TriBool;
  breathingAfterAirway: TriBool;
  obeysCommands: TriBool;
  airwayCompromised: TriBool;
  uncontrolledBleeding: TriBool;
}[] = [
  {
    id: "bleed",
    label: "CRITICAL BLEED (RED / UNSTABLE)",
    btnClass: "btn btn-red",
    tags: ["severe_bleeding"],
    canWalk: false,
    breathingAfterAirway: true,
    obeysCommands: true,
    airwayCompromised: false,
    uncontrolledBleeding: true,
  },
  {
    id: "airway",
    label: "AIRWAY / UNCONSCIOUS (RED / UNSTABLE)",
    btnClass: "btn btn-red",
    tags: ["unconscious_breathing"],
    canWalk: false,
    breathingAfterAirway: true,
    obeysCommands: false,
    airwayCompromised: true,
    uncontrolledBleeding: false,
  },
  {
    id: "head",
    label: "HEAD INJURY (RED)",
    btnClass: "btn btn-amber",
    tags: ["head_injury"],
    canWalk: false,
    breathingAfterAirway: true,
    obeysCommands: false,
    airwayCompromised: false,
    uncontrolledBleeding: false,
  },
  {
    id: "fracture",
    label: "FRACTURE (YELLOW)",
    btnClass: "btn btn-chip",
    tags: ["limb_fracture"],
    canWalk: false,
    breathingAfterAirway: true,
    obeysCommands: true,
    airwayCompromised: false,
    uncontrolledBleeding: false,
  },
  {
    id: "walking",
    label: "WALKING (GREEN)",
    btnClass: "btn btn-green",
    tags: ["minor_cut"],
    canWalk: true,
    breathingAfterAirway: true,
    obeysCommands: true,
    airwayCompromised: false,
    uncontrolledBleeding: false,
  },
];

function previewParamedicStart(req: TriageUpdateRequest): {
  priority: Priority;
  unstable: boolean;
} {
  const unstable =
    req.airway_compromised === true || req.uncontrolled_bleeding === true;
  const rr = req.resp_rate ?? null;
  const hasRedFlag =
    unstable ||
    (rr !== null && (rr > 30 || rr === 0)) ||
    req.radial_pulse_present === false ||
    req.cap_refill_gt_2s === true ||
    req.obeys_commands === false;

  if (req.breathing_after_airway === false) {
    return {
      priority: req.can_walk === true ? "RED" : "BLACK",
      unstable,
    };
  }
  if (hasRedFlag) return { priority: "RED", unstable };
  if (req.can_walk === true) return { priority: "GREEN", unstable };
  return { priority: "YELLOW", unstable };
}

function TriField({
  label,
  hint,
  value,
  onChange,
}: {
  label: string;
  hint?: string;
  value: TriBool;
  onChange: (next: TriBool) => void;
}) {
  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "8px",
        padding: "10px 0",
        borderBottom: "1px solid #e2e8f0",
      }}
    >
      <div>
        <div style={{ fontWeight: 700, fontSize: "14px" }}>{label}</div>
        {hint && <div className="muted">{hint}</div>}
      </div>
      <div className="row">
        <button
          type="button"
          className={`btn btn-chip btn-tri-yes ${value === true ? "active" : ""}`}
          onClick={() => onChange(true)}
        >
          YES
        </button>
        <button
          type="button"
          className={`btn btn-chip btn-tri-no ${value === false ? "active" : ""}`}
          onClick={() => onChange(false)}
        >
          NO
        </button>
        <button
          type="button"
          className={`btn btn-chip btn-tri-unk ${value === null ? "active" : ""}`}
          onClick={() => onChange(null)}
        >
          UNKNOWN
        </button>
      </div>
    </div>
  );
}

export default function CrewPage() {
  const [ambulances, setAmbulances] = useState<Ambulance[]>([]);
  const [selectedAmbId, setSelectedAmbId] = useState<string>("");
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [incident, setIncident] = useState<Incident | null>(null);
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [mode, setMode] = useState<"loading" | "mock" | "live">("loading");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const selectedIncidentIdRef = useRef<string>("");
  const reqSeqRef = useRef(0);
  const incidentRef = useRef<Incident | null>(null);
  incidentRef.current = incident;

  // START form fields (paramedic input).
  const [canWalk, setCanWalk] = useState<TriBool>(null);
  const [breathingAfterAirway, setBreathingAfterAirway] = useState<TriBool>(null);
  const [respRate, setRespRate] = useState<string>("");
  const [radialPulse, setRadialPulse] = useState<TriBool>(null);
  const [capRefillGt2, setCapRefillGt2] = useState<TriBool>(null);
  const [obeysCommands, setObeysCommands] = useState<TriBool>(null);
  const [airwayCompromised, setAirwayCompromised] = useState<TriBool>(null);
  const [uncontrolledBleeding, setUncontrolledBleeding] = useState<TriBool>(null);
  const [injuryTags, setInjuryTags] = useState<string[]>([]);

  const loadData = useCallback(async () => {
    const seq = ++reqSeqRef.current;
    try {
      const [ambList, hospList, incList] = await Promise.all([
        api.getAmbulances(),
        api.getHospitals(),
        api.getIncidents(),
      ]);
      if (seq !== reqSeqRef.current) return;
      setAmbulances(ambList);
      setSelectedAmbId((prev) =>
        ambList.some((a) => a.id === prev) ? prev : ambList[0]?.id ?? "",
      );
      setHospitals(hospList);
      if (incList.length > 0) {
        setIncidents(incList);
        const preferred = selectedIncidentIdRef.current;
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
      }
      setMode("live");
    } catch (err) {
      if (seq !== reqSeqRef.current) return;
      if (err instanceof ApiError) {
        setMessage(err.status === 401 ? "Sign-in required (AUTH_ENABLED=true)." : err.message);
        return;
      }
      setAmbulances(MOCK_AMBULANCES);
      setSelectedAmbId((prev) =>
        MOCK_AMBULANCES.some((a) => a.id === prev) ? prev : MOCK_AMBULANCES[0].id,
      );
      setHospitals(MOCK_HOSPITALS);
      selectedIncidentIdRef.current = MOCK_INCIDENT.id;
      setIncidents([MOCK_INCIDENT]);
      setIncident(MOCK_INCIDENT);
      setAssignments(MOCK_ASSIGNMENTS);
      setMode("mock");
    }
  }, []);

  useEffect(() => {
    void loadData();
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
        };
        ws.onmessage = (evt) => {
          try {
            const parsed = JSON.parse(String(evt.data)) as { type?: string };
            if (parsed.type === "CONNECTED") return;
          } catch {
            // Refresh anyway.
          }
          if (debounceTimer) window.clearTimeout(debounceTimer);
          debounceTimer = window.setTimeout(() => void loadData(), 200);
        };
        ws.onclose = () => {
          if (!closed) {
            reconnectTimer = window.setTimeout(connect, retryMs);
            retryMs = Math.min(10000, retryMs * 2);
          }
        };
      } catch {
        // Mock fallback stays usable offline.
      }
    };
    connect();
    return () => {
      closed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (debounceTimer) window.clearTimeout(debounceTimer);
      ws?.close();
    };
  }, [loadData]);

  const ambulance = ambulances.find((a) => a.id === selectedAmbId) ?? ambulances[0] ?? null;
  const ambAssignments = ambulance
    ? assignments
        .filter((a) => a.ambulance_id === ambulance.id)
        .sort((a, b) => a.trip_number - b.trip_number)
    : [];
  const assignment =
    ambAssignments.find((a) => a.status !== "ARRIVED") ??
    ambAssignments[ambAssignments.length - 1] ??
    null;
  const victim: Victim | null =
    assignment && incident
      ? incident.victims.find((v) => v.id === assignment.victim_id) ?? null
      : null;
  const hospital: Hospital | null = assignment
    ? hospitals.find((h) => h.id === assignment.hospital_id) ?? null
    : null;

  const victimId = victim?.id ?? null;

  useEffect(() => {
    if (!victimId) return;
    const current = incidentRef.current?.victims.find((v) => v.id === victimId);
    if (!current) return;
    setCanWalk(current.can_walk);
    setBreathingAfterAirway(current.breathing_after_airway);
    setRespRate(current.resp_rate === null ? "" : String(current.resp_rate));
    setRadialPulse(current.radial_pulse_present);
    setCapRefillGt2(current.cap_refill_gt_2s);
    setObeysCommands(current.obeys_commands);
    setAirwayCompromised(current.airway_compromised);
    setUncontrolledBleeding(current.uncontrolled_bleeding);
    setInjuryTags(current.injury_tags);
  }, [victimId]);

  const toggleTag = (tag: string) => {
    setInjuryTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag],
    );
  };

  const handleSubmitStart = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!victim) return;

    let parsedRr: number | null = null;
    if (respRate.trim() !== "") {
      const n = Number(respRate);
      if (!Number.isInteger(n) || n < 0 || n > 120) {
        setMessage("Respiratory rate must be an integer between 0 and 120.");
        return;
      }
      parsedRr = n;
    }

    const req: TriageUpdateRequest = {
      triage_source: "PARAMEDIC",
      can_walk: canWalk,
      breathing_after_airway: breathingAfterAirway,
      resp_rate: parsedRr,
      radial_pulse_present: radialPulse,
      cap_refill_gt_2s: capRefillGt2,
      obeys_commands: obeysCommands,
      airway_compromised: airwayCompromised,
      uncontrolled_bleeding: uncontrolledBleeding,
      injury_tags: injuryTags,
    };

    setBusy(true);
    setMessage(null);
    try {
      const res = await api.updateVictimTriage(victim.id, req);
      setIncident((prev) =>
        prev
          ? {
              ...prev,
              victims: prev.victims.map((v) => (v.id === res.victim.id ? res.victim : v)),
            }
          : prev,
      );
      if (res.incident_id === selectedIncidentIdRef.current) {
        setAssignments(res.assignments);
      }
      setMessage(
        `PARAMEDIC START saved: ${res.victim.id} -> ${res.victim.priority}` +
          `${res.victim.unstable ? " (UNSTABLE)" : ""}` +
          `${res.victim.priority === "BLACK" ? " — unassigned (no transport)." : `. Rerouted: ${res.rerouted_victims.length}.`}`,
      );
      setMode("live");
    } catch (err) {
      if (err instanceof ApiError) {
        setMessage(`Triage save rejected: ${err.message}`);
        return;
      }
      const preview = previewParamedicStart(req);
      setIncident((prev) =>
        prev
          ? {
              ...prev,
              victims: prev.victims.map((v) =>
                v.id === victim.id
                  ? {
                      ...v,
                      ...req,
                      priority: preview.priority,
                      unstable: preview.unstable,
                      provisional: false,
                      triage_source: "PARAMEDIC",
                      injury_tags: injuryTags,
                    }
                  : v,
              ),
            }
          : prev,
      );
      if (preview.priority === "BLACK") {
        setAssignments((prev) => prev.filter((a) => a.victim_id !== victim.id));
      }
      setMessage(
        `MOCK MODE: paramedic START preview set ${victim.id} -> ${preview.priority} (provisional=false).`,
      );
      setMode("mock");
    } finally {
      setBusy(false);
    }
  };

  const handleStatus = async (status: AssignmentStatus, etaRemainingMin?: number) => {
    if (!ambulance || !assignment) return;
    if (assignment.status === "ARRIVED" && status !== "ARRIVED") {
      setMessage("ARRIVED assignments cannot revert or be rerouted (Rule 8).");
      return;
    }

    const willLock =
      status === "ARRIVED" ||
      (status === "EN_ROUTE_HOSPITAL" &&
        etaRemainingMin !== undefined &&
        etaRemainingMin < 5);

    setBusy(true);
    setMessage(null);
    try {
      const res = await api.updateAmbulanceStatus(ambulance.id, {
        status,
        victim_id: assignment.victim_id,
        eta_hospital_remaining_min: etaRemainingMin ?? null,
      });
      setAmbulances((prev) =>
        prev.map((a) => (a.id === res.ambulance.id ? res.ambulance : a)),
      );
      const updatedAssignment = res.assignment;
      if (updatedAssignment) {
        setAssignments((prev) =>
          prev.map((a) =>
            a.victim_id === updatedAssignment.victim_id ? updatedAssignment : a,
          ),
        );
      }
      setMessage(
        `Updated ${ambulance.id} status -> ${status}` +
          `${willLock ? " (ROUTE LOCKED <5m to gate)" : ""}.`,
      );
      setMode("live");
    } catch (err) {
      if (err instanceof ApiError) {
        setMessage(`Status update rejected: ${err.message}`);
        return;
      }
      setAssignments((prev) =>
        prev.map((a) =>
          a.victim_id === assignment.victim_id
            ? {
                ...a,
                status,
                eta_hospital_remaining_min: etaRemainingMin ?? a.eta_hospital_remaining_min,
                route_locked: willLock || Boolean(a.route_locked),
              }
            : a,
        ),
      );
      setMessage(
        `MOCK MODE: updated ${ambulance.id} status -> ${status}` +
          `${willLock ? " (ROUTE LOCKED <5m to gate)" : ""}.`,
      );
      setMode("mock");
    } finally {
      setBusy(false);
    }
  };

  const applyPreset = (preset: (typeof QUICK_EMT_PRESETS)[number]) => {
    setCanWalk(preset.canWalk);
    setBreathingAfterAirway(preset.breathingAfterAirway);
    // Clear hidden detailed vitals so stale RED flags inside <details> never override the preset.
    setRespRate("");
    setRadialPulse(null);
    setCapRefillGt2(null);
    setObeysCommands(preset.obeysCommands);
    setAirwayCompromised(preset.airwayCompromised);
    setUncontrolledBleeding(preset.uncontrolledBleeding);
    setInjuryTags(preset.tags);
    setMessage(`1-tap preset loaded: ${preset.label}. Tap "Save START & Re-plan" to confirm.`);
  };

  const mapsUrl = hospital
    ? `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(
        `${hospital.lat},${hospital.lng}`,
      )}`
    : null;

  return (
    <section className="container-narrow stack">
      <div className="row-between">
        <div>
          <h1 className="page-title">Ambulance Crew View</h1>
          <p className="page-sub" style={{ marginBottom: 0 }}>
            Adult START tap form — paramedic input overrides bystander provisional priority
            and triggers re-plan.
          </p>
        </div>
        <span
          className={`badge ${
            mode === "live" ? "badge-green" : mode === "mock" ? "badge-amber" : "badge-slate"
          }`}
        >
          {mode === "live" ? "LIVE API" : mode === "mock" ? "MOCK DATA" : "LOADING"}
        </span>
      </div>

      <div className="card stack">
        <div>
          <label htmlFor="amb-select" className="label">
            Ambulance Unit (SIMULATED)
          </label>
          <select
            id="amb-select"
            className="select"
            value={ambulance?.id ?? ""}
            onChange={(e) => {
              setSelectedAmbId(e.target.value);
              setMessage(null);
            }}
          >
            {ambulances.map((a) => (
              <option key={a.id} value={a.id}>
                {a.id} ({a.type})
              </option>
            ))}
          </select>
        </div>

        {incidents.length > 1 && incident && (
          <div>
            <label htmlFor="crew-inc-select" className="label">
              Incident
            </label>
            <select
              id="crew-inc-select"
              className="select"
              value={incident.id}
              onChange={(e) => {
                selectedIncidentIdRef.current = e.target.value;
                setMessage(null);
                void loadData();
              }}
            >
              {incidents.map((inc) => (
                <option key={inc.id} value={inc.id}>
                  {inc.id} ({inc.victim_count} victims · {inc.status})
                </option>
              ))}
            </select>
          </div>
        )}

        {mode === "loading" ? (
          <div className="muted">Connecting to backend...</div>
        ) : !incident ? (
          <div className="row-between">
            <div>
              <strong>No incidents yet</strong>
              <div className="muted">No active dispatches on the live backend.</div>
            </div>
            <Link href="/caller" className="btn btn-primary">
              Report an incident
            </Link>
          </div>
        ) : assignment && victim && hospital ? (
          <div className="card" style={{ marginTop: 0, background: "#f8fafc" }}>
            <div className="row-between">
              <strong>
                {victim.id} · Trip #{assignment.trip_number}
              </strong>
              <div className="row">
                <span
                  className={`badge ${
                    victim.priority === "RED"
                      ? "badge-red"
                      : victim.priority === "YELLOW"
                        ? "badge-amber"
                        : victim.priority === "GREEN"
                          ? "badge-green"
                          : "badge-dark"
                  }`}
                >
                  {victim.priority}
                </span>
                <span className={`badge ${victim.provisional ? "badge-slate" : "badge-blue"}`}>
                  {victim.provisional ? "PROVISIONAL" : "PARAMEDIC FINAL"}
                </span>
                {victim.unstable && <span className="badge badge-red">UNSTABLE</span>}
              </div>
            </div>

            <div style={{ marginTop: "8px", fontSize: "14px" }}>
              Destination: <strong>{hospital.id}</strong> — {hospital.name}
            </div>
            <div className="muted">
              ETA total: <strong>{assignment.total_min.toFixed(1)} min</strong> (scene{" "}
              {assignment.eta_scene_min} + load {assignment.loading_min} + drive{" "}
              {assignment.drive_min} + queue {assignment.queue_min})
            </div>

            {(assignment.call_hospital || hospital.status === "UNKNOWN") && (
              <div className="alert alert-danger" style={{ marginTop: "8px" }}>
                <strong>UNKNOWN hospital — call hospital</strong> before arrival.
              </div>
            )}

            <div className="row" style={{ marginTop: "10px" }}>
              {mapsUrl && (
                <a
                  href={mapsUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn btn-primary"
                >
                  Open in Google Maps
                </a>
              )}
              <span className="badge badge-blue">Status: {assignment.status}</span>
              {assignment.route_locked && (
                <span className="badge badge-dark">ROUTE LOCKED (&lt;5m / ARRIVED)</span>
              )}
            </div>
          </div>
        ) : (
          <div className="muted">No active assignment for {ambulance?.id}.</div>
        )}
      </div>

      {assignment && (
        <div className="card stack">
          <h2 style={{ margin: 0, fontSize: "16px" }}>Trip Status</h2>
          <div className="row">
            {LIFECYCLE_STEPS.map((step) => {
              const locked = assignment.status === "ARRIVED" && step !== "ARRIVED";
              return (
                <button
                  key={step}
                  type="button"
                  disabled={busy || locked}
                  className={`btn btn-chip ${
                    assignment.status === step ? "active" : ""
                  }`}
                  onClick={() => void handleStatus(step)}
                >
                  {step}
                </button>
              );
            })}
            <button
              type="button"
              disabled={busy || assignment.status === "ARRIVED"}
              className="btn btn-amber"
              onClick={() => void handleStatus("EN_ROUTE_HOSPITAL", 3)}
            >
              &lt;5m from Gate (Lock Route)
            </button>
          </div>
        </div>
      )}

      {victim && (
        <form onSubmit={handleSubmitStart} className="card stack">
          <div>
            <h2 style={{ margin: "0 0 4px", fontSize: "16px" }}>
              Solo-EMT 1-Tap Mode (ADR-011)
            </h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Pick one big preset button (pre-filled &amp; editable) — detailed START
              vitals below are optional so a solo EMT is never delayed.
            </p>
            <div className="row">
              {QUICK_EMT_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  className={preset.btnClass}
                  onClick={() => applyPreset(preset)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>

          <details>
            <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: "14px" }}>
              Expand detailed adult START vitals (optional)
            </summary>
            <div className="stack" style={{ marginTop: "8px" }}>
              <TriField label="Can walk?" value={canWalk} onChange={setCanWalk} />
              <TriField
                label="Breathing after airway opened?"
                hint="Only paramedic NO sets BLACK"
                value={breathingAfterAirway}
                onChange={setBreathingAfterAirway}
              />

              <div style={{ padding: "10px 0", borderBottom: "1px solid #e2e8f0" }}>
                <label htmlFor="resp-rate" className="label">
                  Respiratory Rate (breaths / min, optional)
                </label>
                <input
                  id="resp-rate"
                  type="number"
                  min={0}
                  max={120}
                  className="input"
                  placeholder="e.g. 22 (>30 triggers RED)"
                  value={respRate}
                  onChange={(e) => setRespRate(e.target.value)}
                />
              </div>

              <TriField
                label="Radial pulse present?"
                hint="NO triggers RED"
                value={radialPulse}
                onChange={setRadialPulse}
              />
              <TriField
                label="Capillary refill > 2s?"
                hint="YES triggers RED"
                value={capRefillGt2}
                onChange={setCapRefillGt2}
              />
              <TriField
                label="Obeys simple commands?"
                hint="NO triggers RED"
                value={obeysCommands}
                onChange={setObeysCommands}
              />
              <TriField
                label="Airway compromised? (UNSTABLE)"
                hint="Two-tier: routes to fastest stabilization ER; DIVERT never blocks"
                value={airwayCompromised}
                onChange={setAirwayCompromised}
              />
              <TriField
                label="Uncontrolled bleeding? (UNSTABLE)"
                hint="Two-tier: routes to fastest stabilization ER; DIVERT never blocks"
                value={uncontrolledBleeding}
                onChange={setUncontrolledBleeding}
              />

              <div>
                <span className="label">Injury tags</span>
                <div className="row">
                  {INJURY_TAG_OPTIONS.map((tag) => (
                    <button
                      key={tag}
                      type="button"
                      className={`btn btn-chip ${injuryTags.includes(tag) ? "active" : ""}`}
                      onClick={() => toggleTag(tag)}
                    >
                      {tag.replace(/_/g, " ")}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </details>

          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Saving START Triage..." : "Save START & Re-plan"}
          </button>
        </form>
      )}

      {message && <div className="alert alert-info">{message}</div>}
    </section>
  );
}
