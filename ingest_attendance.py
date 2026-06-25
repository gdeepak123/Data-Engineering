"""
=============================================================================
ingest_attendance.py
=============================================================================
Purpose : Lightweight ingest skeleton for loading a CSV attendance file,
          performing validation, and preparing data for SQL Server insertion.

Author  : Deepak
Layer   : Bronze → Silver handoff utility

Design Decisions:
  - Credentials are never hardcoded. A secrets abstraction (get_db_config)
    reads from environment variables or a secrets manager.
  - Logging is used throughout instead of print statements.
  - Full DB connectivity is stubbed out — the function signatures and
    docstrings describe the contract clearly.
  - Functions are small and single-purpose for testability.
=============================================================================
"""

import logging
import os
import sys
from datetime import datetime
from typing import Optional

import pandas as pd

# ---------------------------------------------------------------------------
# Logging setup — structured, level-configurable via environment
# ---------------------------------------------------------------------------
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("attendance_ingest")


# ---------------------------------------------------------------------------
# Constants — centralised so they're easy to find and change
# ---------------------------------------------------------------------------
EXPECTED_COLUMNS = {
    "student_id",
    "school_id",
    "attendance_date",
    "attendance_code",
    "record_created_dts",
}

VALID_ATTENDANCE_CODES = {"P", "A", "T"}  # extend as business rules evolve

NULL_THRESHOLD_PCT = 0.10   # alert if >10% of any critical column is null
MAX_ACCEPTABLE_DUPE_PCT = 0.05  # alert if >5% of rows are duplicates


# ---------------------------------------------------------------------------
# Section 1: Secrets / Config abstraction
# ---------------------------------------------------------------------------

def get_db_config() -> dict:
    """
    Return database connection parameters from environment variables.

    In production, swap this body for a call to your secrets manager
    (e.g., Azure Key Vault, AWS Secrets Manager, HashiCorp Vault).

    Returns
    -------
    dict with keys: server, database, username, password, driver
    """
    config = {
        "server":   os.environ["DB_SERVER"],
        "database": os.environ["DB_NAME"],
        "username": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "driver":   os.getenv("DB_DRIVER", "ODBC Driver 17 for SQL Server"),
    }
    logger.info("DB config loaded (credentials redacted).")
    return config


# ---------------------------------------------------------------------------
# Section 2: CSV Reading
# ---------------------------------------------------------------------------

def read_csv(file_path: str) -> pd.DataFrame:
    """
    Read the attendance CSV into a DataFrame with safe type coercion.

    Parameters
    ----------
    file_path : str
        Absolute or relative path to the source CSV.

    Returns
    -------
    pd.DataFrame

    Raises
    ------
    FileNotFoundError if the file does not exist.
    ValueError if the file is empty.
    """
    if not os.path.exists(file_path):
        logger.error("File not found: %s", file_path)
        raise FileNotFoundError(f"Source file not found: {file_path}")

    logger.info("Reading CSV: %s", file_path)

    df = pd.read_csv(
        file_path,
        dtype={
            "student_id":   "Int64",    # nullable integer (capital I)
            "school_id":    "Int64",
            "attendance_code": "string",
        },
        parse_dates=["attendance_date", "record_created_dts"],
        keep_default_na=True,
    )

    if df.empty:
        logger.error("CSV loaded but is empty: %s", file_path)
        raise ValueError("Source CSV has no rows.")

    logger.info("Loaded %d rows, %d columns.", len(df), len(df.columns))
    return df


# ---------------------------------------------------------------------------
# Section 3: Validation
# ---------------------------------------------------------------------------

def validate_schema(df: pd.DataFrame) -> None:
    """
    Assert that all expected columns are present.

    Raises
    ------
    ValueError with missing column names if schema check fails.
    """
    actual_cols = set(df.columns.str.lower())
    missing = EXPECTED_COLUMNS - actual_cols
    if missing:
        logger.error("Schema validation FAILED. Missing columns: %s", missing)
        raise ValueError(f"Missing required columns: {missing}")
    logger.info("Schema validation PASSED.")


def validate_row_count(df: pd.DataFrame, min_rows: int = 1) -> None:
    """
    Ensure the DataFrame meets a minimum row count threshold.
    Useful for detecting truncated file deliveries.
    """
    if len(df) < min_rows:
        logger.warning(
            "Row count check: only %d rows found (expected >= %d).",
            len(df), min_rows,
        )
    else:
        logger.info("Row count check PASSED: %d rows.", len(df))


