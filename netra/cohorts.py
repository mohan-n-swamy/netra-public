"""Current TrainingAcademy department and exact Scheduler identity hub attribution."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

import psycopg

from web import db

COHORTS = ("At Home", "ServiceHub", "Other", "Unknown")


def cohort_for_department(department: str | None) -> str:
    """Consume TrainingAcademy's canonical spelling; do not invent another alias dictionary."""
    if not department or department == "Unknown":
        return "Unknown"
    return department if department in {"At Home", "ServiceHub"} else "Other"


def enrich_attendance(rows: list[dict]) -> list[dict]:
    """Keep all people and annotate current lookup facts, including lookup failures."""
    if not rows:
        return rows
    observed = datetime.now(timezone.utc)
    records, failure = [], None
    if not db.rbac_dsn():
        failure = "CLASSIFICATION_SOURCE_NOT_CONFIGURED"
    else:
        try:
            records = db.fetchall_rbac("""SELECT employee_code,department_canonical,department_synced_at,
                specialist_id,hub_name,city_code,hub_synced_at FROM netra_reference.specialist_classification
                WHERE employee_code=ANY(%s)""", (list({r["emp_id"] for r in rows}),))
        except psycopg.Error as exc:
            failure = "CLASSIFICATION_" + type(exc).__name__
    by_employee = defaultdict(list)
    for record in records:
        by_employee[str(record["employee_code"])].append(record)
    for row in rows:
        row.update(cohort="Unknown", classification_source="unavailable" if failure else "not_found",
                   classification_observed_at=observed, classification_error=failure, hub_source="unavailable",
                   department_synced_at=None, hub_synced_at=None)
        matches = by_employee[row["emp_id"]]
        departments = {m["department_canonical"] for m in matches if m.get("department_canonical")}
        if len(departments) == 1:
            row["cohort"] = cohort_for_department(next(iter(departments)))
            row["classification_source"] = "academy_current"
            row["department_synced_at"] = next((m.get("department_synced_at") for m in matches if m.get("department_synced_at")), None)
        elif len(departments) > 1:
            row["classification_source"] = "conflict"
            row["classification_error"] = "CLASSIFICATION_CONFLICT"
        exact = [m for m in matches if row.get("scheduler_specialist_id") is not None
                 and m.get("specialist_id") == row["scheduler_specialist_id"]]
        hubs = {(m.get("hub_name"), m.get("city_code")) for m in exact if m.get("hub_name")}
        if len(hubs) == 1:
            name, city = next(iter(hubs))
            if city == row["city"]:
                row["hub"] = name
                row["hub_source"] = "hub_org_current_exact_scheduler_id"
                row["hub_synced_at"] = next((m.get("hub_synced_at") for m in exact if m.get("hub_synced_at")), None)
            else:
                row["hub_source"] = "city_mismatch"
        elif len(hubs) > 1:
            row["hub_source"] = "conflict"
    return rows
