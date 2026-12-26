/**
 * Typed REST + WebSocket helpers reading backend URLs from `NEXT_PUBLIC_*` env vars.
 * Never throws unhandled crashes on offline demos: callers fall back cleanly to mock state.
 */

import type {
  Ambulance,
  AmbulanceStatusRequest,
  Assignment,
  Hospital,
  HospitalRespondRequest,
  Incident,
  IncidentBundle,
  IntakeReport,
  TriageUpdateRequest,
  Victim,
} from "./types";

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

export const WS_URL =
  process.env.NEXT_PUBLIC_WS_URL ?? "ws://localhost:8000/live";

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`HTTP ${res.status}: ${text || res.statusText}`);
  }
  return (await res.json()) as T;
}

export const api = {
  getIncidents: () => apiFetch<Incident[]>("/incidents"),
  getIncident: (id: string) => apiFetch<IncidentBundle>(`/incidents/${encodeURIComponent(id)}`),
  getHospitals: () => apiFetch<Hospital[]>("/hospitals"),
  getAmbulances: () => apiFetch<Ambulance[]>("/ambulances"),
  submitIntake: (report: IntakeReport) =>
    apiFetch<IncidentBundle>("/intake", {
      method: "POST",
      body: JSON.stringify(report),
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
};
