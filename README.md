# Suite local de IA con llama.cpp · v4

Proyecto listo para GitHub para desplegar una app local con tres modos:

- **Chat simple**
- **RAG con citas visibles**
- **Agente SQL sobre CSV**

Esta versión 4 añade:

- **selector de modelo** en la interfaz
- **editor web** de la base de conocimiento
- subida de **TXT / MD / PDF / DOCX / CSV** desde la web
- **fuentes visibles** en las respuestas del modo RAG
- **persistencia del historial** en disco (`data/history.json`)

## Arquitectura

- `llama.cpp` sirve el modelo local mediante API OpenAI-compatible
- la app FastAPI ofrece la interfaz web y la lógica de Chat / RAG / SQL
- Chroma indexa la base de conocimiento para el modo RAG
- DuckDB consulta el CSV para el modo `agentia`

## Estructura

```text
rag-llama-cpp-suite/
├─ app/
│  ├─ main.py
│  └─ static/
├─ docs/
│  ├─ knowledge_base.txt
│  ├─ knowledge_base_store.json
│  ├─ system_prompt_chat.txt
│  ├─ system_prompt_rag.txt
│  └─ system_prompt_agentia.txt
├─ data/
│  ├─ facturas.csv
│  └─ history.json
├─ models/
│  └─ .gitkeep
├─ scripts/
├─ docker-compose.yml
├─ Dockerfile.app
├─ requirements.txt
├─ .env.example
└─ README.md
```

## Requisitos

- Docker Desktop en Windows o Docker Engine + Compose en Linux
- un modelo GGUF compatible en `models/`

Ejemplo recomendado:

- `Llama-3.2-3B-Instruct-Q4_K_M.gguf`

## Puesta en marcha

### 1. Clonar o descomprimir el repo

### 2. Copiar el modelo a `models/`

Ejemplo:

```text
models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
```

### 3. Crear `.env`

Copia `.env.example` a `.env`.

### 4. Arrancar

#### Linux

```bash
cp .env.example .env
docker compose up --build -d
```

#### Windows PowerShell

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

### 5. Abrir la app

- App: `http://localhost:8000`
- llama.cpp: `http://localhost:8080`

## Modos de uso

### Chat simple
Usa el modelo seleccionado sin recuperación adicional.

### RAG
Usa la base de conocimiento indexada en Chroma y muestra las **fuentes utilizadas** al final de cada respuesta.

### Agente SQL
Convierte preguntas a SQL sobre `data/facturas.csv`, ejecuta la consulta con DuckDB y resume el resultado.

## Base de conocimiento

### Opción 1: editar desde la web
En el panel lateral puedes escribir o pegar bloques de texto y guardarlos.

### Opción 2: subir documentos
Desde la web puedes subir:

- `.txt`
- `.md`
- `.pdf`
- `.docx`
- `.csv`

Puedes:

- **añadir** al contenido existente
- **reemplazar** toda la base actual

### Cómo se generan las citas
- texto manual: `Manual · bloque N`
- PDF: `archivo.pdf · página N`
- DOCX/TXT/MD/CSV: `archivo.ext · bloque N`

## Historial persistente

El historial ya no vive solo en el navegador.

Se guarda en:

```text
data/history.json
```

Se mantiene por modo:

- `chat`
- `rag`
- `agentia`

## Dataset CSV

El modo SQL usa por defecto:

```text
data/facturas.csv
```

También puedes sustituirlo desde la web con otro CSV.

## Scripts de ayuda

### Linux

```bash
./scripts/start.sh
./scripts/stop.sh
```

### Windows

```powershell
./scripts/start.ps1
./scripts/stop.ps1
```

## Desarrollo local sin Docker

```bash
pip install -r requirements.txt
python app/main.py
```

Y asegúrate de tener `llama.cpp` sirviendo el modelo en `http://127.0.0.1:8080/v1`.

## Endpoints útiles

- `GET /health`
- `GET /config`
- `GET /models`
- `GET /knowledge-base`
- `PUT /knowledge-base`
- `POST /upload/documents`
- `POST /upload/csv`
- `GET /dataset-info`
- `GET /history`
- `PUT /history`
- `DELETE /history/{mode}`

## Qué mejora esta v4 respecto a la v3

- soporta **DOCX** en la carga documental
- el modo RAG enseña **fuentes visibles**
- el historial queda **persistido en disco**

## Siguiente evolución posible

Una v5 podría añadir:

- autenticación básica
- varios conjuntos de conocimiento
- exportación/importación desde la interfaz
- OCR opcional para PDFs escaneados
- citas con fragmentos resaltados
