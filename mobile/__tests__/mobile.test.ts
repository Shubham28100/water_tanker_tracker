import type { ReportRow } from '@/src/api/client';

const mockStore = new Map<string, string>();

jest.mock('expo-secure-store', () => ({
  setItemAsync: jest.fn(async (k: string, v: string) => {
    mockStore.set(k, v);
  }),
  getItemAsync: jest.fn(async (k: string) => mockStore.get(k) ?? null),
  deleteItemAsync: jest.fn(async (k: string) => {
    mockStore.delete(k);
  }),
}));

jest.mock('react-native', () => ({
  Platform: { OS: 'android' },
}));

import { TankerApiClient } from '@/src/api/client';
import { buildCirclePolygonFeature } from '@/src/utils/geo';
import {
  filterReportRows,
  formatReportRowDisplay,
  shiftDateString,
} from '@/src/utils/reports';

describe('TankerApiClient auth refresh', () => {
  beforeEach(() => {
    mockStore.clear();
    jest.restoreAllMocks();
  });

  it('refreshes access token on 401 and retries request once', async () => {
    const client = new TankerApiClient('http://localhost:8000');
    await client.saveTokens({
      access_token: 'expired-access',
      refresh_token: 'valid-refresh',
      token_type: 'bearer',
      expires_in: 900,
      username: 'admin',
    });

    const fetchMock = jest
      .fn()
      // 1st call: /api/live-positions -> 401
      .mockResolvedValueOnce({
        ok: false,
        status: 401,
        json: async () => ({ detail: 'Expired' }),
      })
      // 2nd call: /api/auth/refresh -> 200 new tokens
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          access_token: 'fresh-access',
          refresh_token: 'fresh-refresh',
          token_type: 'bearer',
          expires_in: 900,
          username: 'admin',
        }),
      })
      // 3rd call: retried /api/live-positions -> 200 GeoJSON
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ type: 'FeatureCollection', features: [] }),
      });

    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const fc = await client.getLivePositions();
    expect(fc.type).toBe('FeatureCollection');
    expect(fetchMock).toHaveBeenCalledTimes(3);

    const retryHeaders = fetchMock.mock.calls[2][1].headers as Record<string, string>;
    expect(retryHeaders.Authorization).toBe('Bearer fresh-access');
  });

  it('clears tokens and notifies unauthorized handler when refresh fails', async () => {
    const client = new TankerApiClient('http://localhost:8000');
    const onUnauth = jest.fn();
    client.setUnauthorizedHandler(onUnauth);
    await client.saveTokens({
      access_token: 'expired-access',
      refresh_token: 'expired-refresh',
      token_type: 'bearer',
      expires_in: 900,
      username: 'admin',
    });

    globalThis.fetch = jest
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) })
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) }) as unknown as typeof fetch;

    await expect(client.getLivePositions()).rejects.toThrow('Session expired');
    expect(onUnauth).toHaveBeenCalledTimes(1);
    expect(await client.getValidAccessToken()).toBeNull();
  });
});

describe('Report formatting, filtering, and geofence helpers', () => {
  const sampleRows: ReportRow[] = [
    {
      vehicle_id: 1,
      vehicle_number: 'MH-13-WT-0001',
      start_location: 'Sangola WTP Fill Station 1',
      end_location: 'Kadlas Village Drop-off',
      trips_expected: 3,
      trips_completed: 3,
      distance_travelled_km: 69.28,
      completion_pct: 100.0,
      manual_override_count: 0,
    },
    {
      vehicle_id: 2,
      vehicle_number: 'MH-13-WT-0002',
      start_location: 'Sangola WTP Fill Station 1',
      end_location: 'Waki Shivne Drop-off',
      trips_expected: 4,
      trips_completed: 1,
      distance_travelled_km: 23.4,
      completion_pct: 25.0,
      manual_override_count: 1,
    },
  ];

  it('formats report rows with route, trip progress, distance, and override badge', () => {
    const okView = formatReportRowDisplay(sampleRows[0]);
    expect(okView.routeLabel).toBe('Sangola WTP Fill Station 1 -> Kadlas Village Drop-off');
    expect(okView.tripsLabel).toBe('3 / 3 (100.0%)');
    expect(okView.distanceLabel).toBe('69.28 km');
    expect(okView.overrideBadge).toBeNull();
    expect(okView.isShortfall).toBe(false);

    const shortView = formatReportRowDisplay(sampleRows[1]);
    expect(shortView.overrideBadge).toBe('+1 Manual');
    expect(shortView.isShortfall).toBe(true);
  });

  it('filters shortfalls and search query accurately', () => {
    expect(filterReportRows(sampleRows, true, '')).toHaveLength(1);
    expect(filterReportRows(sampleRows, true, '')[0].vehicle_number).toBe('MH-13-WT-0002');
    expect(filterReportRows(sampleRows, false, 'kadlas')).toHaveLength(1);
    expect(filterReportRows(sampleRows, true, 'kadlas')).toHaveLength(0);
  });

  it('shifts IST date strings across daily, weekly, and monthly periods', () => {
    expect(shiftDateString('2026-12-15', 'daily', -1)).toBe('2026-12-14');
    expect(shiftDateString('2026-12-15', 'weekly', 1)).toBe('2026-12-22');
    expect(shiftDateString('2026-12-15', 'monthly', -1)).toBe('2026-11-01');
  });

  it('builds closed circular GeoJSON polygon features for geofence preview', () => {
    const feature = buildCirclePolygonFeature(17.4378, 75.1939, 150);
    const ring = feature.geometry.coordinates[0];
    expect(feature.geometry.type).toBe('Polygon');
    expect(ring.length).toBe(49);
    expect(ring[0]).toEqual(ring[ring.length - 1]);
  });
});
