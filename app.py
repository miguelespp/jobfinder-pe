from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv
from matching import (
    DEFAULT_PROFILE,
    WEIGHT_KEYS,
    canonical_role,
    detect_role,
    detect_technologies,
    is_false_internship,
    profile_from_dict,
    profile_to_dict,
    score_offer,
)

load_dotenv()
DB_PATH = Path("jobradar.db")
API = "https://api.apify.com/v2"
DEFAULT_ACTOR_ID = "sones~computrabajo-bumeran-scraper-lowcost"
MAX_ALLOWED_CHARGE_USD = 0.25


def configured_max_charge() -> float:
    try:
        configured = float(os.getenv("APIFY_MAX_CHARGE_USD", "0.25"))
    except ValueError:
        configured = MAX_ALLOWED_CHARGE_USD
    return min(MAX_ALLOWED_CHARGE_USD, max(0.05, configured))

st.set_page_config(page_title="JobRadar Perú", page_icon="🎯", layout="wide")


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            company TEXT,
            location TEXT,
            source TEXT,
            salary TEXT,
            remote_type TEXT,
            description TEXT,
            posted_at TEXT,
            technologies TEXT,
            role TEXT,
            experience_level TEXT NOT NULL DEFAULT 'No indicado',
            match_score INTEGER NOT NULL DEFAULT 0,
            match_label TEXT NOT NULL DEFAULT 'Baja coincidencia',
            status TEXT NOT NULL DEFAULT 'Nueva',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
        """)
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
        migrations = {
            "experience_level": "TEXT NOT NULL DEFAULT 'No indicado'",
            "match_score": "INTEGER NOT NULL DEFAULT 0",
            "match_label": "TEXT NOT NULL DEFAULT 'Baja coincidencia'",
        }
        for name, definition in migrations.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
        # One-time repair: the stored level is reused as a hint when scoring, so
        # offers wrongly saved as Practicante would otherwise stay that way.
        repair_key = "repair_false_internships"
        if not conn.execute("SELECT 1 FROM settings WHERE key=?", (repair_key,)).fetchone():
            rows = conn.execute(
                "SELECT id, title, description FROM jobs WHERE experience_level='Practicante'"
            ).fetchall()
            conn.executemany(
                "UPDATE jobs SET experience_level='No indicado' WHERE id=?",
                [(row["id"],) for row in rows if is_false_internship(row["title"], row["description"] or "")],
            )
            conn.execute("INSERT INTO settings(key,value) VALUES(?,'done')", (repair_key,))


def load_pending_run() -> str | None:
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key='pending_run'").fetchone()
    return row["value"] if row else None


def save_pending_run(run_id: str | None) -> None:
    """Remember a started run until its results are stored; None clears it."""
    with db() as conn:
        conn.execute("DELETE FROM settings WHERE key='pending_run'")
        if run_id:
            conn.execute("INSERT INTO settings(key,value) VALUES('pending_run',?)", (run_id,))


def load_matching_profile():
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key='matching_profile'").fetchone()
    if not row:
        return DEFAULT_PROFILE
    try:
        return profile_from_dict(json.loads(row["value"]))
    except (json.JSONDecodeError, TypeError):
        return DEFAULT_PROFILE


def save_matching_profile(profile) -> None:
    value = json.dumps(profile_to_dict(profile), ensure_ascii=False)
    with db() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('matching_profile',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (value,),
        )


def normalize_item(item: dict[str, Any], profile=DEFAULT_PROFILE) -> dict[str, Any] | None:
    # Mapeo de campos comunes. Ajusta aquí si tu Actor usa otro esquema.
    title = str(item.get("title") or item.get("jobTitle") or item.get("position") or "").strip()
    url = str(item.get("url") or item.get("jobUrl") or item.get("link") or "").strip()
    if not title or not url.startswith(("http://", "https://")):
        return None

    description = str(item.get("description") or item.get("summary") or "")
    combined = f"{title} {description}"
    remote = item.get("remote") or item.get("remoteType") or item.get("modality")
    if isinstance(remote, bool):
        remote = "Remoto" if remote else "No indicado"
    elif isinstance(remote, str):
        remote_labels = {
            "onsite": "Presencial",
            "on-site": "Presencial",
            "presencial": "Presencial",
            "hybrid": "Híbrido",
            "híbrido": "Híbrido",
            "hibrido": "Híbrido",
            "remote": "Remoto",
            "remoto": "Remoto",
        }
        remote = remote_labels.get(remote.strip().casefold(), remote)

    return {
        "url": url,
        "title": title,
        "company": item.get("company") or item.get("companyName"),
        "location": item.get("location") or item.get("city") or "Perú",
        "source": item.get("site") or item.get("source") or "Apify",
        "salary": item.get("salary") or item.get("salaryText"),
        "remote_type": str(remote or "No indicada"),
        "description": description[:12000],
        "posted_at": str(item.get("postedAt") or item.get("publishedAt") or item.get("date") or ""),
        "technologies": detect_technologies(combined, profile.technologies),
        "role": detect_role(title, description, profile.roles),
        "experience_level": item.get("experience") or item.get("experienceLevel") or item.get("seniority") or "",
    }


def save_items(items: list[dict[str, Any]], profile=DEFAULT_PROFILE) -> tuple[int, int]:
    inserted = updated = 0
    now = datetime.now(timezone.utc).isoformat()
    with db() as conn:
        for raw in items:
            if not isinstance(raw, dict):
                continue
            job = normalize_item(raw, profile)
            if not job:
                continue
            match = score_offer(job, profile)
            exists = conn.execute("SELECT id FROM jobs WHERE url = ?", (job["url"],)).fetchone()
            conn.execute("""
                INSERT INTO jobs
                (url,title,company,location,source,salary,remote_type,description,
                 posted_at,technologies,role,experience_level,match_score,match_label,status,first_seen,last_seen)
                VALUES
                (:url,:title,:company,:location,:source,:salary,:remote_type,:description,:posted_at,
                 :technologies,:role,:experience_level,:match_score,:match_label,'Nueva',:now,:now)
                ON CONFLICT(url) DO UPDATE SET
                  title=excluded.title,
                  company=COALESCE(excluded.company,jobs.company),
                  location=COALESCE(excluded.location,jobs.location),
                  salary=COALESCE(excluded.salary,jobs.salary),
                  remote_type=excluded.remote_type,
                  description=CASE WHEN excluded.description != '' THEN excluded.description ELSE jobs.description END,
                  technologies=excluded.technologies,
                  role=excluded.role,
                  experience_level=excluded.experience_level,
                  match_score=excluded.match_score,
                  match_label=excluded.match_label,
                  last_seen=excluded.last_seen
            """, {
                **job,
                "technologies": json.dumps(job["technologies"], ensure_ascii=False),
                "match_score": match["match_score"],
                "match_label": match["match_label"],
                "experience_level": match["experience_level"],
                "now": now,
            })
            if exists:
                updated += 1
            else:
                inserted += 1
    return inserted, updated


class RunFinishedWithoutResults(RuntimeError):
    """The run ended badly, so there is nothing left to recover."""


def start_actor(token: str, actor_id: str, actor_input: dict[str, Any], max_charge: float) -> str:
    encoded_actor = requests.utils.quote(actor_id, safe="~")
    response = requests.post(
        f"{API}/acts/{encoded_actor}/runs",
        params={"maxTotalChargeUsd": f"{max_charge:.2f}"},
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=actor_input,
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json().get("data", {})
    run_id = payload.get("id")
    if not run_id:
        raise RuntimeError("Apify no devolvió el identificador de ejecución.")
    return run_id


def collect_run(token: str, run_id: str) -> list[dict[str, Any]]:
    """Wait for an existing run and download its results. Never starts a new one."""
    progress = st.progress(0, text="Actor iniciado…")
    deadline = time.time() + 300
    while time.time() < deadline:
        check = requests.get(
            f"{API}/actor-runs/{run_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        check.raise_for_status()
        run = check.json().get("data", {})
        status = run.get("status")
        if status in {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}:
            break
        progress.progress(min(90, int((300 - max(0, deadline - time.time())) / 300 * 90)), text=f"Ejecutando… {status}")
        time.sleep(5)
    else:
        raise TimeoutError(f"La ejecución {run_id} sigue activa. Usa Recuperar resultados en unos minutos.")

    progress.empty()
    if run.get("status") != "SUCCEEDED":
        raise RunFinishedWithoutResults(f"El Actor terminó con estado: {run.get('status')}")

    dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        return []

    data_response = requests.get(
        f"{API}/datasets/{dataset_id}/items",
        params={"format": "json", "clean": "true"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=90,
    )
    data_response.raise_for_status()
    result = data_response.json()
    return result if isinstance(result, list) else []


def load_jobs(profile=DEFAULT_PROFILE) -> pd.DataFrame:
    with db() as conn:
        frame = pd.read_sql_query("SELECT * FROM jobs ORDER BY COALESCE(posted_at, first_seen) DESC", conn)
    if not frame.empty:
        # Detect again on every load so profile changes also reach saved offers.
        texts = list(zip(frame["title"], frame["description"].fillna("")))
        frame["technologies_list"] = pd.Series(
            [detect_technologies(f"{title} {text}", profile.technologies) for title, text in texts],
            index=frame.index, dtype=object,
        )
        frame["role"] = [detect_role(title, text, profile.roles) for title, text in texts]
        matches = [
            score_offer({**row.to_dict(), "technologies": row["technologies_list"]}, profile)
            for _, row in frame.iterrows()
        ]
        frame["match_score"] = [match["match_score"] for match in matches]
        frame["match_label"] = [match["match_label"] for match in matches]
        frame["match_color"] = [match["match_color"] for match in matches]
        frame["experience_level"] = [match["experience_level"] for match in matches]
        with db() as conn:
            conn.executemany(
                "UPDATE jobs SET match_score=?, match_label=?, experience_level=? WHERE id=?",
                [
                    (match["match_score"], match["match_label"], match["experience_level"], int(row["id"]))
                    for (_, row), match in zip(frame.iterrows(), matches)
                ],
            )
    return frame


init_db()

st.markdown("""
<style>
.stApp {background: #0b1220;}
.block-container {padding-top: 2rem; max-width: 1400px;}
.job-card {background:#111c2e;border:1px solid #26354d;border-radius:14px;padding:18px;margin:10px 0;}
.muted {color:#9aabc2;font-size:0.9rem;}
</style>
""", unsafe_allow_html=True)

current_profile = load_matching_profile()
with st.sidebar:
    st.title("🎯 JobRadar Perú")
    st.caption("Tu radar personal de empleos tech")
    token = os.getenv("APIFY_TOKEN", "").strip()
    actor_id = os.getenv("APIFY_ACTOR_ID", DEFAULT_ACTOR_ID).strip() or DEFAULT_ACTOR_ID
    st.caption("Token de Apify: configurado desde .env" if token else "Configura APIFY_TOKEN en .env")
    st.caption(f"Actor: {actor_id}")
    max_charge = st.number_input(
        "Límite por ejecución (USD)",
        min_value=0.05, max_value=MAX_ALLOWED_CHARGE_USD,
        value=configured_max_charge(),
        step=0.05,
    )
    st.divider()
    st.markdown("**Criterios de búsqueda**")
    keywords = [
        "desarrollador full stack", "backend developer", "frontend developer",
        "software engineer", "Laravel PHP", "Vue.js", "React", "Node.js", "Python"
    ]
    st.caption("Perú · Junior / Semi Senior · presencial, híbrido y remoto")

    with st.expander("🎯 Personalizar compatibilidad"):
        st.caption("Los cambios se guardan en SQLite y recalculan todas las ofertas.")
        with st.form("matching-profile-form"):
            technologies_text = st.text_area(
                "Tecnologías (separadas por comas)",
                value=", ".join(current_profile.technologies),
                key="profile-technologies",
            )
            roles_text = st.text_area(
                "Puestos (separados por comas)",
                value=", ".join(current_profile.roles),
                key="profile-roles",
            )
            profile_country = st.text_input("País preferido", value=current_profile.preferred_country)
            profile_city = st.text_input("Ciudad preferida", value=current_profile.preferred_city)
            weight_labels = {
                "technologies": "Tecnologías",
                "role": "Puesto",
                "experience": "Experiencia",
                "location_modality": "Ubicación y modalidad",
                "recency": "Antigüedad",
            }
            weight_values = {}
            for weight_key, initial in zip(WEIGHT_KEYS, current_profile.weights):
                weight_values[weight_key] = st.number_input(
                    f"Peso: {weight_labels[weight_key]}",
                    min_value=0,
                    max_value=100,
                    value=initial,
                    step=1,
                    key=f"profile-weight-{weight_key}",
                )
            st.caption(f"Suma de pesos: {sum(weight_values.values())}/100")
            save_profile_clicked = st.form_submit_button("Guardar perfil")
        if save_profile_clicked:
            technologies = [value.strip() for value in re.split(r"[,\n]", technologies_text) if value.strip()]
            roles = [value.strip() for value in re.split(r"[,\n]", roles_text) if value.strip()]
            if not technologies or not roles:
                st.error("Indica al menos una tecnología y un puesto.")
            elif sum(weight_values.values()) != 100:
                st.error("Los pesos deben sumar exactamente 100.")
            elif not profile_country.strip() or not profile_city.strip():
                st.error("Indica el país y la ciudad preferidos.")
            else:
                updated_profile = profile_from_dict({
                    "technologies": technologies,
                    "roles": roles,
                    "preferred_country": profile_country,
                    "preferred_city": profile_city,
                    "weights": weight_values,
                })
                save_matching_profile(updated_profile)
                st.rerun()
        if st.button("Restaurar perfil inicial", key="reset-matching-profile"):
            save_matching_profile(DEFAULT_PROFILE)
            st.rerun()

st.title("Oportunidades para tu siguiente paso")
st.caption("Computrabajo, Bumeran u otros portales mediante el Actor que configures.")

all_jobs = load_jobs(current_profile)
total = len(all_jobs)
new_count = int((all_jobs["status"] == "Nueva").sum()) if total else 0
saved_count = int((all_jobs["status"] == "Guardada").sum()) if total else 0
applied_count = int((all_jobs["status"] == "Postulé").sum()) if total else 0

c1, c2, c3, c4 = st.columns(4)
c1.metric("Ofertas guardadas", total)
c2.metric("Ofertas nuevas", new_count)
c3.metric("Guardadas", saved_count)
c4.metric("Postulaciones", applied_count)

with st.expander("⚙️ Configurar entrada del Actor", expanded=not bool(actor_id)):
    st.info("Cada Actor tiene su propio esquema de entrada. Copia aquí el JSON de la pestaña Input de Apify Store. Este ejemplo es orientativo.")
    default_input = {
        "keywords": keywords,
        "country": "pe",
        "location": "Lima",
        "sites": ["computrabajo", "bumeran"],
        "maxJobsPerSearch": 15,
        "includeDetails": False
    }
    input_text = st.text_area("JSON de entrada", value=json.dumps(default_input, ensure_ascii=False, indent=2), height=220)
    st.caption("Campos según el input publicado por el Actor. Confirma allí cualquier cambio futuro.")

flash = st.session_state.pop("scrape_flash", None)
if flash:
    kind, message = flash
    (st.success if kind == "success" else st.error)(message)

pending_run = load_pending_run()
recover_clicked = False
if pending_run:
    st.warning(
        f"La ejecución {pending_run} quedó pendiente. Puedes recuperar sus resultados "
        "sin iniciar otra ni gastar en un nuevo scraping."
    )
    p1, p2 = st.columns(2)
    recover_clicked = p1.button("Recuperar resultados", type="primary", use_container_width=True)
    if p2.button("Olvidar ejecución", use_container_width=True):
        save_pending_run(None)
        st.rerun()

left, right = st.columns([1, 2])
with left:
    run_clicked = st.button(
        "🚀 Ejecutar scraping", type="primary", use_container_width=True, disabled=bool(pending_run),
    )
with right:
    st.caption(f"Presupuesto máximo solicitado para esta ejecución: USD {max_charge:.2f}")

if run_clicked or recover_clicked:
    if not token or not actor_id:
        st.error("Introduce tu API token y el Actor ID.")
    else:
        try:
            if recover_clicked:
                run_id = pending_run
            else:
                actor_input = json.loads(input_text)
                if not isinstance(actor_input, dict):
                    raise ValueError("El JSON de entrada debe ser un objeto.")
                run_id = start_actor(token, actor_id, actor_input, max_charge)
                save_pending_run(run_id)
            with st.spinner("Esperando los resultados de Apify…"):
                results = collect_run(token, run_id)
            inserted, updated = save_items(results, current_profile)
            save_pending_run(None)
            flash = ("success", f"Run {run_id}: {len(results)} resultados recibidos; {inserted} nuevas ofertas y {updated} actualizadas.")
        except Exception as exc:
            if isinstance(exc, RunFinishedWithoutResults):
                save_pending_run(None)
            if isinstance(exc, requests.RequestException):
                flash = ("error", "Error de conexión con Apify. Revisa tu conexión, el token y el estado del Actor; el token no se mostrará.")
            else:
                flash = ("error", f"No se pudo completar el scraping: {exc}")
        # Shown after the reload, so the message is not lost.
        st.session_state["scrape_flash"] = flash
        st.rerun()

st.divider()
st.subheader("Explorar ofertas")
if all_jobs.empty:
    st.info("Todavía no hay ofertas. Configura un Actor y ejecuta una búsqueda pequeña.")
else:
    f1, f2, f3, f4, f5 = st.columns([2, 1, 1, 1, 1])
    query = f1.text_input("Buscar", placeholder="Laravel, frontend, empresa…")
    role_filter = f2.selectbox("Puesto", list(dict.fromkeys(["Todos", *map(canonical_role, current_profile.roles), "Software"])))
    remote_filter = f3.selectbox("Modalidad", ["Todas", "Remoto", "Híbrido", "Presencial", "No indicada"])
    experience_filter = f4.selectbox("Experiencia", ["Todos", "Junior", "Semi Senior", "Senior", "Practicante", "No indicado"])
    status_filter = f5.selectbox("Estado", ["Todos", "Nueva", "Guardada", "Postulé", "Entrevista", "Descartada", "Oferta"])
    g1, g2, g3 = st.columns([1, 2, 1])
    minimum_score = g1.slider("Puntuación mínima", min_value=0, max_value=100, value=0, step=5)
    technology_filter = g2.multiselect("Tecnologías", list(current_profile.technologies), help="Muestra ofertas con al menos una de las tecnologías seleccionadas.")
    salary_filter = g3.selectbox("Salario", ["Todos", "Publicado", "No publicado"])

    view = all_jobs.copy()
    if query:
        mask = view[["title", "company", "location", "description"]].fillna("").astype(str).agg(" ".join, axis=1).str.contains(query, case=False, regex=False)
        view = view[mask]
    if role_filter != "Todos":
        view = view[view["role"] == role_filter]
    if remote_filter != "Todas":
        view = view[view["remote_type"].fillna("").str.contains(remote_filter, case=False, regex=False)]
    if status_filter != "Todos":
        view = view[view["status"] == status_filter]
    if experience_filter != "Todos":
        view = view[view["experience_level"] == experience_filter]
    view = view[view["match_score"] >= minimum_score]
    if technology_filter:
        view = view[view["technologies_list"].apply(lambda values: bool(set(values) & set(technology_filter)))]
    has_salary = view["salary"].fillna("").astype(str).str.strip().ne("")
    if salary_filter == "Publicado":
        view = view[has_salary]
    elif salary_filter == "No publicado":
        view = view[~has_salary]
    view = view.sort_values("match_score", ascending=False, kind="stable")

    st.caption(f"{len(view)} ofertas coinciden con tus filtros.")
    for _, job in view.iterrows():
        with st.container(border=True):
            top1, top2 = st.columns([4, 1])
            with top1:
                st.markdown(f"### {job['title']}")
                st.caption(f"{job['company'] or 'Empresa no indicada'} · {job['location'] or 'Perú'} · {job['source']}")
            with top2:
                st.markdown(f"**{job['role']}**")
                st.caption(job["remote_type"] or "Modalidad no indicada")
            st.progress(int(job["match_score"]), text=f"Compatibilidad: {int(job['match_score'])}/100")
            st.markdown(
                f"<span style='color:{job['match_color']};font-weight:700'>{job['match_label']}</span>",
                unsafe_allow_html=True,
            )
            st.write(f"**Salario:** {job['salary'] or 'No publicado'}")
            techs = job["technologies_list"]
            if techs:
                st.write(" · ".join(f"`{tech}`" for tech in techs))
            b1, b2 = st.columns([1, 2])
            with b1:
                new_status = st.selectbox(
                    "Seguimiento", ["Nueva", "Guardada", "Postulé", "Entrevista", "Descartada", "Oferta"],
                    index=["Nueva", "Guardada", "Postulé", "Entrevista", "Descartada", "Oferta"].index(job["status"]),
                    key=f"status-{job['id']}",
                )
                if new_status != job["status"]:
                    with db() as conn:
                        conn.execute("UPDATE jobs SET status=? WHERE id=?", (new_status, int(job["id"])))
                    st.rerun()
            with b2:
                st.link_button("Abrir oferta ↗", job["url"])
            if job["description"]:
                with st.expander("Ver descripción"):
                    st.write(job["description"][:5000])
