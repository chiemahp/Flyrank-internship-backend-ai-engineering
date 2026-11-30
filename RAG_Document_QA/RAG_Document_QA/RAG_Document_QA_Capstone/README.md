# Enterprise RAG and Document Pipeline with RBAC and Guardrails

A local Retrieval-Augmented Generation (RAG) prototype for company documents. It indexes PDF, Markdown, XLSX, and SQLite table content in Chroma and answers questions with authorized source citations.

## Features

- PDF, Markdown, XLSX, and read-only SQLite table ingestion
- Configurable-size text chunking with source, sheet, table, and page metadata
- Persistent local Chroma storage with stable chunk IDs
- Groq chat completion with a configurable model
- Local embeddings through Chroma's default `all-MiniLM-L6-v2` model
- Tenant- and role-filtered MMR retrieval, with access checks repeated before
  any context is sent to the language model
- Local, administrator-provisioned accounts; roles cannot be selected at login
- Administrator-managed user roles and per-document role permissions
- Prompt-injection-aware grounding, bounded question length, and abstention when
  there are no authorized sources
- Source citations for files, pages, sheets, and SQL tables
- Administrator-visible latency, retrieval, abstention, guardrail, and user
  feedback metrics. Questions and generated answers are not persisted in metrics.
- File validation, filename sanitization, read-only SQLite access, and a 20 MB
  per-file upload limit
- Local Python and Docker Compose run options
- Unit tests for ingestion formats, ACL filtering, authentication, and metrics

## Requirements

- Python 3.10 or later (the Docker image uses Python 3.12)
- A Groq API key for answering questions
- Documents that you are authorized to process

<<<<<<< HEAD
Question text and retrieved passages are sent to Groq for answers. Embeddings
are generated locally by ChromaDB; its embedding model may be downloaded the
first time it is used. Do not upload confidential or regulated documents
unless your organization's policy permits this.
=======
Question text and authorized retrieved passages are sent to Groq for answers.
Embeddings are generated locally by Chroma; its embedding model may be
downloaded the first time it is used. Do not upload confidential or regulated
documents unless your organization's policy permits this.
>>>>>>> 1f35bdc (Updated RAG application with new SQL dataset)

## Local setup (PowerShell)

Run from this project directory:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:GROQ_API_KEY = "your-key"
$env:RAG_ADMIN_EMAIL = "admin@example.com"
$env:RAG_ADMIN_PASSWORD = "use-a-unique-password-of-at-least-12-characters"
# Optional: $env:GROQ_MODEL = "openai/gpt-oss-120b"
# Optional: $env:RAG_TENANT_ID = "your-company"
```

The app also loads a local `.env` file at startup; `.env` is ignored by Git.
Never commit API keys. Alternatively, set `GROQ_API_KEY` in the current
PowerShell session as shown above.
Set the initial administrator credentials before the first launch. The
administrator can provision users and assign one of the built-in roles:
`admin`, `hr`, `finance`, `legal`, `engineering`, `manager`, or `employee`.
No public signup or role selection at sign-in is provided. Passwords are stored
as salted PBKDF2 hashes in the local application database.

## Run

### Web application

```powershell
streamlit run streamlit_app.py
```

Open the displayed local URL and sign in with the provisioned account. An
administrator can create users and select which roles may retrieve each
uploaded document; new uploads default to admin-only. Supported uploads are
PDF, `.md`/`.markdown`, `.xlsx`, and SQLite `.db`/`.sqlite`/`.sqlite3` files.
Files are checked, saved under `docs/uploads/`, split into chunks, and indexed
into the current Chroma collection. Re-indexing a file replaces its previous
chunks and permissions for that tenant.

Users can only retrieve documents assigned to their role within the configured
tenant. The app applies the ACL in vector search and checks every returned
document again before constructing model context. Each answer lists its
authorized source files, page numbers, sheets, or SQL tables. Users can provide
thumbs-up/down quality feedback; admins can view aggregate feedback and query
performance metrics in the sidebar.

The Streamlit server and application both enforce the 20 MB per-file upload
limit. Image-only/scanned PDFs require OCR and are not indexed as text.
SQLite databases are opened read-only; each table and worksheet is limited to
10,000 rows for ingestion.

### Command-line pipeline

The first three scripts are optional inspection and terminal workflows; they
are not required before using the upload-enabled app.

```powershell
python 01_ingest_chunk.py
python 02_embed_store.py
python 03_qa_chain.py "What are the main topics?"
```

`01_ingest_chunk.py` inspects PDFs under `docs/`. `02_embed_store.py` embeds and
upserts them with admin-only access by default. `03_qa_chain.py` asks for a
provisioned account's credentials before running a query and logs its metrics.
Run these commands from this directory so the default `docs/` and `chroma_db/`
paths resolve consistently.

## Docker Compose

Set the key in the current PowerShell session, then build and run:

```powershell
$env:GROQ_API_KEY = "your-key"
$env:RAG_ADMIN_EMAIL = "admin@example.com"
$env:RAG_ADMIN_PASSWORD = "use-a-unique-password-of-at-least-12-characters"
docker compose up --build
```

Optionally set `GROQ_MODEL` to choose another Groq model.

Open `http://localhost:8501`. Compose mounts named volumes for uploaded
documents, the vector database, and the local user/metrics database, so they
persist across container restarts. Stop with `docker compose down`; to
explicitly remove persisted data too, use `docker compose down --volumes`.

