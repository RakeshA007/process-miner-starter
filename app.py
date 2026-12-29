"""
app.py

Phase 2 of the build route: the same mining logic from src/discover.py,
now wrapped so a real person can use it through a browser instead of a
terminal. Phase 4 adds real user accounts on top (src/auth.py) -- nobody
reaches the mining tool below without logging in first.

Run:  streamlit run app.py
Then open the URL it prints (usually http://localhost:8501).
"""

import os
import re
import sys

import duckdb
import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))
from auth import require_login, sign_out  # noqa: E402
from discover import build_cases, directly_follows_graph, build_graph, compute_variants, compute_kpis  # noqa: E402
import extract_from_db  # noqa: E402
import cloud_store  # noqa: E402
import ai_insights  # noqa: E402

st.set_page_config(page_title="Process Miner", layout="wide")

# Phase 4: nothing below this line runs until someone is logged in.
# require_login() renders its own login/sign-up screen and calls
# st.stop() if nobody's authenticated yet.
current_user = require_login()

st.sidebar.success(f"Logged in as {current_user['email']}")
if st.sidebar.button("Log out"):
    sign_out()
    st.rerun()

st.title("Process Miner")
st.caption("Phase 2 — the Phase 1 mining logic, wrapped for a real user instead of a terminal.")

# Every KPI the app knows how to compute, keyed by the label shown on
# screen. Add a new metric here (and to compute_kpis in src/discover.py if
# it isn't already in the dict it returns) and it automatically becomes
# something the user can choose to display below.
KPI_CATALOG = {
    "Cases": "case_count",
    "Events": "event_count",
    "Avg case duration (hrs)": "avg_case_duration_hours",
    "Median case duration (hrs)": "median_case_duration_hours",
    "Min case duration (hrs)": "min_case_duration_hours",
    "Max case duration (hrs)": "max_case_duration_hours",
    "Distinct variants": "distinct_variants",
    "Distinct activities": "distinct_activities",
    "Avg events per case": "avg_events_per_case",
}
DEFAULT_KPIS = ["Cases", "Events", "Avg case duration (hrs)", "Distinct variants"]


def compute_mining_results(mapped_log: pd.DataFrame) -> dict:
    """The expensive, once-per-dataset work: build cases, the
    directly-follows graph, KPIs, and variants. Kept separate from
    rendering so a cheap, interactive control (like the process map's
    frequency slider) never has to re-run this from scratch -- only a
    fresh "Run process mining" click does."""
    mapped_log = mapped_log.sort_values(["case_id", "timestamp"])
    cases = build_cases(mapped_log)
    node_counts, edge_counts, start_counts, end_counts = directly_follows_graph(cases)
    return {
        "node_counts": node_counts,
        "edge_counts": edge_counts,
        "start_counts": start_counts,
        "end_counts": end_counts,
        "kpis": compute_kpis(mapped_log, cases),
        "variants_df": compute_variants(cases),
    }


def read_csv_robust(uploaded_file) -> pd.DataFrame:
    """Reads an uploaded CSV, coping with two things raw system-table
    exports (like SAP's SE16N "download to local file") very often get
    wrong compared to a clean, hand-made CSV:

    1. Encoding -- these exports are frequently saved as cp1252/Latin-1
       (common on European-locale Windows systems) rather than UTF-8,
       which makes plain pd.read_csv() raise a UnicodeDecodeError.
    2. Delimiter -- the same exports often use ";" instead of "," (common
       wherever "," is the decimal separator), which doesn't raise an
       error but silently produces one giant unusable column instead of
       many -- so a successful read is also checked for "did this
       actually split into more than one column" before being accepted.
    """
    last_error = None
    for encoding in ["utf-8", "utf-8-sig", "cp1252", "latin-1"]:
        for sep in [",", ";", "\t"]:
            try:
                uploaded_file.seek(0)
                df = pd.read_csv(uploaded_file, encoding=encoding, sep=sep)
            except (UnicodeDecodeError, UnicodeError) as e:
                last_error = e
                continue
            except Exception as e:
                last_error = e
                continue
            if len(df.columns) > 1:
                if encoding != "utf-8" or sep != ",":
                    st.sidebar.caption(
                        f"Note: this file wasn't a plain UTF-8, comma-separated "
                        f"CSV -- read it as {encoding} with '{sep}' as the "
                        f"separator instead."
                    )
                return df
    raise last_error if last_error else ValueError("Couldn't parse this file as a CSV.")


