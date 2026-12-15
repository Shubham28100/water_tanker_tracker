import { FlashList } from '@shopify/flash-list';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import React, { useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';

import { apiClient, type VehicleItem } from '@/src/api/client';
import { OfflineBanner } from '@/src/components/OfflineBanner';
import { getTodayIstDateString } from '@/src/utils/reports';

export default function FleetScreen() {
  const queryClient = useQueryClient();

  const [searchText, setSearchText] = useState('');
  const [selectedVehicle, setSelectedVehicle] = useState<VehicleItem | null>(null);
  const [startGfId, setStartGfId] = useState<number | null>(null);
  const [endGfId, setEndGfId] = useState<number | null>(null);
  const [expectedTrips, setExpectedTrips] = useState('3');
  const [effectiveFrom, setEffectiveFrom] = useState(getTodayIstDateString);

  const { data: vehiclesResp, isLoading, isError, refetch, isRefetching } = useQuery({
    queryKey: ['vehicles-all'],
    queryFn: () => apiClient.listVehicles({ page: 1, pageSize: 500 }),
  });

  const { data: geofences = [] } = useQuery({
    queryKey: ['geofences'],
    queryFn: () => apiClient.listGeofences(true),
  });

  const { data: history = [] } = useQuery({
    queryKey: ['route-assignments', selectedVehicle?.id],
    queryFn: () => apiClient.listRouteAssignments(selectedVehicle!.id),
    enabled: selectedVehicle !== null,
  });

  const startGeofences = useMemo(
    () => geofences.filter((g) => g.zone_type === 'START'),
    [geofences],
  );
  const endGeofences = useMemo(
    () => geofences.filter((g) => g.zone_type === 'END'),
    [geofences],
  );

  const filteredVehicles = useMemo(() => {
    const q = searchText.trim().toUpperCase();
    const list = vehiclesResp?.items ?? [];
    if (!q) return list;
    return list.filter(
      (v) =>
        v.vehicle_number.toUpperCase().includes(q) || v.imei.toUpperCase().includes(q),
    );
  }, [vehiclesResp, searchText]);

  const reassignMutation = useMutation({
    mutationFn: () => {
      if (!selectedVehicle || !startGfId || !endGfId) {
        throw new Error('Select start and end geofences.');
      }
      const trips = Number.parseInt(expectedTrips, 10);
      if (!Number.isFinite(trips) || trips <= 0) {
        throw new Error('Expected trips per day must be > 0.');
      }
      return apiClient.createRouteAssignment({
        vehicle_id: selectedVehicle.id,
        start_geofence_id: startGfId,
        end_geofence_id: endGfId,
        expected_trips_per_day: trips,
        effective_from: effectiveFrom.trim(),
      });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['vehicles-all'] });
      void queryClient.invalidateQueries({ queryKey: ['route-assignments'] });
      void queryClient.invalidateQueries({ queryKey: ['reports'] });
      void queryClient.invalidateQueries({ queryKey: ['live-positions'] });
      Alert.alert('Route Reassigned', 'New effective route assignment saved.');
    },
    onError: (err) => {
      Alert.alert('Error', err instanceof Error ? err.message : 'Reassignment failed');
    },
  });

  const openReassignModal = (vehicle: VehicleItem) => {
    setSelectedVehicle(vehicle);
    const sMatch = startGeofences.find((g) => g.name === vehicle.start_location);
    const eMatch = endGeofences.find((g) => g.name === vehicle.end_location);
    setStartGfId(sMatch?.id ?? startGeofences[0]?.id ?? null);
    setEndGfId(eMatch?.id ?? endGeofences[0]?.id ?? null);
    setExpectedTrips(String(vehicle.expected_trips_per_day ?? 3));
    setEffectiveFrom(getTodayIstDateString());
  };

  return (
    <View style={styles.container}>
      <OfflineBanner visible={isError} onRetry={() => void refetch()} />

      <View style={styles.searchBar}>
        <TextInput
          style={styles.searchInput}
          value={searchText}
          onChangeText={setSearchText}
          placeholder="Search 500+ tankers by number or IMEI..."
          placeholderTextColor="#94A3B8"
          autoCapitalize="characters"
        />
        <Text style={styles.countText}>
          {filteredVehicles.length} / {vehiclesResp?.total ?? 0}
        </Text>
      </View>

      {isLoading ? (
        <ActivityIndicator size="large" color="#0F4C81" style={{ marginTop: 32 }} />
      ) : (
        <FlashList
          data={filteredVehicles}
          refreshing={isRefetching}
          onRefresh={() => void refetch()}
          keyExtractor={(item) => String(item.id)}
          contentContainerStyle={{ padding: 12 }}
          renderItem={({ item }) => (
            <Pressable style={styles.card} onPress={() => openReassignModal(item)}>
              <View style={styles.cardTop}>
                <Text style={styles.vehicleNum}>{item.vehicle_number}</Text>
                <View
                  style={[
                    styles.statusPill,
                    { backgroundColor: item.active ? '#DCFCE7' : '#FEE2E2' },
                  ]}>
                  <Text
                    style={{
                      color: item.active ? '#166534' : '#991B1B',
                      fontSize: 11,
                      fontWeight: '800',
                    }}>
                    {item.active ? 'ACTIVE' : 'INACTIVE'}
                  </Text>
                </View>
              </View>
              <Text style={styles.meta}>
                IMEI: {item.imei} | Capacity: {item.capacity_liters} L
              </Text>
              <Text style={styles.routeText}>
                {item.start_location && item.end_location
                  ? `${item.start_location} -> ${item.end_location} (${item.expected_trips_per_day}/day)`
                  : 'Tap to assign route'}
              </Text>
            </Pressable>
          )}
        />
      )}

      {/* Reassign Route Modal + History */}
      <Modal visible={selectedVehicle !== null} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <View style={styles.cardTop}>
              <Text style={styles.modalTitle}>
                {selectedVehicle?.vehicle_number} — Reassign Route
              </Text>
              <Pressable onPress={() => setSelectedVehicle(null)}>
                <Text style={{ color: '#0F4C81', fontWeight: '700' }}>Close</Text>
              </Pressable>
            </View>

            <ScrollView style={{ maxHeight: 460 }}>
              <Text style={styles.label}>Start Fill Station</Text>
              <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.hScroll}>
                {startGeofences.map((g) => (
                  <Pressable
                    key={g.id}
                    style={[styles.chip, startGfId === g.id && styles.chipActive]}
                    onPress={() => setStartGfId(g.id)}>
                    <Text style={[styles.chipText, startGfId === g.id && styles.chipTextActive]}>
                      {g.name}
                    </Text>
                  </Pressable>
                ))}
              </ScrollView>

              <Text style={styles.label}>End Drop-off</Text>
              <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.hScroll}>
                {endGeofences.map((g) => (
                  <Pressable
                    key={g.id}
                    style={[styles.chip, endGfId === g.id && styles.chipActive]}
                    onPress={() => setEndGfId(g.id)}>
                    <Text style={[styles.chipText, endGfId === g.id && styles.chipTextActive]}>
                      {g.name}
                    </Text>
                  </Pressable>
                ))}
              </ScrollView>

              <View style={styles.twoCol}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.label}>Expected Trips/Day</Text>
                  <TextInput
                    style={styles.input}
                    value={expectedTrips}
                    onChangeText={setExpectedTrips}
                    keyboardType="number-pad"
                  />
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={styles.label}>Effective From (IST)</Text>
                  <TextInput
                    style={styles.input}
                    value={effectiveFrom}
                    onChangeText={setEffectiveFrom}
                    placeholder="YYYY-MM-DD"
                  />
                </View>
              </View>

              <Pressable
                style={styles.saveBtn}
                disabled={reassignMutation.isPending}
                onPress={() => reassignMutation.mutate()}>
                <Text style={styles.saveBtnText}>
                  {reassignMutation.isPending ? 'Saving...' : 'Save Route Assignment'}
                </Text>
              </Pressable>

              <Text style={[styles.label, { marginTop: 16 }]}>Assignment History</Text>
              {history.map((h) => (
                <View key={h.id} style={styles.historyRow}>
                  <Text style={styles.historyTitle}>
                    {h.start_location} {'->'} {h.end_location} ({h.expected_trips_per_day}/day)
                  </Text>
                  <Text style={styles.historyDates}>
                    {h.effective_from} to {h.effective_to ?? 'Present'}
                  </Text>
                </View>
              ))}
            </ScrollView>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#F8FAFC' },
  searchBar: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 10,
    backgroundColor: '#FFFFFF',
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
    gap: 10,
  },
  searchInput: {
    flex: 1,
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 14,
    color: '#0F172A',
  },
  countText: { fontSize: 12, fontWeight: '700', color: '#475569' },
  card: {
    backgroundColor: '#FFFFFF',
    borderRadius: 12,
    padding: 12,
    marginBottom: 8,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  cardTop: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 4,
  },
  vehicleNum: { fontSize: 15, fontWeight: '800', color: '#0F172A' },
  statusPill: { paddingHorizontal: 8, paddingVertical: 2, borderRadius: 999 },
  meta: { fontSize: 12, color: '#64748B', marginBottom: 4 },
  routeText: { fontSize: 12, fontWeight: '600', color: '#0F4C81' },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(15, 23, 42, 0.5)',
    justifyContent: 'center',
    padding: 16,
  },
  modalCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 16,
    padding: 16,
  },
  modalTitle: { fontSize: 16, fontWeight: '800', color: '#0F172A', flex: 1 },
  label: { fontSize: 12, fontWeight: '700', color: '#334155', marginTop: 8, marginBottom: 4 },
  hScroll: { maxHeight: 38 },
  chip: {
    backgroundColor: '#F1F5F9',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    marginRight: 6,
  },
  chipActive: { backgroundColor: '#0F4C81' },
  chipText: { fontSize: 12, fontWeight: '700', color: '#334155' },
  chipTextActive: { color: '#FFFFFF' },
  twoCol: { flexDirection: 'row', gap: 10, marginTop: 4 },
  input: {
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 14,
    color: '#0F172A',
  },
  saveBtn: {
    backgroundColor: '#0F4C81',
    borderRadius: 10,
    paddingVertical: 12,
    alignItems: 'center',
    marginTop: 12,
  },
  saveBtnText: { color: '#FFFFFF', fontWeight: '700', fontSize: 14 },
  historyRow: {
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
    paddingVertical: 8,
  },
  historyTitle: { fontSize: 12, fontWeight: '700', color: '#0F172A' },
  historyDates: { fontSize: 11, color: '#64748B', marginTop: 2 },
});
