import {
  Camera,
  type CameraRef,
  GeoJSONSource,
  Layer,
  Map,
} from '@maplibre/maplibre-react-native';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Location from 'expo-location';
import type { FeatureCollection, Polygon } from 'geojson';
import React, { useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';

import { apiClient, type GeofenceItem, type ZoneType } from '@/src/api/client';
import { OfflineBanner } from '@/src/components/OfflineBanner';
import {
  buildCirclePolygonFeature,
  OPENFREEMAP_STYLE_URL,
  SANGOLA_CENTER,
} from '@/src/utils/geo';

const RADIUS_PRESETS = [100, 150, 200, 300, 500];

export default function GeofencesScreen() {
  const queryClient = useQueryClient();
  const cameraRef = useRef<CameraRef>(null);

  const [mode, setMode] = useState<'map' | 'list'>('map');
  const [name, setName] = useState('');
  const [zoneType, setZoneType] = useState<ZoneType>('START');
  const [radiusMeters, setRadiusMeters] = useState<number>(150);
  const [pickedCoord, setPickedCoord] = useState<{ lat: number; lon: number } | null>(null);
  const [locating, setLocating] = useState(false);

  const { data: geofences = [], isError, refetch } = useQuery({
    queryKey: ['geofences'],
    queryFn: () => apiClient.listGeofences(true),
  });

  const createMutation = useMutation({
    mutationFn: () => {
      if (!pickedCoord) {
        throw new Error('Tap the map or use your current GPS location first.');
      }
      return apiClient.createGeofence({
        name: name.trim(),
        zone_type: zoneType,
        center_lat: pickedCoord.lat,
        center_lon: pickedCoord.lon,
        radius_meters: radiusMeters,
      });
    },
    onSuccess: () => {
      setName('');
      setPickedCoord(null);
      void queryClient.invalidateQueries({ queryKey: ['geofences'] });
      Alert.alert('Saved', 'Geofence created.');
    },
    onError: (err) => {
      Alert.alert('Error', err instanceof Error ? err.message : 'Failed to create geofence');
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => apiClient.deleteGeofence(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['geofences'] });
    },
    onError: (err) => {
      Alert.alert('Error', err instanceof Error ? err.message : 'Failed to delete geofence');
    },
  });

  const existingPolygons = useMemo<FeatureCollection<Polygon>>(() => {
    return {
      type: 'FeatureCollection',
      features: geofences.map((gf) => ({
        type: 'Feature' as const,
        geometry: gf.geometry,
        properties: { id: gf.id, name: gf.name, zone_type: gf.zone_type },
      })),
    };
  }, [geofences]);

  const previewPolygon = useMemo<FeatureCollection<Polygon>>(() => {
    if (!pickedCoord) {
      return { type: 'FeatureCollection', features: [] };
    }
    return {
      type: 'FeatureCollection',
      features: [
        buildCirclePolygonFeature(pickedCoord.lat, pickedCoord.lon, radiusMeters, {
          zone_type: zoneType,
        }),
      ],
    };
  }, [pickedCoord, radiusMeters, zoneType]);

  const useCurrentLocation = async () => {
    setLocating(true);
    try {
      const { status } = await Location.requestForegroundPermissionsAsync();
      if (status !== 'granted') {
        Alert.alert('Permission Required', 'Location permission is needed to capture GPS.');
        return;
      }
      const loc = await Location.getCurrentPositionAsync({
        accuracy: Location.Accuracy.High,
      });
      const coords = { lat: loc.coords.latitude, lon: loc.coords.longitude };
      setPickedCoord(coords);
      cameraRef.current?.flyTo({
        center: [coords.lon, coords.lat],
        zoom: 15,
        duration: 600,
      });
    } catch (err) {
      Alert.alert('GPS Error', err instanceof Error ? err.message : 'Unable to read GPS');
    } finally {
      setLocating(false);
    }
  };

  const confirmDelete = (gf: GeofenceItem) => {
    Alert.alert('Delete Geofence', `Remove "${gf.name}"?`, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: () => deleteMutation.mutate(gf.id),
      },
    ]);
  };

  return (
    <View style={styles.container}>
      <OfflineBanner visible={isError} onRetry={() => void refetch()} />

      <View style={styles.modeSwitch}>
        <Pressable
          style={[styles.modeBtn, mode === 'map' && styles.modeBtnActive]}
          onPress={() => setMode('map')}>
          <Text style={[styles.modeBtnText, mode === 'map' && styles.modeBtnTextActive]}>
            Map & Add Zone
          </Text>
        </Pressable>
        <Pressable
          style={[styles.modeBtn, mode === 'list' && styles.modeBtnActive]}
          onPress={() => setMode('list')}>
          <Text style={[styles.modeBtnText, mode === 'list' && styles.modeBtnTextActive]}>
            Saved Zones ({geofences.length})
          </Text>
        </Pressable>
      </View>

      {mode === 'map' ? (
        <View style={styles.mapWrap}>
          <Map
            style={styles.map}
            mapStyle={OPENFREEMAP_STYLE_URL}
            onPress={(event) => {
              const [lon, lat] = event.nativeEvent.lngLat;
              setPickedCoord({ lat, lon });
            }}>
            <Camera
              ref={cameraRef}
              initialViewState={{ center: SANGOLA_CENTER, zoom: 11 }}
            />

            <GeoJSONSource id="existing-geofences" data={existingPolygons}>
              <Layer
                id="gf-fill"
                type="fill"
                paint={{
                  'fill-color': [
                    'match',
                    ['get', 'zone_type'],
                    'START',
                    '#2563EB',
                    'END',
                    '#16A34A',
                    '#64748B',
                  ],
                  'fill-opacity': 0.28,
                }}
              />
              <Layer
                id="gf-outline"
                type="line"
                paint={{
                  'line-color': [
                    'match',
                    ['get', 'zone_type'],
                    'START',
                    '#1D4ED8',
                    'END',
                    '#15803D',
                    '#475569',
                  ],
                  'line-width': 2,
                }}
              />
            </GeoJSONSource>

            <GeoJSONSource id="preview-geofence" data={previewPolygon}>
              <Layer
                id="gf-preview-fill"
                type="fill"
                paint={{
                  'fill-color': zoneType === 'START' ? '#3B82F6' : '#22C55E',
                  'fill-opacity': 0.4,
                }}
              />
              <Layer
                id="gf-preview-line"
                type="line"
                paint={{
                  'line-color': '#0F172A',
                  'line-width': 2,
                  'line-dasharray': [2, 2],
                }}
              />
            </GeoJSONSource>
          </Map>

          <ScrollView style={styles.creatorPanel} keyboardShouldPersistTaps="handled">
            <View style={styles.creatorRow}>
              <Pressable
                style={styles.gpsBtn}
                onPress={() => void useCurrentLocation()}
                disabled={locating}>
                {locating ? (
                  <ActivityIndicator size="small" color="#FFFFFF" />
                ) : (
                  <Text style={styles.gpsBtnText}>Use My Current GPS Location</Text>
                )}
              </Pressable>
            </View>

            <Text style={styles.coordHint}>
              {pickedCoord
                ? `Selected: ${pickedCoord.lat.toFixed(5)}, ${pickedCoord.lon.toFixed(5)}`
                : 'Tap anywhere on the map or press GPS above'}
            </Text>

            <View style={styles.zoneTypeRow}>
              <Pressable
                style={[styles.typeChip, zoneType === 'START' && styles.typeStartActive]}
                onPress={() => setZoneType('START')}>
                <Text
                  style={[
                    styles.typeChipText,
                    zoneType === 'START' && styles.typeChipTextActive,
                  ]}>
                  START (Fill Station)
                </Text>
              </Pressable>
              <Pressable
                style={[styles.typeChip, zoneType === 'END' && styles.typeEndActive]}
                onPress={() => setZoneType('END')}>
                <Text
                  style={[
                    styles.typeChipText,
                    zoneType === 'END' && styles.typeChipTextActive,
                  ]}>
                  END (Drop-off)
                </Text>
              </Pressable>
            </View>

            <Text style={styles.fieldLabel}>Radius: {radiusMeters} m (100m – 500m)</Text>
            <View style={styles.radiusRow}>
              <Pressable
                style={styles.stepBtn}
                onPress={() => setRadiusMeters((r) => Math.max(100, r - 25))}>
                <Text style={styles.stepBtnText}>-25m</Text>
              </Pressable>
              {RADIUS_PRESETS.map((preset) => (
                <Pressable
                  key={preset}
                  style={[styles.presetBtn, radiusMeters === preset && styles.presetBtnActive]}
                  onPress={() => setRadiusMeters(preset)}>
                  <Text
                    style={[
                      styles.presetText,
                      radiusMeters === preset && styles.presetTextActive,
                    ]}>
                    {preset}
                  </Text>
                </Pressable>
              ))}
              <Pressable
                style={styles.stepBtn}
                onPress={() => setRadiusMeters((r) => Math.min(500, r + 25))}>
                <Text style={styles.stepBtnText}>+25m</Text>
              </Pressable>
            </View>

            <View style={styles.saveRow}>
              <TextInput
                style={styles.nameInput}
                value={name}
                onChangeText={setName}
                placeholder="Geofence name (e.g. Borewell Point 3)"
                placeholderTextColor="#94A3B8"
              />
              <Pressable
                style={[
                  styles.saveBtn,
                  (!pickedCoord || !name.trim() || createMutation.isPending) &&
                    styles.saveBtnDisabled,
                ]}
                disabled={!pickedCoord || !name.trim() || createMutation.isPending}
                onPress={() => createMutation.mutate()}>
                <Text style={styles.saveBtnText}>
                  {createMutation.isPending ? 'Saving...' : 'Save'}
                </Text>
              </Pressable>
            </View>
          </ScrollView>
        </View>
      ) : (
        <FlatList
          data={geofences}
          keyExtractor={(item) => String(item.id)}
          contentContainerStyle={styles.listContent}
          onRefresh={() => void refetch()}
          refreshing={false}
          renderItem={({ item }) => (
            <View style={styles.listCard}>
              <View style={{ flex: 1 }}>
                <View style={styles.listHeader}>
                  <Text style={styles.listTitle}>{item.name}</Text>
                  <View
                    style={[
                      styles.zonePill,
                      {
                        backgroundColor:
                          item.zone_type === 'START' ? '#DBEAFE' : '#DCFCE7',
                      },
                    ]}>
                    <Text
                      style={{
                        color: item.zone_type === 'START' ? '#1D4ED8' : '#15803D',
                        fontSize: 11,
                        fontWeight: '800',
                      }}>
                      {item.zone_type}
                    </Text>
                  </View>
                </View>
                <Text style={styles.listMeta}>
                  Radius: {Math.round(item.radius_meters)}m | {item.center_lat.toFixed(4)},{' '}
                  {item.center_lon.toFixed(4)}
                </Text>
              </View>
              <Pressable style={styles.deleteBtn} onPress={() => confirmDelete(item)}>
                <Text style={styles.deleteBtnText}>Delete</Text>
              </Pressable>
            </View>
          )}
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#F8FAFC' },
  modeSwitch: {
    flexDirection: 'row',
    padding: 8,
    gap: 8,
    backgroundColor: '#FFFFFF',
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
  },
  modeBtn: {
    flex: 1,
    paddingVertical: 8,
    borderRadius: 8,
    alignItems: 'center',
    backgroundColor: '#F1F5F9',
  },
  modeBtnActive: { backgroundColor: '#0F4C81' },
  modeBtnText: { fontSize: 13, fontWeight: '700', color: '#475569' },
  modeBtnTextActive: { color: '#FFFFFF' },
  mapWrap: { flex: 1 },
  map: { flex: 1 },
  creatorPanel: {
    maxHeight: 255,
    backgroundColor: '#FFFFFF',
    borderTopWidth: 1,
    borderTopColor: '#CBD5E1',
    padding: 12,
  },
  creatorRow: { flexDirection: 'row', marginBottom: 6 },
  gpsBtn: {
    flex: 1,
    backgroundColor: '#0F4C81',
    paddingVertical: 10,
    borderRadius: 8,
    alignItems: 'center',
  },
  gpsBtnText: { color: '#FFFFFF', fontWeight: '700', fontSize: 13 },
  coordHint: { fontSize: 11, color: '#475569', marginBottom: 8, textAlign: 'center' },
  zoneTypeRow: { flexDirection: 'row', gap: 8, marginBottom: 8 },
  typeChip: {
    flex: 1,
    paddingVertical: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#CBD5E1',
    alignItems: 'center',
  },
  typeStartActive: { backgroundColor: '#2563EB', borderColor: '#2563EB' },
  typeEndActive: { backgroundColor: '#16A34A', borderColor: '#16A34A' },
  typeChipText: { fontSize: 12, fontWeight: '700', color: '#334155' },
  typeChipTextActive: { color: '#FFFFFF' },
  fieldLabel: { fontSize: 12, fontWeight: '700', color: '#334155', marginBottom: 6 },
  radiusRow: { flexDirection: 'row', gap: 4, marginBottom: 10 },
  stepBtn: {
    backgroundColor: '#E2E8F0',
    paddingHorizontal: 8,
    paddingVertical: 6,
    borderRadius: 6,
  },
  stepBtnText: { fontSize: 11, fontWeight: '700', color: '#0F172A' },
  presetBtn: {
    flex: 1,
    backgroundColor: '#F1F5F9',
    paddingVertical: 6,
    borderRadius: 6,
    alignItems: 'center',
  },
  presetBtnActive: { backgroundColor: '#0F4C81' },
  presetText: { fontSize: 11, fontWeight: '700', color: '#334155' },
  presetTextActive: { color: '#FFFFFF' },
  saveRow: { flexDirection: 'row', gap: 8, paddingBottom: 8 },
  nameInput: {
    flex: 1,
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 13,
    color: '#0F172A',
  },
  saveBtn: {
    backgroundColor: '#16A34A',
    borderRadius: 8,
    paddingHorizontal: 16,
    justifyContent: 'center',
  },
  saveBtnDisabled: { opacity: 0.45 },
  saveBtnText: { color: '#FFFFFF', fontWeight: '700', fontSize: 13 },
  listContent: { padding: 12, gap: 10 },
  listCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 12,
    padding: 14,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  listHeader: { flexDirection: 'row', alignItems: 'center', gap: 8, marginBottom: 4 },
  listTitle: { fontSize: 15, fontWeight: '700', color: '#0F172A' },
  zonePill: { paddingHorizontal: 8, paddingVertical: 2, borderRadius: 999 },
  listMeta: { fontSize: 12, color: '#64748B' },
  deleteBtn: {
    backgroundColor: '#FEE2E2',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
  },
  deleteBtnText: { color: '#B91C1C', fontWeight: '700', fontSize: 12 },
});