def check_mapping_quality(mapped: pd.DataFrame) -> list:
    """Runs the same sanity checks an experienced process mining consultant
    would eyeball before trusting a data model -- catching a wrong column
    choice in seconds, instead of only noticing after a full mining run on
    hundreds of thousands of rows produces a nonsense result. Returns a
    list of warning strings; empty means nothing looked obviously wrong."""
    warnings = []
    n_rows = len(mapped)
    if n_rows == 0:
        return ["No rows to check -- is the uploaded file empty?"]

    n_cases = mapped["case_id"].nunique()
    n_activities = mapped["activity"].nunique()
    events_per_case = n_rows / n_cases if n_cases else 0

    if n_cases <= 1:
        warnings.append(
            "Every row maps to the same single case ID. That's almost "
            "certainly the wrong column -- a real process needs many "
            "distinct cases."
        )
    elif n_cases == n_rows:
        warnings.append(
            "Every row has its own unique case ID, meaning no case has "
            "more than one event. Check whether the Case ID column is "
            "really a per-row ID rather than a document/order number "
            "that repeats across multiple events."
        )
    elif events_per_case > 200:
        warnings.append(
            f"Each case has {events_per_case:,.0f} events on average -- "
            f"unusually high. This often means the Case ID column is too "
            f"broad (e.g. a category like SAP's OBJECTCLAS instead of a "
            f"specific document number like OBJECTID)."
        )

    if n_activities > 0 and n_activities > 0.5 * n_rows:
        warnings.append(
            "The Activity column has almost as many distinct values as "
            "there are rows -- it might be an ID or free-text field "
            "rather than a repeatable process step."
        )

    n_bad_timestamps = int(mapped["timestamp"].isna().sum())
    if n_bad_timestamps:
        warnings.append(
            f"{n_bad_timestamps:,} row(s) couldn't be parsed as a valid "
            f"timestamp and will be dropped from the analysis."
        )

    valid_timestamps = mapped["timestamp"].dropna()
    if len(valid_timestamps):
        span_days = (valid_timestamps.max() - valid_timestamps.min()).days
        if span_days > 365 * 20:
            warnings.append(
                f"Timestamps span {span_days:,} days (over 20 years) -- "
                f"double check the Date/Time columns are mapped correctly."
            )

    return warnings


