# Informe de decisiones - Project Break 3: PCompAgent publicado

En el PB2 construimos un agente multiagente que monta configuraciones de PC con piezas reales del catálogo y no cierra el plan hasta que una persona lo aprueba. En este PB3 lo hemos sacado de nuestra máquina: el mismo agente responde ahora por una API REST con FastAPI, guarda el historial en PostgreSQL, viaja en una imagen Docker y está desplegado en Render. El front de Streamlit sigue en local y solo habla con esa URL.

El informe del PB2 está en `entregables/informe_decisiones_pb2.md`.

**URL del servicio:** https://pcompagent.onrender.com (Swagger en `/docs`, estado en `/health`).

## 1. Sistema desplegado

```text
Front Streamlit (front/streamlit.py, en nuestro PC)
   |  HTTPS  ·  API_BASE_URL = https://pcompagent.onrender.com  ·  ?api_key=...
   v
Render Web Service (plan Free): un contenedor Docker
   FastAPI (api.py)
     |-- /health  /docs                              (públicas)
     |-- /ask  /approve  /threads/{id}/messages      (api_key, rate limit, timeout, logs)
     v
   agente PB2 (src/graph.py, checkpoint en MemorySaver)
     |-- tools: RAG (logic.responder + chroma/), catálogo CSV, divisas, auxiliares, imagen
     |
     |-- DATABASE_URL ------> Render PostgreSQL (plan Free): historial
     |-- GEMINI_API_KEY ----> Gemini: agente, generación del RAG, embeddings de la consulta, imagen
     '-- HTTPS -------------> Frankfurter: tipos de cambio (con respaldo local)
```

El RAG no es un servicio aparte. El índice de ChromaDB (`chroma/`) y el corpus (`data/`) entran en la imagen con el `COPY` del Dockerfile, y la tool lo consulta dentro del mismo proceso.

## 2. Contrato: qué es público y qué lleva api_key

| Método | Ruta | api_key | Qué hace |
|---|---|---|---|
| GET | `/health` | No | Comprueba que Postgres responde y devuelve `{"status": "ok", "storage": "postgres"}` |
| GET | `/docs` | No | Swagger con los schemas |
| POST | `/ask` | Sí | Un turno del agente (`AskIn` -> `AskOut`) |
| POST | `/approve` | Sí | HITL: aprobar o rechazar el plan pendiente (`ApproveIn` -> `AskOut`) |
| GET | `/threads/{thread_id}/messages` | Sí | Historial del hilo leído de Postgres (`list[MessageOut]`) |

`/health` y `/docs` son públicas: Render usa `/health` como health check, y cualquiera puede ver el contrato en Swagger. Todo lo que gasta LLM o lee conversaciones necesita la clave. Los códigos son los del Sprint 15:

- sin clave o con una clave incorrecta, **401**;
- sin `API_KEY` configurada en el servicio, **503**;
- body inválido, **422**;
- más de `RATE_LIMIT_PER_MINUTE` peticiones por minuto con la misma clave, **429**;
- un turno que pasa de `ASK_TIMEOUT_SECONDS`, **504**.

Lo hemos comprobado en la URL pública: `/health` y `/docs` dan 200, y `/ask` y `/threads/.../messages` sin clave dan 401. El 429 y el 504 los cubren los tests de la API (`tests/test_api.py`) y se ven en local bajando `RATE_LIMIT_PER_MINUTE` y `ASK_TIMEOUT_SECONDS`.

## 3. Datos: qué hay en Postgres y qué se pierde al reiniciar

Usamos dos tablas, que la API crea al arrancar con `SQLModel.metadata.create_all`:

| Tabla | Columnas | Qué guarda |
|---|---|---|
| `conversations` | `thread_id` (clave primaria), `created_at` | Una fila por conversación |
| `messages` | `id`, `thread_id` (clave foránea), `role`, `content`, `created_at` | Cada mensaje del usuario y del asistente |

Cada turno que el agente procesa guarda la pregunta y la respuesta en una sola transacción: o se guardan las dos o ninguna. Las decisiones de HITL también quedan en el historial ("Aprobar plan" o "Rechazar plan" y la respuesta del agente). Un turno que el agente no llega a procesar, por ejemplo por un error de Gemini o por el límite de `max_turns`, no se guarda. Dos `thread_id` distintos nunca mezclan mensajes.

El checkpoint del grafo sigue en `MemorySaver`, en la memoria del proceso de uvicorn. Si Render reinicia el contenedor (redeploy, cambio de variables, caída o cuando el plan Free lo duerme), se pierde el estado interno del grafo. Un plan que estaba esperando aprobación desaparece y `/approve` responde que no hay nada pendiente. El usuario conserva su historial, pero tiene que volver a pedir el plan. Por eso arrancamos un solo proceso de uvicorn: con varios, cada uno tendría su propia memoria y un `/approve` podría llegar a un proceso que no conoce el plan. Llevar el checkpoint a Postgres resolvería esto, pero queda fuera del alcance del proyecto.

## 4. Prueba de vida

