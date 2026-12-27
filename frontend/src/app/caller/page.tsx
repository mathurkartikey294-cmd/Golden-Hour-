"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import {
  DEFAULT_SCENE_COORDS,
  HAZARD_OPTIONS,
  INJURY_TAG_OPTIONS,
} from "@/lib/mocks";
import type { IntakeReport } from "@/lib/types";

type TriBool = boolean | null;

function TriToggle({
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

export default function CallerPage() {
  const [text, setText] = useState("");
  const [lat, setLat] = useState(String(DEFAULT_SCENE_COORDS.lat));
  const [lng, setLng] = useState(String(DEFAULT_SCENE_COORDS.lng));
  const [direction, setDirection] = useState<string>("");
  const [victimCount, setVictimCount] = useState(1);
  const [injuryTags, setInjuryTags] = useState<string[]>([]);
  const [hazards, setHazards] = useState<string[]>(["vehicle_collision"]);

  const [canWalk, setCanWalk] = useState<TriBool>(null);
  const [unresponsive, setUnresponsive] = useState<TriBool>(null);
  const [abnormalBreathing, setAbnormalBreathing] = useState<TriBool>(null);
  const [heavyBleeding, setHeavyBleeding] = useState<TriBool>(null);
  const [airwayCompromised, setAirwayCompromised] = useState<TriBool>(null);
  const [uncontrolledBleeding, setUncontrolledBleeding] = useState<TriBool>(null);

  const [gpsMsg, setGpsMsg] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [mode, setMode] = useState<"idle" | "live" | "mock">("idle");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [submittedReport, setSubmittedReport] = useState<IntakeReport | null>(null);
  const [incidentId, setIncidentId] = useState<string | null>(null);
  const [firstAidCards, setFirstAidCards] = useState<
    { tag: string; title: string; is_placeholder: boolean; steps: string[] }[]
  >([]);

  const toggleItem = (
    list: string[],
    setList: (next: string[]) => void,
    item: string,
  ) => {
    setList(list.includes(item) ? list.filter((x) => x !== item) : [...list, item]);
  };

  const handleUseGps = () => {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setGpsMsg("GPS unavailable in this browser — using simulated Delhi coords.");
      return;
    }
    setGpsMsg("Fetching location...");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLat(pos.coords.latitude.toFixed(5));
        setLng(pos.coords.longitude.toFixed(5));
        setGpsMsg("GPS coordinates captured.");
      },
      () => {
        setGpsMsg("Location denied — keeping simulated Mukarba Chowk coords.");
      },
      { timeout: 6000 },
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setErrorMsg(null);

    const trimmedLat = lat.trim();
    const trimmedLng = lng.trim();
    const parsedLat = Number(trimmedLat);
    const parsedLng = Number(trimmedLng);
    if (
      trimmedLat === "" ||
      trimmedLng === "" ||
      !Number.isFinite(parsedLat) ||
      !Number.isFinite(parsedLng) ||
      parsedLat < -90 ||
      parsedLat > 90 ||
      parsedLng < -180 ||
      parsedLng > 180
    ) {
      setErrorMsg("Enter valid latitude (-90..90) and longitude (-180..180).");
      setSubmitting(false);
      return;
    }

    // Explicitly NO priority / provisional / medical advice fields (Rule 1).
    const payload: IntakeReport = {
      lat: parsedLat,
      lng: parsedLng,
      reported_at: new Date().toISOString(),
      victim_count: Math.max(1, victimCount),
      observations: [
        {
          label: "V1",
          injury_tags: injuryTags,
          can_walk: canWalk,
          unresponsive,
          abnormal_breathing: abnormalBreathing,
          heavy_bleeding: heavyBleeding,
          airway_compromised: airwayCompromised,
          uncontrolled_bleeding: uncontrolledBleeding,
        },
      ],
      hazards,
      confidence: text.trim() ? 0.65 : 0.6,
      raw_text: text.trim() || null,
      direction: direction || null,
    };

    try {
      const res = await api.submitIntake(payload);
      setSubmittedReport(payload);
      setIncidentId(res.incident.id);
      setMode("live");
      try {
        const fa = await api.getFirstAid(injuryTags.length > 0 ? injuryTags : ["fallback"]);
        setFirstAidCards(fa.cards);
      } catch {
        setFirstAidCards([]);
      }
    } catch {
      // Offline / mock fallback so phone UI works standalone against mock API.
      setSubmittedReport(payload);
      setIncidentId("MOCK-INC-LOCAL");
      setFirstAidCards([]);
      setMode("mock");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="container-narrow stack">
      <div>
        <div className="row-between">
          <h1 className="page-title">Caller View</h1>
          <span className="badge badge-amber">SIMULATED · NO PII</span>
        </div>
        <p className="page-sub">
          Quick text &amp; button crash report. Do NOT enter patient names, phone numbers,
          or Aadhaar. In a real emergency, call <strong>112</strong> directly.
        </p>
      </div>

      <form onSubmit={handleSubmit} className="stack">
        <div className="card stack">
          <div>
            <label htmlFor="report-text" className="label">
              What happened? (English / Hindi / Hinglish)
            </label>
            <textarea
              id="report-text"
              className="textarea"
              rows={3}
              placeholder="e.g. Mukarba flyover ke paas car aur tempo takra gaye, 5 log ghayal hain..."
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </div>

          <div className="grid-2">
            <div>
              <label htmlFor="lat-input" className="label">
                Latitude
              </label>
              <input
                id="lat-input"
                className="input"
                value={lat}
                onChange={(e) => setLat(e.target.value)}
              />
            </div>
            <div>
              <label htmlFor="lng-input" className="label">
                Longitude
              </label>
              <input
                id="lng-input"
                className="input"
                value={lng}
                onChange={(e) => setLng(e.target.value)}
              />
            </div>
          </div>

          <div className="row">
            <button type="button" className="btn" onClick={handleUseGps}>
              Use Phone GPS
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setLat(String(DEFAULT_SCENE_COORDS.lat));
                setLng(String(DEFAULT_SCENE_COORDS.lng));
                setGpsMsg(`Reset to ${DEFAULT_SCENE_COORDS.label}`);
              }}
            >
              Use Simulated Location
            </button>
          </div>
          {gpsMsg && <div className="muted">{gpsMsg}</div>}

          <div>
            <label htmlFor="direction-select" className="label">
              Highway side / lane (optional — prevents opposite-lane U-turn mix-up)
            </label>
            <select
              id="direction-select"
              className="select"
              value={direction}
              onChange={(e) => setDirection(e.target.value)}
            >
              <option value="">Unknown / city road</option>
              <option value="NORTHBOUND">Northbound</option>
              <option value="SOUTHBOUND">Southbound</option>
              <option value="EASTBOUND">Eastbound</option>
              <option value="WESTBOUND">Westbound</option>
              <option value="SERVICE_LANE">Service lane</option>
            </select>
          </div>
        </div>

        <div className="card stack">
          <div className="row-between">
            <span className="label" style={{ marginBottom: 0 }}>
              Estimated victims
            </span>
            <div className="row">
              <button
                type="button"
                className="btn"
                aria-label="Decrease victims"
                onClick={() => setVictimCount((c) => Math.max(1, c - 1))}
              >
                -
              </button>
              <strong style={{ minWidth: "32px", textAlign: "center", fontSize: "18px" }}>
                {victimCount}
              </strong>
              <button
                type="button"
                className="btn"
                aria-label="Increase victims"
                onClick={() => setVictimCount((c) => Math.min(50, c + 1))}
              >
                +
              </button>
            </div>
          </div>

          <div>
            <span className="label">Observed injuries (tags only)</span>
            <div className="row">
              {INJURY_TAG_OPTIONS.map((tag) => (
                <button
                  key={tag}
                  type="button"
                  className={`btn btn-chip ${injuryTags.includes(tag) ? "active" : ""}`}
                  onClick={() => toggleItem(injuryTags, setInjuryTags, tag)}
                >
                  {tag.replace(/_/g, " ")}
                </button>
              ))}
            </div>
          </div>

          <div>
            <span className="label">Scene hazards</span>
            <div className="row">
              {HAZARD_OPTIONS.map((haz) => (
                <button
                  key={haz}
                  type="button"
                  className={`btn btn-chip ${hazards.includes(haz) ? "active" : ""}`}
                  onClick={() => toggleItem(hazards, setHazards, haz)}
                >
                  {haz.replace(/_/g, " ")}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="card">
          <h2 style={{ margin: "0 0 4px", fontSize: "16px" }}>
            Quick YES / NO Confirmation (Provisional Only)
          </h2>
          <p className="muted" style={{ marginTop: 0 }}>
            Unknown answers never count as normal. Only paramedic START triage overrides
            provisional priority.
          </p>
          <TriToggle
            label="Can the victim walk? (Chal sakta hai?)"
            value={canWalk}
            onChange={setCanWalk}
          />
          <TriToggle
            label="Unresponsive? (Behosh hai?)"
            value={unresponsive}
            onChange={setUnresponsive}
          />
          <TriToggle
            label="Abnormal / not breathing? (Saans normal nahi hai?)"
            value={abnormalBreathing}
            onChange={setAbnormalBreathing}
          />
          <TriToggle
            label="Heavy bleeding? (Tez khoon beh raha hai?)"
            value={heavyBleeding}
            onChange={setHeavyBleeding}
          />
          <TriToggle
            label="Airway compromised?"
            hint="Optional — helps flag UNSTABLE"
            value={airwayCompromised}
            onChange={setAirwayCompromised}
          />
          <TriToggle
            label="Uncontrolled bleeding?"
            hint="Optional — helps flag UNSTABLE"
            value={uncontrolledBleeding}
            onChange={setUncontrolledBleeding}
          />
        </div>

        {errorMsg && <div className="alert alert-danger">{errorMsg}</div>}

        <button type="submit" className="btn btn-primary" disabled={submitting}>
          {submitting ? "Sending IntakeReport..." : "Send Report (IntakeReport JSON)"}
        </button>
      </form>

      {submittedReport && (
        <div className="card stack">
          <div className="row-between">
            <strong>Report Sent · {incidentId}</strong>
            <span className={`badge ${mode === "live" ? "badge-green" : "badge-amber"}`}>
              {mode === "live" ? "LIVE BACKEND" : "MOCK FALLBACK"}
            </span>
          </div>

          <div className="alert alert-info">
            Priority is computed strictly on the backend by{" "}
            <code>backend/app/core/triage.py</code> as <strong>PROVISIONAL</strong> until
            paramedic START input arrives.
          </div>

          {/* Hard Rule 2: Zero AI-written medical advice — backend returns verified JSON or placeholder only. */}
          <div className="alert alert-warn">
            <strong>Verified First-Aid Card (data/first_aid.json):</strong>{" "}
            {firstAidCards.length > 0 ? (
              <span>
                {firstAidCards.map((c) => `${c.tag}: ${c.title}`).join(" | ")}
                {firstAidCards.some((c) => c.is_placeholder)
                  ? " — Awaiting human-verified WHO / Indian Red Cross text with source URL."
                  : ""}
              </span>
            ) : (
              <span>
                <code>TODO_VERIFIED_TEXT</code> — Awaiting human-verified WHO / Indian Red
                Cross instructions with source URL.
              </span>
            )}
          </div>

          <div className="code-box">{JSON.stringify(submittedReport, null, 2)}</div>
        </div>
      )}
    </section>
  );
}
