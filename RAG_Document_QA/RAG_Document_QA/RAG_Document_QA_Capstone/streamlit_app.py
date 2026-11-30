"""Enterprise document Q&A with local login, tenant isolation, and RBAC."""

import os
from pathlib import Path

import streamlit as st

from access_control import (
    DEFAULT_APP_DB_PATH,
    DEFAULT_TENANT_ID,
    ROLES,
    authenticate_user,
    create_user,
    get_admin_metrics,
    initialize_database,
    log_query_metrics,
    record_feedback,
)
from rag_core import (
    DEFAULT_DB_DIR,
    DEFAULT_DOCS_DIR,
    MAX_QUESTION_CHARS,
    build_qa_chain,
    index_uploaded_document,
)

st.set_page_config(page_title="Enterprise RAG", page_icon="📄")
st.title("Enterprise RAG and Document Pipeline")
st.caption(
    "Role-scoped answers for company documents, with tenant isolation, "
    "prompt-injection-aware grounding, and evaluation metrics."
)


@st.cache_resource
def initialize_app_database() -> None:
    initialize_database(
        DEFAULT_APP_DB_PATH,
        DEFAULT_TENANT_ID,
        os.getenv("RAG_ADMIN_EMAIL"),
        os.getenv("RAG_ADMIN_PASSWORD"),
    )


@st.cache_resource
def get_qa_chain(db_directory: str, role: str, tenant_id: str):
    return build_qa_chain(
        Path(db_directory),
        role=role,
        tenant_id=tenant_id,
    )


initialize_app_database()

if "user" not in st.session_state:
    st.session_state.user = None

if st.session_state.user is None:
    st.subheader("Sign in")
    with st.form("login_form"):
        email = st.text_input("Company email")
        password = st.text_input("Password", type="password")
        submit_login = st.form_submit_button("Sign in")

    if submit_login:
        user = authenticate_user(
            email,
            password,
            DEFAULT_APP_DB_PATH,
            DEFAULT_TENANT_ID,
        )
        if user is None:
            st.error("Sign-in failed. Check your credentials or contact an administrator.")
        else:
            st.session_state.user = user
            st.session_state.history = []
            st.rerun()

    st.info(
        "Accounts are provisioned by an administrator. On first startup, set "
        "RAG_ADMIN_EMAIL and RAG_ADMIN_PASSWORD to create the initial admin account."
    )
    st.stop()

user = st.session_state.user
if user["role"] not in ROLES or user["tenant_id"] != DEFAULT_TENANT_ID:
    st.session_state.user = None
    st.error("The stored session identity is invalid. Sign in again.")
    st.stop()

with st.sidebar:
    st.write(f"Signed in as **{user['email']}**")
    st.caption(f"Role: {user['role']} · Company: {user['tenant_id']}")
    if st.button("Sign out"):
        st.session_state.user = None
        st.session_state.history = []
        st.rerun()

    if user["role"] == "admin":
        st.divider()
        st.subheader("Provision a user")
        with st.form("provision_user_form", clear_on_submit=True):
            new_email = st.text_input("User email")
            new_password = st.text_input("Temporary password", type="password")
            new_role = st.selectbox("Assign role", ROLES)
            submit_user = st.form_submit_button("Create account")
        if submit_user:
            try:
                create_user(
                    new_email,
                    new_password,
                    new_role,
                    user["role"],
                    DEFAULT_APP_DB_PATH,
                    user["tenant_id"],
                )
                st.success(f"Created {new_role} account for {new_email.strip().lower()}.")
            except (ValueError, PermissionError) as exc:
                st.error(str(exc))

        st.divider()
        st.subheader("Ingest company documents")
        with st.form("document_upload_form", clear_on_submit=True):
            uploaded_files = st.file_uploader(
                "Choose PDF, Markdown, XLSX, or SQLite files",
                type=["pdf", "md", "markdown", "xlsx", "db", "sqlite", "sqlite3"],
                accept_multiple_files=True,
                help="Maximum 20 MB per file. New documents are admin-only by default.",
            )
            allowed_roles = st.multiselect(
                "Roles allowed to retrieve these documents",
                options=ROLES,
                default=["admin"],
            )
            submit_uploads = st.form_submit_button("Index documents")

        if submit_uploads:
            if not uploaded_files:
                st.warning("Choose at least one document.")
            elif not allowed_roles:
                st.error("Select at least one role before indexing.")
            else:
                for uploaded_file in uploaded_files:
                    try:
                        source, chunk_count = index_uploaded_document(
                            uploaded_file.name,
                            uploaded_file.getvalue(),
                            allowed_roles,
                            DEFAULT_DOCS_DIR,
                            DEFAULT_DB_DIR,
                            user["tenant_id"],
                        )
                        st.success(f"Indexed {source} ({chunk_count} chunks).")
                    except (ValueError, RuntimeError, OSError) as exc:
                        st.error(f"Could not index {uploaded_file.name}: {exc}")

        st.caption("Evaluation metrics contain timings and counts, not query or answer text.")
        try:
            metrics = get_admin_metrics(
                user["role"], user["tenant_id"], DEFAULT_APP_DB_PATH
            )
        except (PermissionError, OSError) as exc:
            st.error(f"Could not load evaluation metrics: {exc}")
        else:
            summary = metrics["summary"]
            feedback = metrics["feedback"]
            st.metric("Queries logged", summary["query_count"] or 0)
            st.metric("Average total latency (ms)", summary["avg_total_ms"] or 0)
            st.metric("Average retrieval latency (ms)", summary["avg_retrieval_ms"] or 0)
            st.metric("Abstentions", summary["abstentions"] or 0)
            st.metric("Guardrail blocks", summary["blocked_queries"] or 0)
            st.metric(
                "Positive feedback rate",
                feedback["avg_rating"] if feedback["avg_rating"] is not None else "No ratings",
                help=f"{feedback['feedback_count']} user ratings",
            )
            if metrics["recent"]:
                st.dataframe(metrics["recent"], use_container_width=True, hide_index=True)