Hicimos la prueba contra la URL pública con `verificar_despliegue.py`, que lee la API key de demo del `.env` y no la imprime.

**1. Turno** (29/11/2026, 22:47:53, hora de España):

```text
python verificar_despliegue.py --url https://pcompagent.onrender.com --ask --thread prueba-vida-1

  GET /health -> 200 {'status': 'ok', 'storage': 'postgres'} (0.4 s)
  GET /docs -> 200 (0.3 s)
  POST /ask sin clave -> 401
  GET /threads/prueba-vida-1/messages sin clave -> 401
  POST /ask -> 200 en 107 s: done=True pendiente_hitl=False error=None
     - Placa base: ASRock B450M/ac R2.0 (74.99 USD)
     - RAM: Patriot Viper 4 Blackout 16 GB (2x8 GB) (40.99 USD)
  GET /threads/prueba-vida-1/messages -> 200, 2 mensajes
     [user] 2026-11-29T21:47:53.095685Z Ya tengo un Ryzen con socket AM4, ¿qué placa base y RAM me recomiendas por menos de 150 USD?
     [assistant] 2026-11-29T21:47:53.095791Z Para actualizar tu equipo con socket AM4 ...
```

**2. Redeploy:** *Manual Deploy* en Render, que quedó *Deployed* el 29/11/2026 a las 22:50:49 (GMT+1), tres minutos después del turno.

**3. El historial sigue después del redeploy:**

```text
python verificar_despliegue.py --url https://pcompagent.onrender.com --thread prueba-vida-1

  GET /health -> 200 {'status': 'ok', 'storage': 'postgres'} (0.4 s)
  GET /threads/prueba-vida-1/messages -> 200, 2 mensajes (0.4 s)
     [user] 2026-11-29T21:47:53.095685Z Ya tengo un Ryzen con socket AM4, ¿qué placa base y RAM ...
     [assistant] 2026-11-29T21:47:53.095791Z Para actualizar tu equipo con socket AM4 ...
OK
```

El contenedor es nuevo, pero los dos mensajes siguen ahí con la misma marca de tiempo: el historial vive en Postgres y no en el contenedor. La respuesta usa piezas reales del catálogo (las mismas que en las pruebas del PB2), así que las tools y el RAG funcionan dentro de la imagen.

Antes de Render hicimos la misma prueba en local, con la imagen Docker y Postgres en otro contenedor: un turno real de 177 s con `done=True`, y 2 mensajes guardados.

## 5. Conclusiones de arquitectura y coste

**Piezas.** Son tres:
- un front Streamlit en local;
- un Web Service de Render con una sola imagen (API, agente y RAG);
- un PostgreSQL gestionado de Render.

La API va en un solo contenedor porque el agente, las tools y el índice se usan en el mismo turno y en el mismo proceso. Separarlos en servicios añadiría red, latencia, coste y otro deploy, sin aportar nada para un producto de este tamaño.

El índice va ya construido en `chroma/`. Construirlo en el `docker build` o al arrancar necesitaría la clave de Gemini dentro de la imagen y miles de llamadas de embeddings, que agotarían la cuota gratuita y alargarían cada arranque. La contrapartida es que si cambia el corpus hay que regenerar el índice en local, hacer commit y redesplegar.

Para que la imagen fuera viable quitamos `torch`, `torchvision`, `transformers` y `sentence-transformers` de `requirements.txt`. Solo se usaban para los embeddings locales opcionales del PB1 y en Linux arrastran varios GB de librerías de CUDA. Sin ellos, la imagen pesa unos 1,9 GB.

**Límite que hemos notado: la latencia y la disponibilidad del LLM.** Un turno completo hace unas 10-15 llamadas a Gemini en la capa gratuita, espaciadas para no pasar del límite de peticiones por minuto. En Render el turno de la prueba tardó **107 s** y en local **177 s**.

En la demo eso significa que, después de enviar una pregunta desde el front, hay que esperar casi dos minutos sin respuesta parcial. Por eso dejamos `ASK_TIMEOUT_SECONDS=300` y el front espera 330 s.

Además, en una de las pruebas en local Gemini devolvió **503 UNAVAILABLE** ("This model is currently experiencing high demand"). El servicio estaba bien, pero el turno terminó con error y no se guardó. Nuestro código reintenta, pero no puede hacer nada si el modelo no está disponible.

No hemos llegado a notar el arranque en frío: en nuestras pruebas `/health` respondía en 0,4 s. Aun así, el plan Free duerme el servicio tras 15 minutos sin tráfico, así que antes de la presentación abrimos `/health` con un minuto de margen.

**Escalado.** Con más usuarios, lo primero sería:
- subir de plan el Web Service, para tener más RAM y CPU y que no se duerma;
- pasar Gemini a un plan de pago, para quitar el límite de peticiones por minuto, que es el verdadero cuello de botella.

No montamos varias réplicas ni colas. El `MemorySaver` vive en un proceso, y con varias réplicas los planes pendientes se perderían entre ellas. Antes habría que llevar el checkpoint a Postgres.

