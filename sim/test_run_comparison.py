"""Pure-stdlib unit tests for the T06 seeded benchmark harness (`sim/run_comparison.py`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from contracts.schemas import (
    Ambulance,
    AmbulanceType,
    Assignment,
    AssignmentStatus,
    Hospital,
    HospitalStatus,
    Incident,
    IncidentStatus,
    Priority,
    TriageSource,
    Victim,
)
from sim import run_comparison as rc


def test_no_ortools_imported_at_module_load() -> None:
    assert "ortools" not in sys.modules


def test_generate_scenarios_deterministic_and_valid() -> None:
    run_a = rc.generate_scenarios(count=100, seed=42)
    run_b = rc.generate_scenarios(count=100, seed=42)
    assert len(run_a) == 100
    assert len(run_b) == 100

    for sa, sb in zip(run_a, run_b):
        assert sa.id == sb.id
        assert sa.seed == sb.seed
        assert sa.incident.model_dump() == sb.incident.model_dump()
        assert [h.model_dump() for h in sa.planning_hospitals] == [
            h.model_dump() for h in sb.planning_hospitals
        ]
        assert [h.model_dump() for h in sa.ground_truth_hospitals] == [
            h.model_dump() for h in sb.ground_truth_hospitals
        ]
        assert [a.model_dump() for a in sa.ambulances] == [a.model_dump() for a in sb.ambulances]
        assert sa.has_stale_or_unknown == sb.has_stale_or_unknown
        assert sa.stale_mutations == sb.stale_mutations

        # Basic bounds & SIMULATED invariants
        assert rc.DELHI_LAT_RANGE[0] <= sa.incident.lat <= rc.DELHI_LAT_RANGE[1]
        assert rc.DELHI_LNG_RANGE[0] <= sa.incident.lng <= rc.DELHI_LNG_RANGE[1]
        assert 3 <= len(sa.incident.victims) <= 10
        assert 6 <= len(sa.planning_hospitals) <= 10
        assert 3 <= len(sa.ambulances) <= 6
        assert any(a.type == AmbulanceType.ALS for a in sa.ambulances)
        assert any(a.type == AmbulanceType.BLS for a in sa.ambulances)
        assert all(h.simulated is True for h in sa.planning_hospitals)
        assert all(h.simulated is True for h in sa.ground_truth_hospitals)
        assert all(a.simulated is True for a in sa.ambulances)

    assert any(s.has_stale_mismatch for s in run_a)
    assert any(s.has_unknown for s in run_a)
    assert any(s.has_healthy_unknown for s in run_a)


def test_naive_vs_greedy_100_scenarios_clean_and_deterministic() -> None:
    res_a = rc.run_benchmark(count=100, seed=42)
    res_b = rc.run_benchmark(count=100, seed=42)

    assert res_a.scenario_count == 100
    assert res_a.solvers == ("naive_nearest", "greedy")
    assert res_a.optimal_solver_name is None
    assert res_a.optimal_worse_cases == []
    assert res_a.stale_or_unknown_count > 0

    # Metrics identical across runs (excluding volatile wall-clock runtime_ms).
    for solver in ("naive_nearest", "greedy"):
        agg_a = res_a.all_aggregates[solver]
        agg_b = res_b.all_aggregates[solver]
        assert agg_a.mean_planned_objective == agg_b.mean_planned_objective
        assert agg_a.mean_realized_objective == agg_b.mean_realized_objective
        assert agg_a.mean_planned_unweighted_avg_min == agg_b.mean_planned_unweighted_avg_min
        assert agg_a.mean_realized_worst_victim_min == agg_b.mean_realized_worst_victim_min
        assert agg_a.total_unassigned == 0
        assert agg_a.total_black_assigned == 0
        assert agg_a.total_duplicate_victims == 0
        assert agg_a.total_invalid_refs == 0
        assert agg_a.total_call_hospital_missing == 0
        assert agg_a.error_count == 0

    # Check every non-BLACK victim assigned with total_min >= 0 and UNKNOWN -> call_hospital=True.
    scenarios = {s.id: s for s in rc.generate_scenarios(count=100, seed=42)}
    for row in res_a.per_scenario:
        scenario = scenarios[row["greedy"].scenario_id]
        plan_h_by_id = {h.id: h for h in scenario.planning_hospitals}
        expected_ids = {v.id for v in scenario.incident.victims if v.priority != Priority.BLACK}
        for solver in ("naive_nearest", "greedy"):
            sr = row[solver]
            assigned_ids = {a.victim_id for a in sr.assignments}
            assert assigned_ids == expected_ids
            for a in sr.assignments:
                assert a.total_min >= 0.0
                if plan_h_by_id[a.hospital_id].status == HospitalStatus.UNKNOWN:
                    assert a.call_hospital is True
            assert all(t >= 0.0 for t in sr.planned.per_victim_total_min.values())

    # Greedy should achieve lower mean planned objective than naive_nearest across 100 MCI scenarios.
    assert (
        res_a.all_aggregates["greedy"].mean_planned_objective
        < res_a.all_aggregates["naive_nearest"].mean_planned_objective
    )


def test_pluggable_optimal_hook_and_worse_cases_detection() -> None:
    """Synthetic solver deliberately trades worse avg/worst/stale outcomes to verify reporting."""
    now = rc.DEFAULT_BASE_TIME
    incident = Incident(
        id="SYN-1",
        lat=28.7000,
        lng=77.1500,
        reported_at=now,
        victim_count=2,
        victims=[
            Victim(
                id="V1",
                priority=Priority.RED,
                provisional=False,
                unstable=False,
                injury_tags=["limb_fracture"],
                required_capabilities=["trauma", "ortho"],
                triage_source=TriageSource.PARAMEDIC,
            ),
            Victim(
                id="V2",
                priority=Priority.GREEN,
                provisional=False,
                unstable=False,
                injury_tags=["minor_cut"],
                required_capabilities=[],
                triage_source=TriageSource.PARAMEDIC,
            ),
        ],
        confidence=0.95,
        status=IncidentStatus.OPEN,
    )
    h_near_unk = Hospital(
        id="H-NEAR-UNK",
        name="Near Clinic Simulated (Fictional)",
        lat=28.7050,
        lng=77.1500,
        capabilities=["trauma", "ortho"],
        free_resus_bays=2,
        ct_available=False,
        status=HospitalStatus.UNKNOWN,
        updated_at=now,
        simulated=True,
    )
    h_far_ok = Hospital(
        id="H-FAR-OK",
        name="Far Trauma Simulated (Fictional)",
        lat=28.7600,
        lng=77.2200,
        capabilities=["trauma", "ortho"],
        free_resus_bays=2,
        ct_available=True,
        status=HospitalStatus.ACCEPT,
        updated_at=now,
        simulated=True,
    )
    # Reality: H-NEAR-UNK is actually healthy ACCEPT, so avoiding it causes worse realized times!
    h_near_truth = h_near_unk.model_copy(update={"status": HospitalStatus.ACCEPT})
    amb = Ambulance(
        id="A1",
        type=AmbulanceType.ALS,
        lat=28.7000,
        lng=77.1500,
        available_at=now,
        simulated=True,
    )
    scenario = rc.Scenario(
        id="SYN-1",
        seed=1,
        incident=incident,
        planning_hospitals=[h_near_unk, h_far_ok],
        ground_truth_hospitals=[h_near_truth, h_far_ok.model_copy(deep=True)],
        ambulances=[amb],
        has_stale_or_unknown=True,
        has_stale_mismatch=True,
        has_unknown=True,
        has_healthy_unknown=True,
        stale_hospital_ids=("H-NEAR-UNK",),
        unknown_hospital_ids=("H-NEAR-UNK",),
        stale_mutations=("H-NEAR-UNK: UNKNOWN -> actual ACCEPT (healthy, bays=2)",),
    )

    seen_config_attrs: dict[str, object] = {}

    def synthetic_optimal(
        inc: Incident,
        hosps: list[Hospital],
        ambs: list[Ambulance],
        existing: list[Assignment],
        cfg: rc.BenchmarkConfig,
        force: set[str],
    ) -> list[Assignment]:
        del hosps, existing, force
        # Verify RuntimeConfig duck-typing attributes exist.
        for attr in (
            "queue_penalty_min",
            "loading_time_min",
            "reroute_min_saving_min",
            "hospital_timeout_sec",
            "unknown_hospital_penalty_min",
            "als_max_extra_wait_min",
        ):
            seen_config_attrs[attr] = getattr(cfg, attr)
        # Deliberately send both victims to the far ACCEPT hospital (avoids UNKNOWN penalty).
        return [
            Assignment(
                victim_id=v.id,
                ambulance_id=ambs[0].id,
                hospital_id="H-FAR-OK",
                eta_scene_min=1.0,
                drive_min=15.0,
                queue_min=0.0,
                total_min=19.0,
                reason="synthetic optimal test hook",
                trip_number=idx + 1,
                status=AssignmentStatus.ASSIGNED,
                call_hospital=False,
                loading_min=cfg.loading_time_min,
            )
            for idx, v in enumerate(inc.victims)
        ]

    result = rc.run_benchmark(
        scenarios=[scenario],
        optimal_solver=synthetic_optimal,
        optimal_solver_name="synthetic_opt",
    )

    assert len(seen_config_attrs) == 6
    assert result.optimal_solver_name == "synthetic_opt"
    assert result.solvers == ("naive_nearest", "greedy", "synthetic_opt")

    # Compared to naive_nearest (which took H-NEAR-UNK), synthetic_opt MUST be flagged as worse
    # on planned unweighted avg, planned worst victim time, AND realized stale outcomes.
    vs_naive = [wc for wc in result.optimal_worse_cases if wc.baseline_solver == "naive_nearest"]
    assert len(vs_naive) == 1
    reasons = set(vs_naive[0].reasons)
    assert "planned_unweighted_avg_worse" in reasons
    assert "planned_worst_victim_worse" in reasons
    assert "stale_realized_worse" in reasons
    assert vs_naive[0].has_healthy_unknown is True

    # Markdown report explicitly includes the flagged scenario and disclaimer.
    md = rc.format_markdown_report(result)
    assert "SYN-1" in md
    assert "synthetic_opt" in md
    assert "not medically validated" in md


def test_unknown_penalty_excluded_from_physical_total_min() -> None:
    now = rc.DEFAULT_BASE_TIME
    cfg = rc.BenchmarkConfig(unknown_hospital_penalty_min=25.0)
    inc = Incident(
        id="UNK-1",
        lat=28.7000,
        lng=77.1500,
        reported_at=now,
        victim_count=1,
        victims=[
            Victim(
                id="V1",
                priority=Priority.RED,
                provisional=False,
                unstable=False,
                injury_tags=["severe_bleeding"],
                required_capabilities=["trauma"],
                triage_source=TriageSource.PARAMEDIC,
            )
        ],
        confidence=0.9,
        status=IncidentStatus.OPEN,
    )
    h = Hospital(
        id="H1",
        name="Silent Hospital Simulated (Fictional)",
        lat=28.7000,
        lng=77.1500,
        capabilities=["trauma"],
        free_resus_bays=1,
        ct_available=False,
        status=HospitalStatus.UNKNOWN,
        updated_at=now,
        simulated=True,
    )
    amb = Ambulance(
        id="A1",
        type=AmbulanceType.ALS,
        lat=28.7000,
        lng=77.1500,
        available_at=now,
        simulated=True,
    )
    assignments = rc.greedy(inc, [h], [amb], [], cfg, set())
    assert len(assignments) == 1
    assert assignments[0].call_hospital is True
    # Physical time = 1.0 (min_eta scene) + 3.0 (loading) + 1.0 (min_eta drive) + 0.0 (queue) = 5.0
    assert assignments[0].total_min == pytest.approx(5.0)

    plan = rc.evaluate_assignments(inc, [h], [h], [amb], assignments, cfg)
    assert plan.unweighted_avg_min == pytest.approx(5.0)
    assert plan.worst_victim_min == pytest.approx(5.0)
    # Objective includes UNKNOWN penalty weighted by RED=10: 10 * (5.0 + 25.0) = 300.0
    assert plan.objective == pytest.approx(300.0)


def test_cli_smoke_json_and_markdown_export(tmp_path: Path) -> None:
    json_path = tmp_path / "bench.json"
    md_path = tmp_path / "bench.md"
    exit_code = rc.main(
        [
            "--scenarios",
            "10",
            "--seed",
            "7",
            "--json-out",
            str(json_path),
            "--md-out",
            str(md_path),
        ]
    )
    assert exit_code == 0
    assert json_path.is_file()
    assert md_path.is_file()

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["metadata"]["scenario_count"] == 10
    assert payload["metadata"]["seed"] == 7
    assert payload["metadata"]["data_mode"] == "SIMULATED"
    assert set(payload["all_scenarios"].keys()) == {"naive_nearest", "greedy"}
    assert len(payload["per_scenario"]) == 10

    md_text = md_path.read_text(encoding="utf-8")
    assert "Golden Hour — T06 Benchmark Report (SIMULATED)" in md_text
    assert "`naive_nearest`" in md_text
    assert "`greedy`" in md_text
    assert "optimal_solver" in md_text


def test_als_miss_and_physical_max_trip_metrics() -> None:
    now = rc.DEFAULT_BASE_TIME
    cfg = rc.BenchmarkConfig(als_max_extra_wait_min=8.0)
    inc = Incident(
        id="ALS-1",
        lat=28.7000,
        lng=77.1500,
        reported_at=now,
        victim_count=2,
        victims=[
            Victim(
                id="V1",
                priority=Priority.RED,
                provisional=False,
                unstable=False,
                injury_tags=["severe_bleeding"],
                required_capabilities=["trauma"],
                triage_source=TriageSource.PARAMEDIC,
            ),
            Victim(
                id="V2",
                priority=Priority.RED,
                provisional=False,
                unstable=False,
                injury_tags=["severe_bleeding"],
                required_capabilities=["trauma"],
                triage_source=TriageSource.PARAMEDIC,
            ),
        ],
        confidence=0.95,
        status=IncidentStatus.OPEN,
    )
    h = Hospital(
        id="H1",
        name="Trauma Hub Simulated (Fictional)",
        lat=28.7500,
        lng=77.1500,
        capabilities=["trauma"],
        free_resus_bays=2,
        ct_available=False,
        status=HospitalStatus.ACCEPT,
        updated_at=now,
        simulated=True,
    )
    als = Ambulance(
        id="ALS-1", type=AmbulanceType.ALS, lat=28.7000, lng=77.1500, available_at=now, simulated=True
    )
    bls = Ambulance(
        id="BLS-1", type=AmbulanceType.BLS, lat=28.7000, lng=77.1500, available_at=now, simulated=True
    )
    # Greedy gives ALS to V1 and BLS to V2 (both RED): NOT an ALS miss.
    greedy_plan = rc.greedy(inc, [h], [als, bls], [], cfg, set())
    ev_greedy = rc.evaluate_assignments(inc, [h], [h], [als, bls], greedy_plan, cfg)
    assert ev_greedy.als_preferred_missed_count == 0
    assert ev_greedy.max_trip_number == 1

    # Naive-like pile-up onto BLS alone leaves ALS unused and makes 2 physical trips even if trip_number=1.
    piled_on_bls = [
        Assignment(
            victim_id=v.id,
            ambulance_id="BLS-1",
            hospital_id="H1",
            eta_scene_min=1.0,
            drive_min=1.0,
            queue_min=0.0,
            total_min=5.0,
            reason="synthetic pile-up",
            trip_number=1,
            status=AssignmentStatus.ASSIGNED,
            call_hospital=False,
            loading_min=3.0,
        )
        for v in inc.victims
    ]
    ev_piled = rc.evaluate_assignments(inc, [h], [h], [als, bls], piled_on_bls, cfg)
    assert ev_piled.als_preferred_missed_count == 1
    assert ev_piled.max_trip_number == 2


def test_two_tier_stabilization_separated_from_true_capability_mismatch() -> None:
    now = rc.DEFAULT_BASE_TIME
    cfg = rc.BenchmarkConfig(stabilize_transfer_penalty_min=4.0)
    v_unstable = Victim(
        id="V-UNS",
        priority=Priority.RED,
        provisional=False,
        unstable=True,
        injury_tags=["head_injury", "severe_bleeding"],
        required_capabilities=["trauma", "ct", "neuro"],
        triage_source=TriageSource.PARAMEDIC,
    )
    v_stable = Victim(
        id="V-STB",
        priority=Priority.YELLOW,
        provisional=False,
        unstable=False,
        injury_tags=["head_injury"],
        required_capabilities=["trauma", "ct", "neuro"],
        triage_source=TriageSource.PARAMEDIC,
    )
    inc = Incident(
        id="TT-1",
        lat=28.7000,
        lng=77.1500,
        reported_at=now,
        victim_count=2,
        victims=[v_unstable, v_stable],
        confidence=0.95,
        status=IncidentStatus.OPEN,
    )
    h_close_er = Hospital(
        id="H-ER",
        name="Near Trauma Simulated (Fictional)",
        lat=28.7050,
        lng=77.1500,
        capabilities=["trauma"],
        free_resus_bays=2,
        ct_available=False,
        status=HospitalStatus.ACCEPT,
        updated_at=now,
        simulated=True,
    )
    h_far_neuro = Hospital(
        id="H-NEURO",
        name="Far Neuro Simulated (Fictional)",
        lat=28.7900,
        lng=77.2400,
        capabilities=["trauma", "ct", "neuro"],
        free_resus_bays=2,
        ct_available=True,
        status=HospitalStatus.ACCEPT,
        updated_at=now,
        simulated=True,
    )
    ambs = [
        Ambulance(id="A1", type=AmbulanceType.ALS, lat=28.7000, lng=77.1500, available_at=now, simulated=True),
        Ambulance(id="A2", type=AmbulanceType.BLS, lat=28.7000, lng=77.1500, available_at=now, simulated=True),
    ]
    g_res = rc.greedy(inc, [h_close_er, h_far_neuro], ambs, [], cfg, set())
    by_vid = {a.victim_id: a for a in g_res}
    assert by_vid["V-UNS"].hospital_id == "H-ER"
    assert by_vid["V-STB"].hospital_id == "H-NEURO"
    ev = rc.evaluate_assignments(inc, [h_close_er, h_far_neuro], [h_close_er, h_far_neuro], ambs, g_res, cfg)
    assert ev.stabilization_stop_count == 1
    assert ev.unexpected_capability_mismatch_count == 0
    assert ev.capability_mismatch_count == 1


