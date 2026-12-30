# JobRadar Perú

Aplicación local en Python para buscar y organizar ofertas laborales usando Streamlit, SQLite y Apify.

## Qué hace
- Panel web local en Streamlit.
- Ejecuta un Actor de Apify bajo demanda.
- Permite configurar el JSON de entrada del Actor desde la interfaz.
- Recupera el Dataset de resultados y guarda ofertas en SQLite.
- Deduplica por URL.
- Filtros por puesto, empresa, ubicación y tecnología.
- Guarda estado de postulación.
- Calcula y ordena ofertas por compatibilidad laboral de 0 a 100.
- Límite de gasto por ejecución configurable (consulta `maxTotalChargeUsd` en la API de Apify).

## Requisitos
- Python 3.10+
- Cuenta Apify y API token.
- Actor `sones~computrabajo-bumeran-scraper-lowcost` disponible en tu cuenta de Apify.

## Instalación

### Windows PowerShell
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

### Linux / WSL
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edita `.env`:
```dotenv
APIFY_TOKEN=tu_token_de_apify
APIFY_ACTOR_ID=sones~computrabajo-bumeran-scraper-lowcost
APIFY_MAX_CHARGE_USD=0.25
```

`APIFY_TOKEN` es obligatorio. La aplicación lo lee desde `.env` y no lo muestra. `.env` está excluido de Git; no compartas ni subas el token. El Actor ID tiene ese Actor como valor predeterminado y puede sobrescribirse con `APIFY_ACTOR_ID`.

## Ejecutar
```bash
streamlit run app.py
```
Abre http://localhost:8501

## Conectar el Actor y ejecutar el scraping
La aplicación usa el Actor `sones~computrabajo-bumeran-scraper-lowcost`. En **Configurar entrada del Actor** aparece el JSON inicial documentado por el Actor:

```json
{
  "keywords": ["desarrollador full stack", "backend developer"],
  "country": "pe",
  "location": "Lima",
  "sites": ["computrabajo", "bumeran"],
  "maxJobsPerSearch": 15,
  "includeDetails": false
}
```

Puedes editar el JSON desde Streamlit. Los nombres corresponden al input publicado en [Apify Store](https://apify.com/sones/computrabajo-bumeran-scraper-lowcost/input-schema); confirma ese esquema si el Actor se actualiza. La búsqueda se ejecuta únicamente al pulsar **Ejecutar scraping**. La interfaz indica cuántas ofertas nuevas y actualizadas se guardaron. Si la espera supera 5 minutos o se corta la conexión, la ejecución queda pendiente y **Recuperar resultados** descarga sus ofertas sin iniciar otra.

## Presupuesto
El límite inicial es USD 0.25 por ejecución y la interfaz no permite subirlo por encima de esa cantidad. `APIFY_MAX_CHARGE_USD` permite establecer un límite inferior (mínimo USD 0.05). Mantén pocas palabras clave e `includeDetails` en `false` para controlar el consumo. Apify aplica `maxTotalChargeUsd` a cada ejecución; revisa también Usage en Apify Console después de ejecutar.

## Normalización
El importador entiende los campos devueltos por este Actor, incluidos `title`, `url`, `company`, `location`, `description`, `summary`, `salary`, `remote` y `postedAt`. Las modalidades `onsite`/`on-site`/`presencial`, `hybrid`/`híbrido`/`hibrido` y `remote`/`remoto` se muestran como Presencial, Híbrido y Remoto. Otros valores se conservan.

## Consultar resultados
Las ofertas se guardan en `jobradar.db` (SQLite), con una restricción única por URL. Al actualizar una oferta existente se actualizan los datos y la fecha de consulta, manteniendo su estado de seguimiento (`Nueva`, `Guardada`, `Postulé`, etc.). Usa los filtros y abre cada oferta desde su enlace.

## Compatibilidad laboral
Cada oferta recibe un score de 0 a 100: tecnologías 40 puntos, puesto 25, experiencia 20, ubicación/modalidad 10 y antigüedad 5. Cada tecnología del perfil, incluidas las que agregues, se busca en el título y la descripción y cuenta una sola vez. Junior y Semi Senior reciben la puntuación máxima de experiencia; Senior recibe menos y Practicante una puntuación media. Una experiencia desconocida recibe un valor neutral. Lima y el trabajo remoto compatible con Perú puntúan bien; la falta de ubicación o modalidad tampoco descarta una oferta. La fecha ausente suma 3 de los 5 puntos de antigüedad. El salario no participa en el cálculo.

Abre **Personalizar compatibilidad** en la barra lateral para editar puestos, tecnologías, país, ciudad y los cinco pesos. Deben sumar 100. El perfil se guarda en SQLite en este equipo y se aplica al importar ofertas y al volver a cargar el dashboard. **Restaurar perfil inicial** recupera los valores predeterminados. Codex también puede leer `AGENTS.md`, que explica cómo asistir con ajustes de perfil sin tocar las credenciales ni iniciar scraping.

Las etiquetas son **Excelente** (85–100), **Buena** (70–84), **Moderada** (50–69) y **Baja** (0–49). El perfil predeterminado está en `matching.py` (`DEFAULT_PROFILE`) y se puede ampliar allí. En cada carga del dashboard se vuelve a calcular el score para que un cambio del perfil también actualice ofertas existentes. SQLite agrega las columnas de score de forma compatible si la base ya existe.

El dashboard ordena por score e incluye filtros por puntuación mínima, tecnología, experiencia y disponibilidad de salario. Las ofertas sin salario siguen visibles en **Todos** o **No publicado**.

## Validar sin ejecutar scraping
```powershell
python -m unittest discover -s tests -v
python -m py_compile app.py matching.py tests\test_matching.py tests\test_app.py
```

La aplicación no inicia el Actor al abrirse; el scraping requiere pulsar el botón correspondiente.

## Seguridad y uso responsable
- Usa únicamente información pública a la que tengas acceso legítimo.
- Respeta términos y restricciones de cada portal.
- No automatiza postulaciones ni recopila datos privados.
- Los resultados pueden estar desactualizados o dejar de estar disponibles.
