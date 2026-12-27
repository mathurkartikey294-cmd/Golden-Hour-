"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type {
  BenchmarksSummaryResponse,
  Incident,
  IncidentReplayResponse,
  ReplayStep,
  SolverMetrics,
} from "@/lib/types";

function computeStateAtStep(steps: ReplayStep[], uptoIndex: number) {
  let victimCount: number | null = null;
  let reportCount = 0;
  let countConflict = false;
  const hospitalStatuses: Record<string, string> = {};
  const victimPriorities: Record<string, string> = {};
  const chaosEvents: string[] = [];
  let lastPlanReason: string | null = null;

  for (let i = 0; i <= uptoIndex && i < steps.length; i++) {
    const s = steps[i];
    const p = s.payload;
    if (s.type === "INCIDENT_CREATED") {
      victimCount = typeof p.victim_count === "number" ? p.victim_count : victimCount;
      reportCount = 1;
    } else if (s.type === "INCIDENT_MERGED") {
      victimCount = typeof p.victim_count === "number" ? p.victim_count : victimCount;
      reportCount = typeof p.report_count === "number" ? p.report_count : reportCount + 1;
      countConflict = Boolean(p.count_conflict ?? countConflict);
    } else if (s.type === "HOSPITAL_UPDATED" || s.type === "HOSPITAL_UNKNOWN") {
      if (typeof p.hospital_id === "string" && typeof p.status === "string") {
        hospitalStatuses[p.hospital_id] = p.status;
      }
    } else if (s.type === "TRIAGE_UPDATED") {
      if (typeof p.victim_id === "string" && typeof p.priority === "string") {
        victimPriorities[p.victim_id] = p.priority;
      }
    } else if (s.type === "CHAOS_INJECTED" && typeof p.event_type === "string") {
      chaosEvents.push(p.event_type);
    } else if (s.type === "PLAN_UPDATED" && typeof p.reason === "string") {
      lastPlanReason = p.reason;
    }
  }
  return {
    victimCount,
    reportCount,
    countConflict,
    hospitalStatuses,
    victimPriorities,
    chaosEvents,
    lastPlanReason,
  };
}

function solverLabel(key: string): string {
  if (key === "naive_nearest") return "Naive Nearest";
  if (key === "greedy") return "Greedy";
  if (key === "cp_sat_optimal") return "CP-SAT Optimal";
  return key;
}

