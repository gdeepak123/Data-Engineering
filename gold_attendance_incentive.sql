/*
=============================================================================
Gold Layer: Student Attendance Incentive Eligibility
=============================================================================
Purpose   : Determines per-student, per-school-day incentive eligibility
            from the Silver-layer attendance events table.
Author    : Deepak
Layer     : Gold
Source    : silver.student_attendance_events
Target    : gold.student_attendance_incentive_eligibility

Grain     : One row per (student_id, school_id, attendance_date)
=============================================================================

Assumptions:
  1. Duplicate rows for the same student/date (e.g., student 1001 on 2024-09-03)
     are de-duplicated by taking the LATEST record per record_created_dts.
     Rationale: Late corrections are common in SIS systems; the most recent
     entry is assumed to be authoritative.

  2. 'P' (Present) is the only code that qualifies for the incentive.
     'T' (Tardy) does NOT qualify — tardiness reflects a partial attendance
     concern. If business requirements change, the CASE expression in
     is_incentive_eligible can be updated without changing the grain or CTE structure.

  3. attendance_code = NULL (e.g., student 1004 on 2024-09-05) is treated as
     UNKNOWN and results in is_incentive_eligible = NULL (not eligible by default).
     This is safer than assuming absent or present.

  4. Absence of a row for a student/date is NOT treated as absent or present.
     No synthetic rows are generated for missing dates. Downstream consumers
     (e.g., incentive reports) must account for gaps.

  5. school_id is included in the grain because a student may theoretically
     appear across schools (transfer edge cases). This preserves fidelity
     without collapsing potentially meaningful distinctions.

Known Limitation:
  - Business rules for "eligibility" are not formally defined. This model
    assumes Present-only eligibility, which may exclude valid edge cases
    such as excused absences, remote learning days, or partial-day codes.
    This definition should be validated with the business/policy team before
    production use.

Bronze / Silver / Gold Architecture Fit:
  - Bronze  : Raw ingest from source system (SIS/CSV), no transformation,
              append-only. Preserves every row including duplicates.
  - Silver  : Cleaned, typed, and lightly validated events table.
              Duplicates may still exist (as seen in sample data).
  - Gold    : Business-ready, de-duplicated, aggregated to the reporting grain.
              This view is the contract surface for dashboards, incentive engines,
              and downstream analytics.
=============================================================================
*/

-- ============================================================
-- CTE 1: De-duplicate Silver events
--         Take the latest record per (student_id, school_id, attendance_date)
-- ============================================================
WITH deduped AS (
    SELECT
        student_id,
        school_id,
        attendance_date,
        attendance_code,
        record_created_dts,
        ROW_NUMBER() OVER (
            PARTITION BY student_id, school_id, attendance_date
            ORDER BY record_created_dts DESC
        ) AS rn
    FROM silver.student_attendance_events
),

-- ============================================================
-- CTE 2: Keep only the canonical row per grain
-- ============================================================
canonical AS (
    SELECT
        student_id,
        school_id,
        attendance_date,
        attendance_code,
        record_created_dts AS canonical_record_dts
    FROM deduped
    WHERE rn = 1
),

-- ============================================================
-- CTE 3: Apply business rule — determine incentive eligibility
-- ============================================================
eligibility AS (
    SELECT
        student_id,
        school_id,
        attendance_date,
        attendance_code,
        canonical_record_dts,

        -- Eligibility logic: only 'P' qualifies.
        -- NULL attendance_code yields NULL (unknown / not eligible by default).
        CASE
            WHEN attendance_code = 'P' THEN 1
            WHEN attendance_code IS NULL THEN NULL   -- intentional: unknown state
            ELSE 0
        END AS is_incentive_eligible,

        -- Human-readable reason — useful for audit trails and debugging
        CASE
            WHEN attendance_code = 'P'    THEN 'Present'
            WHEN attendance_code = 'A'    THEN 'Absent - not eligible'
            WHEN attendance_code = 'T'    THEN 'Tardy - not eligible'
            WHEN attendance_code IS NULL  THEN 'Unknown attendance code'
            ELSE 'Unrecognized code: ' + attendance_code
        END AS eligibility_reason,

        -- Audit columns
        GETDATE()        AS gold_load_dts,
        'silver.student_attendance_events' AS source_table
    FROM canonical
)

-- ============================================================
-- Final Select: Gold layer output
-- ============================================================
SELECT
    student_id,
    school_id,
    attendance_date,
    attendance_code,
    is_incentive_eligible,
    eligibility_reason,
    canonical_record_dts,
    gold_load_dts,
    source_table
FROM eligibility
ORDER BY
    student_id,
    attendance_date;


/*
=============================================================================
Optional: Materialized as a view or table

  -- As a view (no storage cost, always fresh):
  CREATE OR REPLACE VIEW gold.student_attendance_incentive_eligibility AS
  <above query>

  -- As a physical table (for performance at scale):
  CREATE TABLE gold.student_attendance_incentive_eligibility AS
  SELECT * FROM (<above query>) t;

  -- Incremental load pattern (if scheduling daily runs):
  -- MERGE or INSERT WHERE attendance_date >= CAST(GETDATE()-1 AS DATE)
  -- after truncating the prior day's partition.
=============================================================================
*/