try:
    qa_chain = get_qa_chain(
        str(DEFAULT_DB_DIR),
        user["role"],
        user["tenant_id"],
    )
except (FileNotFoundError, ValueError, RuntimeError) as exc:
    st.error(str(exc))
    st.info(
        "Set GROQ_API_KEY, index documents as an administrator, or add supported "
        "documents under docs/ and run 02_embed_store.py."
    )
    st.stop()

if "history" not in st.session_state:
    st.session_state.history = []

for index, message in enumerate(st.session_state.history):
    with st.chat_message(message["role"]):
        st.write(message["content"])
        if message.get("sources"):
            with st.expander("Authorized sources"):
                for source in message["sources"]:
                    st.write(f"- {source}")
        if (
            index == len(st.session_state.history) - 1
            and message["role"] == "assistant"
            and message.get("metric_id") is not None
        ):
            rating = st.feedback(
                "thumbs",
                key=f"feedback_{message['metric_id']}",
                disabled=message["metric_id"] in st.session_state.get("rated_metrics", []),
            )
            if rating is not None:
                record_feedback(
                    message["metric_id"],
                    user["id"],
                    int(rating),
                    DEFAULT_APP_DB_PATH,
                )
                rated = st.session_state.setdefault("rated_metrics", [])
                if message["metric_id"] not in rated:
                    rated.append(message["metric_id"])

query = st.chat_input("Ask a question about documents your role can access...")
if query:
    st.session_state.history.append({"role": "user", "content": query})
    with st.chat_message("user"):
        st.write(query)

    if len(query) > MAX_QUESTION_CHARS:
        answer = f"Questions must be no longer than {MAX_QUESTION_CHARS} characters."
        metric_id = log_query_metrics(
            user,
            {
                "guardrail_blocked": True,
                "status": "blocked",
            },
            DEFAULT_APP_DB_PATH,
        )
        st.error(answer)
        st.session_state.history.append(
            {
                "role": "assistant",
                "content": answer,
                "sources": [],
                "metric_id": metric_id,
            }
        )
        st.rerun()

    with st.chat_message("assistant"):
        with st.spinner("Searching authorized documents..."):
            result = qa_chain.invoke(query)
        answer = result["result"]
        sources = list(
            dict.fromkeys(
                f"{document.metadata.get('source', 'unknown')}"
                + (
                    f" (page {int(document.metadata['page']) + 1})"
                    if "page" in document.metadata
                    else f" (table {document.metadata['table']})"
                    if "table" in document.metadata
                    else f" (sheet {document.metadata['sheet']})"
                    if "sheet" in document.metadata
                    else ""
                )
                for document in result["source_documents"]
            )
        )
        st.write(answer)
        if sources:
            with st.expander("Authorized sources"):
                for source in sources:
                    st.write(f"- {source}")

    metric_id = log_query_metrics(
        user,
        {
            "retrieval_ms": result["retrieval_ms"],
            "generation_ms": result["generation_ms"],
            "total_ms": result["total_ms"],
            "retrieved_chunks": result["retrieved_chunks"],
            "source_count": len(sources),
            "answer_chars": len(answer),
            "abstained": result["abstained"],
        },
        DEFAULT_APP_DB_PATH,
    )
    st.session_state.history.append(
        {
            "role": "assistant",
            "content": answer,
            "sources": sources,
            "metric_id": metric_id,
        }
    )
    st.rerun()
