import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Golden Hour (SIMULATED)",
  description:
    "Emergency dispatcher decision-support coordination layer — simulated prototype.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>
        <div className="sim-banner">
          SIMULATED DATA — Decision-support prototype. Does not replace 112 / CATS /
          emergency services. No patient PII stored.
        </div>
        <nav className="top-nav" aria-label="Primary">
          <Link href="/" className="top-nav-brand">
            Golden Hour · SIMULATED
          </Link>
          <div className="top-nav-links">
            <Link href="/caller">Caller</Link>
            <Link href="/crew">Crew (START)</Link>
            <Link href="/hospital">Hospital</Link>
            <Link href="/command">Command Map</Link>
            <Link href="/replay">Replay</Link>
          </div>
        </nav>
        <main className="container">{children}</main>
      </body>
    </html>
  );
}
