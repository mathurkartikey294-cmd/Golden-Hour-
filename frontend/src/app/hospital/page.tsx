"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, WS_URL } from "@/lib/api";
import { MOCK_ASSIGNMENTS, MOCK_HOSPITALS, MOCK_INCIDENT } from "@/lib/mocks";
import type {
  Assignment,
  ERLoad,
  Hospital,
  HospitalRespondAction,
  Incident,
  NeuroMode,
} from "@/lib/types";

const ACTIONS: {
  action: HospitalRespondAction;
  label: string;
  desc: string;
  btnClass: string;
}[] = [
  {
    action: "ACCEPT",
    label: "ACK PRE-ALERT",
    desc: "Confirms bay prep; clears ER LOAD RED & UNKNOWN (keeps CT/Neuro faults per ADR-006b)",
    btnClass: "btn btn-green",
  },
  {
    action: "NO_BAY",
    label: "ER LOAD RED (Audited)",
    desc: "Surge alert logged for 112 audit — never refuses UNSTABLE stabilization",
    btnClass: "btn btn-amber",
  },
  {
    action: "CT_DOWN",
    label: "CT DOWN (Audited)",
    desc: "Logged fault; affects only stable victims needing CT",
    btnClass: "btn btn-red",
  },
  {
    action: "NO_NEURO",
    label: "NO NEURO (Audited)",
    desc: "Logged fault; affects only stable victims needing neuro",
    btnClass: "btn btn-red",
  },
];

function playAlertChime() {
  try {
    const AudioCtx = window.AudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = 880;
    gain.gain.value = 0.08;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.18);
  } catch {
    // Ignore autoplay restriction silently.
  }
}