def validate_nulls(df: pd.DataFrame) -> None:
    """
    Flag columns where null rate exceeds NULL_THRESHOLD_PCT.
    attendance_code nulls are surfaced as a specific warning because
    they directly affect incentive eligibility logic.
    """
    for col in ["student_id", "school_id", "attendance_date", "attendance_code"]:
        if col not in df.columns:
            continue
        null_pct = df[col].isna().mean()
        if null_pct > NULL_THRESHOLD_PCT:
            logger.warning(
                "Null check: column '%s' has %.1f%% nulls (threshold: %.1f%%).",
                col, null_pct * 100, NULL_THRESHOLD_PCT * 100,
            )
        else:
            logger.info("Null check PASSED for '%s': %.1f%% nulls.", col, null_pct * 100)

    # Specific audit for attendance_code nulls — these surface in Gold as 'UNKNOWN'
    if "attendance_code" in df.columns:
        null_codes = df["attendance_code"].isna().sum()
        if null_codes > 0:
            logger.warning(
                "%d rows have NULL attendance_code. These will be flagged as "
                "UNKNOWN eligibility in the Gold layer.", null_codes,
            )


def validate_attendance_codes(df: pd.DataFrame) -> None:
    """
    Warn on any attendance_code values outside the known set.
    Does not raise — unexpected codes are surfaced for review, not rejected,
    because SIS systems sometimes introduce new codes mid-year.
    """
    if "attendance_code" not in df.columns:
        return
    unknown_codes = (
        df["attendance_code"]
        .dropna()
        .pipe(lambda s: s[~s.isin(VALID_ATTENDANCE_CODES)])
        .unique()
        .tolist()
    )
    if unknown_codes:
        logger.warning("Unknown attendance codes found: %s", unknown_codes)
    else:
        logger.info("Attendance code check PASSED. All codes are in known set.")


def validate_duplicates(df: pd.DataFrame) -> pd.DataFrame:
    """
    Detect and log duplicate rows on the natural key
    (student_id, school_id, attendance_date).

    Returns the DataFrame with a 'is_duplicate' flag column added.
    Duplicates are NOT dropped here — that is the Silver→Gold layer's job.
    """
    key_cols = ["student_id", "school_id", "attendance_date"]
    available_keys = [c for c in key_cols if c in df.columns]

    df = df.copy()
    df["is_duplicate"] = df.duplicated(subset=available_keys, keep=False)

    dupe_count = df["is_duplicate"].sum()
    dupe_pct = dupe_count / len(df) if len(df) > 0 else 0

    if dupe_pct > MAX_ACCEPTABLE_DUPE_PCT:
        logger.warning(
            "Duplicate check: %d duplicate rows (%.1f%%) on key %s. "
            "Investigate source system for double-posting.",
            dupe_count, dupe_pct * 100, available_keys,
        )
    else:
        logger.info(
            "Duplicate check: %d duplicate rows (%.1f%%).", dupe_count, dupe_pct * 100
        )
    return df


def run_all_validations(df: pd.DataFrame, min_rows: int = 1) -> pd.DataFrame:
    """
    Orchestrate all validation checks. Returns the DataFrame (with is_duplicate flag).
    Raises on hard failures; logs warnings on soft failures.
    """
    validate_schema(df)
    validate_row_count(df, min_rows=min_rows)
    validate_nulls(df)
    validate_attendance_codes(df)
    df = validate_duplicates(df)
    return df


# ---------------------------------------------------------------------------
# Section 4: Data Preparation
# ---------------------------------------------------------------------------

def prepare_for_insert(df: pd.DataFrame) -> pd.DataFrame:
    """
    Normalise and enrich the DataFrame before writing to SQL Server.

    Steps:
      1. Standardise column names to snake_case.
      2. Strip leading/trailing whitespace from string columns.
      3. Uppercase attendance_code for consistency.
      4. Add ingest metadata columns.
    """
    df = df.copy()

    # Standardise column names
    df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]

    # Clean string columns
    str_cols = df.select_dtypes(include=["string", "object"]).columns
    for col in str_cols:
        df[col] = df[col].str.strip()

    # Normalise attendance codes
    if "attendance_code" in df.columns:
        df["attendance_code"] = df["attendance_code"].str.upper()

    # Ingest audit columns
    df["ingest_dts"] = datetime.utcnow()
    df["source_file"] = os.getenv("SOURCE_FILE_NAME", "unknown")

    logger.info("Data preparation complete. Output shape: %s", df.shape)
    return df


# ---------------------------------------------------------------------------
# Section 5: DB Write (stubbed — no live connection required)
# ---------------------------------------------------------------------------

