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
      <div>
        <h1 className="page-title">Golden Hour</h1>
        <p className="page-sub">
          Dispatcher decision-support prototype assigning road-crash victims to capable,
          ready hospitals — all ambulance and live capacity data is SIMULATED.
        </p>
      </div>

      <div className="grid-2">
        {FLOW_STEPS.map((view) => (
          <Link
            key={view.href}
            href={view.href}
            className="card"
            style={{ color: "inherit", textDecoration: "none", display: "block" }}
          >
            <div className="row-between">
              <strong style={{ fontSize: "16px" }}>
                {view.step}. {view.title}
              </strong>
            </div>
            <p className="muted" style={{ marginBottom: 0 }}>
              {view.desc}
            </p>
          </Link>
        ))}
      </div>
    </section>
  );
}