export default function HospitalPage() {
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [incident, setIncident] = useState<Incident | null>(null);
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [mode, setMode] = useState<"loading" | "mock" | "live">("loading");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [audioEnabled, setAudioEnabled] = useState(false);
  const [hbErLoad, setHbErLoad] = useState<ERLoad>("GREEN");
  const [hbCtAvailable, setHbCtAvailable] = useState(true);
  const [hbNeuroMode, setHbNeuroMode] = useState<NeuroMode>("IN_HOUSE");

  const selectedIncidentIdRef = useRef<string>("");
  const audioEnabledRef = useRef(false);
  audioEnabledRef.current = audioEnabled;

  const loadData = useCallback(async () => {
    try {
      const [hospList, incList] = await Promise.all([
        api.getHospitals(),
        api.getIncidents(),
      ]);
      setHospitals(hospList);
      setSelectedId((prev) =>
        hospList.some((h) => h.id === prev) ? prev : hospList[0]?.id ?? "",
      );
      if (incList.length > 0) {
        setIncidents(incList);
        const preferred = selectedIncidentIdRef.current;
        const target =
          incList.find((i) => i.id === preferred) ??
          incList.find((i) => i.status !== "RESOLVED") ??
          incList[0];
        selectedIncidentIdRef.current = target.id;
        const bundle = await api.getIncident(target.id);
        setIncident(bundle.incident);
        setAssignments(bundle.assignments);
      } else {
        selectedIncidentIdRef.current = "";
        setIncidents([]);
        setIncident(null);
        setAssignments([]);
      }
      setMode("live");
    } catch {
      setHospitals(MOCK_HOSPITALS);
      setSelectedId((prev) =>
        MOCK_HOSPITALS.some((h) => h.id === prev) ? prev : MOCK_HOSPITALS[0].id,
      );
      selectedIncidentIdRef.current = MOCK_INCIDENT.id;
      setIncidents([MOCK_INCIDENT]);
      setIncident(MOCK_INCIDENT);
      setAssignments(MOCK_ASSIGNMENTS);
      setMode("mock");
    }
  }, []);

  useEffect(() => {
    void loadData();
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(WS_URL);
      ws.onmessage = () => {
        if (audioEnabledRef.current) {
          playAlertChime();
        }
        void loadData();
      };
    } catch {
      // Offline mock mode stays usable.
    }
    return () => {
      ws?.close();
    };
  }, [loadData]);

  const hospital = hospitals.find((h) => h.id === selectedId) ?? hospitals[0] ?? null;
  const inbound = hospital ? assignments.filter((a) => a.hospital_id === hospital.id) : [];
  const victimById = new Map((incident?.victims ?? []).map((v) => [v.id, v]));

  const handleSaveHeartbeat = async () => {
    if (!hospital) return;
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await api.sendHospitalHeartbeat(hospital.id, {
        er_load: hbErLoad,
        ct_available: hbCtAvailable,
        neuro_mode: hbNeuroMode,
        actor_id: "shift_desk",
        note: "shift_readiness_heartbeat",
      });
      setHospitals((prev) =>
        prev.map((h) => (h.id === res.hospital.id ? res.hospital : h)),
      );
      setStatusMsg(
        `Shift Heartbeat saved (audited) for ${hospital.id}: ER=${hbErLoad}, CT=${hbCtAvailable ? "ON" : "OFF"}, Neuro=${hbNeuroMode}.`,
      );
      setMode("live");
    } catch {
      setHospitals((prev) =>
        prev.map((h) =>
          h.id !== hospital.id
            ? h
            : {
                ...h,
                er_load: hbErLoad,
                ct_available: hbCtAvailable,
                neuro_mode: hbNeuroMode,
                status: hbErLoad === "RED" ? "DIVERT" : "ACCEPT",
                capabilities:
                  hbNeuroMode === "UNAVAILABLE"
                    ? h.capabilities.filter((c) => c !== "neuro")
                    : h.capabilities.includes("neuro")
                      ? h.capabilities
                      : [...h.capabilities, "neuro"],
                shift_updated_at: new Date().toISOString(),
              },
        ),
      );
      setStatusMsg(`MOCK MODE: shift heartbeat previewed on ${hospital.id}.`);
      setMode("mock");
    } finally {
      setBusy(false);
    }
  };

  const handleAction = async (action: HospitalRespondAction) => {
    if (!hospital || !incident) return;
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await api.hospitalRespond(hospital.id, {
        action,
        incident_id: incident.id,
        note: "hospital_card_tap",
      });
      setHospitals((prev) =>
        prev.map((h) => (h.id === res.hospital.id ? res.hospital : h)),
      );
      setAssignments(res.assignments);
      setStatusMsg(
        `Sent ${action} for ${hospital.id} (rerouted: ${res.rerouted_victims.length}).`,
      );
      setMode("live");
    } catch {
      // Apply ADR-006 Option (b) preview locally in mock mode.
      setHospitals((prev) =>
        prev.map((h) => {
          if (h.id !== hospital.id) return h;
          if (action === "ACCEPT") {
            const seed = MOCK_HOSPITALS.find((m) => m.id === h.id);
            return {
              ...h,
              status: "ACCEPT",
              free_resus_bays: seed ? seed.free_resus_bays : h.free_resus_bays,
            };
          }
          if (action === "NO_BAY") {
            return { ...h, status: "DIVERT", free_resus_bays: 0 };
          }
          if (action === "CT_DOWN") {
            return { ...h, ct_available: false };
          }
          return {
            ...h,
            capabilities: h.capabilities.filter((c) => c !== "neuro"),
          };
        }),
      );
      setStatusMsg(`MOCK MODE: previewed ${action} locally on ${hospital.id}.`);
      setMode("mock");
    } finally {
      setBusy(false);
    }
  };

  if (mode === "loading") {
    return <p>Connecting to backend...</p>;
  }

  if (!hospital) {
    return <p>No hospitals available.</p>;
  }

  return (
    <section className="container-narrow stack">
      <div className="row-between">
        <div>
          <h1 className="page-title">Hospital Response Card</h1>
          <p className="page-sub" style={{ marginBottom: 0 }}>
            Zero-PII inbound alerts · 1-tap temporary override (seed registry untouched).
          </p>
        </div>
        <div className="row">
          <button
            type="button"
            className={`btn btn-chip ${audioEnabled ? "active" : ""}`}
            onClick={() => setAudioEnabled((prev) => !prev)}
          >
            {audioEnabled ? "Chime ON" : "Enable Chime"}
          </button>
          <span
            className={`badge ${
              mode === "live" ? "badge-green" : mode === "mock" ? "badge-amber" : "badge-slate"
            }`}
          >
            {mode === "live" ? "LIVE API" : mode === "mock" ? "MOCK DATA" : "LOADING"}
          </span>
        </div>
      </div>

      <div className="alert alert-info">
        <strong>Production ER Kiosk (ADR-011):</strong> Emergency stabilization cannot be
        refused — pre-alerts are un-rejectable and every surge/fault tap is logged for 112
        audit. Telegram is an optional demo adapter only.
      </div>

      <div className="card stack">
        <div>
          <label htmlFor="hospital-select" className="label">
            Hospital (SIMULATED)
          </label>
          <select
            id="hospital-select"
            className="select"
            value={hospital.id}
            onChange={(e) => {
              setSelectedId(e.target.value);
              setStatusMsg(null);
            }}
          >
            {hospitals.map((h) => (
              <option key={h.id} value={h.id}>
                {h.id} — {h.name} ({h.status})
              </option>
            ))}
          </select>
        </div>

        {incidents.length > 1 && incident && (
          <div>
            <label htmlFor="hospital-inc-select" className="label">
              Incident
            </label>
            <select
              id="hospital-inc-select"
              className="select"
              value={incident.id}
              onChange={(e) => {
                selectedIncidentIdRef.current = e.target.value;
                setStatusMsg(null);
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

        <div className="row">
          <span
            className={`badge ${
              hospital.status === "ACCEPT"
                ? "badge-green"
                : hospital.status === "DIVERT"
                  ? "badge-amber"
                  : "badge-red pulse-badge"
            }`}
          >
            {hospital.status === "UNKNOWN" ? "UNKNOWN — call hospital" : hospital.status}
          </span>
          <span className="badge badge-slate">Free bays: {hospital.free_resus_bays}</span>
          <span className={`badge ${hospital.ct_available ? "badge-green" : "badge-red"}`}>
            CT: {hospital.ct_available ? "UP" : "DOWN"}
          </span>
          <span
            className={`badge ${
              (hospital.er_load ?? "GREEN") === "GREEN"
                ? "badge-green"
                : hospital.er_load === "AMBER"
                  ? "badge-amber"
                  : "badge-red"
            }`}
          >
            ER LOAD: {hospital.er_load ?? "GREEN"}
          </span>
          {hospital.neuro_mode && (
            <span className="badge badge-slate">Neuro: {hospital.neuro_mode}</span>
          )}
          {hospital.designated && <span className="badge badge-blue">PM-RAHAT</span>}
        </div>
        <div className="muted">Capabilities: {hospital.capabilities.join(", ")}</div>
      </div>

      <div className="card stack">
        <h2 style={{ margin: 0, fontSize: "16px" }}>
          Shift Readiness Heartbeat (6–8 hr Update)
        </h2>
        <div className="grid-3">
          <div>
            <label htmlFor="hb-er-load" className="label">
              ER Load
            </label>
            <select
              id="hb-er-load"
              className="select"
              value={hbErLoad}
              onChange={(e) => setHbErLoad(e.target.value as ERLoad)}
            >
              <option value="GREEN">GREEN (Ready)</option>
              <option value="AMBER">AMBER (Busy)</option>
              <option value="RED">RED (Surge — audited)</option>
            </select>
          </div>
          <div>
            <label htmlFor="hb-ct" className="label">
              CT Scanner
            </label>
            <select
              id="hb-ct"
              className="select"
              value={hbCtAvailable ? "ON" : "OFF"}
              onChange={(e) => setHbCtAvailable(e.target.value === "ON")}
            >
              <option value="ON">ON</option>
              <option value="OFF">OFF</option>
            </select>
          </div>
          <div>
            <label htmlFor="hb-neuro" className="label">
              Neuro Coverage
            </label>
            <select
              id="hb-neuro"
              className="select"
              value={hbNeuroMode}
              onChange={(e) => setHbNeuroMode(e.target.value as NeuroMode)}
            >
              <option value="IN_HOUSE">IN_HOUSE</option>
              <option value="ON_CALL">ON_CALL</option>
              <option value="UNAVAILABLE">UNAVAILABLE</option>
            </select>
          </div>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy}
          onClick={() => void handleSaveHeartbeat()}
        >
          Save Shift Heartbeat (Audited)
        </button>
      </div>

      <div className="card stack">
        <h2 style={{ margin: 0, fontSize: "16px" }}>
          Audited Fault / Pre-Alert Actions (No Reject Button)
        </h2>
        <div className="grid-2">
          {ACTIONS.map((item) => (
            <button
              key={item.action}
              type="button"
              className={item.btnClass}
              disabled={busy || !incident}
              onClick={() => void handleAction(item.action)}
              style={{ flexDirection: "column", alignItems: "flex-start", padding: "12px" }}
            >
              <span>{item.label}</span>
              <span style={{ fontSize: "11px", fontWeight: 500, opacity: 0.92 }}>
                {item.desc}
              </span>
            </button>
          ))}
        </div>
        {statusMsg && <div className="alert alert-info">{statusMsg}</div>}
      </div>

      <div className="card stack">
        <h2 style={{ margin: 0, fontSize: "16px" }}>
          Inbound Anonymous Cases ({inbound.length})
          {incident ? ` — ${incident.id}` : ""}
        </h2>
        {!incident ? (
          <div className="row-between">
            <div>
              <strong>No incidents yet</strong>
              <div className="muted">No inbound cases on the live backend right now.</div>
            </div>
            <Link href="/caller" className="btn btn-primary">
              Report an incident
            </Link>
          </div>
        ) : inbound.length === 0 ? (
          <div className="muted">No victims currently routed to {hospital.id}.</div>
        ) : (
          inbound.map((a) => {
            const victim = victimById.get(a.victim_id);
            return (
              <div
                key={a.victim_id}
                className="card"
                style={{ marginTop: 0, background: "#f8fafc" }}
              >
                <div className="row-between">
                  <strong>
                    {a.victim_id} (zero PII) · Trip #{a.trip_number}
                  </strong>
                  <div className="row">
                    {victim && (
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
                    )}
                    {victim?.unstable && (
                      <span className="badge badge-red">UNSTABLE</span>
                    )}
                  </div>
                </div>
                <div className="muted" style={{ marginTop: "6px" }}>
                  ETA total: <strong>{a.total_min.toFixed(1)} min</strong> (drive{" "}
                  {a.drive_min}m, queue {a.queue_min}m) · Status: {a.status}
                  {a.route_locked ? " · ROUTE LOCKED (<5m)" : ""}
                </div>
                {victim?.required_capabilities.length ? (
                  <div className="muted">
                    Required: {victim.required_capabilities.join(", ")}
                  </div>
                ) : null}
                {victim?.unstable && (
                  <div className="alert alert-danger" style={{ marginTop: "8px" }}>
                    UNSTABLE victim — DIVERT is advisory only and never blocks arrival for
                    stabilisation (Hard Rule 5).
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