export default function ReplayPage() {
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [replay, setReplay] = useState<IncidentReplayResponse | null>(null);
  const [stepIdx, setStepIdx] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [benchmarks, setBenchmarks] = useState<BenchmarksSummaryResponse | null>(null);
  const [apiState, setApiState] = useState<"loading" | "live" | "offline">("loading");
  const [replayError, setReplayError] = useState<string | null>(null);

  const loadReplay = useCallback(async (id: string) => {
    setReplayError(null);
    setPlaying(false);
    try {
      const res = await api.getIncidentReplay(id);
      setReplay(res);
      setStepIdx(res.steps.length > 0 ? 0 : 0);
    } catch {
      setReplay(null);
      setReplayError("Could not load event log for this incident.");
    }
  }, []);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const [incList, bench] = await Promise.all([
          api.getIncidents(),
          api.getBenchmarksSummary().catch(() => null),
        ]);
        if (!active) return;
        setIncidents(incList);
        setBenchmarks(bench);
        setApiState("live");
        if (incList.length > 0) {
          setSelectedId(incList[0].id);
          void loadReplay(incList[0].id);
        }
      } catch {
        if (!active) return;
        setApiState("offline");
      }
    })();
    return () => {
      active = false;
    };
  }, [loadReplay]);

  useEffect(() => {
    if (!playing || !replay || replay.steps.length === 0) return;
    if (stepIdx + 1 >= replay.steps.length) {
      setPlaying(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setStepIdx((prev) => Math.min(replay.steps.length - 1, prev + 1));
    }, 900);
    return () => window.clearTimeout(timer);
  }, [playing, replay, stepIdx]);

  const fmtNum = (val: unknown, digits = 2): string =>
    typeof val === "number" && Number.isFinite(val) ? val.toFixed(digits) : "—";

  const currentStep = replay && replay.steps.length > 0 ? replay.steps[stepIdx] : null;
  const stateAtStep = useMemo(() => {
    if (!replay || replay.steps.length === 0) return null;
    return computeStateAtStep(replay.steps, stepIdx);
  }, [replay, stepIdx]);

  const t06Rows: SolverMetrics[] = useMemo(() => {
    const map = benchmarks?.t06?.all_scenarios;
    if (!map) return [];
    return ["naive_nearest", "greedy", "cp_sat_optimal"]
      .map((k) => map[k])
      .filter((x): x is SolverMetrics => Boolean(x));
  }, [benchmarks]);

  const maxAvgMin = useMemo(
    () => Math.max(1, ...t06Rows.map((r) => r.mean_planned_unweighted_avg_min)),
    [t06Rows],
  );

  return (
    <section className="stack">
      <div className="row-between">
        <div>
          <h1 className="page-title">Replay &amp; Benchmarks</h1>
          <p className="page-sub" style={{ marginBottom: 0 }}>
            Step-by-step incident timeline from the event log alongside verified{" "}
            <strong>SIMULATED</strong> solver comparisons.
          </p>
        </div>
        <span
          className={`badge ${
            apiState === "live"
              ? "badge-green"
              : apiState === "offline"
                ? "badge-amber"
                : "badge-slate"
          }`}
        >
          {apiState === "live"
            ? "LIVE API"
            : apiState === "offline"
              ? "API OFFLINE"
              : "LOADING"}
        </span>
      </div>

      {/* Incident Scrubber */}
      <div className="card stack">
        <div className="row-between">
          <h2 className="section-title">Incident Event Replay Scrubber</h2>
          {incidents.length > 0 && (
            <div className="row">
              <select
                className="select"
                style={{ width: "auto", minWidth: "220px" }}
                value={selectedId}
                aria-label="Select incident to replay"
                onChange={(e) => {
                  setSelectedId(e.target.value);
                  void loadReplay(e.target.value);
                }}
              >
                {incidents.map((inc) => (
                  <option key={inc.id} value={inc.id}>
                    {inc.id} ({inc.victim_count} victims · {inc.status})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn"
                onClick={() => void loadReplay(selectedId)}
              >
                Refresh
              </button>
            </div>
          )}
        </div>

        {apiState === "loading" ? (
          <div className="muted">Connecting to backend...</div>
        ) : apiState === "offline" ? (
          <div className="alert alert-warn">
            Backend is unreachable right now. Start the FastAPI server to scrub live
            incident timelines and load benchmark JSON files.
          </div>
        ) : incidents.length === 0 ? (
          <div className="row-between">
            <div>
              <strong>No incidents yet</strong>
              <div className="muted">
                Submit a report to record events you can scrub step by step.
              </div>
            </div>
            <Link href="/caller" className="btn btn-primary">
              Report an incident
            </Link>
          </div>
        ) : replayError ? (
          <div className="alert alert-danger">{replayError}</div>
        ) : !replay || replay.steps.length === 0 ? (
          <div className="muted">No events logged yet for {selectedId}.</div>
        ) : (
          <div className="stack">
            <div className="row-between">
              <span className="badge badge-blue">
                Step {stepIdx + 1} / {replay.steps.length}
              </span>
              <span className="muted tabular-nums">
                t+{currentStep?.offset_sec.toFixed(2)}s
              </span>
            </div>

            <input
              type="range"
              min={0}
              max={replay.steps.length - 1}
              value={stepIdx}
              aria-label="Replay timeline step"
              onChange={(e) => {
                setPlaying(false);
                setStepIdx(Number(e.target.value));
              }}
              style={{ width: "100%" }}
            />

            <div className="row">
              <button
                type="button"
                className="btn"
                disabled={stepIdx <= 0}
                onClick={() => {
                  setPlaying(false);
                  setStepIdx((i) => Math.max(0, i - 1));
                }}
              >
                Prev
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  if (stepIdx + 1 >= replay.steps.length) {
                    setStepIdx(0);
                  }
                  setPlaying((p) => !p);
                }}
              >
                {playing ? "Pause" : "Play Timeline"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={stepIdx + 1 >= replay.steps.length}
                onClick={() => {
                  setPlaying(false);
                  setStepIdx((i) => Math.min(replay.steps.length - 1, i + 1));
                }}
              >
                Next
              </button>
            </div>

            {currentStep && stateAtStep && (
              <div className="grid-2">
                <div className="card" style={{ marginTop: 0, background: "var(--surface-alt)" }}>
                  <div className="badge badge-dark">{currentStep.type}</div>
                  <p style={{ margin: "8px 0 6px", fontWeight: 700 }}>
                    {currentStep.summary}
                  </p>
                  <div className="muted tabular-nums">{currentStep.timestamp}</div>
                </div>

                <div className="card" style={{ marginTop: 0, background: "var(--surface-alt)" }}>
                  <div className="label">Reconstructed State at Step {stepIdx + 1}</div>
                  <div className="kpi-row">
                    <div>
                      <div className="kpi-value tabular-nums">
                        {stateAtStep.victimCount ?? "—"}
                      </div>
                      <div className="muted">Victims</div>
                    </div>
                    <div>
                      <div className="kpi-value tabular-nums">
                        {stateAtStep.reportCount}
                      </div>
                      <div className="muted">Reports</div>
                    </div>
                    <div>
                      <div className="kpi-value tabular-nums">
                        {stateAtStep.chaosEvents.length}
                      </div>
                      <div className="muted">Chaos</div>
                    </div>
                  </div>
                  {stateAtStep.countConflict && (
                    <div style={{ marginTop: "8px" }}>
                      <span className="badge badge-amber">
                        Count conflict (kept max)
                      </span>
                    </div>
                  )}
                  {Object.keys(stateAtStep.hospitalStatuses).length > 0 && (
                    <div className="row" style={{ marginTop: "8px" }}>
                      {Object.entries(stateAtStep.hospitalStatuses).map(([hid, st]) => (
                        <span
                          key={hid}
                          className={`badge ${
                            st === "ACCEPT"
                              ? "badge-green"
                              : st === "DIVERT"
                                ? "badge-amber"
                                : "badge-red"
                          }`}
                        >
                          {hid}: {st}
                        </span>
                      ))}
                    </div>
                  )}
                  {stateAtStep.lastPlanReason && (
                    <div className="muted" style={{ marginTop: "6px" }}>
                      Last plan reason: <strong>{stateAtStep.lastPlanReason}</strong>
                    </div>
                  )}
                  {Object.keys(stateAtStep.victimPriorities).length > 0 && (
                    <div className="row" style={{ marginTop: "8px" }}>
                      {Object.entries(stateAtStep.victimPriorities).map(([vid, prio]) => (
                        <span
                          key={vid}
                          className={`badge ${
                            prio === "RED"
                              ? "badge-red"
                              : prio === "YELLOW"
                                ? "badge-amber"
                                : prio === "GREEN"
                                  ? "badge-green"
                                  : "badge-dark"
                          }`}
                        >
                          {vid.split("-").pop()}: {prio}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* 100-Scenario Solver Comparison */}
      <div className="card stack">
        <div className="row-between">
          <h2 className="section-title">
            100-Scenario Solver Comparison (SIMULATED)
          </h2>
          <span className="badge badge-slate">seed=42 · heuristics unvalidated</span>
        </div>

        {t06Rows.length === 0 ? (
          <div className="muted">
            Benchmark summary unavailable (backend offline or report file missing).
          </div>
        ) : (
          <>
            <div className="stack" style={{ gap: "10px" }}>
              {t06Rows.map((row) => {
                const widthPct = Math.max(
                  4,
                  (row.mean_planned_unweighted_avg_min / maxAvgMin) * 100,
                );
                const barColor =
                  row.solver === "cp_sat_optimal"
                    ? "var(--primary)"
                    : row.solver === "greedy"
                      ? "var(--green)"
                      : "var(--amber)";
                return (
                  <div key={row.solver}>
                    <div className="row-between" style={{ marginBottom: "4px" }}>
                      <strong>{solverLabel(row.solver)}</strong>
                      <span className="muted tabular-nums">
                        {row.mean_planned_unweighted_avg_min.toFixed(2)} min avg ·{" "}
                        {row.total_divert_violations} divert viol ·{" "}
                        {row.total_als_preferred_missed} ALS miss
                      </span>
                    </div>
                    <div className="bar-track" aria-hidden="true">
                      <div
                        className="bar-fill"
                        style={{ width: `${widthPct}%`, background: barColor }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Solver</th>
                    <th>Avg ETA (min)</th>
                    <th>Worst Mean (min)</th>
                    <th>Runtime Mean (ms)</th>
                    <th>Divert Viol.</th>
                    <th>ALS Missed</th>
                  </tr>
                </thead>
                <tbody className="tabular-nums">
                  {t06Rows.map((row) => (
                    <tr key={row.solver}>
                      <td>
                        <strong>{solverLabel(row.solver)}</strong>
                      </td>
                      <td>{fmtNum(row.mean_planned_unweighted_avg_min)}</td>
                      <td>{fmtNum(row.mean_planned_worst_victim_min)}</td>
                      <td>{fmtNum(row.runtime_mean_ms)}</td>
                      <td>{row.total_divert_violations}</td>
                      <td>{row.total_als_preferred_missed}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      {/* 3-Crash 50-Victim Stress Test */}
      {benchmarks?.t17 && benchmarks.t17.modes.length > 0 && (
        <div className="card stack">
          <div className="row-between">
            <h2 className="section-title">
              Stress Test: 3 Crashes · 50 Victims · 15 Ambulances · 36 Hospitals
            </h2>
            <span className="badge badge-amber">SIMULATED LIVE BAYS</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Mode</th>
                  <th>Router</th>
                  <th>Time Limit (s)</th>
                  <th>Assigned</th>
                  <th>Unassigned</th>
                  <th>Wall Time (ms)</th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {benchmarks.t17.modes.map((m) => (
                  <tr key={m.mode}>
                    <td>
                      <strong>{m.mode}</strong>
                    </td>
                    <td>{m.router}</td>
                    <td>{m.time_limit_sec}</td>
                    <td>
                      {m.assigned_count} / {m.total_victims}
                    </td>
                    <td>{m.unassigned}</td>
                    <td>{fmtNum(m.wall_total_ms, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
