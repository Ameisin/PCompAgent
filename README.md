![!\[Cabecera\](./assets/cabecera_thebridge.png)](assets/cabecera_thebridge.png)

# Asistente PcComponentes

<p align="left">
<img src="https://img.shields.io/badge/STATUS-EN%20DESARROLLO-green">
</p> 

[![GitHub stars](https://img.shields.io/github/stars/Ameisin?style=for-the-badge&label=Estrellas&logo=github)](https://github.com/Ameisin/PCompAgent)

**Servicio desplegado:** https://pcompagent.onrender.com (Swagger en [/docs](https://pcompagent.onrender.com/docs), estado en [/health](https://pcompagent.onrender.com/health))


## Índice
* [Descripción del proyecto](#descripción-del-proyecto)
* [Características de la aplicación](#características-de-la-aplicación)
* [Acceso al proyecto](#acceso-al-proyecto)
* [Despliegue con Docker y Render](#despliegue-con-docker-y-render)
* [Tecnologías utilizadas](#tecnologías-utilizadas)
* [Desarrolladores del proyecto](#desarrolladores-del-proyecto)
* [Conclusión](#conclusión)

## Descripción del proyecto
**PCompAgent** es un asistente para elegir componentes de PC: procesador, tarjeta gráfica, placa base, memoria, almacenamiento, fuente de alimentación, caja y refrigeración. A partir del uso y el presupuesto del usuario propone una configuración con piezas **reales** del catálogo, comprueba compatibilidad (socket, tipo de memoria, formato de placa y caja) y precio, y **no da el plan por cerrado hasta que una persona lo aprueba**.

El proyecto se ha construido en tres fases:

1. **Project Break 1 - RAG**: un sistema RAG completo (Retrieval-Augmented Generation) sobre un corpus propio indexado en ChromaDB. Responde preguntas sobre componentes, compatibilidades, guías de compra y requisitos de videojuegos usando solo ese corpus, y se abstiene si no tiene la información.
2. **Project Break 2 - Agente multiagente**: un agente orquestado con **LangGraph** que usa el RAG anterior como una herramienta (*tool*), junto con una búsqueda en el catálogo, una API externa de divisas, herramientas auxiliares y una herramienta multimodal que lee imágenes. Un supervisor reparte el trabajo entre dos especialistas y el plan final pasa por una **revisión humana (HITL, human-in-the-loop)**.
3. **Project Break 3 - MLOps**: ese mismo agente, publicado como servicio. Una **API REST con FastAPI** (con su Swagger), el historial de conversaciones en **PostgreSQL**, una **imagen Docker** con la API, el agente y el RAG dentro, el despliegue en **Render** y un **front Streamlit** que solo habla con la URL pública.

```text
Front Streamlit (en local)
        |  HTTPS, API_BASE_URL = URL de Render
        v
FastAPI + agente PB2 + RAG          <- un solo contenedor en Render
        |  /health  /docs  /ask  /approve  /threads/{id}/messages
        |  DATABASE_URL
        v
PostgreSQL gestionado (Render)
```

El corpus del RAG combina dos formatos:

- **CSV** con el catálogo de componentes (12 categorías) y un CSV de requisitos mínimos y recomendados de videojuegos. Cada fila se convierte en una frase en lenguaje natural con metadatos (categoría, socket, precio, etc.).
- **Markdown** con guías de compra y montaje (elección de CPU, RAM, placa base, fuente, SSD, refrigeración y una guía de montaje de PC gaming).

## Características de la aplicación
### API REST (`api.py`)

La API es la forma de usar el agente desde fuera. Swagger (`/docs`) se genera solo y muestra las rutas y los schemas.

| Método | Ruta | ¿`api_key`? | Qué hace |
|---|---|---|---|
| GET | `/health` | No | Pulso. Comprueba la conexión con Postgres y devuelve `{"status": "ok", "storage": "postgres"}` |
| GET | `/docs` | No | Swagger con los schemas |
| POST | `/ask` | Sí | Un turno del agente |
| POST | `/approve` | Sí | HITL: aprobar o rechazar el plan pendiente |
| GET | `/threads/{thread_id}/messages` | Sí | Historial del hilo leído de Postgres, en orden temporal |

Contrato (modelos Pydantic en `schemas.py`):

- **AskIn:** `pregunta` (1-500 caracteres), `thread_id` (opcional; si no se envía, la API crea uno nuevo) y `auto_aprobar` (por defecto `true`, cómodo para probar en Swagger).
- **AskOut:** `respuesta`, `thread_id`, `done`, `pendiente_hitl`, `error`.
- **ApproveIn:** `thread_id`, `aprobado` (`true` aprueba, `false` rechaza).
- **MessageOut:** `role` (`user` o `assistant`), `content`, `created_at`.

Con `auto_aprobar=true`, si el grafo queda pendiente de aprobación la API cierra el turno sola. Con `auto_aprobar=false`, la respuesta vuelve con `pendiente_hitl=true` y el plan se decide con `POST /approve`.

La `api_key` va como query parameter (`?api_key=...`), para poder probarla en Swagger. Códigos de error:

| Situación | Código |
|---|---|
| Body inválido | **422** |
| Sin `api_key` o clave incorrecta | **401** |
| El servicio no tiene `API_KEY` configurada | **503** |
| Más de `RATE_LIMIT_PER_MINUTE` peticiones por minuto con la misma clave | **429** |
| El turno tarda más de `ASK_TIMEOUT_SECONDS` | **504** |
| Postgres no responde (en `/health`) | **503** |

Cada petición deja una línea de log con método, ruta, `thread_id`, status y `duration_ms`. Los logs no incluyen la `api_key`, la clave de Gemini ni la connection string. CORS solo admite los orígenes de `CORS_ORIGINS`.

### Historial en PostgreSQL

Dos tablas, creadas al arrancar la API (`SQLModel.metadata.create_all`):

- **`conversations`**: una fila por `thread_id`.
- **`messages`**: los mensajes de cada hilo (`role`, `content`, `created_at`), unidos por `thread_id`.

Cada turno que el agente procesa guarda la pregunta y la respuesta en una sola transacción. Las decisiones de HITL también se guardan ("Aprobar plan" o "Rechazar plan" y la respuesta del agente). Dos `thread_id` distintos nunca mezclan mensajes.

El checkpoint del grafo sigue en `MemorySaver`, en la memoria del proceso. El historial sobrevive a un reinicio o a un redeploy; un plan que estaba pendiente de aprobación en ese momento, no. Por eso el servicio arranca un solo proceso de uvicorn.

### Agente multiagente (LangGraph)

```text
START -> supervisor --+-- requisitos ---+
                      +-- componentes --+--> supervisor -> ...
                      +-- sintetizar ---+
                FINISH --+-- aplicar (pausa: la persona aprueba o rechaza) -> END
                         +-- END (faltan presupuesto o uso: se pregunta al usuario)
```

- **Supervisor**: elige el siguiente paso con el LLM. Si contesta algo que no tiene sentido, decide una regla en Python. Tiene un tope de vueltas (`MAX_ITER`).
- **Especialista `requisitos`**: traduce el pedido a requisitos técnicos y a un reparto del presupuesto. Si hace falta, lee la ficha de una imagen o convierte la moneda.
- **Especialista `componentes`**: busca piezas reales del catálogo y comprueba que sean compatibles entre sí.
- **`sintetizar`**: junta las notas en un plan con viñetas. Python suma los precios y avisa si se pasa del presupuesto.
- **`aplicar` (HITL)**: solo se ejecuta tras la decisión humana. Si se aprueba, la conversación queda cerrada (`done=True`). Si se rechaza, el plan se vacía y el motivo se tiene en cuenta en el siguiente turno.
- **Límites decididos en Python**: `MAX_ITER` (vueltas del supervisor), `max_steps` (llamadas a tools por especialista) y `max_turns` (mensajes por conversación).

### Herramientas del agente
Todas están en una lista de herramientas permitidas (`src/tools/__init__.py`). El LLM propone la llamada, pero el código valida los argumentos y bloquea cualquier herramienta que no esté registrada.

| Categoría | Tool | Qué hace |
|---|---|---|
| RAG completo | `RAG_consultar_catalogo` | Llama a `responder()` del RAG del PB1: respuesta basada en el corpus con sus fuentes, o abstención |
| Catálogo | `buscar_componentes` | Productos reales del CSV por categoría y rango de precio, con sus especificaciones |
| API externa | `convertir_divisa` | [Frankfurter](https://frankfurter.dev) (tipos de cambio del BCE, sin clave). Si no hay red usa `data/divisas_fallback.json` |
| Auxiliares | `calcular_total_build`, `hora_actual` | Suma de la configuración frente al presupuesto, y fecha y hora |
| Multimodal | `describir_imagen` | Gemini lee `assets/imagen_demo.jpg` (ficha técnica de prueba) u otra imagen de `assets/` |

### RAG (Project Break 1)
- **Respuestas ancladas al corpus**: el LLM solo utiliza los fragmentos recuperados y cita la fuente de cada dato.
- **Abstención**: ante preguntas fuera de dominio el asistente indica que no tiene esa información en lugar de inventar.
- **Compatibilidad entre piezas**: el corpus incluye tablas derivadas (microarquitectura -> socket, socket -> tipo de memoria, tipo de caja -> formatos de placa admitidos).
- **Requisitos de videojuegos**: requisitos mínimos y recomendados de más de 2.000 juegos publicados desde 2019.

### Procesamiento de datos
Un área de los datos del corpus ha sido procesada para **favorecer la eficiencia en el consumo de tokens** del modelo LLM. 

Los datos se han obtenido de la **[página web oficial de Intel](https://www.intel.la/content/www/xl/es/gaming/resources/how-to-build-a-gaming-pc.html)**. Se han descargado todas las páginas con contenido relevante para el proyecto en formato **HTML**. Después, se ha desarrollado un script, `convertir_html_a_markdown`, para **convertir todos los archivos en HTML a Markdown**. 

El modelo LLM podría leer el archivo en formato HTML, pero además de leer la información crucial, leería toda la información del estilo visual, la estructura y semántica compleja, multimedia y recursos embebidos, scripts, metadatos y comportamiento. Esa información no es útil, **podría encaminar a errores** y sobre todo, **costar más cantidad de tokens de lectura** de los necesarios. 

### Front Streamlit (`front/streamlit.py`)
Es un cliente HTTP de la API: no importa el grafo ni ejecuta tools.

- Estado del servicio en la barra lateral (`/health`): disponible o no, y el almacenamiento (`postgres`). Si Render tiene el servicio dormido, espera hasta 90 s a que despierte.
- Chat que hace `POST /ask` con `auto_aprobar=false`.
- Historial leído de `GET /threads/{thread_id}/messages`, es decir, de Postgres.
- Botones **Aprobar** y **Rechazar** cuando hay un plan pendiente, que llaman a `POST /approve`.
- `thread_id` visible; **Nueva conversación** empieza otro hilo.

La interfaz del PB2 (`app.py`) sigue disponible para usar el agente en local sin la API.

### CLI
| Comando | Descripción |
|---|---|
| `python main.py --prepare` | Carga, limpia, fragmenta y vectoriza el corpus (`output/embeddings.json`) |
| `python main.py --index [--recreate-index]` | Indexa los embeddings en ChromaDB |
| `python main.py --query "pregunta" [--top-k N]` | Solo retrieval: fragmentos recuperados y su contexto |
| `python main.py --ask "pregunta" [--top-k N]` | RAG completo: respuesta del LLM con fuentes y métricas |
| `python main.py --eval` | Barrido de varios valores de K sobre las preguntas de evaluación |
| `python -m src.cli --interactivo` | El agente en la terminal; con un plan pendiente se escribe `aprobar` o `rechazar` |
| `python -m src.verificar_grafo` | Comprobaciones del grafo, el HITL y las tools sin llamar a la API |
| `python verificar_despliegue.py [--url URL]` | Comprobaciones del repositorio y prueba de humo de la API (ver más abajo) |

### Configuración
- **`config.py`** (RAG): rutas, corpus, chunking, embeddings, `TOP_K` y modelo de generación.
- **`src/config_grafo.py`** (agente): modelo del agente, límites (`MAX_ITER`, `MAX_STEPS_DEFAULT`, `MAX_TURNS_DEFAULT`) y rutas de las tools. El modelo se puede cambiar sin tocar código con `AGENTE_GEMINI_MODEL` y `AGENTE_RAG_MODEL`.
- **Variables de entorno de la API** (`.env` en local, panel de Render en producción):

| Variable | Para qué |
|---|---|
| `GEMINI_API_KEY` | Clave de Google AI Studio (agente, RAG e imagen) |
| `DATABASE_URL` | Conexión a PostgreSQL. Sin ella la API no arranca |
| `API_KEY` | Clave que piden las rutas protegidas (`?api_key=`) |
| `CORS_ORIGINS` | Orígenes permitidos, separados por comas |
| `ASK_TIMEOUT_SECONDS` | Tiempo máximo de un turno (por defecto 300) |
| `RATE_LIMIT_PER_MINUTE` | Peticiones por minuto y clave (por defecto 30) |

> ⚠️ Si cambias el modelo de embeddings, `CHUNK_SIZE` o `MAX_CHUNKS`, regenera el índice con `python main.py --index --recreate-index`.

## Acceso al proyecto
### Requisitos

- **Python 3.10 o superior** (el proyecto se ha desarrollado con Python 3.14).
- **Git** para clonar el repositorio.
- **Docker Desktop**, para Postgres en local y para construir la imagen.
- **Clave de API de Gemini** (Google AI Studio). Puedes obtenerla en https://aistudio.google.com/apikey.
- Conexión a internet para llamar a la API de Gemini y a la API de divisas.

### Entorno virtual

1. Clona el repositorio:

   ```bash
   git clone https://github.com/Ameisin/PCompAgent.git
   cd PCompAgent
   ```

2. Crea y activa el entorno virtual.

   Windows (PowerShell):
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

   Linux / macOS:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   ```

3. Instala las dependencias:

   ```bash
   python -m pip install -r requirements.txt
   ```

4. Copia la plantilla de variables y complétala (ver la tabla de variables de arriba):

   ```bash
   cp .env.example .env
   ```

   > El fichero `.env` está en `.gitignore` y en `.dockerignore`: nunca se sube al repositorio ni entra en la imagen.

5. El índice de ChromaDB ya viene en el repositorio (`chroma/`). Solo hace falta regenerarlo si cambia el corpus:

   ```bash
   python main.py --prepare
   python main.py --index --recreate-index
   ```

### PostgreSQL en local

La API necesita un Postgres de verdad, también en local. Lo levantamos en un contenedor:

```bash
docker run --name pcompagent-pg -e POSTGRES_PASSWORD=123456 -d -p 5432:5432 postgres
```

En el `.env`, el host de `DATABASE_URL` depende de dónde corra la API:

```text
# API con uvicorn en el PC
DATABASE_URL=postgresql://postgres:123456@127.0.0.1:5432/postgres

# API dentro de Docker (Windows / macOS)
DATABASE_URL=postgresql://postgres:123456@host.docker.internal:5432/postgres
```

Si el contenedor de Postgres se para (por ejemplo, al reiniciar Docker Desktop), se vuelve a arrancar con `docker start pcompagent-pg`. Las tablas las crea la API al arrancar.

### Arrancar la API en local

```bash
python -m uvicorn api:app --reload
```

- Swagger: http://127.0.0.1:8000/docs. En las rutas protegidas: *Try it out* y la `api_key` en el campo de query.
- Health: http://127.0.0.1:8000/health

### Arrancar el front

```bash
cp front/.env.example front/.env
streamlit run front/streamlit.py
```

En `front/.env`, `API_BASE_URL` es la URL de la API (`http://127.0.0.1:8000` en local, la de Render en la demo) y `API_KEY` la misma clave que tiene el servicio.

### Pruebas

```bash
python -m unittest tests.test_api      # API: contrato, 401, 429, 504, HITL (sin LLM ni Postgres)
python -m src.verificar_grafo          # grafo y tools (sin LLM)
python verificar_despliegue.py         # repositorio: Dockerfile, variables, RAG dentro, sin secretos
```

`verificar_despliegue.py --url URL` hace la prueba de humo contra una API en marcha (`/health`, `/docs`, 401 sin clave e historial). Con `--ask --thread ID` lanza además un turno real (gasta cuota de Gemini) y comprueba que queda guardado. La `api_key` la lee de la variable `API_KEY` del `.env`.

### Estructura del proyecto

```
PCompAgent/
├── README.md
├── requirements.txt
├── Dockerfile                   # imagen: API + agente + RAG
├── .dockerignore                # fuera de la imagen: .env, .venv, .git, output/...
├── .env.example                 # plantilla de variables de entorno
├── .gitignore
├── api.py                       # API FastAPI: rutas, api_key, rate limit, timeout, CORS, logs
├── schemas.py                   # contrato Pydantic: AskIn, AskOut, ApproveIn, MessageOut
├── verificar_despliegue.py      # comprobaciones del repo y prueba de humo de la API
├── app.py                       # interfaz Streamlit del PB2 (agente en local, sin API)
├── config.py                    # configuración del RAG
├── main.py                      # CLI del RAG: prepare / index / query / ask / eval
├── load.py, clean.py, chunk.py, embed.py, index.py, retrieve.py,
├── context.py, prompt.py, generate_rep.py, response.py, logic.py
│                                # pipeline del RAG (logic.responder es su API interna)
├── eval_retrival.py, verificar.py, gemini_auto.py, convertir_html_a_markdown.py
│
├── front/
│   ├── streamlit.py             # front del PB3: cliente HTTP de la API
│   └── .env.example             # API_BASE_URL y API_KEY del front
├── src/                         # agente multiagente (PB2) + persistencia (PB3)
│   ├── graph.py                 # StateGraph: supervisor, especialistas, sintetizar, aplicar (HITL)
│   ├── agent.py                 # procesar_turno / aprobar_plan
│   ├── state.py, guardrails.py, llm.py, config_grafo.py, registro_tools.py, cli.py
│   ├── verificar_grafo.py       # comprobaciones sin API
│   ├── db.py                    # engine de SQLModel y creación de tablas
│   ├── models.py                # tablas Conversation y Message
│   ├── repository.py            # guardar y leer el historial
│   └── tools/                   # allowlist + RAG, catálogo, divisas, auxiliares, imagen
├── tools/
│   ├── tools.py                 # funciones de catálogo y presupuesto que usan las tools
│   └── agent_rag_tools.py       # prototipo inicial (no se usa en el agente final)
├── tests/
│   ├── test_api.py              # tests de la API sin LLM ni Postgres
│   └── test_repository.py       # tests del historial (pytest, SQLite en memoria)
├── test_aislamiento.py          # prueba contra un Postgres real: dos hilos no se mezclan
├── test_integracion_api.py      # prueba contra un Postgres real: /ask y /approve guardan el turno
│
├── data/
│   ├── csv/                     # catálogo de componentes + requisitos de videojuegos
│   ├── md/                      # guías de compra y montaje en Markdown
│   └── divisas_fallback.json    # tipos de cambio de respaldo
├── assets/                      # cabecera e imagen_demo.jpg (tool multimodal)
├── queries/                     # preguntas de evaluación del RAG
├── entregables/                 # informes del equipo
├── output/                      # embeddings.json (no entra en la imagen)
└── chroma/                      # índice ChromaDB, ya construido (entra en la imagen)
```

### Fuentes del corpus

| Fuente | Formato | Contenido | Enlace |
|---|---|---|---|
| Dataset de componentes de PC (PCPartPicker) | CSV | 12 categorías de componentes con precio y especificaciones | [PCPartPicker](https://www.kaggle.com/datasets/baraazaid/pc-video-game-requirements-v2) |
| Dataset de requisitos de videojuegos | CSV | Requisitos mínimos y recomendados por juego | [Kaggle](https://www.kaggle.com/datasets/baraazaid/pc-video-game-requirements-v2) |
| Guías de compra y montaje | Markdown | 7 guías (CPU, RAM, placa base, fuente, SSD, refrigeración, montaje) | [Intel](https://www.intel.la/content/www/xl/es/gaming/resources/how-to-build-a-gaming-pc.html) |
| Tipos de cambio | API JSON | Conversión de moneda (tipos del Banco Central Europeo) | [Frankfurter](https://frankfurter.dev) |

Todos los datos son públicos y se utilizan con fines educativos. La imagen de `assets/imagen_demo.jpg` es una ficha técnica creada para el proyecto.

### Preguntas de ejemplo

- Ya tengo un Ryzen con socket AM4, ¿qué placa base y RAM me recomiendas por menos de 150 USD?
- Quiero un PC gaming para jugar a 1080p con 60 fps estables, presupuesto de 700 USD.
- Mira la ficha técnica de la imagen y dime qué placa base y RAM compatibles me recomiendas.
- ¿Qué requisitos recomendados tiene Cyberpunk 2077?
- ¿Cuál es la capital de Francia? *(fuera de dominio: el asistente debe abstenerse)*

## Despliegue con Docker y Render

### Imagen Docker

Una sola imagen con la API, el agente, el corpus (`data/`) y el índice del RAG (`chroma/`). El índice entra **ya construido**: construirlo en el `docker build` necesitaría la clave de Gemini dentro de la imagen y miles de llamadas de embeddings. El proceso escucha en `0.0.0.0` y en el puerto `${PORT:-8000}`, que en Render inyecta el propio servicio.

```bash
docker build -t pcompagent .
docker run --rm --name pcompagent-api -p 8000:8000 --env-file .env pcompagent
```

Con Postgres en el contenedor `pcompagent-pg` y `DATABASE_URL` con `host.docker.internal`. Los secretos llegan en el `docker run` (`--env-file`), nunca dentro de la imagen. Tras cambiar código hay que volver a hacer `docker build`.

### Render

1. **New > Postgres** (plan Free) y copiar su **Internal Database URL**.
2. **New > Web Service** desde este repositorio, rama `main`, entorno **Docker**, en la misma región que la base de datos. Health Check Path: `/health`.
3. Variables en el panel de **Environment**: `DATABASE_URL` (la Internal Database URL), `API_KEY`, `GEMINI_API_KEY`, `CORS_ORIGINS`, `ASK_TIMEOUT_SECONDS` y `RATE_LIMIT_PER_MINUTE`. Ninguna va en el repositorio.
4. Auto-deploy activado: cada push a `main` construye la imagen y la publica.

Comprobación en la URL pública:

```bash
python verificar_despliegue.py --url https://pcompagent.onrender.com --ask --thread prueba-vida-1
# redeploy en Render (Manual Deploy) y, cuando esté Live:
python verificar_despliegue.py --url https://pcompagent.onrender.com --thread prueba-vida-1
```

Si el segundo comando sigue mostrando los mensajes del turno, el historial ha sobrevivido al redeploy.

> El plan Free de Render duerme el servicio tras 15 minutos sin tráfico; la primera petición tarda cerca de un minuto en despertarlo. Antes de una demo conviene abrir `/health`.

## Tecnologías utilizadas

| Área | Tecnología | Uso en el proyecto |
|---|---|---|
| Lenguaje | **Python 3.10+** | Todo el proyecto |
| API | **FastAPI** + **Pydantic** + **uvicorn** | Rutas, contrato, Swagger y servidor |
| Base de datos | **PostgreSQL** + **SQLModel** + **psycopg** | Historial de conversaciones |
| Contenedor | **Docker** | Imagen con la API, el agente y el RAG |
| Despliegue | **Render** | Web Service con la imagen y Postgres gestionado |
| Agente | **LangGraph** | Grafo multiagente, `MemorySaver` e `interrupt_before` (HITL) |
| LLM del agente | **LangChain** (`langchain-google-genai`) · modelo `gemini-3.1-flash-lite` | Supervisor, especialistas y tools |
| Carga y chunking | **LangChain** (`langchain-core`, `langchain-community`, `langchain-text-splitters`) | `Document`, loaders y splitters |
| Datos tabulares | **pandas** | Lectura y filtrado de los CSV del catálogo |
| Embeddings | **Google GenAI SDK** (`google-genai`) · modelo `gemini-embedding-001` | Vectorización de chunks y consultas |
| Base vectorial | **ChromaDB** | Índice persistente con distancia coseno y metadatos |
| Generación del RAG | **Gemini** (`gemini-3-flash-preview`) | Respuesta anclada al contexto en `main.py --ask` |
| Multimodal | **Google GenAI SDK** | Lectura de imágenes en la tool `describir_imagen` |
| API externa | **Frankfurter** + `requests` | Conversión de moneda con respaldo local |
| Front | **Streamlit** + `requests` | Cliente HTTP de la API |
| Configuración | **python-dotenv** | Variables desde `.env` |
| Utilidades | **BeautifulSoup4** | Conversión de guías HTML a Markdown |
| Control de versiones | **Git + GitHub** | Ramas `main` / `develop` / `feature/*` / `fix/*` y pull requests |

## Desarrolladores del proyecto
 - Mario Bac Díaz (github: Ameisin)
 - Javier (github: TermiJP)
 - Jaime Pérez (github: JaimePVillanueva)

## Conclusión

PCompAgent ha pasado de ser un RAG que responde preguntas sueltas a un agente que monta configuraciones completas, y de ahí a un servicio publicado. El RAG del PB1 sigue siendo la base del conocimiento, como una tool más del grafo multiagente del PB2, y ese grafo responde ahora detrás de una API con su contrato, su historial en Postgres y su URL pública. El front solo habla HTTP con esa URL.

### Qué hemos aprendido

- **El corpus manda.** La mayor parte del esfuerzo del RAG no estuvo en el LLM sino en preparar los datos. Un retrieval mediocre no se arregla con un prompt mejor.
- **El modelo propone, Python decide.** Los límites, la lista de herramientas permitidas, la suma del presupuesto y el cierre del plan los decide el código, no el LLM.
- **El contrato primero.** Fijar rutas, bodies y códigos antes de programar la API nos permitió repartir el trabajo (API, Postgres, seguridad y front) sin pisarnos, y que el front no necesite saber nada del grafo.
- **El disco del contenedor es efímero.** Lo que tiene que sobrevivir a un redeploy (el historial) vive en Postgres; lo que se puede reconstruir (el índice) viaja en la imagen; los secretos, solo en las variables del servicio.
- **Integrar pronto y probar juntos.** Los fallos más difíciles de esta fase no salieron de ninguna parte por separado, sino de los merges entre ramas. Probar `develop` en Docker antes de llevarlo a `main` nos los descubrió a tiempo.

### Limitaciones actuales

- El checkpoint del grafo está en memoria (`MemorySaver`): un reinicio del servicio pierde el plan que estuviera pendiente de aprobación, aunque el historial se conserva.
- Con la capa gratuita de Gemini un turno tarda 2-3 minutos y a veces el modelo no está disponible (503 por alta demanda).
- El plan Free de Render duerme el servicio y tiene poca RAM; el Postgres Free caduca a los 30 días.
- Los precios y el catálogo son una foto fija del dataset, y el índice vectorial no contiene todas las categorías del catálogo.

---
