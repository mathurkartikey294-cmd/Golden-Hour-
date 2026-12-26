import Link from "next/link";

const VIEWS = [
  {
    href: "/caller",
    title: "Caller View (T09)",
    desc: "Mobile-friendly text & button intake with YES/NO confirmation and placeholder first-aid card (no priority from caller/AI).",
    badge: "READY",
  },
  {
    href: "/crew",
    title: "Ambulance Crew View (T14)",
    desc: "Adult START tap form, unstable flag, Google Maps deep link, and lifecycle status buttons.",
    badge: "READY",
  },
  {
    href: "/hospital",
    title: "Hospital Response Card (T11)",
    desc: "Zero-PII inbound alerts with 1-tap ACCEPT / NO BAY / CT DOWN / NO NEURO overrides.",
    badge: "READY",
  },
  {
    href: "/command",
    title: "Command Map (T11)",
    desc: "Leaflet + OpenStreetMap view of simulated hospitals, ambulances, routes, and UNKNOWN warnings.",
    badge: "READY",
  },
  {
    href: "/replay",
    title: "Replay & Comparison (T25 — Phase 2)",
    desc: "Deferred until after T13 integration passes.",
    badge: "PHASE 2",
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
        {VIEWS.map((view) => (
          <Link
            key={view.href}
            href={view.href}
            className="card"
            style={{ color: "inherit", textDecoration: "none", display: "block" }}
          >
            <div className="row-between">
              <strong style={{ fontSize: "16px" }}>{view.title}</strong>
              <span className="badge badge-blue">{view.badge}</span>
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
