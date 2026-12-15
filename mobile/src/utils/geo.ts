import type { Feature, Polygon } from 'geojson';

export const OPENFREEMAP_STYLE_URL = 'https://tiles.openfreemap.org/styles/liberty';
export const SANGOLA_CENTER: [number, number] = [75.1939, 17.4378];

const EARTH_RADIUS_M = 6_371_000;

export function buildCirclePolygonFeature(
  lat: number,
  lon: number,
  radiusMeters: number,
  properties: Record<string, unknown> = {},
  steps: number = 48,
): Feature<Polygon> {
  const coords: [number, number][] = [];
  const latRad = (lat * Math.PI) / 180;
  const dLat = (radiusMeters / EARTH_RADIUS_M) * (180 / Math.PI);
  const dLon = (radiusMeters / (EARTH_RADIUS_M * Math.cos(latRad))) * (180 / Math.PI);

  for (let i = 0; i <= steps; i++) {
    const theta = (i / steps) * 2 * Math.PI;
    coords.push([lon + dLon * Math.cos(theta), lat + dLat * Math.sin(theta)]);
  }

  return {
    type: 'Feature',
    geometry: {
      type: 'Polygon',
      coordinates: [coords],
    },
    properties,
  };
}

export function formatIstTime(isoString: string | null): string {
  if (!isoString) return 'No GPS fix yet';
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return isoString;
  return parsed.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  });
}
