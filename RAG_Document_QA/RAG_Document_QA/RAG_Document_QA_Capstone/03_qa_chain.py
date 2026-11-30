"""Step 3: query the persistent RAG chain from the terminal."""

import argparse
import getpass
from pathlib import Path

from access_control import (
    DEFAULT_APP_DB_PATH,
    DEFAULT_TENANT_ID,
    authenticate_user,
    initialize_database,
    log_query_metrics,
)
from rag_core import DEFAULT_DB_DIR, build_qa_chain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "question",
        nargs="?",
        default="What are the main topics covered?",
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_DIR)
    parser.add_argument("--app-db", type=Path, default=DEFAULT_APP_DB_PATH)
    args = parser.parse_args()

    initialize_database(
        args.app_db,
        DEFAULT_TENANT_ID,
    )
    email = input("Company email: ")
    password = getpass.getpass("Password: ")
    user = authenticate_user(email, password, args.app_db, DEFAULT_TENANT_ID)
    if user is None:
        raise SystemExit("Sign-in failed.")

    result = build_qa_chain(
        args.db,
        role=user["role"],
        tenant_id=user["tenant_id"],
    ).invoke(args.question)
    log_query_metrics(
        user,
        {
            "retrieval_ms": result["retrieval_ms"],
            "generation_ms": result["generation_ms"],
            "total_ms": result["total_ms"],
            "retrieved_chunks": result["retrieved_chunks"],
            "source_count": len(result["source_documents"]),
            "answer_chars": len(result["result"]),
            "abstained": result["abstained"],
        },
        args.app_db,
    )
    print("Answer:", result["result"])
    print("Sources:")
    for document in result["source_documents"]:
        source = document.metadata.get("source", "unknown")
        details = []
        if "page" in document.metadata:
            details.append(f"page {int(document.metadata['page']) + 1}")
        if "table" in document.metadata:
            details.append(f"table {document.metadata['table']}")
        if "sheet" in document.metadata:
            details.append(f"sheet {document.metadata['sheet']}")
        suffix = f" ({', '.join(details)})" if details else ""
        print(f"- {source}{suffix}")


if __name__ == "__main__":
    main()
