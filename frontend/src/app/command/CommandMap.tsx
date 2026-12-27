"use client";

import "leaflet/dist/leaflet.css";
import { useEffect, useRef } from "react";
import L from "leaflet";
import type { Ambulance, Assignment, Hospital, Incident, Priority } from "@/lib/types";

interface CommandMapProps {
  incident: Incident | null;
  hospitals: Hospital[];
  ambulances: Ambulance[];
  assignments: Assignment[];
}

function priorityColor(priority: Priority | undefined): string {
  if (priority === "RED") return "#dc2626";
  if (priority === "YELLOW") return "#d97706";
  if (priority === "GREEN") return "#15803d";
  return "#0f172a";
}

function hospitalColor(status: Hospital["status"]): string {
  if (status === "ACCEPT") return "#15803d";
  if (status === "DIVERT") return "#d97706";
  return "#dc2626";
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export default function CommandMap({
  incident,
  hospitals,
  ambulances,
  assignments,
}: CommandMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerGroupRef = useRef<L.LayerGroup | null>(null);

  const initialCenterRef = useRef<[number, number]>(
    incident
      ? [incident.lat, incident.lng]
      : hospitals.length > 0
        ? [hospitals[0].lat, hospitals[0].lng]
        : [28.7041, 77.1025],
  );
  const lastFittedKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    const map = L.map(containerRef.current, {
      center: initialCenterRef.current,
      zoom: 12,
      scrollWheelZoom: true,
    });
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(map);
    layerGroupRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      layerGroupRef.current = null;
    };
  }, []);

  useEffect(() => {
    const group = layerGroupRef.current;
    const map = mapRef.current;
    if (!group || !map) return;

    group.clearLayers();

    const hospitalById = new Map(hospitals.map((h) => [h.id, h]));
    const ambulanceById = new Map(ambulances.map((a) => [a.id, a]));
    const victimById = new Map((incident?.victims ?? []).map((v) => [v.id, v]));

    // Draw assignment routes first so markers sit above lines.
    if (incident) {
      assignments.forEach((a) => {
        const victim = victimById.get(a.victim_id);
        const hosp = hospitalById.get(a.hospital_id);
        const amb = ambulanceById.get(a.ambulance_id);
        const color = priorityColor(victim?.priority);

        if (amb) {
          L.polyline(
            [
              [amb.lat, amb.lng],
              [incident.lat, incident.lng],
            ],
            { color, weight: 2, dashArray: "5 5", opacity: 0.7 },
          ).addTo(group);
        }
        if (hosp) {
          L.polyline(
            [
              [incident.lat, incident.lng],
              [hosp.lat, hosp.lng],
            ],
            {
              color: a.call_hospital || hosp.status === "UNKNOWN" ? "#dc2626" : color,
              weight: victim?.unstable ? 4 : 3,
              opacity: 0.85,
            },
          ).addTo(group);
        }
      });

      // Incident marker (diamond-style divIcon — zero PNG dependency).
      const incIcon = L.divIcon({
        className: "",
        html: `<div style="width:18px;height:18px;background:#dc2626;border:3px solid #fff;border-radius:4px;transform:rotate(45deg);box-shadow:0 1px 4px rgba(0,0,0,0.4);"></div>`,
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      });
      L.marker([incident.lat, incident.lng], { icon: incIcon })
        .bindPopup(
          `<strong>${escapeHtml(incident.id)} (SIMULATED)</strong><br/>` +
            `Victims: ${incident.victim_count} (reports: ${incident.report_count}` +
            `${incident.count_conflict ? " — CONFLICT" : ""})<br/>` +
            `Hazards: ${escapeHtml(incident.hazards.join(", ") || "none")}`,
        )
        .addTo(group);
    }

    // Hospital markers.
    hospitals.forEach((h) => {
      const color = hospitalColor(h.status);
      const badge = h.status === "UNKNOWN" ? "UNKNOWN — call hospital" : h.status;
      L.circleMarker([h.lat, h.lng], {
        radius: h.designated ? 10 : 8,
        fillColor: color,
        color: "#ffffff",
        weight: 2,
        fillOpacity: 0.92,
      })
        .bindPopup(
          `<strong>${escapeHtml(h.id)}</strong> (${escapeHtml(badge)})<br/>` +
            `${escapeHtml(h.name)}<br/>` +
            `Bays: ${h.free_resus_bays} | CT: ${h.ct_available ? "UP" : "DOWN"}` +
            `${h.designated ? " | PM-RAHAT" : ""}<br/>` +
            `Caps: ${escapeHtml(h.capabilities.join(", "))}<br/>` +
            `<em>SIMULATED capacity</em>`,
        )
        .addTo(group);
    });

    // Ambulance markers.
    ambulances.forEach((a) => {
      const bg = a.type === "ALS" ? "#1d4ed8" : "#475569";
      const ambIcon = L.divIcon({
        className: "",
        html: `<div style="padding:2px 5px;background:${bg};color:#fff;font-size:10px;font-weight:800;border-radius:4px;border:1px solid #fff;white-space:nowrap;box-shadow:0 1px 3px rgba(0,0,0,0.35);">${escapeHtml(a.type)}</div>`,
        iconSize: [28, 16],
        iconAnchor: [14, 8],
      });
      L.marker([a.lat, a.lng], { icon: ambIcon })
        .bindPopup(
          `<strong>${escapeHtml(a.id)} (${escapeHtml(a.type)})</strong><br/>` +
            `Available: ${escapeHtml(a.available_at)}<br/><em>SIMULATED</em>`,
        )
        .addTo(group);
    });

    const points: [number, number][] = [
      ...(incident ? [[incident.lat, incident.lng] as [number, number]] : []),
      ...hospitals.map((h): [number, number] => [h.lat, h.lng]),
      ...ambulances.map((a): [number, number] => [a.lat, a.lng]),
    ];
    const fitKey = incident
      ? `inc:${incident.id}`
      : points.length > 0
        ? `base:${hospitals.length}:${ambulances.length}`
        : "";
    if (points.length > 1 && fitKey && lastFittedKeyRef.current !== fitKey) {
      map.fitBounds(points, { padding: [24, 24], maxZoom: 13 });
      lastFittedKeyRef.current = fitKey;
    }
  }, [incident, hospitals, ambulances, assignments]);

  return <div ref={containerRef} className="map-container" aria-label="Command map" />;
}
