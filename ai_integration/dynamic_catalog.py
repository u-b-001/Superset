"""
SamarthX Superset - Dynamic Dashboard & Chart Catalog Engine
═══════════════════════════════════════════════════════════════════════════════
Auto-discovers, monitors, and dynamically aligns AI queries with ANY dashboard
and chart created inside Apache Superset.

No hardcoded chart numbers or manual slice mappings required.
═══════════════════════════════════════════════════════════════════════════════
"""

import os
import sys
import json
import time
import re
import logging
from typing import Dict, Any, List, Optional, Tuple, Set
from pathlib import Path
import psycopg2

try:
    from ai_integration.env_loader import DatabaseQueryError, load_project_env
except ImportError:
    from env_loader import DatabaseQueryError, load_project_env

load_project_env()

logger = logging.getLogger("samarthx.dynamic_catalog")
if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [DynamicCatalog] %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

SUPERSET_METADATA_URI = os.environ.get(
    "DATABASE_URI",
    "postgresql://superset_user:password@localhost:5432/superset"
).replace("postgresql+psycopg2://", "postgresql://")

DEFAULT_DB_PWD = os.environ.get("DB_PASSWORD", "Zup1!whb")


class SupersetDynamicCatalog:
    """
    Maintains an active, live-synced catalog of all Superset dashboards,
    slices/charts, dataset schemas, and database connections.
    """

    def __init__(self, metadata_db_uri: str = SUPERSET_METADATA_URI, cache_ttl_seconds: int = 180):
        self.metadata_db_uri = metadata_db_uri
        self.cache_ttl = cache_ttl_seconds
        self.last_refresh_time: float = 0.0

        # In-memory indexes
        self.dashboards: Dict[int, Dict[str, Any]] = {}
        self.dashboards_by_slug: Dict[str, int] = {}
        self.slices: Dict[int, Dict[str, Any]] = {}
        self.slices_by_dashboard: Dict[int, List[int]] = {}
        self.datasets: Dict[int, Dict[str, Any]] = {}
        self.databases: Dict[int, Dict[str, Any]] = {}

        # Cached slice values: { slice_id: { "value": Any, "breakdown": Dict, "computed_at": float } }
        self._computed_cache: Dict[int, Dict[str, Any]] = {}
        self._sql_cache: Dict[str, Tuple[Any, float]] = {}
        self._values_cache: Dict[Any, Tuple[Dict[str, List[str]], float]] = {}

    def is_cache_stale(self) -> bool:
        return (time.time() - self.last_refresh_time) > self.cache_ttl

    def refresh(self, force: bool = False) -> bool:
        """
        Pulls latest dashboards, slices, and datasets from Superset's metadata database.
        """
        if not force and not self.is_cache_stale() and self.dashboards:
            return True

        try:
            conn = psycopg2.connect(self.metadata_db_uri, connect_timeout=5)
            cur = conn.cursor()

            # 1. Fetch Databases
            cur.execute("SELECT id, database_name, sqlalchemy_uri FROM dbs ORDER BY id")
            databases = {}
            for db_id, db_name, sa_uri in cur.fetchall():
                clean_uri = sa_uri.replace("postgresql+psycopg2://", "postgresql://") if sa_uri else ""
                if "XXXXXXXXXX" in clean_uri:
                    clean_uri = clean_uri.replace("XXXXXXXXXX", DEFAULT_DB_PWD)
                databases[db_id] = {
                    "id": db_id,
                    "name": db_name,
                    "uri": clean_uri
                }

            # 2. Fetch Datasets (tables)
            cur.execute("SELECT id, table_name, schema, sql, database_id, main_dttm_col FROM tables ORDER BY id")
            datasets = {}
            for ds_id, tbl_name, tbl_schema, custom_sql, db_id, main_dttm in cur.fetchall():
                datasets[ds_id] = {
                    "id": ds_id,
                    "table_name": tbl_name,
                    "schema": tbl_schema,
                    "custom_sql": custom_sql,
                    "database_id": db_id,
                    "main_dttm_col": main_dttm,
                    "db_info": databases.get(db_id, {}),
                    "columns": {},   # column_name -> {type, is_dttm, groupby, expression, verbose_name}
                    "metrics": {},   # saved metric name -> {expression, verbose_name}
                }

            # 2b. Dataset columns (types, temporal flags, calculated expressions)
            cur.execute("SELECT table_id, column_name, type, is_dttm, groupby, expression, verbose_name FROM table_columns")
            for t_id, col, ctype, is_dttm, groupby, expr, verbose in cur.fetchall():
                if t_id in datasets and col:
                    datasets[t_id]["columns"][col] = {
                        "type": (ctype or "").upper(), "is_dttm": bool(is_dttm), "groupby": bool(groupby),
                        "expression": expr or None, "verbose_name": verbose or None,
                    }

            # 2c. Saved metrics
            cur.execute("SELECT table_id, metric_name, expression, verbose_name FROM sql_metrics")
            for t_id, m_name, expr, verbose in cur.fetchall():
                if t_id in datasets and m_name:
                    datasets[t_id]["metrics"][m_name] = {"expression": expr, "verbose_name": verbose or None}

            # 3. Fetch Dashboards
            cur.execute("SELECT id, dashboard_title, slug FROM dashboards ORDER BY id")
            dashboards = {}
            dashboards_by_slug = {}
            for d_id, title, slug in cur.fetchall():
                clean_slug = (slug or "").lower().strip()
                dashboards[d_id] = {
                    "id": d_id,
                    "title": title or f"Dashboard {d_id}",
                    "slug": clean_slug,
                    "slice_ids": []
                }
                if clean_slug:
                    dashboards_by_slug[clean_slug] = d_id
                dashboards_by_slug[str(d_id)] = d_id
                # Also index title slugified
                clean_title_slug = re.sub(r'[^a-z0-9]+', '-', (title or "").lower()).strip('-')
                if clean_title_slug:
                    dashboards_by_slug[clean_title_slug] = d_id

            # 4. Fetch Slices & Dashboard Mappings
            cur.execute("""
                SELECT d.id, d.dashboard_title, s.id, s.slice_name, s.viz_type, s.datasource_id, s.params
                FROM dashboard_slices ds
                JOIN dashboards d ON d.id = ds.dashboard_id
                JOIN slices s ON s.id = ds.slice_id
                ORDER BY d.id, s.id
            """)
            slices = {}
            slices_by_dash: Dict[int, List[int]] = {}

            for d_id, d_title, s_id, s_name, viz_type, ds_id, params_raw in cur.fetchall():
                params = {}
                try:
                    params = json.loads(params_raw) if params_raw else {}
                except Exception:
                    pass

                ds_info = datasets.get(ds_id, {})
                slice_entry = {
                    "slice_id": s_id,
                    "slice_name": s_name,
                    "title": s_name,
                    "viz_type": viz_type,
                    "dashboard_id": d_id,
                    "dashboard_title": d_title,
                    "datasource_id": ds_id,
                    "dataset": ds_info,
                    "metric": params.get("metric"),
                    "metrics": params.get("metrics") or ([params.get("metric")] if params.get("metric") else []),
                    "groupby": params.get("groupby") or params.get("columns") or [],
                    "adhoc_filters": params.get("adhoc_filters") or [],
                    "params": params
                }
                slices[s_id] = slice_entry

                if d_id in dashboards:
                    dashboards[d_id]["slice_ids"].append(s_id)

                if d_id not in slices_by_dash:
                    slices_by_dash[d_id] = []
                slices_by_dash[d_id].append(s_id)

            conn.close()

            # Atomically update catalog
            self.databases = databases
            self.datasets = datasets
            self.dashboards = dashboards
            self.dashboards_by_slug = dashboards_by_slug
            self.slices = slices
            self.slices_by_dashboard = slices_by_dash
            self.last_refresh_time = time.time()

            logger.info(f"Loaded dynamic catalog: {len(self.dashboards)} dashboards, {len(self.slices)} slices across {len(self.datasets)} datasets.")
            return True

        except Exception as e:
            logger.warning(f"Could not refresh dynamic catalog from Superset DB: {e}")
            return False

    def resolve_active_dashboard(self, url_or_slug: str) -> Optional[Dict[str, Any]]:
        """
        Identifies active dashboard from browser URL, pathname, or slug.
        e.g. '/superset/dashboard/schools/' or '/superset/dashboard/2/'
        """
        self.refresh()
        if not url_or_slug:
            return None

        # Clean pathname
        match = re.search(r'/dashboard/([a-zA-Z0-9_\-]+)', url_or_slug)
        candidate = match.group(1).lower().strip() if match else url_or_slug.lower().strip()

        # Check by slug or ID
        if candidate in self.dashboards_by_slug:
            dash_id = self.dashboards_by_slug[candidate]
            return self.dashboards.get(dash_id)

        try:
            d_id = int(candidate)
            if d_id in self.dashboards:
                return self.dashboards[d_id]
        except Exception:
            pass

        return None

    def dataset_column_names(self, dataset: Dict[str, Any]) -> Set[str]:
        """Collect column/field names from table metadata, virtual SQL, and dependent slices."""
        cols: Set[str] = set((dataset.get("columns") or {}).keys())
        custom_sql = str(dataset.get("custom_sql") or "")
        if custom_sql:
            for col in re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\.([a-zA-Z_][a-zA-Z0-9_]*)\b", custom_sql):
                cols.add(col)
            for alias in re.findall(r"\bAS\s+\"?([a-zA-Z_][a-zA-Z0-9_]*)\"?", custom_sql, re.IGNORECASE):
                cols.add(alias)
        ds_id = dataset.get("id")
        if ds_id is not None:
            for s in self.slices.values():
                if (s.get("dataset") or {}).get("id") != ds_id:
                    continue
                for _, label in self.breakdown_dimensions(s):
                    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", label.strip().lower()).strip("_")
                    if clean:
                        cols.add(clean)
        return cols

    @staticmethod
    def slice_filter_literals(slice_info: Dict[str, Any]) -> List[str]:
        """Extract literal filter values embedded inside a chart's adhoc_filters."""
        out: List[str] = []
        for flt in slice_info.get("adhoc_filters") or []:
            comp = flt.get("comparator")
            if isinstance(comp, list):
                out.extend(str(v) for v in comp if v is not None)
            elif comp and comp != "No filter":
                out.append(str(comp))
            sql_expr = flt.get("sqlExpression")
            if sql_expr:
                out.extend(re.findall(r"'([^']+)'", str(sql_expr)))
        return out

    def find_matching_slice(self, question: str, active_dashboard_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """
        Dynamically matches user question against charts only when the chart covers all
        constraints requested in the question (never dropping extra filters or row-list requests).
        """
        self.refresh()
        try:
            from ai_integration.schema_grounding import requests_entity_list, slice_covers_question  # type: ignore
        except ImportError:
            try:
                from schema_grounding import requests_entity_list, slice_covers_question  # type: ignore
            except ImportError:
                requests_entity_list = None
                slice_covers_question = None

        if requests_entity_list and requests_entity_list(question):
            return None

        # Scalar KPI / pie slices cannot answer ranking or average questions.
        try:
            try:
                from ai_integration.question_intent import analyze_intent  # type: ignore
            except ImportError:
                from question_intent import analyze_intent  # type: ignore
            if analyze_intent(question).kind in ("ranking", "average"):
                return None
        except Exception:
            pass

        q_clean = question.lower().strip()
        q_tokens = set(re.findall(r'\b[a-z0-9]{3,}\b', q_clean))

        is_non_reg = bool(re.search(r'\b(non-regular|non\s+regular|contract|temporary)\b', q_clean))
        is_reg = bool(re.search(r'\b(regular|permanent)\b', q_clean)) and not is_non_reg

        search_slices = []

        # 1. Search Active Dashboard First
        if active_dashboard_id and active_dashboard_id in self.slices_by_dashboard:
            active_ids = self.slices_by_dashboard[active_dashboard_id]
            for sid in active_ids:
                if sid in self.slices:
                    search_slices.append((self.slices[sid], 5.0)) # strong active dashboard priority

        # 2. Add other slices
        for sid, s_info in self.slices.items():
            if not any(s[0]["slice_id"] == sid for s in search_slices):
                search_slices.append((s_info, 1.0))

        best_slice = None
        highest_score = 0.0

        for s_info, priority_boost in search_slices:
            s_name = s_info["slice_name"].lower()
            s_tokens = set(re.findall(r'\b[a-z0-9]{3,}\b', s_name))

            # Disambiguation guards
            if is_non_reg and "non-regular" not in s_name and "contract" not in s_name:
                continue
            if is_reg and ("non-regular" in s_name or "contract" in s_name):
                continue

            # Substring match
            if s_name in q_clean:
                score = 10.0 * priority_boost
            else:
                overlap = len(q_tokens.intersection(s_tokens))
                score = (overlap / max(len(s_tokens), 1)) * 5.0 * priority_boost if overlap > 0 else 0.0

            # Boost for matching groupby dimension (e.g. 'gender', 'designation', 'level', 'category')
            gb = s_info.get("groupby") or []
            for gb_item in gb:
                gb_name = ""
                if isinstance(gb_item, dict):
                    gb_name = (gb_item.get("label") or gb_item.get("sqlExpression") or "").lower()
                else:
                    gb_name = str(gb_item).lower()
                if gb_name and gb_name in q_clean:
                    score += 4.0 * priority_boost
                if "gender" in gb_name and any(re.search(rf'\b{re.escape(g)}\b', q_clean) for g in ["female", "male", "women", "men", "transgender"]):
                    score += 8.0 * priority_boost
                if "designation" in gb_name and any(re.search(rf'\b{re.escape(d)}\b', q_clean) for d in ["head of institution", "lecturer", "acting head", "designation"]):
                    score += 8.0 * priority_boost
                if "social_category" in gb_name and any(re.search(rf'\b{re.escape(c)}\b', q_clean) for c in ["obc", "st", "sc", "general"]):
                    score += 8.0 * priority_boost
                if "management" in gb_name and any(re.search(rf'\b{re.escape(m)}\b', q_clean) for m in ["trust", "society", "religious", "state govt", "private"]):
                    score += 8.0 * priority_boost

            if score > highest_score and score >= 2.0:
                if slice_covers_question and not slice_covers_question(question, s_info):
                    continue
                highest_score = score
                best_slice = s_info

        return best_slice

    # ═══════════════════════════════════════════════════════════════════════════
    # Generic SQL builders — everything below is derived from Superset metadata,
    # so any new chart / dataset / dashboard works without code changes.
    # ═══════════════════════════════════════════════════════════════════════════

    GRAIN_UNITS = {
        "PT1S": "second", "PT1M": "minute", "PT1H": "hour", "P1D": "day",
        "P1W": "week", "P1M": "month", "P3M": "quarter", "P1Y": "year",
    }

    @staticmethod
    def sql_literal(value: Any) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        return "'" + str(value).replace("'", "''") + "'"

    def db_uri_for(self, dataset: Dict[str, Any]) -> str:
        """Connection URI of the database a dataset lives in (password restored if Superset masked it)."""
        db_uri = (dataset.get("db_info") or {}).get("uri") or ""
        if "XXXXXXXXXX" in db_uri:
            db_uri = db_uri.replace("XXXXXXXXXX", DEFAULT_DB_PWD)
        if not db_uri:
            # Legacy fallback when the metadata DB has no usable URI
            tbl = dataset.get("table_name", "")
            db_name = "org_db" if tbl == "schools" else "employee_db"
            db_uri = f"postgresql://dashboard_read_only_user:{DEFAULT_DB_PWD}@172.16.0.119:5432/{db_name}"
        return db_uri

    def db_label_for(self, dataset: Dict[str, Any]) -> str:
        """Human label such as 'PostgreSQL (org_db)' derived from the connection URI."""
        uri = self.db_uri_for(dataset)
        m = re.match(r"^([a-z0-9]+)(?:\+[a-z0-9]+)?://[^/]*/([^?]+)", uri)
        if not m:
            return (dataset.get("db_info") or {}).get("name") or "Database"
        dialect = {"postgresql": "PostgreSQL", "postgres": "PostgreSQL", "mysql": "MySQL"}.get(m.group(1), m.group(1))
        return f"{dialect} ({m.group(2)})"

    def run_sql(self, dataset: Dict[str, Any], sql: str, ttl: float = 60.0, raise_on_error: bool = False) -> Optional[List[tuple]]:
        """Runs a read-only query against the dataset's database. Returns None or raises DatabaseQueryError on error."""
        key = f"{dataset.get('id')}::{sql}"
        cached = self._sql_cache.get(key)
        if cached and time.time() - cached[1] < ttl:
            return cached[0]
        conn = None
        try:
            conn = psycopg2.connect(self.db_uri_for(dataset), connect_timeout=5)
            conn.set_session(readonly=True, autocommit=True)
            cur = conn.cursor()
            cur.execute("SET statement_timeout = 15000")
            cur.execute(sql)
            rows = cur.fetchall()
            self._sql_cache[key] = (rows, time.time())
            return rows
        except Exception as e:
            logger.warning(f"Query failed on dataset {dataset.get('table_name')}: {e}\nSQL: {sql}")
            if raise_on_error:
                raise DatabaseQueryError(f"Query failed on dataset {dataset.get('table_name')}: {e}") from e
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    @staticmethod
    def from_clause(dataset: Dict[str, Any]) -> str:
        custom_sql = (dataset.get("custom_sql") or "").strip().rstrip(";")
        if custom_sql:
            return f"({custom_sql}) AS virtual_table"
        schema = dataset.get("schema")
        return f"{schema}.{dataset.get('table_name')}" if schema else str(dataset.get("table_name"))

    @staticmethod
    def column_expr(dataset: Dict[str, Any], col: Any) -> Optional[str]:
        """SQL for a column reference: plain name, calculated column, or adhoc column dict."""
        if isinstance(col, dict):
            return col.get("sqlExpression") or col.get("column_name") or col.get("label")
        if not col:
            return None
        info = (dataset.get("columns") or {}).get(col) or {}
        return f"({info['expression']})" if info.get("expression") else str(col)

    def where_conditions(self, slice_info: Dict[str, Any]) -> List[str]:
        """Translates a chart's adhoc_filters into SQL WHERE conditions."""
        dataset = slice_info.get("dataset", {})
        conds: List[str] = []
        for flt in slice_info.get("adhoc_filters") or []:
            if (flt.get("clause") or "WHERE").upper() != "WHERE":
                continue
            if flt.get("expressionType") == "SQL":
                if flt.get("sqlExpression"):
                    conds.append(f"({flt['sqlExpression']})")
                continue
            subj = self.column_expr(dataset, flt.get("subject"))
            op = (flt.get("operator") or "IN").upper()
            comp = flt.get("comparator")
            if not subj:
                continue
            if op in ("IS NULL", "IS NOT NULL", "IS TRUE", "IS FALSE"):
                conds.append(f"{subj} {op}")
            elif op == "TEMPORAL_RANGE":
                if isinstance(comp, str) and " : " in comp:
                    lo, hi = [p.strip() for p in comp.split(" : ", 1)]
                    if re.match(r"^\d{4}-\d{2}-\d{2}", lo):
                        conds.append(f"{subj} >= {self.sql_literal(lo)}")
                    if re.match(r"^\d{4}-\d{2}-\d{2}", hi):
                        conds.append(f"{subj} < {self.sql_literal(hi)}")
            elif comp is None or comp == "No filter":
                continue
            elif op in ("IN", "NOT IN"):
                vals = comp if isinstance(comp, list) else [comp]
                if vals:
                    conds.append(f"{subj} {op} ({', '.join(self.sql_literal(v) for v in vals)})")
            elif op in ("==", "="):
                conds.append(f"{subj} = {self.sql_literal(comp)}")
            elif op in ("!=", "<>"):
                conds.append(f"{subj} <> {self.sql_literal(comp)}")
            elif op in (">", "<", ">=", "<=", "LIKE", "ILIKE", "NOT LIKE"):
                conds.append(f"{subj} {op} {self.sql_literal(comp)}")
        return conds

    def metric_sql(self, slice_info: Dict[str, Any]) -> Tuple[str, str, bool]:
        """Returns (sql_expression, label, is_additive) for the chart's first metric."""
        dataset = slice_info.get("dataset", {})
        metrics = slice_info.get("metrics") or []
        m = metrics[0] if metrics else slice_info.get("metric")
        expr, label = "COUNT(*)", "count"
        if isinstance(m, dict):
            if m.get("expressionType") == "SQL" and m.get("sqlExpression"):
                expr = m["sqlExpression"]
            else:
                agg = (m.get("aggregate") or "COUNT").upper()
                col = (m.get("column") or {}).get("column_name") or "*"
                col_sql = self.column_expr(dataset, col) if col != "*" else "*"
                expr = f"COUNT(DISTINCT {col_sql})" if agg == "COUNT_DISTINCT" else f"{agg}({col_sql})"
            label = m.get("label") or expr
        elif isinstance(m, str) and m:
            saved = (dataset.get("metrics") or {}).get(m)
            if saved and saved.get("expression"):
                expr, label = saved["expression"], saved.get("verbose_name") or m
            elif m.lower() != "count":
                expr, label = m, m
        additive = bool(re.match(r"^\s*(COUNT|SUM)\s*\(", expr, re.IGNORECASE))
        return expr, label, additive

    def temporal_column(self, slice_info: Dict[str, Any]) -> Optional[str]:
        """SQL of the chart's time axis, or None when the chart is not a time series."""
        params = slice_info.get("params") or {}
        dataset = slice_info.get("dataset", {})
        x = params.get("x_axis") or params.get("granularity_sqla")
        if not x:
            return None
        if isinstance(x, dict):
            return self.column_expr(dataset, x) if params.get("time_grain_sqla") else None
        cols = dataset.get("columns") or {}
        if x in cols:
            return self.column_expr(dataset, x) if cols[x].get("is_dttm") else None
        # Column metadata unavailable: trust the presence of a time grain
        return x if params.get("time_grain_sqla") or x == dataset.get("main_dttm_col") else None

    def time_series_slices(self) -> List[Dict[str, Any]]:
        """All dashboard charts that plot a metric over time."""
        self.refresh()
        return [s for s in self.slices.values() if self.temporal_column(s)]

    _SENSITIVE_COL_RE = re.compile(
        r"(aadhaar|pan_number|\bpan\b|driving_licen|passport|password|passwd|secret|token|api_key|"
        r"auth_key|salt|hash|signature|form_json|created_by|updated_by|deleted_by|"
        r"phone|mobile|contact|email|dob|date_of_birth|address|pincode)",
        re.IGNORECASE,
    )

    def sensitive_columns(self, dataset: Dict[str, Any]) -> Set[str]:
        """Classify PII, credential, and audit columns dynamically from dataset metadata."""
        cols = dataset.get("columns") or {}
        out: Set[str] = set()
        for col_name, info in cols.items():
            cname = str(col_name)
            ctype = str((info or {}).get("type") or "").upper()
            if "JSON" in ctype or self._SENSITIVE_COL_RE.search(cname):
                out.add(cname)
        return out

    def breakdown_dimensions(self, slice_info: Dict[str, Any]) -> List[Tuple[str, str]]:
        """Extract all non-temporal (sql_expr, label) grouping axes defined on a Superset chart."""
        dataset = slice_info.get("dataset") or {}
        params = slice_info.get("params") or {}
        raw_items: List[Any] = list(slice_info.get("groupby") or [])
        for key in ("x_axis", "series", "columns"):
            val = params.get(key)
            if isinstance(val, list):
                raw_items.extend(val)
            elif val:
                raw_items.append(val)

        cols_meta = dataset.get("columns") or {}
        t_col = self.temporal_column(slice_info)
        seen_exprs: Set[str] = set()
        dims: List[Tuple[str, str]] = []
        for item in raw_items:
            if isinstance(item, dict):
                expr = item.get("sqlExpression") or item.get("column_name")
                label = str(item.get("label") or expr or "").strip()
            else:
                col_name = str(item).strip()
                if not col_name:
                    continue
                if (cols_meta.get(col_name) or {}).get("is_dttm"):
                    continue
                expr = self.column_expr(dataset, col_name)
                label = col_name
            if not expr:
                continue
            if t_col and " ".join(expr.lower().split()) == " ".join(t_col.lower().split()):
                continue
            norm_expr = " ".join(expr.lower().split())
            if norm_expr not in seen_exprs:
                seen_exprs.add(norm_expr)
                dims.append((expr, label or expr))
        return dims

    def build_text_to_sql_context(self, active_dashboard_id: Optional[int] = None) -> Dict[str, Any]:
        """Build dynamic schema, chart filter, and safe-column metadata for Text-to-SQL."""
        self.refresh()
        datasets_ctx: List[Dict[str, Any]] = []
        blocked_cols: Set[str] = set()

        for ds in self.datasets.values():
            sens = self.sensitive_columns(ds)
            blocked_cols |= sens
            col_meta = ds.get("columns") or {}
            col_names = sorted(self.dataset_column_names(ds))
            safe_cols = [
                {
                    "name": c,
                    "type": (col_meta.get(c) or {}).get("type") or "",
                    "is_dttm": bool((col_meta.get(c) or {}).get("is_dttm")),
                    "expression": (col_meta.get(c) or {}).get("expression"),
                }
                for c in col_names
                if c not in sens
            ]
            # Derive db key ("org_db" / "employee_db") from connection URI
            uri = self.db_uri_for(ds)
            db_key = uri.rsplit("/", 1)[-1].split("?")[0] if "/" in uri else "employee_db"
            # Collect canonical chart WHERE filters per dataset
            chart_filters: List[Dict[str, Any]] = []
            for s in self.slices.values():
                if (s.get("dataset") or {}).get("id") != ds.get("id"):
                    continue
                conds = self.where_conditions(s)
                if conds:
                    chart_filters.append({
                        "slice_name": s.get("slice_name"),
                        "metric": self.metric_sql(s)[0],
                        "where": conds,
                    })

            datasets_ctx.append({
                "id": ds.get("id"),
                "db": db_key,
                "schema": ds.get("schema") or "public",
                "table_name": ds.get("table_name"),
                "from_clause": self.from_clause(ds),
                "columns": safe_cols[:45],
                "categorical_values": self.categorical_values(ds),
                "chart_filters": chart_filters[:8],
            })

        return {
            "active_dashboard_id": active_dashboard_id,
            "datasets": datasets_ctx,
            "blocked_columns": sorted(blocked_cols),
        }

    def categorical_values(self, dataset: Dict[str, Any], max_distinct: int = 50) -> Dict[str, List[str]]:
        """Distinct values of each low-cardinality text column of a dataset (cached 10 min).

        Skips sensitive PII/audit columns and lets agents recognise filters dynamically
        without any hardcoded vocabulary.
        """
        ds_id = dataset.get("id")
        cached = self._values_cache.get(ds_id)
        if cached and time.time() - cached[1] < 600:
            return cached[0]
        text_types = ("CHAR", "TEXT", "STRING", "VARCHAR")
        sens = self.sensitive_columns(dataset)
        cols = [c for c, info in (dataset.get("columns") or {}).items()
                if c not in sens and info.get("groupby") and not info.get("is_dttm")
                and any(t in info.get("type", "") for t in text_types)]
        values: Dict[str, List[str]] = {}
        if cols:
            src = self.from_clause(dataset)
            parts = [
                f"(SELECT {self.sql_literal(c)} AS col, CAST({self.column_expr(dataset, c)} AS TEXT) AS val "
                f"FROM {src} WHERE {self.column_expr(dataset, c)} IS NOT NULL GROUP BY 2 LIMIT {max_distinct + 1})"
                for c in cols
            ]
            rows = self.run_sql(dataset, " UNION ALL ".join(parts) + ";", ttl=600) or []
            for col, val in rows:
                values.setdefault(col, []).append(val)
            values = {c: v for c, v in values.items() if len(v) <= max_distinct}
        if values or not cols:   # an empty result for real columns means the query failed: do not remember it
            self._values_cache[ds_id] = (values, time.time())
        return values

    def execute_slice_query(self, slice_info: Dict[str, Any]) -> Tuple[Optional[int], Dict[str, int]]:
        """
        Constructs and executes the canonical SQL query for a slice against its target database,
        guaranteeing exact collinearity with Superset.
        """
        s_id = slice_info.get("slice_id")
        now = time.time()

        # Check cache (120s TTL)
        if s_id in self._computed_cache:
            entry = self._computed_cache[s_id]
            if (now - entry["computed_at"]) < 120.0:
                return entry["value"], entry["breakdown"]

        dataset = slice_info.get("dataset", {})
        db_uri = self.db_uri_for(dataset)
        from_clause = self.from_clause(dataset)
        where_conds = self.where_conditions(slice_info)
        where_str = f" WHERE {' AND '.join(where_conds)}" if where_conds else ""
        metric_sql, _label, _additive = self.metric_sql(slice_info)

        # Execute
        try:
            conn = psycopg2.connect(db_uri, connect_timeout=5)
            cur = conn.cursor()

            # 1. Total aggregate
            total_sql = f"SELECT {metric_sql} FROM {from_clause}{where_str};"
            cur.execute(total_sql)
            row = cur.fetchone()
            val = int(row[0]) if row and row[0] is not None else 0

            # 2. Breakdown if grouping dimensions are present
            breakdown: Dict[str, int] = {}
            dims = self.breakdown_dimensions(slice_info)
            if dims:
                gb_expr, _gb_label = dims[0]
                if gb_expr:
                    gb_conds = list(where_conds) + [f"{gb_expr} IS NOT NULL"]
                    gb_where = f" WHERE {' AND '.join(gb_conds)}"
                    gb_sql = (
                        f"SELECT TRIM(CAST({gb_expr} AS TEXT)), {metric_sql} "
                        f"FROM {from_clause}{gb_where} GROUP BY 1 ORDER BY 2 DESC LIMIT 50;"
                    )
                    try:
                        cur.execute(gb_sql)
                        for r in cur.fetchall():
                            k_name = str(r[0]).strip() if r[0] is not None else ""
                            if not k_name:
                                continue
                            k_val = int(r[1]) if r[1] is not None else 0
                            breakdown[k_name] = breakdown.get(k_name, 0) + k_val
                    except Exception as ge:
                        logger.warning(f"Error in dynamic groupby query: {ge}")

            conn.close()

            # Cache result
            self._computed_cache[s_id] = {
                "value": val,
                "breakdown": breakdown,
                "computed_at": now
            }
            return val, breakdown

        except Exception as e:
            logger.warning(f"Error computing live value for slice {s_id} ({slice_info.get('slice_name')}): {e}")
            raise DatabaseQueryError(f"Live slice query failed for {slice_info.get('slice_name')}: {e}") from e

    def extract_metric_for_query(self, slice_info: Dict[str, Any], question: str) -> Tuple[Optional[int], str, Dict[str, int]]:
        """
        Executes the slice query and checks if the question asks for a specific category in the breakdown.
        Returns: (resolved_value, resolved_tag, breakdown_dict)
        """
        val, breakdown = self.execute_slice_query(slice_info)
        if val is None:
            return None, slice_info.get("slice_name", ""), {}

        q_lower = question.lower()

        # Check breakdown keys against question tokens (only select a single key when exactly
        # one key is asked for; multi-key queries like "male and female" return the full breakdown).
        if breakdown:
            q_words = set(re.findall(r'\b[a-z0-9]+\b', q_lower))
            matched_items: List[Tuple[str, int]] = []
            for k, num in breakdown.items():
                k_clean = str(k).lower().strip()
                if not k_clean:
                    continue
                if re.search(rf'(?<![a-z0-9]){re.escape(k_clean)}(?![a-z0-9])', q_lower) or (
                    len(k_clean) > 3 and k_clean in q_words
                ):
                    matched_items.append((str(k), num))
                elif k_clean == "female" and any(w in q_words for w in ("female", "females", "women", "woman")):
                    matched_items.append(("Female", num))
                elif k_clean == "male" and any(w in q_words for w in ("male", "males", "men", "man")):
                    matched_items.append(("Male", num))
            if len(matched_items) == 1:
                return matched_items[0][1], matched_items[0][0], breakdown

        return val, slice_info.get("slice_name", ""), breakdown


# Global Singleton Instance
dynamic_catalog = SupersetDynamicCatalog()
