import csv
import io
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

import chromadb
import duckdb
import httpx
import uvicorn
from docx import Document as DocxDocument
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from openai import AsyncOpenAI
from pydantic import BaseModel
from pypdf import PdfReader
from websockets.exceptions import ConnectionClosed

BASE_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "docs"
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = Path(__file__).resolve().parent / "static"

DEFAULT_MODE = os.getenv("APP_MODE", "rag").strip().lower()
DEFAULT_MODEL = os.getenv("MODEL_FILE", "Llama-3.2-3B-Instruct-Q4_K_M.gguf")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.6"))
TOP_P = float(os.getenv("TOP_P", "0.9"))
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "512"))
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "2"))
KB_STORE_FILE = DOCS_DIR / "knowledge_base_store.json"
KB_FILE = DOCS_DIR / "knowledge_base.txt"
CSV_FILE = DATA_DIR / "facturas.csv"
HISTORY_FILE = DATA_DIR / "history.json"
VALID_MODES = {"chat", "rag", "agentia"}
MODE_LABELS = {
    "chat": "Chat simple",
    "rag": "RAG",
    "agentia": "Agente SQL",
}
MODE_DESCRIPTIONS = {
    "chat": "Conversación general usando solo el modelo seleccionado.",
    "rag": "Busca contexto en la base de conocimiento y muestra también las fuentes utilizadas.",
    "agentia": "Traduce preguntas a SQL sobre el CSV cargado, ejecuta la consulta y resume el resultado.",
}

app = FastAPI(title="RAG + llama.cpp suite v4")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

client = AsyncOpenAI(base_url=LLM_BASE_URL, api_key="not-needed")
chroma_client = chromadb.Client()
collection = chroma_client.get_or_create_collection("knowledge-base")


class KnowledgeBasePayload(BaseModel):
    text: str


class HistoryPayload(BaseModel):
    history: Dict[str, List[dict]]


def read_text_file(path: Path, fallback: str) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return fallback


SYSTEM_PROMPTS = {
    "chat": read_text_file(DOCS_DIR / "system_prompt_chat.txt", "Eres un asistente útil y claro."),
    "rag": read_text_file(DOCS_DIR / "system_prompt_rag.txt", "Usa solo el contexto proporcionado."),
    "agentia": read_text_file(DOCS_DIR / "system_prompt_agentia.txt", "Genera SQL válido o responde No."),
}


def normalize_mode(mode: str | None) -> str:
    mode = (mode or DEFAULT_MODE).strip().lower()
    return mode if mode in VALID_MODES else DEFAULT_MODE


async def fetch_available_models() -> List[Dict[str, str]]:
    url = f"{LLM_BASE_URL.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            response = await http.get(url)
            response.raise_for_status()
            payload = response.json()
    except Exception:
        return [{"id": DEFAULT_MODEL, "label": DEFAULT_MODEL}]

    raw_models = payload.get("data") or payload.get("models") or []
    models: List[Dict[str, str]] = []
    for item in raw_models:
        if isinstance(item, str):
            model_id = item
        else:
            model_id = item.get("id") or item.get("model") or item.get("name")
        if model_id:
            models.append({"id": model_id, "label": model_id})
    if not models:
        models.append({"id": DEFAULT_MODEL, "label": DEFAULT_MODEL})
    return models


def parse_kb_text(text: str) -> List[str]:
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return []
    return [chunk.strip() for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]


def make_entry(text: str, source: str, kind: str = "manual") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "text": text.strip(),
        "source": source.strip(),
        "kind": kind,
    }


def ensure_seed_files() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if not KB_STORE_FILE.exists():
        seed_entries = [
            make_entry("Lostsys desarrolla aplicaciones corporativas, CRMs, ERPs y portales internos.", "Manual · bloque 1"),
            make_entry("Lostsys ofrece formación técnica en IA, Data, desarrollo y DevOps.", "Manual · bloque 2"),
            make_entry("Lostsys ayuda a implantar procesos de CI/CD y automatización con enfoque DevOps.", "Manual · bloque 3"),
        ]
        save_kb_entries(seed_entries)
    elif not KB_FILE.exists():
        entries = load_kb_entries()
        KB_FILE.write_text("\n\n".join(entry["text"] for entry in entries) + "\n", encoding="utf-8")

    if not CSV_FILE.exists():
        CSV_FILE.write_text(
            "fecha,cliente,pais,importe\n2026-01-15,Acme,España,1200\n2026-01-20,Globex,Francia,980\n2026-02-03,Initech,España,1430\n",
            encoding="utf-8",
        )

    if not HISTORY_FILE.exists():
        save_history({"chat": [], "rag": [], "agentia": []})


