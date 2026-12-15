import * as SecureStore from 'expo-secure-store';
import type { FeatureCollection, Point, Polygon } from 'geojson';
import { Platform } from 'react-native';

export const API_BASE_URL = (
  process.env.EXPO_PUBLIC_API_URL || 'http://localhost:8000'
).replace(/\/+$/, '');

const ACCESS_TOKEN_KEY = 'wtt_access_token';
const REFRESH_TOKEN_KEY = 'wtt_refresh_token';
const USERNAME_KEY = 'wtt_username';

const memoryStorage = new Map<string, string>();

async function setItem(key: string, value: string): Promise<void> {
  memoryStorage.set(key, value);
  if (Platform.OS !== 'web') {
    await SecureStore.setItemAsync(key, value);
  }
}

async function getItem(key: string): Promise<string | null> {
  if (Platform.OS !== 'web') {
    const val = await SecureStore.getItemAsync(key);
    if (val !== null) {
      memoryStorage.set(key, val);
    }
    return val;
  }
  return memoryStorage.get(key) ?? null;
}

async function deleteItem(key: string): Promise<void> {
  memoryStorage.delete(key);
  if (Platform.OS !== 'web') {
    await SecureStore.deleteItemAsync(key);
  }
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  username: string;
}

export interface VehicleItem {
  id: number;
  vehicle_number: string;
  traccar_device_id: number | null;
  imei: string;
  capacity_liters: number;
  active: boolean;
  start_location?: string | null;
  end_location?: string | null;
  expected_trips_per_day?: number | null;
}

export interface VehicleListResponse {
  items: VehicleItem[];
  total: number;
  page: number;
  page_size: number;
}

export type ZoneType = 'START' | 'END';

export interface GeofenceItem {
  id: number;
  name: string;
  zone_type: ZoneType;
  center_lat: number;
  center_lon: number;
  radius_meters: number;
  active: boolean;
  geometry: Polygon;
}

export interface RouteAssignmentItem {
  id: number;
  vehicle_id: number;
  vehicle_number: string;
  start_geofence_id: number;
  start_location: string;
  end_geofence_id: number;
  end_location: string;
  expected_trips_per_day: number;
  effective_from: string;
  effective_to: string | null;
}

export interface OverrideItem {
  id: number;
  vehicle_id: number;
  vehicle_number: string;
  trip_date: string;
  start_geofence_id: number;
  start_location: string;
  end_geofence_id: number;
  end_location: string;
  trips_delta: number;
  distance_km: number;
  operator_name: string;
  reason: string;
  created_at: string;
}

export type VehicleLiveStatus = 'MOVING' | 'IDLE' | 'OFFLINE';

export interface LiveVehicleProperties {
  vehicle_id: number;
  vehicle_number: string;
  lat: number | null;
  lon: number | null;
  speed_kmh: number;
  ignition: boolean | null;
  last_seen: string | null;
  status: VehicleLiveStatus;
  start_location: string | null;
  end_location: string | null;
  trips_completed_today: number;
  trips_expected_today: number;
}

export type LivePositionsFeatureCollection = FeatureCollection<
  Point | null,
  LiveVehicleProperties
>;

export type PeriodType = 'daily' | 'weekly' | 'monthly' | 'custom';

export interface ReportRow {
  vehicle_id: number;
  vehicle_number: string;
  start_location: string;
  end_location: string;
  trips_expected: number;
  trips_completed: number;
  distance_travelled_km: number;
  completion_pct: number;
  manual_override_count: number;
}

export interface ReportSummary {
  period_type: PeriodType;
  start_date: string;
  end_date: string;
  generated_at_ist: string;
  rows: ReportRow[];
  total_trips_expected: number;
  total_trips_completed: number;
  total_distance_km: number;
  total_manual_overrides: number;
  overall_completion_pct: number;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

type UnauthorizedHandler = () => void;

export class TankerApiClient {
  private baseUrl: string;
  private refreshPromise: Promise<string | null> | null = null;
  private onUnauthorized?: UnauthorizedHandler;

  constructor(baseUrl: string = API_BASE_URL) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
  }

  setUnauthorizedHandler(handler: UnauthorizedHandler | undefined): void {
    this.onUnauthorized = handler;
  }

  async getStoredSession(): Promise<{ accessToken: string | null; username: string | null }> {
    const [accessToken, username] = await Promise.all([
      getItem(ACCESS_TOKEN_KEY),
      getItem(USERNAME_KEY),
    ]);
    return { accessToken, username };
  }

  async saveTokens(tokens: TokenResponse): Promise<void> {
    await Promise.all([
      setItem(ACCESS_TOKEN_KEY, tokens.access_token),
      setItem(REFRESH_TOKEN_KEY, tokens.refresh_token),
      setItem(USERNAME_KEY, tokens.username),
    ]);
  }

  async clearTokens(): Promise<void> {
    await Promise.all([
      deleteItem(ACCESS_TOKEN_KEY),
      deleteItem(REFRESH_TOKEN_KEY),
      deleteItem(USERNAME_KEY),
    ]);
  }

  async getValidAccessToken(): Promise<string | null> {
    return getItem(ACCESS_TOKEN_KEY);
  }

