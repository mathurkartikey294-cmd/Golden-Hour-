import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Golden Hour (SIMULATED)",
  description: "Emergency dispatcher decision-support coordination layer — simulated prototype.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", margin: 0, padding: 0 }}>
        <div
          style={{
            background: "#fef3c7",
            color: "#92400e",
            padding: "8px 16px",
            fontSize: "13px",
            fontWeight: 600,
            borderBottom: "1px solid #fcd34d",
          }}
        >
          SIMULATED DATA — Decision-support prototype. Does not replace 112 / CATS / emergency services.
        </div>
        <main style={{ padding: "24px", maxWidth: "960px", margin: "0 auto" }}>
          {children}
        </main>
      </body>
    </html>
  );
}