def write_to_sql_server(
    df: pd.DataFrame,
    table_name: str,
    schema: str = "bronze",
    config: Optional[dict] = None,
    if_exists: str = "append",
) -> None:
    """
    Write the prepared DataFrame to SQL Server.

    This function is STUBBED. In production, uncomment the pyodbc/SQLAlchemy
    block below and remove the stub log line.

    Parameters
    ----------
    df         : Prepared DataFrame.
    table_name : Target table name (e.g., 'student_attendance_events').
    schema     : Target schema (default: 'bronze').
    config     : DB config dict from get_db_config().
    if_exists  : pandas behaviour: 'append', 'replace', or 'fail'.
    """
    logger.info(
        "[STUB] Would write %d rows to %s.%s (if_exists='%s').",
        len(df), schema, table_name, if_exists,
    )

    # --- PRODUCTION IMPLEMENTATION (uncomment when DB is available) ----------
    # from sqlalchemy import create_engine
    # import urllib
    #
    # params = urllib.parse.quote_plus(
    #     f"DRIVER={{{config['driver']}}};"
    #     f"SERVER={config['server']};"
    #     f"DATABASE={config['database']};"
    #     f"UID={config['username']};"
    #     f"PWD={config['password']}"
    # )
    # engine = create_engine(f"mssql+pyodbc:///?odbc_connect={params}")
    #
    # df.to_sql(
    #     name=table_name,
    #     schema=schema,
    #     con=engine,
    #     index=False,
    #     if_exists=if_exists,
    #     chunksize=1000,     # avoids SQL Server parameter limit per batch
    #     method="multi",
    # )
    # logger.info("Write complete: %d rows → %s.%s", len(df), schema, table_name)
    # ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Section 6: Pipeline Orchestrator
# ---------------------------------------------------------------------------

def run_pipeline(file_path: str, target_table: str = "student_attendance_events") -> None:
    """
    End-to-end pipeline: read → validate → prepare → write.

    Parameters
    ----------
    file_path    : Path to the source CSV.
    target_table : Destination table name in SQL Server.
    """
    logger.info("=== Attendance Ingest Pipeline START ===")
    logger.info("Source: %s | Target: bronze.%s", file_path, target_table)

    try:
        df = read_csv(file_path)
        df = run_all_validations(df)
        df = prepare_for_insert(df)

        config = get_db_config()
        write_to_sql_server(df, table_name=target_table, schema="bronze", config=config)

        logger.info("=== Attendance Ingest Pipeline COMPLETE ===")

    except FileNotFoundError as e:
        logger.error("Pipeline ABORTED — source file missing: %s", e)
        sys.exit(1)
    except ValueError as e:
        logger.error("Pipeline ABORTED — validation failure: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.exception("Pipeline ABORTED — unexpected error: %s", e)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Attendance CSV ingest pipeline.")
    parser.add_argument("file_path", help="Path to the source CSV file.")
    parser.add_argument(
        "--table", default="student_attendance_events",
        help="Target SQL Server table name (default: student_attendance_events)."
    )
    args = parser.parse_args()

    run_pipeline(file_path=args.file_path, target_table=args.table)


# =============================================================================
# TESTING STRATEGY (described, not implemented here to respect the 90-min scope)
# =============================================================================
#
# Unit Tests (pytest):
#   - test_read_csv: mock file path, assert correct dtypes, assert FileNotFoundError
#     on missing file, assert ValueError on empty CSV.
#   - test_validate_schema: pass a df missing a column, assert ValueError raised.
#   - test_validate_nulls: inject a df with 50% nulls in student_id, assert warning logged.
#   - test_validate_duplicates: inject known dupes, assert is_duplicate flag is set.
#   - test_validate_attendance_codes: inject 'X' code, assert warning logged.
#   - test_prepare_for_insert: assert ingest_dts column added, attendance_code uppercased.
#
# Integration Tests:
#   - Spin up a local SQL Server container (or use pytest-mssql fixture).
#   - Run run_pipeline() against a fixture CSV and assert row counts in target table.
#
# Contract / Data Quality Tests (great_expectations or dbt tests):
#   - Expect student_id not null.
#   - Expect attendance_code to be in {'P','A','T'}.
#   - Expect attendance_date to be a valid date and not in the future.
#
# Additional Validation Check I Would Add in Production:
#   - Date range guard: reject or quarantine rows where attendance_date is
#     more than N days in the past (e.g., 90 days) or in the future.
#     Late-arriving data beyond a reasonable window suggests a source system
#     error or feed misconfiguration and should not silently land in Bronze.
#     Implementation: df[df['attendance_date'] < (today - timedelta(days=90))]
# =============================================================================