def render_preview_and_actions(mapped, mapping_error, current_user, key_prefix):
    """Shared by every data-prep path (column mapping or SQL): shows the
    sanity-check panel, then the Run/Save buttons, then kicks off mining
    the same way regardless of how `mapped` was produced. `key_prefix`
    keeps each path's buttons as distinct Streamlit widgets."""
    st.subheader("Preview & sanity check")
    if mapping_error:
        st.error(f"Couldn't produce an event log: {mapping_error}")
    elif mapped is None:
        st.info("Nothing to preview yet.")
    else:
        n_cases = mapped["case_id"].nunique()
        n_rows = len(mapped)
        col1, col2, col3 = st.columns(3)
        col1.metric("Distinct cases", f"{n_cases:,}")
        col2.metric("Distinct activities", f"{mapped['activity'].nunique():,}")
        col3.metric("Avg events per case", f"{n_rows / n_cases:,.1f}" if n_cases else "—")

        issues = check_mapping_quality(mapped)
        if issues:
            for msg in issues:
                st.warning(msg)
        else:
            st.success("No obvious mapping issues detected.")

        st.caption("First few mapped rows (this is exactly what process mining will see):")
        st.dataframe(mapped.head(10), use_container_width=True)

    # Two-step "disable, then crunch" so the button visibly greys out the
    # instant you click it, instead of sitting there looking unresponsive
    # while a big file is processed. Streamlit reruns the whole script on
    # every interaction, so this takes two reruns: one to show the
    # disabled button, one to do the actual work.
    run_clicked = st.sidebar.button(
        "Run process mining", type="primary",
        disabled=st.session_state.get("mining_running", False) or mapped is None,
        key=f"{key_prefix}_run",
    )
    save_clicked = st.sidebar.button(
        "☁️ Save this data to my account",
        help="Stores this event log in your account (private to you) so "
             "it's there next time you log in, from any device -- pick "
             "'My saved data (cloud)' above to load it back.",
        disabled=st.session_state.get("mining_running", False) or mapped is None,
        key=f"{key_prefix}_save",
    )
    if mapped is not None and save_clicked:
        with st.spinner("Saving to your account..."):
            saved_count = cloud_store.save_event_log(current_user, mapped)
        st.sidebar.success(f"Saved {saved_count} events to your account.")
    if mapped is not None and run_clicked:
        st.session_state["pending_mapped_log"] = mapped
        st.session_state["mining_running"] = True
        st.rerun()


def combine_date_and_time(date_series: pd.Series, time_series: pd.Series) -> pd.Series:
    """Combines separate date and time columns into one timestamp column --
    the shape almost every raw system-table export comes in (e.g. SAP's
    CDHDR table, which has UDATE and UTIME as two separate columns),
    rather than a single combined timestamp.

    Detects SAP's raw numeric format (dates as YYYYMMDD, times as HHMMSS,
    e.g. straight out of CDHDR) and parses those deterministically and
    fast. Otherwise falls back to pandas' general-purpose parser, which
    handles ordinary-looking dates/times (e.g. "2023-01-15" / "14:30:00")."""

    def strip_trailing_decimal(series):
        # Exports opened in Excel sometimes turn "20230105" into the float
        # 20230105.0, which str()'s to "20230105.0" -- strip that off
        # before deciding whether this column is "all digits."
        return series.astype(str).str.strip().str.replace(r"\.0$", "", regex=True)

    date_clean = strip_trailing_decimal(date_series)
    time_clean = strip_trailing_decimal(time_series)

    looks_like_raw_sap = (
        date_clean.str.fullmatch(r"\d{1,8}").all()
        and time_clean.str.fullmatch(r"\d{1,6}").all()
    )
    if looks_like_raw_sap:
        # Zero-pad in case a leading zero (e.g. a time like "90500" for
        # 09:05:00) got silently dropped somewhere along the way.
        return pd.to_datetime(
            date_clean.str.zfill(8) + time_clean.str.zfill(6),
            format="%Y%m%d%H%M%S", errors="coerce",
        )

    return pd.to_datetime(date_clean + " " + time_clean, errors="coerce")