def load_kb_entries() -> List[dict]:
    if not KB_STORE_FILE.exists():
        return []
    try:
        data = json.loads(KB_STORE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [entry for entry in data if entry.get("text")]
    except Exception:
        return []
    return []


def save_kb_entries(entries: List[dict]) -> None:
    entries = [entry for entry in entries if entry.get("text", "").strip()]
    KB_STORE_FILE.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    KB_FILE.write_text("\n\n".join(entry["text"] for entry in entries) + ("\n" if entries else ""), encoding="utf-8")
    refresh_collection()


def load_knowledge_base_text() -> str:
    entries = load_kb_entries()
    return "\n\n".join(entry["text"] for entry in entries)


def refresh_collection() -> None:
    entries = load_kb_entries()
    existing = collection.get()
    ids = existing.get("ids", []) if existing else []
    if ids:
        collection.delete(ids=ids)
    if entries:
        collection.add(
            documents=[entry["text"] for entry in entries],
            ids=[entry["id"] for entry in entries],
            metadatas=[{"source": entry["source"], "kind": entry.get("kind", "manual")} for entry in entries],
        )


def save_knowledge_base_text(text: str) -> None:
    docs = parse_kb_text(text)
    entries = [make_entry(doc, f"Manual · bloque {i+1}", "manual") for i, doc in enumerate(docs)]
    save_kb_entries(entries)


def load_history() -> Dict[str, List[dict]]:
    if not HISTORY_FILE.exists():
        return {"chat": [], "rag": [], "agentia": []}
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        result = {"chat": [], "rag": [], "agentia": []}
        if isinstance(data, dict):
            for key in result:
                value = data.get(key, [])
                if isinstance(value, list):
                    result[key] = value
        return result
    except Exception:
        return {"chat": [], "rag": [], "agentia": []}


def save_history(history: Dict[str, List[dict]]) -> None:
    normalized = {mode: history.get(mode, []) if isinstance(history.get(mode, []), list) else [] for mode in VALID_MODES}
    HISTORY_FILE.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")


def extract_pdf_entries(content: bytes, filename: str) -> List[dict]:
    reader = PdfReader(io.BytesIO(content))
    entries: List[dict] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        for chunk_idx, chunk in enumerate(parse_kb_text(text), start=1):
            suffix = f"página {idx}" if chunk_idx == 1 else f"página {idx} · bloque {chunk_idx}"
            entries.append(make_entry(chunk, f"{filename} · {suffix}", "upload"))
    return entries


def extract_docx_entries(content: bytes, filename: str) -> List[dict]:
    document = DocxDocument(io.BytesIO(content))
    paragraphs = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    text = "\n\n".join(paragraphs)
    return [make_entry(chunk, f"{filename} · bloque {i+1}", "upload") for i, chunk in enumerate(parse_kb_text(text))]


def extract_plain_entries(content: bytes, filename: str) -> List[dict]:
    text = content.decode("utf-8", errors="ignore").strip()
    return [make_entry(chunk, f"{filename} · bloque {i+1}", "upload") for i, chunk in enumerate(parse_kb_text(text))]


def dataset_columns() -> List[str]:
    if not CSV_FILE.exists():
        return []
    try:
        with CSV_FILE.open("r", encoding="utf-8", newline="") as f:
            reader = csv.reader(f)
            return next(reader, [])
    except Exception:
        return []


def dataset_preview(limit: int = 5) -> List[Dict[str, Any]]:
    if not CSV_FILE.exists():
        return []
    try:
        query = f"SELECT * FROM read_csv_auto('{CSV_FILE.as_posix()}') LIMIT {limit}"
        relation = duckdb.sql(query)
        columns = [desc[0] for desc in relation.description]
        return [dict(zip(columns, row)) for row in relation.fetchall()]
    except Exception:
        return []


def build_agentia_prompt() -> str:
    columns = dataset_columns()
    preview = dataset_preview(3)
    schema = ", ".join(columns) if columns else "sin columnas detectadas"
    return (
        SYSTEM_PROMPTS["agentia"]
        + "\n\nLa tabla lógica se llama facturas."
        + f"\nColumnas disponibles: {schema}."
        + f"\nEjemplos de filas: {json.dumps(preview, ensure_ascii=False)}"
        + "\nResponde solo con una consulta SQL SELECT válida sobre la tabla facturas, o con 'No' si no procede."
    )


def clean_sql(sql: str) -> str:
    sql = (sql or "").strip()
    for marker in ["<|end_of_text|>", "</think>"]:
        if marker in sql:
            sql = sql.split(marker, 1)[-1].strip()
    sql = re.sub(r"^```sql", "", sql, flags=re.IGNORECASE).strip()
    sql = re.sub(r"^```", "", sql).strip()
    sql = re.sub(r"```$", "", sql).strip()
    return sql


def execute_query(sql: str) -> List[Dict[str, Any]]:
    safe_sql = sql.replace("FROM facturas", f"FROM read_csv_auto('{CSV_FILE.as_posix()}')")
    relation = duckdb.sql(safe_sql)
    columns = [desc[0] for desc in relation.description]
    rows = relation.fetchall()
    return [dict(zip(columns, row)) for row in rows]


ensure_seed_files()
refresh_collection()


def parse_payload(data: Any) -> Tuple[str, str, List[dict]]:
    if isinstance(data, list):
        return DEFAULT_MODE, DEFAULT_MODEL, data
    if isinstance(data, dict):
        mode = normalize_mode(data.get("mode"))
        model = str(data.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        messages = data.get("messages", [])
        if not isinstance(messages, list):
            messages = []
        return mode, model, messages
    return DEFAULT_MODE, DEFAULT_MODEL, []


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return RedirectResponse("/static/index.html")


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "default_mode": DEFAULT_MODE,
        "default_model": DEFAULT_MODEL,
        "llm_base_url": LLM_BASE_URL,
        "knowledge_documents": len(load_kb_entries()),
        "csv_file": CSV_FILE.name,
        "history_file": HISTORY_FILE.name,
    }


@app.get("/models")
async def models():
    return {"models": await fetch_available_models(), "default_model": DEFAULT_MODEL}


@app.get("/knowledge-base")
async def get_knowledge_base():
    entries = load_kb_entries()
    return {
        "text": load_knowledge_base_text(),
        "documents": entries,
        "count": len(entries),
    }


@app.put("/knowledge-base")
async def update_knowledge_base(payload: KnowledgeBasePayload):
    save_knowledge_base_text(payload.text)
    entries = load_kb_entries()
    return {"ok": True, "count": len(entries), "documents": entries}


@app.post("/upload/documents")
async def upload_documents(files: List[UploadFile] = File(...), mode: str = Form("append")):
    mode = mode.lower().strip()
    if mode not in {"append", "replace"}:
        raise HTTPException(status_code=400, detail="mode debe ser append o replace")

    extracted: List[dict] = []
    for file in files:
        filename = file.filename or "documento"
        suffix = Path(filename).suffix.lower()
        content = await file.read()
        if not content:
            continue
        if suffix in {".txt", ".md", ".csv"}:
            extracted.extend(extract_plain_entries(content, filename))
        elif suffix == ".pdf":
            extracted.extend(extract_pdf_entries(content, filename))
        elif suffix == ".docx":
            extracted.extend(extract_docx_entries(content, filename))
        else:
            raise HTTPException(status_code=400, detail=f"Formato no soportado: {suffix}")

    current_entries = [] if mode == "replace" else load_kb_entries()
    merged_entries = current_entries + extracted
    save_kb_entries(merged_entries)
    return {"ok": True, "added": len(extracted), "count": len(merged_entries)}


@app.post("/upload/csv")
async def upload_csv(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Debes subir un archivo CSV")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="El archivo CSV está vacío")
    CSV_FILE.write_bytes(content)
    return {"ok": True, "filename": file.filename, "columns": dataset_columns()}


@app.get("/dataset-info")
async def dataset_info():
    return {"filename": CSV_FILE.name, "columns": dataset_columns(), "preview": dataset_preview()}


@app.get("/history")
async def get_history():
    return {"history": load_history()}


@app.put("/history")
async def put_history(payload: HistoryPayload):
    save_history(payload.history)
    return {"ok": True}


@app.delete("/history/{mode}")
async def clear_history(mode: str):
    mode = normalize_mode(mode)
    history = load_history()
    history[mode] = []
    save_history(history)
    return {"ok": True, "mode": mode}


@app.get("/config")
async def config():
    return {
        "default_mode": DEFAULT_MODE,
        "default_model": DEFAULT_MODEL,
        "available_modes": [
            {"id": mode, "label": MODE_LABELS[mode], "description": MODE_DESCRIPTIONS[mode]}
            for mode in ["chat", "rag", "agentia"]
        ],
        "models": await fetch_available_models(),
        "knowledge_count": len(load_kb_entries()),
        "dataset_columns": dataset_columns(),
        "dataset_file": CSV_FILE.name,
    }


@app.websocket("/init")
async def init(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_json()
            mode, model, messages = parse_payload(data)
            await websocket.send_json({"action": "init_system_response", "mode": mode})
            await process_messages(mode, model, messages, websocket)
            await websocket.send_json({"action": "finish_system_response", "mode": mode})
    except (WebSocketDisconnect, ConnectionClosed):
        print("Conexión cerrada")


async def process_messages(mode: str, model: str, messages: List[dict], websocket: WebSocket):
    if not messages:
        await websocket.send_json({"action": "append_system_response", "content": "No se recibió ningún mensaje."})
        return
    if mode == "chat":
        await run_chat(model, messages, websocket)
    elif mode == "rag":
        await run_rag(model, messages, websocket)
    elif mode == "agentia":
        await run_agentia(model, messages, websocket)
    else:
        await websocket.send_json({"action": "append_system_response", "content": f"Modo no válido: {mode}"})


async def stream_completion(model: str, messages: List[dict], websocket: WebSocket, *, temperature: float | None = None, max_tokens: int | None = None):
    response = await client.chat.completions.create(
        model=model,
        messages=messages,
        top_p=TOP_P,
        temperature=temperature if temperature is not None else TEMPERATURE,
        max_tokens=max_tokens if max_tokens is not None else MAX_TOKENS,
        stream=True,
    )
    async for chunk in response:
        if not chunk.choices or not chunk.choices[0].delta or not chunk.choices[0].delta.content:
            continue
        await websocket.send_json({"action": "append_system_response", "content": chunk.choices[0].delta.content})


async def run_chat(model: str, messages: List[dict], websocket: WebSocket):
    payload = [{"role": "system", "content": SYSTEM_PROMPTS["chat"]}] + messages
    await stream_completion(model, payload, websocket)


async def run_rag(model: str, messages: List[dict], websocket: WebSocket):
    question = messages[-1]["content"]
    entries = load_kb_entries()
    if not entries:
        await websocket.send_json({"action": "append_system_response", "content": "La base de conocimiento está vacía. Añade contenido desde el panel lateral."})
        return
    results = collection.query(
        query_texts=[question],
        n_results=min(RAG_TOP_K, len(entries)),
        include=["documents", "metadatas", "distances"],
    )
    retrieved_docs = results.get("documents", [[]])[0]
    retrieved_meta = results.get("metadatas", [[]])[0]
    context = "\n\n".join(f"- {item}" for item in retrieved_docs)
    payload = [{
        "role": "system",
        "content": SYSTEM_PROMPTS["rag"] + "\n\nContexto recuperado:\n" + context,
    }] + messages
    await stream_completion(model, payload, websocket)
    sources = []
    for idx, meta in enumerate(retrieved_meta, start=1):
        if not isinstance(meta, dict):
            continue
        source = meta.get("source") or f"Fuente {idx}"
        if source not in sources:
            sources.append(source)
    if sources:
        await websocket.send_json({"action": "rag_sources", "sources": sources})


async def run_agentia(model: str, messages: List[dict], websocket: WebSocket):
    if not CSV_FILE.exists():
        await websocket.send_json({"action": "append_system_response", "content": "No hay CSV cargado. Sube uno desde el panel lateral."})
        return

    user_message = messages[-1]["content"]
    planner_messages = [
        {"role": "system", "content": build_agentia_prompt()},
        {"role": "user", "content": user_message},
    ]
    plan_response = await client.chat.completions.create(
        model=model,
        messages=planner_messages,
        top_p=TOP_P,
        temperature=0.2,
        max_tokens=200,
        stream=False,
    )
    sql = clean_sql(plan_response.choices[0].message.content or "No")

    if not sql or sql.lower().startswith("no"):
        fallback = [{"role": "system", "content": SYSTEM_PROMPTS["chat"]}] + messages
        await stream_completion(model, fallback, websocket)
        return

    try:
        rows = execute_query(sql)
    except Exception as exc:
        await websocket.send_json({"action": "append_system_response", "content": f"SQL generado:\n{sql}\n\nNo se pudo ejecutar la consulta: {exc}"})
        return

    await websocket.send_json({"action": "append_system_response", "content": f"SQL generado:\n{sql}\n\n"})

    explanation_messages = [
        {
            "role": "system",
            "content": "Responde de forma breve en español usando solo el resultado SQL proporcionado. Si el resultado está vacío, dilo claramente.",
        },
        {
            "role": "user",
            "content": f"Pregunta original: {user_message}\n\nResultado SQL: {json.dumps(rows, ensure_ascii=False)}",
        },
    ]
    await stream_completion(model, explanation_messages, websocket, temperature=0.3, max_tokens=250)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
