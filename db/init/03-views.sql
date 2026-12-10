-- Read-only views for the public read page. Runs after 02-roles.sh on first start.
-- Safe to re-run on an existing database (CREATE OR REPLACE + explicit grants):
--   docker compose exec -T db psql -U <POSTGRES_USER> <POSTGRES_DB> < db/init/03-views.sql
-- Note: CREATE OR REPLACE VIEW can only add columns at the end; to rename, reorder or
-- drop columns, DROP VIEW first.

-- One row per CV point, with the sample and measurement conditions it belongs to.
-- Inner joins: measurements without uploaded points do not appear.
CREATE OR REPLACE VIEW cv_data AS
SELECT s.sample_name,
       s.metal,
       s.ligand,
       m.experiment_date,
       m.scan_rate_mv_s,
       m.num_cycles,
       concat_ws(' ', m.electrolyte, m.electrolyte_concentration, m.electrolyte_conc_unit)
           AS electrolyte,
       m.ph,
       m.temperature_k,
       m.atmosphere,
       m.data_file_id,
       p.point_index,
       p.x,
       p.y,
       p.cycle_number,
       m.created_at
FROM cv_points    AS p
JOIN measurements AS m ON m.data_file_id = p.data_file_id
JOIN samples      AS s ON s.sample_id    = m.sample_id;

COMMENT ON VIEW cv_data IS
    'CV points with their sample and measurement conditions (one row per point)';
COMMENT ON COLUMN cv_data.electrolyte  IS 'Electrolyte, concentration and unit, e.g. "KCl 0.1 mol/L"';
COMMENT ON COLUMN cv_data.data_file_id IS 'Data file of the measurement';
COMMENT ON COLUMN cv_data.point_index  IS 'Acquisition order of the point within the file, starting at 0';
COMMENT ON COLUMN cv_data.x            IS 'Applied potential in V';
COMMENT ON COLUMN cv_data.y            IS 'Current in A';
COMMENT ON COLUMN cv_data.cycle_number IS 'Cycle number of CV measurement';
COMMENT ON COLUMN cv_data.created_at   IS 'Created at of the measurement';

-- Default privileges (02-roles.sh) already cover views created by the owner; the explicit
-- grants make this file correct when run as a migration by another role, too.
-- A join view is not updatable, so the writer only needs to read it.
GRANT SELECT ON cv_data TO app_reader, app_writer;
REVOKE INSERT, UPDATE ON cv_data FROM app_writer;
