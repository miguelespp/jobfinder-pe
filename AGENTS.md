# Instrucciones para Codex

## Proyecto

JobRadar Perú es una aplicación existente de Python, Streamlit y SQLite. Trabaja de forma incremental y conserva las funciones actuales. El scraping de Apify es manual y no debe ejecutarse durante cambios o pruebas.

## Personalizar compatibilidad laboral

- El perfil predeterminado y el algoritmo están en `matching.py`.
- La persona usuaria puede personalizar puestos, tecnologías, país, ciudad y pesos desde **Personalizar compatibilidad** en Streamlit. El perfil individual se guarda en la tabla SQLite `settings`; no lo copies a un archivo compartido ni lo registres.
- Si Codex ayuda a ajustar el perfil, pregunta primero qué puestos, tecnologías, nivel, ubicación y ponderaciones quiere la persona. Edita o explica el perfil desde esa interfaz cuando sea suficiente; modifica `DEFAULT_PROFILE` solo si pide cambiar los valores iniciales para nuevas instalaciones.
- Los cinco pesos deben sumar exactamente 100. Mantén scores acotados entre 0 y 100 y conserva las etiquetas: 85–100 excelente, 70–84 buena, 50–69 moderada y 0–49 baja.
- Añade pruebas en `tests/test_matching.py` cuando cambies el scoring. Ejecuta `python -m unittest discover -s tests -v` y `python -m py_compile app.py matching.py tests/test_matching.py`.
- No elimines el tratamiento neutral de salarios ausentes, fechas ausentes, experiencia desconocida, modalidades no indicadas ni ofertas existentes.

## Restricciones

- No ejecutes el Actor ni hagas llamadas de scraping durante desarrollo o pruebas.
- No muestres, leas para imprimir ni registres `APIFY_TOKEN`.
- No cambies ni aumentes el límite de gasto de Apify.
- No borres ofertas ni alteres el estado de postulación al recalcular puntuaciones.
- No agregues servicios externos ni dependencias si se puede completar con el stack actual.
