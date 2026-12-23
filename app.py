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
            status TEXT NOT NULL DEFAULT 'Nueva',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
        """)


def detect_technologies(text: str) -> list[str]:
    haystack = text.lower()
    patterns = {
        "Laravel": r"\blaravel\b",
        "PHP": r"\bphp\b",
        "Vue.js": r"\bvue(?:\.js)?\b",
        "React": r"\breact(?:\.js)?\b",
        "Node.js": r"\bnode(?:\.js)?\b",
        "Python": r"\bpython\b",
    }
    return [name for name, pattern in patterns.items() if re.search(pattern, haystack)]


def detect_role(text: str) -> str:
    t = text.lower()
    if "full stack" in t or "fullstack" in t:
        return "Full Stack"
    if "backend" in t or "back-end" in t or "back end" in t:
        return "Backend"
    if "frontend" in t or "front-end" in t or "front end" in t:
        return "Frontend"
    if "software engineer" in t or "ingeniero de software" in t:
        return "Software Engineer"
    return "Software"


def normalize_item(item: dict[str, Any]) -> dict[str, Any] | None:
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
        "technologies": detect_technologies(combined),
        "role": detect_role(combined),
    }


def save_items(items: list[dict[str, Any]]) -> tuple[int, int]:
    inserted = updated = 0
    now = datetime.now(timezone.utc).isoformat()
    with db() as conn:
        for raw in items:
            if not isinstance(raw, dict):
                continue
            job = normalize_item(raw)
            if not job:
                continue
            exists = conn.execute("SELECT id FROM jobs WHERE url = ?", (job["url"],)).fetchone()
            conn.execute("""
                INSERT INTO jobs
                (url,title,company,location,source,salary,remote_type,description,
                 posted_at,technologies,role,status,first_seen,last_seen)
                VALUES
                (:url,:title,:company,:location,:source,:salary,:remote_type,:description,
                 :posted_at,:technologies,:role,'Nueva',:now,:now)
                ON CONFLICT(url) DO UPDATE SET
                  title=excluded.title,
                  company=COALESCE(excluded.company,jobs.company),
                  location=COALESCE(excluded.location,jobs.location),
                  salary=COALESCE(excluded.salary,jobs.salary),
                  remote_type=excluded.remote_type,
                  description=CASE WHEN excluded.description != '' THEN excluded.description ELSE jobs.description END,
                  last_seen=excluded.last_seen
            """, {**job, "technologies": json.dumps(job["technologies"], ensure_ascii=False), "now": now})
            if exists:
                updated += 1
            else:
                inserted += 1
    return inserted, updated


def run_actor(token: str, actor_id: str, actor_input: dict[str, Any], max_charge: float) -> tuple[str, list[dict[str, Any]]]:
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
        raise TimeoutError(f"La ejecución {run_id} sigue activa. Revisa Apify Console.")

    progress.empty()
    if run.get("status") != "SUCCEEDED":
        raise RuntimeError(f"El Actor terminó con estado: {run.get('status')}")

    dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        return run_id, []

    data_response = requests.get(
        f"{API}/datasets/{dataset_id}/items",
        params={"format": "json", "clean": "true"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=90,
    )
    data_response.raise_for_status()
    result = data_response.json()
    return run_id, result if isinstance(result, list) else []


def load_jobs() -> pd.DataFrame:
    with db() as conn:
        frame = pd.read_sql_query("SELECT * FROM jobs ORDER BY COALESCE(posted_at, first_seen) DESC", conn)
    if not frame.empty:
        frame["technologies_list"] = frame["technologies"].apply(lambda x: json.loads(x or "[]"))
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

st.title("Oportunidades para tu siguiente paso")
st.caption("Computrabajo, Bumeran u otros portales mediante el Actor que configures.")

all_jobs = load_jobs()
total = len(all_jobs)
new_count = int((all_jobs["status"] == "Nueva").sum()) if total else 0
saved_count = int((all_jobs["status"] == "Guardada").sum()) if total else 0
applied_count = int((all_jobs["status"] == "Postulé").sum()) if total else 0

c1, c2, c3, c4 = st.columns(4)
c1.metric("Ofertas guardadas", total)
c2.metric("Nuevas", new_count)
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

left, right = st.columns([1, 2])
with left:
    run_clicked = st.button("🚀 Ejecutar scraping", type="primary", use_container_width=True)
with right:
    st.caption(f"Presupuesto máximo solicitado para esta ejecución: USD {max_charge:.2f}")

if run_clicked:
    if not token or not actor_id:
        st.error("Introduce tu API token y el Actor ID.")
    else:
        try:
            actor_input = json.loads(input_text)
            if not isinstance(actor_input, dict):
                raise ValueError("El JSON de entrada debe ser un objeto.")
            with st.spinner("Ejecutando Actor en Apify…"):
                run_id, results = run_actor(token, actor_id, actor_input, max_charge)
            inserted, updated = save_items(results)
            st.success(f"Run {run_id}: {len(results)} resultados recibidos; {inserted} nuevas ofertas y {updated} actualizadas.")
            st.rerun()
        except Exception as exc:
            if isinstance(exc, requests.RequestException):
                st.error("Error de conexión con Apify. Revisa tu conexión, el token y el estado del Actor; el token no se mostrará.")
            else:
                st.error(f"No se pudo completar el scraping: {exc}")

st.divider()
st.subheader("Explorar ofertas")
if all_jobs.empty:
    st.info("Todavía no hay ofertas. Configura un Actor y ejecuta una búsqueda pequeña.")
else:
    f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
    query = f1.text_input("Buscar", placeholder="Laravel, frontend, empresa…")
    role_filter = f2.selectbox("Puesto", ["Todos", "Full Stack", "Backend", "Frontend", "Software Engineer", "Software"])
    remote_filter = f3.selectbox("Modalidad", ["Todas", "Remoto", "Híbrido", "Presencial", "No indicada"])
    status_filter = f4.selectbox("Estado", ["Todos", "Nueva", "Guardada", "Postulé", "Entrevista", "Descartada", "Oferta"])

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
            st.write(f"**Salario:** {job['salary'] or 'No publicado'}")
            techs = json.loads(job["technologies"] or "[]")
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