def render_mining_results(results: dict):
    """Cheap rendering step. Streamlit reruns this whole script on every
    interaction -- including just dragging the slider below -- so this
    function deliberately does no heavy recomputation, only reads from
    the already-computed `results` dict."""
    node_counts = results["node_counts"]
    edge_counts = results["edge_counts"]
    start_counts = results["start_counts"]
    end_counts = results["end_counts"]
    kpis = results["kpis"]
    variants_df = results["variants_df"]

    st.subheader("Process map")
    max_edge_count = max(edge_counts.values()) if edge_counts else 1
    if max_edge_count > 1:
        min_edge_count = st.slider(
            "Minimum path frequency — hide paths that happened fewer times than this "
            "(raise this to declutter a tangled map; it only hides rare paths, the "
            "KPIs and variants below are unaffected)",
            min_value=1, max_value=int(max_edge_count), value=1,
        )
    else:
        min_edge_count = 1
    dot = build_graph(node_counts, edge_counts, start_counts, end_counts, min_edge_count=min_edge_count)
    shown = sum(1 for c in edge_counts.values() if c >= min_edge_count)
    hidden = len(edge_counts) - shown
    if hidden:
        st.caption(f"Showing {shown} of {len(edge_counts)} distinct paths "
                    f"({hidden} rarer path{'s' if hidden != 1 else ''} hidden below the threshold).")
    st.graphviz_chart(dot, use_container_width=True)

    st.subheader("KPIs")
    chosen = st.multiselect(
        "Choose which KPIs to show",
        options=list(KPI_CATALOG.keys()),
        default=DEFAULT_KPIS,
    )
    if chosen:
        # Lay chosen metrics out four to a row, however many are picked.
        for row_start in range(0, len(chosen), 4):
            row_labels = chosen[row_start:row_start + 4]
            row_cols = st.columns(len(row_labels))
            for col, label in zip(row_cols, row_labels):
                col.metric(label, kpis[KPI_CATALOG[label]])
    else:
        st.caption("No KPIs selected — pick at least one above to see numbers here.")

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Top variants")
        st.dataframe(variants_df.head(10), use_container_width=True, hide_index=True)
    with right:
        st.subheader("Top variant")
        st.write(f"**{kpis['top_variant_pct']}%** of cases ({kpis['top_variant_case_count']} of {kpis['case_count']}) follow:")
        st.code(kpis["top_variant"].replace(" -> ", "\n-> "))

    st.subheader("🤖 AI insights")
    if st.button("Generate AI insights"):
        with st.spinner("Asking Claude to look over these results..."):
            text, error = ai_insights.generate_insights(kpis, variants_df)
        if error:
            st.error(error)
        else:
            st.session_state["ai_insights_text"] = text
    if "ai_insights_text" in st.session_state:
        st.markdown(st.session_state["ai_insights_text"])
    else:
        st.caption("Click the button above for a short, plain-English read on "
                    "what these numbers suggest -- powered by Claude.")


st.sidebar.header("1. Choose a data source")
source = st.sidebar.radio(
    "Data source",
    ["Upload a CSV", "Write SQL to transform data", "Use the Phase 1 sample data",
     "My saved data (cloud)", "Sync from the demo source database"],
)

# Switching data source starts fresh, so you're never looking at a stale
# map computed from a different file.
if st.session_state.get("mining_source") != source:
    st.session_state.pop("mining_results", None)
    st.session_state.pop("ai_insights_text", None)
    st.session_state["mining_source"] = source

if source == "My saved data (cloud)":
    st.sidebar.caption("This is event-log data you've saved to your account before -- "
                        "private to you, stored in the cloud so it's there on any device.")
    if st.sidebar.button("Load my saved data", type="primary"):
        with st.spinner("Loading your saved data..."):
            mapped = cloud_store.load_event_log(current_user)
        if len(mapped):
            with st.spinner("Running process mining..."):
                st.session_state["mining_results"] = compute_mining_results(mapped)
            st.session_state.pop("ai_insights_text", None)
            st.session_state["cloud_row_count"] = len(mapped)
        else:
            st.session_state.pop("mining_results", None)
            st.session_state.pop("ai_insights_text", None)
            st.sidebar.warning("You haven't saved any data yet.")

    if "mining_results" in st.session_state:
        if st.session_state.get("cloud_row_count"):
            st.info(f"Showing {st.session_state['cloud_row_count']} events you've saved to your account.")
        render_mining_results(st.session_state["mining_results"])
    else:
        st.info("Click 'Load my saved data' in the sidebar to get started. If you "
                "haven't saved anything yet, choose 'Upload a CSV' or 'Use the "
                "Phase 1 sample data' above, map your columns, then click "
                "'Save this data to my account'.")

