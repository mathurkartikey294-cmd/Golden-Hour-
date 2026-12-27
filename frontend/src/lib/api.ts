/**
 * Typed REST + WebSocket helpers reading backend URLs from `NEXT_PUBLIC_*` env vars.
 * Never throws unhandled crashes on offline demos: callers fall back cleanly to mock state.
 */

import type {
  Ambulance,
  AmbulanceStatusRequest,
  Assignment,
  BenchmarksSummaryResponse,
  HazardAnalyzeResponse,
  Hospital,
  HospitalHeartbeatRequest,
  HospitalRespondRequest,
  Incident,
  IncidentBundle,
  IncidentReplayResponse,
  IntakeReport,
  OverrideAuditResponse,
  TriageUpdateRequest,
  Victim,
} from "./types";

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

export const WS_URL =
  process.env.NEXT_PUBLIC_WS_URL ??
  `${API_BASE_URL.replace(/^http/i, "ws")}/live`;

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage.getItem("gh_auth_token");
  } catch {
    return null;
  }
}

export function setAuthToken(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) window.sessionStorage.setItem("gh_auth_token", token);
    else window.sessionStorage.removeItem("gh_auth_token");
  } catch {
    // Ignore storage errors in restricted browsing modes.
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getAuthToken();
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new ApiError(res.status, `HTTP ${res.status}: ${text || res.statusText}`);
  }
  return (await res.json()) as T;
}

export const api = {
  getIncidents: () => apiFetch<Incident[]>("/incidents"),
  getIncident: (id: string) => apiFetch<IncidentBundle>(`/incidents/${encodeURIComponent(id)}`),
  getHospitals: () => apiFetch<Hospital[]>("/hospitals"),
  getAmbulances: () => apiFetch<Ambulance[]>("/ambulances"),
  submitIntake: (report: IntakeReport) =>
    apiFetch<IncidentBundle & { merged?: boolean }>("/intake", {
      method: "POST",
      body: JSON.stringify(report),
    }),
  submitIntakeText: (body: {
    text: string;
    lat: number;
    lng: number;
    direction?: string | null;
    victim_count?: number | null;
    injury_tags?: string[];
    hazards?: string[];
    can_walk?: boolean | null;
    unresponsive?: boolean | null;
    abnormal_breathing?: boolean | null;
    heavy_bleeding?: boolean | null;
    airway_compromised?: boolean | null;
    uncontrolled_bleeding?: boolean | null;
  }) =>
    apiFetch<
      IncidentBundle & {
        merged: boolean;
        used_fallback: boolean;
        model_used: string | null;
        follow_up_questions: string[];
      }
    >("/intake/text", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  optimizeIncident: (id: string) =>
    apiFetch<IncidentBundle & { rerouted_victims: string[] }>(
      `/incidents/${encodeURIComponent(id)}/optimize`,
      { method: "POST" },
    ),
  hospitalRespond: (hospitalId: string, body: HospitalRespondRequest) =>
    apiFetch<{
      hospital: Hospital;
      incident_id: string;
      assignments: Assignment[];
      rerouted_victims: string[];
    }>(`/hospitals/${encodeURIComponent(hospitalId)}/respond`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  sendHospitalHeartbeat: (hospitalId: string, body: HospitalHeartbeatRequest) =>
    apiFetch<{
      hospital: Hospital;
      override: Record<string, unknown>;
    }>(`/hospitals/${encodeURIComponent(hospitalId)}/heartbeat`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getOverrideAudit: (hospitalId?: string) => {
    const qs = hospitalId ? `?hospital_id=${encodeURIComponent(hospitalId)}` : "";
    return apiFetch<OverrideAuditResponse>(`/audit/overrides${qs}`);
  },
  getFirstAid: (tags: string[]) => {
    const qs = tags.length > 0 ? `?tags=${encodeURIComponent(tags.join(","))}` : "";
    return apiFetch<{
      supported_tags: string[];
      cards: {
        tag: string;
        matched: boolean;
        is_placeholder: boolean;
        title: string;
        steps: string[];
        do_not: string[];
        source_url?: string | null;
      }[];
    }>(`/first-aid${qs}`);
  },
  updateVictimTriage: (victimId: string, body: TriageUpdateRequest) =>
    apiFetch<{
      victim: Victim;
      incident_id: string;
      assignments: Assignment[];
      rerouted_victims: string[];
    }>(`/victims/${encodeURIComponent(victimId)}/triage`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateAmbulanceStatus: (ambulanceId: string, body: AmbulanceStatusRequest) =>
    apiFetch<{
      ambulance: Ambulance;
      assignment: Assignment | null;
    }>(`/ambulances/${encodeURIComponent(ambulanceId)}/status`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  submitIntakeVoice: (body: {
    audio_base64?: string | null;
    mime_type?: string;
    fallback_text?: string;
    lat: number;
    lng: number;
    direction?: string | null;
    victim_count?: number | null;
    injury_tags?: string[];
    hazards?: string[];
    can_walk?: boolean | null;
    unresponsive?: boolean | null;
    abnormal_breathing?: boolean | null;
    heavy_bleeding?: boolean | null;
    airway_compromised?: boolean | null;
    uncontrolled_bleeding?: boolean | null;
  }) =>
    apiFetch<
      IncidentBundle & {
        merged: boolean;
        transcript: string;
        transcription_provider: string | null;
        used_voice_fallback: boolean;
        media_deleted: boolean;
        voice_error: string | null;
        warnings: string[];
        used_fallback: boolean;
        model_used: string | null;
        follow_up_questions: string[];
      }
    >("/intake/voice", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  analyzePhotoHazards: (imageBase64: string) =>
    apiFetch<HazardAnalyzeResponse>("/hazards/analyze", {
      method: "POST",
      body: JSON.stringify({ image_base64: imageBase64 }),
    }),
  confirmIncidentHazards: (incidentId: string, hazards: string[]) =>
    apiFetch<{ incident: Incident }>(
      `/incidents/${encodeURIComponent(incidentId)}/hazards/confirm`,
      {
        method: "POST",
        body: JSON.stringify({ hazards }),
      },
    ),
  getIncidentReplay: (incidentId: string) =>
    apiFetch<IncidentReplayResponse>(
      `/incidents/${encodeURIComponent(incidentId)}/events`,
    ),
  getBenchmarksSummary: () =>
    apiFetch<BenchmarksSummaryResponse>("/benchmarks/summary"),
};