## Tests

Run the offline unit tests from the project directory:

```powershell
python -m unittest discover -s tests -v
```

To verify the full application, set a valid API
key, upload a PDF containing text, and compare returned answers and citations
with the document itself.

## Pipeline settings

- Chunk size: 800 characters
- Chunk overlap: 100 characters
- Chroma collection: `my_docs_groq`
- Embedding model: Chroma's local default, `all-MiniLM-L6-v2`
- Chat model: `GROQ_MODEL` (default
  `openai/gpt-oss-120b`), temperature 0
- Retrieval: Maximal Marginal Relevance, `k=5`, `fetch_k=20`

The model is instructed to answer only from retrieved context and say "I don't know" if the context does not provide an answer. Retrieval can still miss relevant passages; validate answers and citations against the source documents.

<<<<<<< HEAD

=======
Older vector indexes do not contain tenant or role metadata and are intentionally
not visible to users under the new access filters. Re-ingest authorized files
through the application (or `02_embed_store.py` for admin-only PDFs) before
switching users to an upgraded installation.
>>>>>>> 1f35bdc (Updated RAG application with new SQL dataset)

## Project files

- `access_control.py` — local authentication, role management, and metrics
- `rag_core.py` — document loading, chunking, ACL metadata, and QA logic
- `01_ingest_chunk.py`, `02_embed_store.py`, `03_qa_chain.py` — command-line
  pipeline steps
- `streamlit_app.py` — login, role-aware chat, ingestion, and admin metrics
- `tests/` — offline unit tests
- `Dockerfile`, `compose.yaml` — container deployment
- `SUBMISSION_CHECKLIST.md` — packaging and final verification checklist
- `package_submission.ps1` — creates a ZIP in the parent folder while excluding local PDFs, vector data, environments, databases, and secrets

To create the archive from PowerShell:

```powershell
.\package_submission.ps1
```

## Limitations and responsible use

This is a local prototype, not a production enterprise identity or compliance
service. Authentication uses local administrator-provisioned accounts rather
than SSO/MFA. Tenant isolation is configured per deployment with
`RAG_TENANT_ID`; this is not a shared multi-company hosting service.
Application data and Chroma are local and have no built-in encryption-at-rest,
backup, or key-management configuration. Groq receives the user's question and
the authorized retrieved passages. The evaluation log records timings, counts,
abstentions, and feedback, not query/answer text; thumbs-up/down is a human
quality signal, not an automated faithfulness benchmark.

The app does not provide OCR, malware scanning, account lockout, password
rotation, a background ingestion queue, or external identity-provider
integration. Set strong unique administrator credentials, restrict network
access, follow company data-handling rules, and complete a security review
before processing confidential or regulated data.