elif source == "Write SQL to transform data":
    st.sidebar.header("1. Upload your source table(s)")
    uploaded_files = st.sidebar.file_uploader(
        "Upload one or more CSVs -- each becomes a table you can query by name",
        type="csv", accept_multiple_files=True,
    )

    tables = {}
    if uploaded_files:
        for f in uploaded_files:
            table_name = re.sub(r"\W+", "_", os.path.splitext(f.name)[0]).strip("_").lower() or "t"
            try:
                tdf = read_csv_robust(f)
                # Raw table exports (SAP's especially) very often have
                # trailing/leading spaces baked into the column headers
                # themselves -- invisible in a preview, but it turns
                # "OBJECTCLAS" into the unusable "OBJECTCLAS " and breaks
                # any query that references it by its visible name.
                tdf.columns = [str(c).strip() for c in tdf.columns]
                tables[table_name] = tdf
            except Exception as e:
                st.sidebar.error(f"Couldn't read {f.name}: {e}")

    if tables:
        st.sidebar.success(
            "Tables available: " + ", ".join(f"`{name}` ({len(tdf):,} rows)" for name, tdf in tables.items())
        )
        with st.expander("Preview uploaded tables"):
            for name, tdf in tables.items():
                st.caption(f"**{name}** — columns: {', '.join(tdf.columns)}")
                st.dataframe(tdf.head(5), use_container_width=True)

    st.subheader("2. Write a SQL query")
    st.caption(
        "This runs on DuckDB, an in-memory SQL engine (full SQL: JOIN, UNION, "
        "WHERE, CASE, window functions...). Your query's result must have "
        "columns named **case_id**, **activity**, **timestamp** (**resource** "
        "is optional) -- query any uploaded table(s) above by the names shown. "
        "Example for a CDHDR-shaped table named `cdhdr`:"
    )
    st.code(
        "SELECT\n"
        "    OBJECTID AS case_id,\n"
        "    TCODE AS activity,\n"
        "    strptime(UDATE::VARCHAR || lpad(UTIME::VARCHAR, 6, '0'), '%Y%m%d%H%M%S') AS timestamp,\n"
        "    USERNAME AS resource\n"
        "FROM cdhdr\n"
        "WHERE TRIM(OBJECTCLAS) = 'EINKBELEG'  -- keep this to one process at a time",
        language="sql",
    )
    st.caption(
        "Tip: SAP's CHAR-type export fields (like OBJECTCLAS) are often "
        "space-padded, so plain `= 'VALUE'` filters can silently match zero "
        "rows -- wrap the column in TRIM(...) as shown above. Not sure what "
        "values are actually in a column? Run "
        "`SELECT DISTINCT col, COUNT(*) FROM table_name GROUP BY 1 ORDER BY 2 DESC` "
        "first to see them."
    )

    default_sql = f"SELECT *\nFROM {next(iter(tables))}\nLIMIT 100" if tables else ""
    sql_text = st.text_area(
        "SQL query", value=st.session_state.get("sql_query_text", default_sql),
        height=220, key="sql_query_text",
    )

    col_run, col_explore = st.columns([1, 1])
    with col_run:
        run_clicked = st.button("Run query", type="primary", disabled=not tables)
    with col_explore:
        explore_clicked = st.button(
            "Explore (preview only)", disabled=not tables,
            help="Run any SQL and just see the result table -- no case_id/activity/"
                 "timestamp columns required. Use this to poke around and check "
                 "values (e.g. SELECT DISTINCT ...) before writing your real mapping query.",
        )

    mapped = None
    mapping_error = None
    if run_clicked:
        con = duckdb.connect(":memory:")
        for name, tdf in tables.items():
            con.register(name, tdf)
        try:
            result = con.execute(sql_text).df()
        except Exception as e:
            mapping_error = f"SQL error: {e}"
        else:
            required = {"case_id", "activity", "timestamp"}
            missing = required - set(result.columns)
            if missing:
                mapping_error = (
                    f"Your query's result is missing required column(s): "
                    f"{', '.join(sorted(missing))}. It must produce columns "
                    f"named case_id, activity, and timestamp (resource is optional)."
                )
            else:
                if "resource" not in result.columns:
                    result["resource"] = ""
                result["case_id"] = result["case_id"].astype(str)
                result["activity"] = result["activity"].astype(str)
                if not pd.api.types.is_datetime64_any_dtype(result["timestamp"]):
                    result["timestamp"] = pd.to_datetime(result["timestamp"], errors="coerce")
                mapped = result[["case_id", "activity", "timestamp", "resource"]]
        st.session_state["sql_mapped_result"] = mapped
        st.session_state["sql_mapping_error"] = mapping_error
        # A fresh mapping run makes any earlier preview-only result stale.
        st.session_state["sql_explore_result"] = None
        st.session_state["sql_explore_error"] = None
    elif explore_clicked:
        con = duckdb.connect(":memory:")
        for name, tdf in tables.items():
            con.register(name, tdf)
        try:
            preview_result = con.execute(sql_text).df()
        except Exception as e:
            st.session_state["sql_explore_result"] = None
            st.session_state["sql_explore_error"] = f"SQL error: {e}"
        else:
            st.session_state["sql_explore_result"] = preview_result
            st.session_state["sql_explore_error"] = None
        # Preview-only runs don't touch the real mapping -- leave it as-is.
        mapped = st.session_state.get("sql_mapped_result")
        mapping_error = st.session_state.get("sql_mapping_error")
    else:
        mapped = st.session_state.get("sql_mapped_result")
        mapping_error = st.session_state.get("sql_mapping_error")

    explore_error = st.session_state.get("sql_explore_error")
    explore_result = st.session_state.get("sql_explore_result")
    if explore_error:
        st.error(f"Couldn't run query: {explore_error}")
    elif explore_result is not None:
        st.caption(
            f"Preview only -- {len(explore_result):,} row(s), not used for process "
            f"mining. Use what you learn here to adjust your mapping query above, "
            f"then click **Run query**."
        )
        st.dataframe(explore_result.head(200), use_container_width=True)

    render_preview_and_actions(mapped, mapping_error, current_user, key_prefix="sql")

