# Written Response – Data Engineer Take-Home Exercise
**Author:** Deepak  
**Date:** May 2026

---

## Section 1 – SQL Explanation

### Grain of Output
One row per `(student_id, school_id, attendance_date)`.  
Each row represents the **canonical attendance status** for a student at a school on a given day, after de-duplication.

### Key Assumptions
- **Duplicate resolution:** When multiple records exist for the same student/school/date (as seen for student 1001 on 2024-09-03), the **latest `record_created_dts` is treated as authoritative**. This mirrors how SIS corrections typically work — the most recent write wins.
- **Eligibility definition:** Only `attendance_code = 'P'` (Present) qualifies for an incentive. `'T'` (Tardy) does not qualify. This is the most defensible default given undefined business rules.
- **NULL attendance_code:** Treated as `UNKNOWN` — `is_incentive_eligible` is set to `NULL`, not `0`. Setting it to `0` would silently mark a student as ineligible when we genuinely don't know their status. This is the safer choice.
- **Missing rows:** Absence of a row for a student/date is **not assumed to mean absent**. No synthetic rows are generated. The exercise explicitly stated this, and generating phantom rows would corrupt downstream counts.
- **`school_id` in the grain:** Retained because a student transferring schools mid-year could appear across school IDs. Collapsing by student alone would lose that distinction.

### One Known Limitation or Risk
The eligibility business rule is undefined by stakeholders. If "excused absences," "remote learning," or partial-day codes are introduced later, the `CASE` expression in this query will silently mis-classify those rows as ineligible. **This logic should be validated with the policy or product team before production use**, and a lookup/reference table for code meanings should replace the hardcoded strings.

### Bronze / Silver / Gold Fit
| Layer | Role in this context |
|-------|---------------------|
| **Bronze** | Raw append-only ingest from the SIS (CSV or API). Every source row lands here — duplicates, nulls, and all. No transformation. |
| **Silver** | `silver.student_attendance_events` — lightly cleaned, typed, and validated. Duplicates may still exist (as in the sample data). This is the source for this query. |
| **Gold** | `gold.student_attendance_incentive_eligibility` — de-duplicated, business-rule-applied, one row per grain. This is the contract surface for dashboards, incentive engines, and downstream consumers. |

---

## Section 3 – Design & Judgment

### What clarifying questions would you ask before productionising this work?

- **What is the official definition of "incentive eligibility"?** Is it just Present, or does it include excused absences, partial-day codes, or remote attendance? This directly changes the `CASE` expression and cannot be assumed safely.
- **What is the SIS source of truth for duplicate records?** Are duplicate rows corrections (last-write-wins), or is each row a distinct event? If they are distinct events (e.g., AM/PM sessions), de-duplicating by latest timestamp is wrong.
- **What is the expected delivery cadence and latency?** Daily batch? Near-real-time? This determines whether the Gold layer should be a view (always fresh) or a scheduled materialized table, and whether incremental or full-refresh loading is appropriate.
- **How far back does historical data go, and is reprocessing required?** If attendance eligibility feeds payroll or grants, reprocessing correctness matters far more than in an exploratory dashboard context.
- **Who owns the downstream contracts?** Knowing which dashboards or systems consume the Gold table determines how carefully we version schema changes and what SLA we hold ourselves to for data freshness.

### What did you intentionally not implement, and why?

- **Full de-duplication to a single "canonical" Silver table** — de-duplication was handled at the Gold layer query level via `ROW_NUMBER()`. In production, a proper Silver de-duplication step (or a `MERGE` into a keyed Silver table) would be cleaner. Skipped here to stay focused on the Gold layer deliverable within the time constraint.
- **Incremental / partition-based loading** — the SQL is written as a full-refresh view. A production system on a large dataset would add a date partition filter and a `MERGE` strategy. Skipped because the sample data is small and the load strategy depends on the scheduler (Airflow, ADF, dbt, etc.) not specified in the exercise.
- **Live database connectivity in Python** — the `write_to_sql_server` function is stubbed with the production code commented in-place. Adding a live connection would have required environment setup outside the exercise scope and added noise without demonstrating additional reasoning.
- **`great_expectations` or `dbt` tests** — described in comments rather than implemented. Setting up a test framework would take longer than the 90-minute window and is environment-specific.

### If this pipeline failed in production, how would you want to know?

- **Structured logging + alerting:** The Python ingest script uses Python's `logging` module at structured levels (`INFO`, `WARNING`, `ERROR`). In production, logs would ship to a central platform (Datadog, Splunk, CloudWatch) with an alert rule on `ERROR`-level log events from the ingest job.
- **Pipeline orchestrator failure notification:** Whether the job runs in Airflow, Azure Data Factory, or dbt Cloud, I'd configure the DAG/pipeline to send a Slack or email alert on task failure, including the job name, run timestamp, and error message.
- **Data quality monitoring on the Gold table:** Row count checks after each load (e.g., "Gold table row count for today is 0" or "80% drop vs yesterday") catch silent failures that don't throw an exception — e.g., a truncated source file that passed schema validation but loaded no real data.
- **SLA breach alerting:** If the Gold table is not refreshed by a certain time window (e.g., 7:00 AM for a school-day report), an SLA monitor should page the on-call engineer regardless of whether a pipeline error was logged.

---

## Section 4 – Final Reflection

I used AI tools during this exercise in the same way I would on the job: as a **thought partner and accelerator, not as the decision-maker**.

Specifically:
- I used AI to validate my de-duplication approach (`ROW_NUMBER() OVER PARTITION BY`) and confirm it handles the multi-row scenario for student 1001 correctly.
- I asked AI to review the Python skeleton's structure to check whether I'd missed any standard ingest concerns (I had initially forgotten to surface the `source_file` audit column — AI flagged it as a common omission).
- All **business logic decisions** — how to handle NULL attendance codes, whether Tardy qualifies, the grain definition, the Bronze/Silver/Gold fit — were my own reasoning, not AI-generated. These are judgment calls that require understanding context, and I validated my reasoning against the exercise notes.

The key discipline I applied: **every AI suggestion went through a "why" filter.** If I couldn't explain the reasoning behind a suggestion in my own words, I didn't use it.
