import Link from "next/link";

const FLOW_STEPS = [
  {
    step: 1,
    href: "/caller",
    title: "Caller",
    desc: "Report a road crash quickly with text and quick confirmation buttons. Never enter names or Aadhaar.",
  },
  {
    step: 2,
    href: "/command",
    title: "Command Map",
    desc: "Live dispatcher map showing incidents, simulated ambulances, hospitals, and routing decisions.",
  },
  {
    step: 3,
    href: "/crew",
    title: "Crew",
    desc: "Ambulance paramedic view for START triage overrides, Google Maps routing, and trip status updates.",
  },
  {
    step: 4,
    href: "/hospital",
    title: "Hospital",
    desc: "Zero-PII inbound alerts, shift readiness updates, and audited equipment or surge notices.",
  },
];

export default function HomePage() {
  return (
    <section className="stack">
      <div className="hero-panel">
        <h1 className="page-title">Golden Hour</h1>
        <p className="page-sub">
          Dispatcher decision-support prototype assigning road-crash victims to capable,
          ready hospitals — not just the nearest one. All ambulance and live capacity
          data is SIMULATED.
        </p>
        <div className="row">
          <Link href="/caller" className="btn btn-red">
            Report Crash (Caller)
          </Link>
          <Link href="/command" className="btn btn-primary">
            Open Command Map
          </Link>
        </div>
      </div>

      <div className="grid-2">
        {FLOW_STEPS.map((view) => (
          <Link key={view.href} href={view.href} className="card flow-card">
            <div className="row">
              <span className="flow-step-num" aria-hidden="true">
                {view.step}
              </span>
              <strong style={{ fontSize: "17px" }}>{view.title}</strong>
            </div>
            <p className="muted" style={{ margin: 0 }}>
              {view.desc}
            </p>
          </Link>
        ))}
      </div>
    </section>
  );
}
