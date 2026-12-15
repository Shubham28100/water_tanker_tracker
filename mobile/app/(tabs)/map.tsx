import {
  Camera,
  type CameraRef,
  GeoJSONSource,
  type GeoJSONSourceRef,
  Layer,
  Map,
} from '@maplibre/maplibre-react-native';
import { useQuery } from '@tanstack/react-query';
import type { FeatureCollection, Point } from 'geojson';
import React, { useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';

import {
  apiClient,
  type LiveVehicleProperties,
  type VehicleLiveStatus,
} from '@/src/api/client';
import { OfflineBanner } from '@/src/components/OfflineBanner';
import { formatIstTime, OPENFREEMAP_STYLE_URL, SANGOLA_CENTER } from '@/src/utils/geo';

const STATUS_COLORS: Record<VehicleLiveStatus, string> = {
  MOVING: '#16A34A',
  IDLE: '#D97706',
  OFFLINE: '#DC2626',
};

export default function LiveMapScreen() {
  const cameraRef = useRef<CameraRef>(null);
  const sourceRef = useRef<GeoJSONSourceRef>(null);

  const [searchText, setSearchText] = useState('');
  const [selectedVehicle, setSelectedVehicle] = useState<LiveVehicleProperties | null>(null);

  const { data, isLoading, isError, refetch, isFetching } = useQuery({
    queryKey: ['live-positions'],
    queryFn: () => apiClient.getLivePositions(),
    refetchInterval: 30_000,
  });

  const positionedGeoJson = useMemo<FeatureCollection<Point, LiveVehicleProperties>>(() => {
    const features = (data?.features ?? []).filter(
      (f): f is GeoJSON.Feature<Point, LiveVehicleProperties> => f.geometry !== null,
    );
    return {
      type: 'FeatureCollection',
      features,
    };
  }, [data]);

  const counts = useMemo(() => {
    const stats = { MOVING: 0, IDLE: 0, OFFLINE: 0 };
    for (const f of data?.features ?? []) {
      const s = f.properties?.status;
      if (s && s in stats) stats[s] += 1;
    }
    return stats;
  }, [data]);

  const searchMatches = useMemo(() => {
    const q = searchText.trim().toUpperCase();
    if (!q) return [];
    return (data?.features ?? [])
      .map((f) => f.properties)
      .filter((p) => p.vehicle_number.toUpperCase().includes(q))
      .slice(0, 8);
  }, [data, searchText]);

  const focusVehicle = (props: LiveVehicleProperties) => {
    setSelectedVehicle(props);
    setSearchText('');
    if (props.lat !== null && props.lon !== null) {
      cameraRef.current?.flyTo({
        center: [props.lon, props.lat],
        zoom: 14,
        duration: 700,
      });
    }
  };

  return (
    <View style={styles.container}>
      <OfflineBanner visible={isError} onRetry={() => void refetch()} />

      <View style={styles.mapContainer}>
        <Map
          style={styles.map}
          mapStyle={OPENFREEMAP_STYLE_URL}
          onPress={() => setSelectedVehicle(null)}>
          <Camera
            ref={cameraRef}
            initialViewState={{ center: SANGOLA_CENTER, zoom: 11 }}
          />
          <GeoJSONSource
            ref={sourceRef}
            id="fleet-vehicles"
            data={positionedGeoJson}
            cluster={true}
            clusterRadius={45}
            onPress={async (event) => {
              event.stopPropagation();
              const feature = event.nativeEvent.features?.[0];
              if (!feature) return;
              const props = (feature.properties ?? {}) as Record<string, unknown>;
              if (props.cluster && typeof props.cluster_id === 'number') {
                const zoom = await sourceRef.current?.getClusterExpansionZoom(props.cluster_id);
                const coords =
                  feature.geometry.type === 'Point'
                    ? (feature.geometry.coordinates as [number, number])
                    : SANGOLA_CENTER;
                cameraRef.current?.flyTo({
                  center: coords,
                  zoom: zoom ?? 13,
                  duration: 500,
                });
                return;
              }
              setSelectedVehicle(props as unknown as LiveVehicleProperties);
            }}>
            <Layer
              id="vehicle-clusters"
              type="circle"
              filter={['has', 'point_count']}
              paint={{
                'circle-color': '#0F4C81',
                'circle-radius': ['step', ['get', 'point_count'], 18, 25, 24, 100, 30],
                'circle-stroke-width': 2,
                'circle-stroke-color': '#FFFFFF',
              }}
            />
            <Layer
              id="vehicle-cluster-count"
              type="symbol"
              filter={['has', 'point_count']}
              layout={{
                'text-field': ['get', 'point_count_abbreviated'],
                'text-size': 12,
              }}
              paint={{
                'text-color': '#FFFFFF',
              }}
            />
            <Layer
              id="vehicle-points"
              type="circle"
              filter={['!', ['has', 'point_count']]}
              paint={{
                'circle-radius': 8,
                'circle-stroke-width': 2,
                'circle-stroke-color': '#FFFFFF',
                'circle-color': [
                  'match',
                  ['get', 'status'],
                  'MOVING',
                  '#16A34A',
                  'IDLE',
                  '#D97706',
                  'OFFLINE',
                  '#DC2626',
                  '#64748B',
                ],
              }}
            />
          </GeoJSONSource>
        </Map>

        {/* Floating search + status bar */}
        <View style={styles.overlayTop}>
          <View style={styles.searchRow}>
            <TextInput
              style={styles.searchInput}
              value={searchText}
              onChangeText={setSearchText}
              placeholder="Search vehicle (e.g. MH-13-WT-0001)..."
              placeholderTextColor="#64748B"
              autoCapitalize="characters"
            />
            <Pressable style={styles.refreshBtn} onPress={() => void refetch()}>
              {isFetching ? (
                <ActivityIndicator size="small" color="#FFFFFF" />
              ) : (
                <Text style={styles.refreshBtnText}>Refresh</Text>
              )}
            </Pressable>
          </View>

          <View style={styles.pillsRow}>
            <View style={[styles.pill, { backgroundColor: '#DCFCE7' }]}>
              <Text style={[styles.pillText, { color: '#166534' }]}>
                Moving: {counts.MOVING}
              </Text>
            </View>
            <View style={[styles.pill, { backgroundColor: '#FEF3C7' }]}>
              <Text style={[styles.pillText, { color: '#92400E' }]}>
                Idle: {counts.IDLE}
              </Text>
            </View>
            <View style={[styles.pill, { backgroundColor: '#FEE2E2' }]}>
              <Text style={[styles.pillText, { color: '#991B1B' }]}>
                Offline: {counts.OFFLINE}
              </Text>
            </View>
          </View>

          {searchMatches.length > 0 && (
            <View style={styles.searchDropdown}>
              <FlatList
                data={searchMatches}
                keyExtractor={(item) => String(item.vehicle_id)}
                keyboardShouldPersistTaps="handled"
                renderItem={({ item }) => (
                  <Pressable style={styles.searchItem} onPress={() => focusVehicle(item)}>
                    <Text style={styles.searchItemTitle}>{item.vehicle_number}</Text>
                    <Text
                      style={[
                        styles.searchItemStatus,
                        { color: STATUS_COLORS[item.status] },
                      ]}>
                      {item.status}
                    </Text>
                  </Pressable>
                )}
              />
            </View>
          )}
        </View>

        {isLoading && (
          <View style={styles.loadingOverlay}>
            <ActivityIndicator size="large" color="#0F4C81" />
          </View>
        )}

        {/* Vehicle detail bottom sheet */}
        {selectedVehicle && (
          <View style={styles.bottomSheet}>
            <View style={styles.sheetHeader}>
              <Text style={styles.sheetTitle}>{selectedVehicle.vehicle_number}</Text>
              <View
                style={[
                  styles.statusBadge,
                  { backgroundColor: STATUS_COLORS[selectedVehicle.status] },
                ]}>
                <Text style={styles.statusBadgeText}>{selectedVehicle.status}</Text>
              </View>
            </View>

            <Text style={styles.sheetRoute}>
              {selectedVehicle.start_location && selectedVehicle.end_location
                ? `${selectedVehicle.start_location} -> ${selectedVehicle.end_location}`
                : 'No active route assigned'}
            </Text>

            <View style={styles.metricsGrid}>
              <View style={styles.metricBox}>
                <Text style={styles.metricLabel}>Speed</Text>
                <Text style={styles.metricValue}>{selectedVehicle.speed_kmh} km/h</Text>
              </View>
              <View style={styles.metricBox}>
                <Text style={styles.metricLabel}>Ignition</Text>
                <Text style={styles.metricValue}>
                  {selectedVehicle.ignition === null
                    ? 'N/A'
                    : selectedVehicle.ignition
                      ? 'ON'
                      : 'OFF'}
                </Text>
              </View>
              <View style={styles.metricBox}>
                <Text style={styles.metricLabel}>Trips Today</Text>
                <Text style={styles.metricValue}>
                  {selectedVehicle.trips_completed_today} / {selectedVehicle.trips_expected_today}
                </Text>
              </View>
            </View>

            <View style={styles.sheetFooter}>
              <Text style={styles.lastSeenText}>
                Last Seen (IST): {formatIstTime(selectedVehicle.last_seen)}
              </Text>
              <Pressable onPress={() => setSelectedVehicle(null)}>
                <Text style={styles.closeText}>Close</Text>
              </Pressable>
            </View>
          </View>
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#F8FAFC' },
  mapContainer: { flex: 1, position: 'relative' },
  map: { flex: 1 },
  overlayTop: {
    position: 'absolute',
    top: 10,
    left: 12,
    right: 12,
    gap: 8,
  },
  searchRow: {
    flexDirection: 'row',
    gap: 8,
  },
  searchInput: {
    flex: 1,
    backgroundColor: '#FFFFFF',
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
    color: '#0F172A',
    shadowColor: '#000',
    shadowOpacity: 0.12,
    shadowRadius: 6,
    elevation: 3,
  },
  refreshBtn: {
    backgroundColor: '#0F4C81',
    borderRadius: 10,
    paddingHorizontal: 14,
    justifyContent: 'center',
    alignItems: 'center',
    elevation: 3,
  },
  refreshBtnText: { color: '#FFFFFF', fontWeight: '700', fontSize: 13 },
  pillsRow: { flexDirection: 'row', gap: 6 },
  pill: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 999,
    elevation: 2,
  },
  pillText: { fontSize: 12, fontWeight: '700' },
  searchDropdown: {
    backgroundColor: '#FFFFFF',
    borderRadius: 10,
    maxHeight: 220,
    elevation: 5,
    shadowColor: '#000',
    shadowOpacity: 0.15,
    shadowRadius: 8,
  },
  searchItem: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 11,
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
  },
  searchItemTitle: { fontSize: 14, fontWeight: '700', color: '#0F172A' },
  searchItemStatus: { fontSize: 12, fontWeight: '700' },
  loadingOverlay: {
    ...StyleSheet.absoluteFill,
    backgroundColor: 'rgba(255,255,255,0.4)',
    justifyContent: 'center',
    alignItems: 'center',
  },
  bottomSheet: {
    position: 'absolute',
    left: 12,
    right: 12,
    bottom: 12,
    backgroundColor: '#FFFFFF',
    borderRadius: 16,
    padding: 16,
    shadowColor: '#000',
    shadowOpacity: 0.18,
    shadowRadius: 12,
    elevation: 6,
  },
  sheetHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 4,
  },
  sheetTitle: { fontSize: 18, fontWeight: '800', color: '#0F172A' },
  statusBadge: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999 },
  statusBadgeText: { color: '#FFFFFF', fontSize: 11, fontWeight: '800' },
  sheetRoute: { fontSize: 13, color: '#475569', marginBottom: 12 },
  metricsGrid: { flexDirection: 'row', gap: 8, marginBottom: 10 },
  metricBox: {
    flex: 1,
    backgroundColor: '#F1F5F9',
    borderRadius: 10,
    padding: 10,
  },
  metricLabel: { fontSize: 11, color: '#64748B', fontWeight: '600' },
  metricValue: { fontSize: 14, color: '#0F172A', fontWeight: '800', marginTop: 2 },
  sheetFooter: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  lastSeenText: { fontSize: 11, color: '#64748B' },
  closeText: { fontSize: 13, fontWeight: '700', color: '#0F4C81' },
});
