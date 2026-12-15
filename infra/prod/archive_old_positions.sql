-- Archive / compress raw Traccar GPS telemetry older than 90 days.
-- Run ONLY after daily/monthly reports and off-server pg_dump backups are verified.

-- 1. Preview chunks older than 90 days before taking action
SELECT chunk_schema, chunk_name, range_start, range_end, is_compressed
FROM timescaledb_information.chunks
WHERE hypertable_schema = 'public'
  AND hypertable_name = 'tc_positions'
  AND range_end < (NOW() AT TIME ZONE 'UTC') - INTERVAL '90 days'
ORDER BY range_start ASC;

-- 2. Option A (Recommended): Enable TimescaleDB compression on chunks older than 90 days
--    Retains raw GPS track history at ~90% disk savings without breaking replays.
ALTER TABLE public.tc_positions SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'deviceid',
    timescaledb.compress_orderby = 'fixtime DESC, id DESC'
);

SELECT compress_chunk(chunk_schema || '.' || chunk_name, if_not_compressed => true)
FROM timescaledb_information.chunks
WHERE hypertable_schema = 'public'
  AND hypertable_name = 'tc_positions'
  AND is_compressed = false
  AND range_end < (NOW() AT TIME ZONE 'UTC') - INTERVAL '90 days';

-- 3. Option B (Hard Retention Purge — Uncomment ONLY if policy requires deleting raw pings > 180 days)
-- SELECT drop_chunks('public.tc_positions', older_than => INTERVAL '180 days');
