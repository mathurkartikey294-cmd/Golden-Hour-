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
        <a href="#main-content" className="skip-link">
          Skip to main content
        </a>
        <div className="sim-banner">
          SIMULATED DATA — Decision-support prototype. Does not replace 112 / CATS /
          emergency services. No patient PII stored.
        </div>
        <nav className="top-nav" aria-label="Primary">
          <Link href="/" className="top-nav-brand">
            <span className="brand-dot" aria-hidden="true" />
            Golden Hour · SIMULATED
          </Link>
          <div className="top-nav-links">
            <Link href="/caller">Caller</Link>
            <Link href="/command">Command Map</Link>
            <Link href="/crew">Crew</Link>
            <Link href="/hospital">Hospital</Link>
            <Link href="/replay">Replay</Link>
          </div>
        </nav>
        <main id="main-content" className="container">
          {children}
        </main>
      </body>
    </html>
  );
}
