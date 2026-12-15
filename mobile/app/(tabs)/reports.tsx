import { FlashList } from '@shopify/flash-list';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { File, Paths } from 'expo-file-system';
import { fetch as expoFetch } from 'expo/fetch';
import * as Sharing from 'expo-sharing';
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

import {
  apiClient,
  type PeriodType,
  type ReportRow,
} from '@/src/api/client';
import { OfflineBanner } from '@/src/components/OfflineBanner';
import {
  filterReportRows,
  formatReportRowDisplay,
  getTodayIstDateString,
  shiftDateString,
} from '@/src/utils/reports';

const PERIOD_OPTIONS: { key: PeriodType; label: string }[] = [
  { key: 'daily', label: 'Daily' },
  { key: 'weekly', label: 'Weekly' },
  { key: 'monthly', label: 'Monthly' },
];

export default function ReportsScreen() {
  const queryClient = useQueryClient();

  const [periodType, setPeriodType] = useState<PeriodType>('daily');
  const [anchorDate, setAnchorDate] = useState<string>(getTodayIstDateString);
  const [searchText, setSearchText] = useState('');
  const [shortfallsOnly, setShortfallsOnly] = useState(false);
  const [exporting, setExporting] = useState<'xlsx' | 'pdf' | null>(null);

  // Manual Override modal + audit drawer state
  const [overrideModalVisible, setOverrideModalVisible] = useState(false);
  const [auditDrawerVisible, setAuditDrawerVisible] = useState(false);
  const [ovVehicleId, setOvVehicleId] = useState<number | null>(null);
  const [ovStartGfId, setOvStartGfId] = useState<number | null>(null);
  const [ovEndGfId, setOvEndGfId] = useState<number | null>(null);
  const [ovTripsDelta, setOvTripsDelta] = useState('1');
  const [ovDistanceKm, setOvDistanceKm] = useState('12.0');
  const [ovReason, setOvReason] = useState('');

  const { data: summary, isLoading, isError, refetch, isRefetching } = useQuery({
    queryKey: ['reports', periodType, anchorDate],
    queryFn: () =>
      apiClient.getReportSummary({
        period_type: periodType,
        start_date: anchorDate,
      }),
  });

  const { data: vehiclesData } = useQuery({
    queryKey: ['vehicles-all'],
    queryFn: () => apiClient.listVehicles({ page: 1, pageSize: 500, activeOnly: true }),
  });

  const { data: geofences = [] } = useQuery({
    queryKey: ['geofences'],
    queryFn: () => apiClient.listGeofences(true),
  });

  const { data: overrideHistory = [], refetch: refetchOverrides } = useQuery({
    queryKey: ['overrides'],
    queryFn: () => apiClient.listOverrides(),
    enabled: auditDrawerVisible,
  });

  const startGeofences = useMemo(
    () => geofences.filter((g) => g.zone_type === 'START'),
    [geofences],
  );
  const endGeofences = useMemo(
    () => geofences.filter((g) => g.zone_type === 'END'),
    [geofences],
  );

  const filteredRows = useMemo(
    () => filterReportRows(summary?.rows ?? [], shortfallsOnly, searchText),
    [summary, shortfallsOnly, searchText],
  );

  const overrideMutation = useMutation({
    mutationFn: () => {
      if (!ovVehicleId || !ovStartGfId || !ovEndGfId) {
        throw new Error('Select vehicle, start station, and end drop-off.');
      }
      const delta = Number.parseInt(ovTripsDelta, 10);
      const dist = Number.parseFloat(ovDistanceKm || '0');
      if (!Number.isFinite(delta) || delta < 1) {
        throw new Error('Trips delta must be at least 1.');
      }
      if (ovReason.trim().length < 3) {
        throw new Error('Enter a reason (at least 3 characters).');
      }
      return apiClient.createOverride({
        vehicle_id: ovVehicleId,
        trip_date: anchorDate,
        start_geofence_id: ovStartGfId,
        end_geofence_id: ovEndGfId,
        trips_delta: delta,
        distance_km: Number.isFinite(dist) && dist >= 0 ? dist : 0,
        reason: ovReason.trim(),
      });
    },
    onSuccess: () => {
      setOverrideModalVisible(false);
      setOvReason('');
      void queryClient.invalidateQueries({ queryKey: ['reports'] });
      void queryClient.invalidateQueries({ queryKey: ['overrides'] });
      void queryClient.invalidateQueries({ queryKey: ['live-positions'] });
      Alert.alert('Override Recorded', 'Manual trip entry added to audit log.');
    },
    onError: (err) => {
      Alert.alert('Error', err instanceof Error ? err.message : 'Failed to save override');
    },
  });

  const handleExport = async (format: 'xlsx' | 'pdf') => {
    setExporting(format);
    try {
      let token = await apiClient.getValidAccessToken();
      const url = apiClient.buildExportUrl(format, {
        period_type: periodType,
        start_date: anchorDate,
        vehicle_number: searchText.trim() || undefined,
        only_underperforming: shortfallsOnly || undefined,
      });

      let resp = await expoFetch(url, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (resp.status === 401) {
        token = await apiClient.refreshAccessToken();
        resp = await expoFetch(url, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
      }
      if (!resp.ok) {
        throw new Error(`Export failed with HTTP ${resp.status}`);
      }

      const bytes = new Uint8Array(await resp.arrayBuffer());
      const filename = `tanker_report_${periodType}_${anchorDate}.${format}`;
      const cacheFile = new File(Paths.cache, filename);
      cacheFile.create({ overwrite: true });
      cacheFile.write(bytes);

      const canShare = await Sharing.isAvailableAsync();
      if (!canShare) {
        Alert.alert('Saved', `Report saved to ${cacheFile.uri}`);
        return;
      }
      await Sharing.shareAsync(cacheFile.uri, {
        mimeType:
          format === 'xlsx'
            ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            : 'application/pdf',
        dialogTitle: `Share ${format.toUpperCase()} Report`,
      });
    } catch (err) {
      Alert.alert('Export Error', err instanceof Error ? err.message : 'Unable to export');
    } finally {
      setExporting(null);
    }
  };

  const openOverrideForRow = (row?: ReportRow) => {
    if (row) {
      setOvVehicleId(row.vehicle_id);
      const sMatch = startGeofences.find((g) => g.name === row.start_location);
      const eMatch = endGeofences.find((g) => g.name === row.end_location);
      setOvStartGfId(sMatch?.id ?? startGeofences[0]?.id ?? null);
      setOvEndGfId(eMatch?.id ?? endGeofences[0]?.id ?? null);
    } else {
      setOvVehicleId(vehiclesData?.items?.[0]?.id ?? null);
      setOvStartGfId(startGeofences[0]?.id ?? null);
      setOvEndGfId(endGeofences[0]?.id ?? null);
    }
    setOvTripsDelta('1');
    setOvDistanceKm('12.0');
    setOvReason('');
    setOverrideModalVisible(true);
  };

  return (
    <View style={styles.container}>
      <OfflineBanner visible={isError} onRetry={() => void refetch()} />

      <View style={styles.controlsCard}>
        {/* Period toggle */}
        <View style={styles.periodRow}>
          {PERIOD_OPTIONS.map((opt) => (
            <Pressable
              key={opt.key}
              style={[styles.periodBtn, periodType === opt.key && styles.periodBtnActive]}
              onPress={() => setPeriodType(opt.key)}>
              <Text
                style={[
                  styles.periodBtnText,
                  periodType === opt.key && styles.periodBtnTextActive,
                ]}>
                {opt.label}
              </Text>
            </Pressable>
          ))}
        </View>

        {/* Date stepper */}
        <View style={styles.stepperRow}>
          <Pressable
            style={styles.stepArrow}
            onPress={() => setAnchorDate((d) => shiftDateString(d, periodType, -1))}>
            <Text style={styles.stepArrowText}>Prev</Text>
          </Pressable>
          <Text style={styles.dateRangeText}>
            {summary ? `${summary.start_date} -> ${summary.end_date}` : anchorDate}
          </Text>
          <Pressable
            style={styles.stepArrow}
            onPress={() => setAnchorDate((d) => shiftDateString(d, periodType, 1))}>
            <Text style={styles.stepArrowText}>Next</Text>
          </Pressable>
        </View>

        {/* Search + Shortfalls filter */}
        <View style={styles.filterRow}>
          <TextInput
            style={styles.searchInput}
            value={searchText}
            onChangeText={setSearchText}
            placeholder="Filter vehicle or route..."
            placeholderTextColor="#94A3B8"
          />
          <Pressable
            style={[styles.chipBtn, shortfallsOnly && styles.chipBtnActive]}
            onPress={() => setShortfallsOnly((v) => !v)}>
            <Text style={[styles.chipText, shortfallsOnly && styles.chipTextActive]}>
              Shortfalls Only
            </Text>
          </Pressable>
        </View>

        {/* KPI Strip */}
        <View style={styles.kpiRow}>
          <View style={styles.kpiCard}>
            <Text style={styles.kpiLabel}>Expected</Text>
            <Text style={styles.kpiVal}>{summary?.total_trips_expected ?? 0}</Text>
          </View>
          <View style={styles.kpiCard}>
            <Text style={styles.kpiLabel}>Completed</Text>
            <Text style={styles.kpiVal}>{summary?.total_trips_completed ?? 0}</Text>
          </View>
          <View style={styles.kpiCard}>
            <Text style={styles.kpiLabel}>Done %</Text>
            <Text style={styles.kpiVal}>{summary?.overall_completion_pct ?? 0}%</Text>
          </View>
          <View style={styles.kpiCard}>
            <Text style={styles.kpiLabel}>Distance</Text>
            <Text style={styles.kpiVal}>{summary?.total_distance_km.toFixed(1) ?? '0.0'} km</Text>
          </View>
        </View>

        {/* Action buttons: Export Excel, Export PDF, Override, Audit */}
        <View style={styles.actionRow}>
          <Pressable
            style={[styles.exportBtn, { backgroundColor: '#15803D' }]}
            disabled={exporting !== null}
            onPress={() => void handleExport('xlsx')}>
            <Text style={styles.exportBtnText}>
              {exporting === 'xlsx' ? 'Exporting...' : 'Export Excel'}
            </Text>
          </Pressable>
          <Pressable
            style={[styles.exportBtn, { backgroundColor: '#B91C1C' }]}
            disabled={exporting !== null}
            onPress={() => void handleExport('pdf')}>
            <Text style={styles.exportBtnText}>
              {exporting === 'pdf' ? 'Exporting...' : 'Export PDF'}
            </Text>
          </Pressable>
          <Pressable
            style={[styles.exportBtn, { backgroundColor: '#0F4C81' }]}
            onPress={() => openOverrideForRow()}>
            <Text style={styles.exportBtnText}>+ Override</Text>
          </Pressable>
          <Pressable
            style={[styles.exportBtn, { backgroundColor: '#475569' }]}
            onPress={() => {
              setAuditDrawerVisible(true);
              void refetchOverrides();
            }}>
            <Text style={styles.exportBtnText}>Audit</Text>
          </Pressable>
        </View>
      </View>

      {isLoading ? (
        <ActivityIndicator size="large" color="#0F4C81" style={{ marginTop: 32 }} />
      ) : (
        <FlashList
          data={filteredRows}
          refreshing={isRefetching}
          onRefresh={() => void refetch()}
          keyExtractor={(item, idx) =>
            `${item.vehicle_id}-${item.start_location}-${item.end_location}-${idx}`
          }
          contentContainerStyle={{ padding: 12 }}
          ListEmptyComponent={
            <Text style={styles.emptyText}>No report rows match the current filter.</Text>
          }
          renderItem={({ item }) => {
            const view = formatReportRowDisplay(item);
            return (
              <Pressable
                style={[styles.rowCard, view.isShortfall && styles.rowCardShortfall]}
                onPress={() => openOverrideForRow(item)}>
                <View style={styles.rowHeader}>
                  <Text style={styles.rowVehicle}>{view.vehicleNumber}</Text>
                  <View style={styles.badgesRow}>
                    {view.overrideBadge && (
                      <View style={styles.overrideBadge}>
                        <Text style={styles.overrideBadgeText}>{view.overrideBadge}</Text>
                      </View>
                    )}
                    <Text
                      style={[
                        styles.rowTrips,
                        { color: view.isShortfall ? '#B91C1C' : '#15803D' },
                      ]}>
                      {view.tripsLabel}
                    </Text>
                  </View>
                </View>
                <View style={styles.rowFooter}>
                  <Text style={styles.rowRoute} numberOfLines={1}>
                    {view.routeLabel}
                  </Text>
                  <Text style={styles.rowDist}>{view.distanceLabel}</Text>
                </View>
              </Pressable>
            );
          }}
        />
      )}

      {/* Manual Override Modal */}
      <Modal visible={overrideModalVisible} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <ScrollView contentContainerStyle={styles.modalCard}>
            <Text style={styles.modalTitle}>Manual Trip Override</Text>

            <Text style={styles.modalLabel}>Vehicle</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.pickerScroll}>
              {(vehiclesData?.items ?? []).slice(0, 30).map((v) => (
                <Pressable
                  key={v.id}
                  style={[styles.pickerChip, ovVehicleId === v.id && styles.pickerChipActive]}
                  onPress={() => setOvVehicleId(v.id)}>
                  <Text
                    style={[
                      styles.pickerChipText,
                      ovVehicleId === v.id && styles.pickerChipTextActive,
                    ]}>
                    {v.vehicle_number}
                  </Text>
                </Pressable>
              ))}
            </ScrollView>

            <Text style={styles.modalLabel}>Start Fill Station</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.pickerScroll}>
              {startGeofences.map((g) => (
                <Pressable
                  key={g.id}
                  style={[styles.pickerChip, ovStartGfId === g.id && styles.pickerChipActive]}
                  onPress={() => setOvStartGfId(g.id)}>
                  <Text
                    style={[
                      styles.pickerChipText,
                      ovStartGfId === g.id && styles.pickerChipTextActive,
                    ]}>
                    {g.name}
                  </Text>
                </Pressable>
              ))}
            </ScrollView>

            <Text style={styles.modalLabel}>End Drop-off</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.pickerScroll}>
              {endGeofences.map((g) => (
                <Pressable
                  key={g.id}
                  style={[styles.pickerChip, ovEndGfId === g.id && styles.pickerChipActive]}
                  onPress={() => setOvEndGfId(g.id)}>
                  <Text
                    style={[
                      styles.pickerChipText,
                      ovEndGfId === g.id && styles.pickerChipTextActive,
                    ]}>
                    {g.name}
                  </Text>
                </Pressable>
              ))}
            </ScrollView>

            <View style={styles.twoCol}>
              <View style={{ flex: 1 }}>
                <Text style={styles.modalLabel}>Trips to Add</Text>
                <TextInput
                  style={styles.modalInput}
                  value={ovTripsDelta}
                  onChangeText={setOvTripsDelta}
                  keyboardType="number-pad"
                />
              </View>
              <View style={{ flex: 1 }}>
                <Text style={styles.modalLabel}>Distance (km)</Text>
                <TextInput
                  style={styles.modalInput}
                  value={ovDistanceKm}
                  onChangeText={setOvDistanceKm}
                  keyboardType="decimal-pad"
                />
              </View>
            </View>

            <Text style={styles.modalLabel}>Reason (Audit Log)</Text>
            <TextInput
              style={styles.modalInput}
              value={ovReason}
              onChangeText={setOvReason}
              placeholder="e.g. Tracker power disconnected during fill"
            />

            <View style={styles.modalBtns}>
              <Pressable
                style={styles.cancelBtn}
                onPress={() => setOverrideModalVisible(false)}>
                <Text style={styles.cancelBtnText}>Cancel</Text>
              </Pressable>
              <Pressable
                style={styles.submitBtn}
                disabled={overrideMutation.isPending}
                onPress={() => overrideMutation.mutate()}>
                <Text style={styles.submitBtnText}>
                  {overrideMutation.isPending ? 'Saving...' : 'Save Override'}
                </Text>
              </Pressable>
            </View>
          </ScrollView>
        </View>
      </Modal>

      {/* Audit History Modal */}
      <Modal visible={auditDrawerVisible} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <View style={[styles.modalCard, { maxHeight: '80%' }]}>
            <View style={styles.rowHeader}>
              <Text style={styles.modalTitle}>Override Audit History</Text>
              <Pressable onPress={() => setAuditDrawerVisible(false)}>
                <Text style={{ color: '#0F4C81', fontWeight: '700' }}>Close</Text>
              </Pressable>
            </View>
            <ScrollView>
              {overrideHistory.length === 0 ? (
                <Text style={styles.emptyText}>No manual overrides recorded.</Text>
              ) : (
                overrideHistory.map((ov) => (
                  <View key={ov.id} style={styles.auditItem}>
                    <Text style={styles.auditTitle}>
                      {ov.vehicle_number} (+{ov.trips_delta} trips, {ov.distance_km} km)
                    </Text>
                    <Text style={styles.auditMeta}>
                      {ov.trip_date} | {ov.start_location} {'->'} {ov.end_location}
                    </Text>
                    <Text style={styles.auditReason}>
                      By {ov.operator_name}: {ov.reason}
                    </Text>
                  </View>
                ))
              )}
            </ScrollView>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#F8FAFC' },
  controlsCard: {
    backgroundColor: '#FFFFFF',
    padding: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
    gap: 8,
  },
  periodRow: { flexDirection: 'row', gap: 8 },
  periodBtn: {
    flex: 1,
    paddingVertical: 7,
    borderRadius: 8,
    backgroundColor: '#F1F5F9',
    alignItems: 'center',
  },
  periodBtnActive: { backgroundColor: '#0F4C81' },
  periodBtnText: { fontSize: 13, fontWeight: '700', color: '#475569' },
  periodBtnTextActive: { color: '#FFFFFF' },
  stepperRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  stepArrow: {
    backgroundColor: '#E2E8F0',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
  },
  stepArrowText: { fontSize: 12, fontWeight: '700', color: '#0F172A' },
  dateRangeText: { fontSize: 13, fontWeight: '700', color: '#0F172A' },
  filterRow: { flexDirection: 'row', gap: 8 },
  searchInput: {
    flex: 1,
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 7,
    fontSize: 13,
    color: '#0F172A',
  },
  chipBtn: {
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    justifyContent: 'center',
  },
  chipBtnActive: { backgroundColor: '#FEF3C7', borderColor: '#D97706' },
  chipText: { fontSize: 12, fontWeight: '700', color: '#475569' },
  chipTextActive: { color: '#92400E' },
  kpiRow: { flexDirection: 'row', gap: 6 },
  kpiCard: {
    flex: 1,
    backgroundColor: '#F1F5F9',
    borderRadius: 8,
    padding: 8,
  },
  kpiLabel: { fontSize: 10, color: '#64748B', fontWeight: '600' },
  kpiVal: { fontSize: 13, fontWeight: '800', color: '#0F172A', marginTop: 2 },
  actionRow: { flexDirection: 'row', gap: 6 },
  exportBtn: {
    flex: 1,
    paddingVertical: 8,
    borderRadius: 8,
    alignItems: 'center',
  },
  exportBtnText: { color: '#FFFFFF', fontSize: 11, fontWeight: '700' },
  emptyText: { textAlign: 'center', color: '#64748B', marginTop: 24, fontSize: 13 },
  rowCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 12,
    padding: 12,
    marginBottom: 8,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  rowCardShortfall: {
    backgroundColor: '#FFFBEB',
    borderColor: '#F59E0B',
  },
  rowHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 4,
  },
  rowVehicle: { fontSize: 15, fontWeight: '800', color: '#0F172A' },
  badgesRow: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  overrideBadge: {
    backgroundColor: '#DBEAFE',
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  overrideBadgeText: { fontSize: 10, fontWeight: '800', color: '#1D4ED8' },
  rowTrips: { fontSize: 13, fontWeight: '800' },
  rowFooter: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    gap: 8,
  },
  rowRoute: { fontSize: 12, color: '#475569', flex: 1 },
  rowDist: { fontSize: 12, fontWeight: '700', color: '#334155' },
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
    gap: 8,
  },
  modalTitle: { fontSize: 17, fontWeight: '800', color: '#0F172A', marginBottom: 4 },
  modalLabel: { fontSize: 12, fontWeight: '700', color: '#334155', marginTop: 4 },
  pickerScroll: { maxHeight: 40 },
  pickerChip: {
    backgroundColor: '#F1F5F9',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    marginRight: 6,
  },
  pickerChipActive: { backgroundColor: '#0F4C81' },
  pickerChipText: { fontSize: 12, fontWeight: '700', color: '#334155' },
  pickerChipTextActive: { color: '#FFFFFF' },
  twoCol: { flexDirection: 'row', gap: 10 },
  modalInput: {
    borderWidth: 1,
    borderColor: '#CBD5E1',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 14,
    color: '#0F172A',
  },
  modalBtns: { flexDirection: 'row', gap: 10, marginTop: 10 },
  cancelBtn: {
    flex: 1,
    backgroundColor: '#E2E8F0',
    paddingVertical: 11,
    borderRadius: 8,
    alignItems: 'center',
  },
  cancelBtnText: { color: '#0F172A', fontWeight: '700' },
  submitBtn: {
    flex: 1,
    backgroundColor: '#0F4C81',
    paddingVertical: 11,
    borderRadius: 8,
    alignItems: 'center',
  },
  submitBtnText: { color: '#FFFFFF', fontWeight: '700' },
  auditItem: {
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
    paddingVertical: 10,
  },
  auditTitle: { fontSize: 13, fontWeight: '800', color: '#0F172A' },
  auditMeta: { fontSize: 11, color: '#64748B', marginTop: 2 },
  auditReason: { fontSize: 12, color: '#334155', marginTop: 3 },
});