**Dos facturas (orden de magnitud).**
- **Infra:** ahora mismo 0 USD, porque el Web Service y el Postgres son Free. El Postgres Free caduca a los 30 días. Para tener un servicio que no duerma y una base de datos permanente:
  - Web Service Starter, unos 7 USD al mes;
  - un Postgres básico, unos 6-20 USD al mes según el tamaño;
  - en total, del orden de **15-25 USD al mes**.
- **Tokens de un `/ask`:** estimamos unos 30.000 tokens de entrada y 3.000 de salida por turno completo, por las 10-15 llamadas con el historial y los resultados de las tools. Con `gemini-3.1-flash-lite`, a unos 0,25 USD por millón de tokens de entrada y 1,50 USD por millón de salida, sale a **alrededor de 1 céntimo por turno**. En la capa gratuita no pagamos, pero el límite real es el número de peticiones por minuto y por día.

## 6. Conclusiones de CI/CD

**Qué comprobaríamos antes de cada deploy.** Dos cosas, sin llamar al LLM:
- **Los tests:**
  - `python -m unittest tests.test_api` (18 tests, con el agente y Postgres simulados);
  - `python -m src.verificar_grafo`;
  - `python verificar_despliegue.py`, que revisa el Dockerfile, las variables de `.env.example`, que el RAG esté en la imagen y que no haya secretos versionados.
- **Un `docker build`.**

Los dos fallos más serios de este proyecto (sección 7) los habría parado este paso. No hemos montado GitHub Actions, pero sería un workflow con estos dos jobs en cada PR a `develop`.

**Dónde están los secretos.** `GEMINI_API_KEY`, `API_KEY` y `DATABASE_URL` están solo en dos sitios:
- en el `.env` local de cada uno, que está en `.gitignore` y en `.dockerignore`;
- en el panel *Environment* del servicio de Render.

No van al repositorio porque cualquiera con acceso podría gastar nuestra cuota o leer la base de datos, y un secreto que llega al historial de git sigue ahí aunque se borre después. Tampoco van a los logs: la API quita la query string (donde va `api_key`) del access log, y nuestra línea por petición solo guarda método, ruta, `thread_id`, status y `duration_ms`. Para el despliegue usamos una `API_KEY` de demo distinta de la de desarrollo.

**Cómo desplegamos.** Integramos con PRs en `develop`. Cuando `develop` levanta la API en Docker en local y pasa `verificar_despliegue.py`, hacemos una PR de `develop` a `main`. Render tiene auto-deploy sobre `main`: cada merge construye la imagen y la publica.

Un rollback, en nuestro caso, es volver al deploy anterior desde la pestaña *Events* de Render, o revertir el commit en `main` para que Render redespliegue la versión buena. El historial no se ve afectado, porque está en Postgres.

**Desarrollo frente a producción.** El código y la imagen son los mismos; cambian las variables:

| | En local | En Render |
|---|---|---|
| Postgres | Un contenedor Docker (`127.0.0.1` con uvicorn, `host.docker.internal` desde el contenedor de la API) | La *Internal Database URL* del Postgres gestionado |
| `API_KEY` | La de desarrollo de cada uno | La de demo |
| `RATE_LIMIT_PER_MINUTE` y `ASK_TIMEOUT_SECONDS` | Valores bajos para probar el 429 y el 504 | Valores holgados: 30 y 300 s |

## 7. Tres fallos y qué haríamos después

1. **Los merges entre ramas rompieron cosas que funcionaban por separado.** Hubo tres casos:
   - Al resolver el conflicto de `api.py` entre la parte de Postgres y la de seguridad, se perdió toda la integración con la base de datos: no había historial ni ruta `/messages`.
   - La parte de seguridad usaba un logger que no estaba definido, y todas las rutas devolvían 500, incluida `/health`.
   - Un merge antiguo de `main` a `develop` había dejado roto el `app.py` del PB2.

   Lo detectamos al probar `develop` en Docker, no antes. **Después:** un CI que pase los tests y el `docker build` en cada PR, y no mergear una PR sin pasar los tests en local.
2. **Dependemos de la capa gratuita de Gemini.** Los turnos tardan casi dos minutos y en algún momento el modelo no estaba disponible (503). En una demo eso es el punto más frágil del sistema. **Después:** una clave de pago para la demo, un modelo de respaldo configurado con `AGENTE_GEMINI_MODEL` y medir los tokens reales por turno.
3. **Un reinicio pierde el plan pendiente de aprobación,** porque el checkpoint del grafo está en `MemorySaver`. Si Render redespliega o duerme el servicio mientras alguien decide si aprueba el plan, ese plan desaparece aunque el historial se conserve. **Después:** un checkpointer de LangGraph sobre el mismo Postgres, que además permitiría tener más de una réplica.

También tuvimos errores de configuración que nos costaron tiempo, aunque se resolvían con una línea:
- `DATABASE_URL` mal copiada en Render (con `https://`);
- `GEMINI_API_KEY` vacía en el `.env`;
- el contenedor de Postgres local parado tras reiniciar Docker Desktop.

Ahora `verificar_despliegue.py` y los mensajes de error de la API los hacen más fáciles de detectar.