elif source == "Sync from the demo source database":
    st.sidebar.caption("This runs the real incremental connector (src/extract_from_db.py) "
                        "and reads whatever's already in data/eventlog.db.")
    if st.sidebar.button("Run sync now"):
        with st.spinner("Syncing..."):
            status, rows = extract_from_db.sync_once()
        st.sidebar.success(f"Sync {status}: {rows} new events")

    if os.path.exists(extract_from_db.TARGET_DB):
        import sqlite3
        conn = sqlite3.connect(extract_from_db.TARGET_DB)
        tables = pd.read_sql("SELECT name FROM sqlite_master WHERE type='table'", conn)["name"].tolist()
        if "event_log" in tables:
            mapped = pd.read_sql("SELECT * FROM event_log", conn, parse_dates=["timestamp"])
            conn.close()
            if len(mapped):
                st.info(f"Showing {len(mapped)} events currently in data/eventlog.db.")
                with st.spinner("Running process mining..."):
                    results = compute_mining_results(mapped)
                render_mining_results(results)
            else:
                st.warning("event_log table exists but is empty — click 'Run sync now' in the sidebar.")
        else:
            conn.close()
            st.warning("No event_log table yet — click 'Run sync now' in the sidebar first.")
    else:
        st.warning("No database yet — click 'Run sync now' in the sidebar first.")