  async refreshAccessToken(): Promise<string | null> {
    if (this.refreshPromise) {
      return this.refreshPromise;
    }

    this.refreshPromise = (async () => {
      const refreshToken = await getItem(REFRESH_TOKEN_KEY);
      if (!refreshToken) {
        return null;
      }

      const resp = await fetch(`${this.baseUrl}/api/auth/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });

      if (!resp.ok) {
        await this.clearTokens();
        this.onUnauthorized?.();
        return null;
      }

      const data = (await resp.json()) as TokenResponse;
      await this.saveTokens(data);
      return data.access_token;
    })();

    try {
      return await this.refreshPromise;
    } finally {
      this.refreshPromise = null;
    }
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    allowRetry: boolean = true,
  ): Promise<T> {
    const token = await getItem(ACCESS_TOKEN_KEY);
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...(init.headers as Record<string, string> | undefined),
    };
    if (init.body && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const resp = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers,
    });

    if (resp.status === 401 && allowRetry) {
      const nextToken = await this.refreshAccessToken();
      if (nextToken) {
        return this.request<T>(path, init, false);
      }
      throw new ApiError(401, 'Session expired. Please sign in again.');
    }

    if (!resp.ok) {
      let message = `Request failed (${resp.status})`;
      try {
        const errBody = (await resp.json()) as { detail?: string };
        if (errBody?.detail) {
          message = errBody.detail;
        }
      } catch {
        // ignore JSON parse errors
      }
      throw new ApiError(resp.status, message);
    }

    return (await resp.json()) as T;
  }

  async login(username: string, password: string): Promise<TokenResponse> {
    const resp = await fetch(`${this.baseUrl}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    if (!resp.ok) {
      let message = 'Invalid credentials';
      try {
        const body = (await resp.json()) as { detail?: string };
        if (body?.detail) message = body.detail;
      } catch {
        // noop
      }
      throw new ApiError(resp.status, message);
    }
    const tokens = (await resp.json()) as TokenResponse;
    await this.saveTokens(tokens);
    return tokens;
  }

  async registerPushToken(expoPushToken: string, platform: 'ios' | 'android' | 'web'): Promise<void> {
    await this.request('/api/notifications/register-token', {
      method: 'POST',
      body: JSON.stringify({ expo_push_token: expoPushToken, platform }),
    });
  }

  async getLivePositions(): Promise<LivePositionsFeatureCollection> {
    return this.request<LivePositionsFeatureCollection>('/api/live-positions');
  }

  async listVehicles(params?: {
    page?: number;
    pageSize?: number;
    search?: string;
    activeOnly?: boolean;
  }): Promise<VehicleListResponse> {
    const qs = new URLSearchParams();
    if (params?.page) qs.set('page', String(params.page));
    if (params?.pageSize) qs.set('page_size', String(params.pageSize));
    if (params?.search) qs.set('search', params.search);
    if (params?.activeOnly !== undefined) qs.set('active_only', String(params.activeOnly));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return this.request<VehicleListResponse>(`/api/vehicles${suffix}`);
  }

  async listGeofences(activeOnly: boolean = true): Promise<GeofenceItem[]> {
    return this.request<GeofenceItem[]>(`/api/geofences?active_only=${activeOnly}`);
  }

  async createGeofence(payload: {
    name: string;
    zone_type: ZoneType;
    center_lat?: number;
    center_lon?: number;
    radius_meters?: number;
    geojson?: Polygon;
  }): Promise<GeofenceItem> {
    return this.request<GeofenceItem>('/api/geofences', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  async deleteGeofence(id: number): Promise<{ id: number; deleted: boolean; active: boolean }> {
    return this.request(`/api/geofences/${id}`, { method: 'DELETE' });
  }

  async listRouteAssignments(vehicleId?: number): Promise<RouteAssignmentItem[]> {
    const suffix = vehicleId ? `?vehicle_id=${vehicleId}` : '';
    return this.request<RouteAssignmentItem[]>(`/api/route-assignments${suffix}`);
  }

  async createRouteAssignment(payload: {
    vehicle_id: number;
    start_geofence_id: number;
    end_geofence_id: number;
    expected_trips_per_day: number;
    effective_from: string;
  }): Promise<RouteAssignmentItem> {
    return this.request<RouteAssignmentItem>('/api/route-assignments', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  async listOverrides(vehicleId?: number): Promise<OverrideItem[]> {
    const suffix = vehicleId ? `?vehicle_id=${vehicleId}` : '';
    return this.request<OverrideItem[]>(`/api/overrides${suffix}`);
  }

  async createOverride(payload: {
    vehicle_id: number;
    trip_date: string;
    start_geofence_id: number;
    end_geofence_id: number;
    trips_delta: number;
    distance_km: number;
    reason: string;
  }): Promise<OverrideItem> {
    return this.request<OverrideItem>('/api/overrides', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  async getReportSummary(params: {
    period_type: PeriodType;
    start_date: string;
    end_date?: string;
    vehicle_number?: string;
    only_underperforming?: boolean;
  }): Promise<ReportSummary> {
    const qs = new URLSearchParams();
    qs.set('period_type', params.period_type);
    qs.set('start_date', params.start_date);
    if (params.end_date) qs.set('end_date', params.end_date);
    if (params.vehicle_number) qs.set('vehicle_number', params.vehicle_number);
    if (params.only_underperforming) qs.set('only_underperforming', 'true');
    return this.request<ReportSummary>(`/api/reports/summary?${qs.toString()}`);
  }

  buildExportUrl(
    format: 'xlsx' | 'pdf',
    params: {
      period_type: PeriodType;
      start_date: string;
      end_date?: string;
      vehicle_number?: string;
      only_underperforming?: boolean;
    },
  ): string {
    const qs = new URLSearchParams();
    qs.set('period_type', params.period_type);
    qs.set('start_date', params.start_date);
    if (params.end_date) qs.set('end_date', params.end_date);
    if (params.vehicle_number) qs.set('vehicle_number', params.vehicle_number);
    if (params.only_underperforming) qs.set('only_underperforming', 'true');
    return `${this.baseUrl}/api/reports/export/${format}?${qs.toString()}`;
  }
}

export const apiClient = new TankerApiClient();
