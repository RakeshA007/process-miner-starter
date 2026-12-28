"""
cloud_store.py

Phase 4, data step: per-user storage of event logs in Supabase Postgres.

Every row this module writes or reads goes through the `event_log` table,
which has Row Level Security (RLS) turned on in Supabase. All users'
data lives in the exact same table -- there's no per-customer database or
schema -- but Postgres itself refuses to let one user's request see or
touch another user's rows. Notice that load_event_log() below never
filters by user_id itself; that's deliberate, to prove the database is
the one enforcing the isolation, not this Python code. If the RLS
policies were ever misconfigured, this code would have no second line of
defense -- which is exactly why the policies matter so much (see
supabase_setup.sql for the exact rules).

Setup this file depends on: the `event_log` table and its RLS policies,
created once by running supabase_setup.sql in the Supabase SQL Editor
(see README Part 4).
"""

import pandas as pd

from auth import get_supabase_client

TABLE = "event_log"

# How many rows to send to Supabase per insert request. PostgREST (the
# API Supabase uses) accepts a whole list in one call, which is far
# faster than one row per request -- but very large event logs still need
# to be chunked so a single request doesn't get too big.
CHUNK_SIZE = 500


def save_event_log(user: dict, mapped_log: pd.DataFrame) -> int:
    """Replaces this user's previously saved event log with `mapped_log`.
    Returns the number of rows saved.

    Deliberately simple: one saved dataset per user, not a history of
    every upload. Saving again overwrites whatever was there before."""
    supabase = get_supabase_client()

    supabase.table(TABLE).delete().eq("user_id", user["id"]).execute()

    records = []
    for row in mapped_log.itertuples(index=False):
        resource = getattr(row, "resource", "")
        records.append({
            "user_id": user["id"],
            "case_id": str(row.case_id),
            "activity": str(row.activity),
            "timestamp": row.timestamp.isoformat(),
            "resource": "" if pd.isna(resource) else str(resource),
        })

    for start in range(0, len(records), CHUNK_SIZE):
        chunk = records[start:start + CHUNK_SIZE]
        supabase.table(TABLE).insert(chunk).execute()

    return len(records)


def load_event_log(user: dict) -> pd.DataFrame:
    """Returns this user's saved event log as a DataFrame shaped the way
    discover.py expects (case_id, activity, timestamp, resource). Empty
    if they haven't saved anything yet."""
    supabase = get_supabase_client()
    result = supabase.table(TABLE).select("*").execute()
    rows = result.data

    columns = ["case_id", "activity", "timestamp", "resource"]
    if not rows:
        return pd.DataFrame(columns=columns)

    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df[columns]