else:
    df = None
    if source == "Upload a CSV":
        uploaded = st.sidebar.file_uploader("Upload an event log CSV", type="csv")
        if uploaded is not None:
            try:
                df = read_csv_robust(uploaded)
            except Exception as e:
                st.sidebar.error(f"Couldn't read this file as a CSV: {e}")
    else:
        sample_path = os.path.join("data", "sample_orders.csv")
        if os.path.exists(sample_path):
            df = pd.read_csv(sample_path)
            st.sidebar.success(f"Loaded {len(df)} rows from data/sample_orders.csv")
        else:
            st.sidebar.error("data/sample_orders.csv not found — run "
                              "'python src/generate_sample_data.py' first.")

    if df is not None:
        st.subheader("Raw data preview")
        st.dataframe(df.head(8), use_container_width=True)

        st.sidebar.header("2. Map your columns")
        st.sidebar.caption("Tell it which of your columns is which — this is the "
                            "same mapping concept as src/map_to_eventlog.py's COLUMN_MAP.")
        cols = list(df.columns)
        case_col = st.sidebar.selectbox("Case ID column", cols, index=0)
        activity_col = st.sidebar.selectbox("Activity column", cols, index=min(1, len(cols) - 1))

        split_datetime = st.sidebar.checkbox(
            "Date and time are in separate columns",
            help="Turn this on for raw system-table exports like SAP's CDHDR "
                 "table, where the date (e.g. UDATE) and time (e.g. UTIME) "
                 "are two separate columns instead of one combined "
                 "timestamp column.",
        )
        if split_datetime:
            date_col = st.sidebar.selectbox("Date column", cols, index=min(2, len(cols) - 1))
            time_col = st.sidebar.selectbox("Time column", cols, index=min(3, len(cols) - 1))
            st.sidebar.caption("Tip: mapping a SAP CDHDR export? Case ID = OBJECTID, "
                                "Activity = TCODE (or OBJECTCLAS), Date = UDATE, "
                                "Time = UTIME, Resource = USERNAME.")
            timestamp_col = None
        else:
            timestamp_col = st.sidebar.selectbox("Timestamp column", cols, index=min(2, len(cols) - 1))
            date_col = time_col = None

        resource_options = ["(none)"] + cols
        resource_col = st.sidebar.selectbox("Resource column (optional)", resource_options,
                                             index=min(4, len(resource_options) - 1))

        # Build the mapping as soon as columns are chosen -- not gated
        # behind a button click -- so a wrong choice shows up immediately
        # as a warning below, rather than only after waiting on a full
        # mining run over potentially hundreds of thousands of rows.
        mapped = None
        mapping_error = None
        try:
            if split_datetime:
                timestamp_series = combine_date_and_time(df[date_col], df[time_col])
            else:
                timestamp_series = pd.to_datetime(df[timestamp_col], errors="coerce")
            mapped = pd.DataFrame({
                "case_id": df[case_col].astype(str),
                "activity": df[activity_col].astype(str),
                "timestamp": timestamp_series,
                "resource": df[resource_col] if resource_col != "(none)" else "",
            })
        except Exception as e:
            mapping_error = str(e)

        render_preview_and_actions(mapped, mapping_error, current_user, key_prefix="colmap")
    else:
        st.info("Choose a data source in the sidebar to get started.")

# Shared by every data-prep path that uses the two-step "disable, then
# crunch" button pattern (render_preview_and_actions sets these same two
# session-state keys regardless of whether the mapping came from column
# selectboxes or a SQL query) -- this has to live outside the if/elif/else
# above so it runs no matter which data source is currently selected.
if st.session_state.get("mining_running"):
    st.info("⏳ Running process mining — this can take a little while on large "
            "files. The button in the sidebar is greyed out until this finishes, "
            "so a single click is enough.")
    with st.spinner("Crunching the event log..."):
        pending = st.session_state.pop("pending_mapped_log")
        st.session_state["mining_results"] = compute_mining_results(pending)
    st.session_state.pop("ai_insights_text", None)
    st.session_state["mining_running"] = False
    st.rerun()

if source in ("Upload a CSV", "Use the Phase 1 sample data", "Write SQL to transform data") \
        and "mining_results" in st.session_state:
    render_mining_results(st.session_state["mining_results"])
