"use client";

import { useRef, useState } from "react";
import { api } from "@/lib/api";
import {
  DEFAULT_SCENE_COORDS,
  HAZARD_OPTIONS,
  INJURY_TAG_OPTIONS,
} from "@/lib/mocks";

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
  const [victimCount, setVictimCount] = useState<number | null>(null);
  const [injuryTags, setInjuryTags] = useState<string[]>([]);
  const [hazards, setHazards] = useState<string[]>(["vehicle_collision"]);

  const [canWalk, setCanWalk] = useState<TriBool>(null);
  const [unresponsive, setUnresponsive] = useState<TriBool>(null);
  const [abnormalBreathing, setAbnormalBreathing] = useState<TriBool>(null);
  const [heavyBleeding, setHeavyBleeding] = useState<TriBool>(null);
  const [airwayCompromised, setAirwayCompromised] = useState<TriBool>(null);
  const [uncontrolledBleeding, setUncontrolledBleeding] = useState<TriBool>(null);

  const [gpsMsg, setGpsMsg] = useState<string | null>(null);
  const [audioBase64, setAudioBase64] = useState<string | null>(null);
  const [audioMimeType, setAudioMimeType] = useState<string>("");
  const [audioLabel, setAudioLabel] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [incidentId, setIncidentId] = useState<string | null>(null);
  const audioInputRef = useRef<HTMLInputElement | null>(null);
  const readerTokenRef = useRef(0);

  const handleAudioPick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    readerTokenRef.current += 1;
    const token = readerTokenRef.current;
    if (!file) {
      setAudioBase64(null);
      setAudioMimeType("");
      setAudioLabel(null);
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      setErrorMsg("Voice clip is larger than 10 MB — use text or buttons instead.");
      e.target.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (token !== readerTokenRef.current) return;
      if (typeof reader.result === "string") {
        setAudioBase64(reader.result);
        setAudioMimeType(file.type || "audio/wav");
        setAudioLabel(file.name);
        setErrorMsg(null);
      }
    };
    reader.onerror = () => {
      if (token !== readerTokenRef.current) return;
      setErrorMsg("Could not read voice file — you can still submit with text/buttons.");
    };
    reader.readAsDataURL(file);
  };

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
    setStatusNote(null);
    setIncidentId(null);

    const hasQuickAnswer =
      injuryTags.length > 0 ||
      canWalk !== null ||
      unresponsive !== null ||
      abnormalBreathing !== null ||
      heavyBleeding !== null ||
      airwayCompromised !== null ||
      uncontrolledBleeding !== null;
    if (!text.trim() && !audioBase64 && !hasQuickAnswer) {
      setErrorMsg("Please describe what happened, attach a voice note, or tap a quick answer.");
      setSubmitting(false);
      return;
    }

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

    try {
      // Untouched victimCount stays null so text count is used; explicit user value overrides.
      if (audioBase64) {
        const res = await api.submitIntakeVoice({
          audio_base64: audioBase64,
          mime_type: audioMimeType || "audio/wav",
          fallback_text: text.trim(),
          lat: parsedLat,
          lng: parsedLng,
          direction: direction || null,
          victim_count: victimCount,
          injury_tags: injuryTags,
          hazards,
          can_walk: canWalk,
          unresponsive,
          abnormal_breathing: abnormalBreathing,
          heavy_bleeding: heavyBleeding,
          airway_compromised: airwayCompromised,
          uncontrolled_bleeding: uncontrolledBleeding,
        });
        setIncidentId(res.incident.id);
        setStatusNote(
          res.used_voice_fallback
            ? "Voice could not be transcribed clearly — your text/button details were still sent."
            : null,
        );
        readerTokenRef.current += 1;
        setAudioBase64(null);
        setAudioMimeType("");
        setAudioLabel(null);
        if (audioInputRef.current) audioInputRef.current.value = "";
      } else {
        const res = await api.submitIntakeText({
          text: text.trim(),
          lat: parsedLat,
          lng: parsedLng,
          direction: direction || null,
          victim_count: victimCount,
          injury_tags: injuryTags,
          hazards,
          can_walk: canWalk,
          unresponsive,
          abnormal_breathing: abnormalBreathing,
          heavy_bleeding: heavyBleeding,
          airway_compromised: airwayCompromised,
          uncontrolled_bleeding: uncontrolledBleeding,
        });
        setIncidentId(res.incident.id);
      }
    } catch {
      setErrorMsg("Could not send your report right now. Please call 112 immediately.");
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

          <details>
            <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: "13px" }}>
              Optional: Attach a short voice note (Hindi / Hinglish / English)
            </summary>
            <div className="stack" style={{ marginTop: "8px", gap: "6px" }}>
              <input
                ref={audioInputRef}
                type="file"
                accept="audio/*"
                aria-label="Upload optional voice note"
                onChange={handleAudioPick}
              />
              <div className="muted">
                Audio is discarded immediately after use. If speech is noisy or unclear,
                your text and buttons are used safely.
              </div>
              {audioLabel && (
                <div className="row">
                  <span className="badge badge-blue">Attached: {audioLabel}</span>
                  <button
                    type="button"
                    className="btn btn-chip"
                    onClick={() => {
                      readerTokenRef.current += 1;
                      setAudioBase64(null);
                      setAudioMimeType("");
                      setAudioLabel(null);
                      if (audioInputRef.current) audioInputRef.current.value = "";
                    }}
                  >
                    Remove
                  </button>
                </div>
              )}
            </div>
          </details>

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
            <div>
              <span className="label" style={{ marginBottom: 0 }}>
                Estimated victims
              </span>
              <div className="muted">
                {victimCount === null
                  ? "Auto — taken from your description unless you set a number."
                  : "Using the number you selected."}
              </div>
            </div>
            <div className="row">
              <button
                type="button"
                className="btn"
                aria-label="Decrease victims"
                disabled={victimCount !== null && victimCount <= 1}
                onClick={() =>
                  setVictimCount((c) => (c === null ? 1 : Math.max(1, c - 1)))
                }
              >
                -
              </button>
              <input
                type="number"
                min={1}
                max={50}
                className="input"
                aria-label="Estimated victims count"
                placeholder="Auto"
                value={victimCount ?? ""}
                onChange={(e) => {
                  const val = e.target.value.trim();
                  if (val === "") {
                    setVictimCount(null);
                    return;
                  }
                  const n = Number(val);
                  if (Number.isInteger(n) && n >= 1 && n <= 50) {
                    setVictimCount(n);
                  }
                }}
                style={{ width: "76px", textAlign: "center", fontWeight: 700 }}
              />
              <button
                type="button"
                className="btn"
                aria-label="Increase victims"
                onClick={() =>
                  setVictimCount((c) => (c === null ? 2 : Math.min(50, c + 1)))
                }
              >
                +
              </button>
              {victimCount !== null && (
                <button
                  type="button"
                  className="btn btn-chip"
                  onClick={() => setVictimCount(null)}
                >
                  Auto
                </button>
              )}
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
          {submitting ? "Sending report..." : "Send Emergency Report"}
        </button>
      </form>

      {incidentId && (
        <div className="card stack">
          <h2 style={{ margin: 0, fontSize: "18px" }}>Report received</h2>
          <p style={{ margin: 0 }}>
            Your report has been logged for emergency coordination.
          </p>
          <div style={{ fontSize: "20px", fontWeight: 800 }}>
            Incident ID: {incidentId}
          </div>
          {statusNote && <div className="alert alert-warn">{statusNote}</div>}
          <div className="alert alert-danger">
            <strong>Please call 112 immediately</strong> if you have not already spoken to
            emergency services.
          </div>
          <div className="row">
            <a href="tel:112" className="btn btn-red">
              Call 112
            </a>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setIncidentId(null);
                setErrorMsg(null);
              }}
            >
              Send another report
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
