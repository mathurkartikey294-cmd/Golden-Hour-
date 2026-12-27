/**
 * Shared TypeScript contracts mirroring `contracts/schemas.py`.
 * Do NOT add patient PII fields (name, Aadhaar, phone) or AI `priority` in IntakeReport.
 */

export type Priority = "RED" | "YELLOW" | "GREEN" | "BLACK";
export type TriageSource = "BYSTANDER" | "PARAMEDIC";
export type HospitalStatus = "ACCEPT" | "DIVERT" | "UNKNOWN";
export type HospitalRespondAction = "ACCEPT" | "NO_BAY" | "CT_DOWN" | "NO_NEURO";
export type ERLoad = "GREEN" | "AMBER" | "RED";
export type NeuroMode = "IN_HOUSE" | "ON_CALL" | "UNAVAILABLE";
export type AmbulanceType = "BLS" | "ALS";
export type AssignmentStatus =
  | "ASSIGNED"
  | "EN_ROUTE_SCENE"
  | "AT_SCENE"
  | "EN_ROUTE_HOSPITAL"
  | "ARRIVED";
export type IncidentStatus = "OPEN" | "ACTIVE" | "RESOLVED" | "SPLIT";

export interface VictimObservation {
  label: string;
  injury_tags: string[];
  can_walk: boolean | null;
  unresponsive: boolean | null;
  abnormal_breathing: boolean | null;
  heavy_bleeding: boolean | null;
  airway_compromised: boolean | null;
  uncontrolled_bleeding: boolean | null;
}

/** AI / Caller intake payload. Explicitly has NO priority field. */
export interface IntakeReport {
  lat: number;
  lng: number;
  reported_at: string;
  victim_count: number;
  observations: VictimObservation[];
  hazards: string[];
  confidence: number;
  raw_text: string | null;
  direction?: string | null;
}

export interface Victim {
  id: string;
  priority: Priority;
  provisional: boolean;
  unstable: boolean;
  injury_tags: string[];
  required_capabilities: string[];
  can_walk: boolean | null;
  breathing_after_airway: boolean | null;
  resp_rate: number | null;
  radial_pulse_present: boolean | null;
  cap_refill_gt_2s: boolean | null;
  obeys_commands: boolean | null;
  airway_compromised: boolean | null;
  uncontrolled_bleeding: boolean | null;
  triage_source: TriageSource | null;
}

export interface Incident {
  id: string;
  lat: number;
  lng: number;
  reported_at: string;
  victim_count: number;
  victims: Victim[];
  hazards: string[];
  confidence: number;
  status: IncidentStatus;
  report_count: number;
  count_conflict: boolean;
  parent_incident_id: string | null;
  direction?: string | null;
}

export interface Hospital {
  id: string;
  name: string;
  lat: number;
  lng: number;
  capabilities: string[];
  free_resus_bays: number;
  ct_available: boolean;
  designated: boolean;
  status: HospitalStatus;
  updated_at: string;
  simulated: boolean;
  source_url: string | null;
  source_date: string | null;
  er_load?: ERLoad;
  neuro_mode?: NeuroMode | null;
  shift_updated_at?: string | null;
}

export interface Ambulance {
  id: string;
  type: AmbulanceType;
  lat: number;
  lng: number;
  available_at: string;
  simulated: boolean;
}

export interface Assignment {
  victim_id: string;
  ambulance_id: string;
  hospital_id: string;
  eta_scene_min: number;
  drive_min: number;
  queue_min: number;
  total_min: number;
  reason: string;
  trip_number: number;
  status: AssignmentStatus;
  call_hospital: boolean;
  loading_min: number;
  eta_hospital_remaining_min?: number | null;
  route_locked?: boolean;
}

export interface IncidentBundle {
  incident: Incident;
  assignments: Assignment[];
}

export interface HospitalRespondRequest {
  action: HospitalRespondAction;
  incident_id: string;
  note?: string;
  actor_id?: string | null;
}

export interface HospitalHeartbeatRequest {
  er_load: ERLoad;
  ct_available: boolean;
  neuro_mode: NeuroMode;
  free_resus_bays?: number | null;
  actor_id?: string | null;
  note?: string | null;
}

export interface OverrideAuditEntry {
  seq: number;
  hospital_id: string;
  action: string;
  incident_id: string | null;
  actor_id: string | null;
  note: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface OverrideAuditResponse {
  entries: OverrideAuditEntry[];
  summary_by_hospital: Record<string, Record<string, number>>;
}

export interface TriageUpdateRequest {
  triage_source: TriageSource;
  can_walk?: boolean | null;
  breathing_after_airway?: boolean | null;
  resp_rate?: number | null;
  radial_pulse_present?: boolean | null;
  cap_refill_gt_2s?: boolean | null;
  obeys_commands?: boolean | null;
  airway_compromised?: boolean | null;
  uncontrolled_bleeding?: boolean | null;
  injury_tags?: string[] | null;
}

export interface AmbulanceStatusRequest {
  status: AssignmentStatus;
  victim_id?: string | null;
  lat?: number | null;
  lng?: number | null;
  available_at?: string | null;
  eta_hospital_remaining_min?: number | null;
}

export interface LiveEvent {
  type: string;
  timestamp: string;
  incident_id: string | null;
  data_mode: string;
  payload: Record<string, unknown>;
}

export interface ReplayStep {
  step: number;
  offset_sec: number;
  type: string;
  timestamp: string;
  summary: string;
  payload: Record<string, unknown>;
}

export interface IncidentReplayResponse {
  incident_id: string;
  event_count: number;
  steps: ReplayStep[];
  replayed_state: {
    victim_count: number | null;
    report_count: number;
    count_conflict: boolean;
    hospital_statuses: Record<string, string>;
    victim_priorities: Record<string, string>;
    chaos_events: string[];
    last_plan_reason: string | null;
  };
}

export interface SolverMetrics {
  solver: string;
  scenario_count: number;
  mean_planned_objective: number;
  mean_planned_unweighted_avg_min: number;
  mean_planned_worst_victim_min: number;
  runtime_mean_ms: number;
  total_divert_violations: number;
  total_als_preferred_missed: number;
  total_call_hospital: number;
}

export interface StressModeMetrics {
  mode: string;
  sequential: boolean;
  time_limit_sec: number;
  router: string;
  wall_total_ms: number;
  total_victims: number;
  assigned_count: number;
  unassigned: number;
  divert_violations?: number;
  als_preferred_missed?: number;
  mean_victim_total_min?: number;
  worst_victim_total_min?: number;
  solver_statuses?: Record<string, number>;
  [key: string]: unknown;
}

export interface BenchmarksSummaryResponse {
  data_mode: string;
  t06: {
    metadata: Record<string, unknown>;
    all_scenarios: Record<string, SolverMetrics>;
  } | null;
  t17: {
    metadata: Record<string, unknown>;
    modes: StressModeMetrics[];
    findings: string[];
  } | null;
}

export interface PhotoHazardDetection {
  hazard: "fire" | "smoke" | "rollover" | "trapped";
  confidence: number;
  note: string;
}

export interface HazardAnalyzeResponse {
  hazards: PhotoHazardDetection[];
  allowed_hazards: string[];
  provider: string | null;
  used_fallback: boolean;
  media_deleted: boolean;
  non_diagnostic: boolean;
  requires_dispatcher_confirmation: boolean;
  error: string | null;
  warnings: string[];
}
