import Link from "next/link";

const views = [
  { href: "/caller", label: "Caller View (T09)" },
  { href: "/crew", label: "Ambulance Crew View (T14)" },
  { href: "/hospital", label: "Hospital Response Card (T11)" },
  { href: "/command", label: "Command Map (T11)" },
  { href: "/replay", label: "Replay & Comparison (T25 — Phase 2)" },
];

export default function HomePage() {
  return (
    <section>
      <h1>Golden Hour</h1>
      <p>Repository bootstrap complete. No feature UI is implemented yet.</p>
      <ul>
        {views.map((view) => (
          <li key={view.href}>
            <Link href={view.href}>{view.label}</Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
