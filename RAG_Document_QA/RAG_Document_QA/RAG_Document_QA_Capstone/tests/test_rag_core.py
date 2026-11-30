"""Focused unit tests for the capstone's document handling."""

import hashlib
import io
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, Mock, patch

from langchain_core.documents import Document
from openpyxl import Workbook

import access_control
import rag_core


class DocumentChunkingTests(unittest.TestCase):
    def test_split_documents_keeps_page_and_source_metadata(self) -> None:
        document = Document(
            page_content="This sentence is long enough to make several chunks.",
            metadata={"source": "docs/example.pdf", "page": 2},
        )

        chunks = rag_core.split_documents([document], chunk_size=18, chunk_overlap=3)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk.metadata["page"] == 2 for chunk in chunks))
        self.assertTrue(all("example.pdf" in chunk.metadata["source"] for chunk in chunks))

    def test_split_documents_rejects_invalid_chunk_settings(self) -> None:
        with self.assertRaises(ValueError):
            rag_core.split_documents([], chunk_size=10, chunk_overlap=10)


class UploadTests(unittest.TestCase):
    @patch("rag_core.store_chunks")
    @patch("rag_core.PyPDFLoader")
    @patch("rag_core.PdfReader")
    def test_upload_safely_stores_and_indexes_pdf(
        self, reader: Mock, loader: Mock, store_chunks: Mock
    ) -> None:
        reader.return_value.pages = [object()]
        loader.return_value.load.return_value = [
            Document(
                page_content="Uploaded PDF contains useful project information.",
                metadata={"source": "uploaded.pdf", "page": 0},
            )
        ]
        content = b"%PDF-1.4 test bytes"

        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source, chunk_count = rag_core.index_uploaded_pdf(
                r"..\final report.pdf",
                content,
                docs_dir=root / "docs",
                persist_directory=root / "chroma_db",
            )

            stored_file = root / "docs" / "uploads" / (
                f"{hashlib.sha256(content).hexdigest()}-final_report.pdf"
            )
            self.assertTrue(stored_file.is_file())
            self.assertEqual(chunk_count, 1)
            self.assertEqual(Path(source), stored_file)
            store_chunks.assert_called_once()

    def test_upload_rejects_non_pdf_header(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, "valid PDF header"):
                rag_core.index_uploaded_pdf(
                    "notes.pdf", b"not a PDF", docs_dir=Path(temporary_directory)
                )

    def test_upload_rejects_wrong_extension(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, r"\.pdf extension"):
                rag_core.index_uploaded_pdf(
                    "notes.txt",
                    b"%PDF-1.4 test",
                    docs_dir=Path(temporary_directory),
                )

    def test_upload_rejects_oversized_file_before_writing(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            docs_dir = Path(temporary_directory) / "docs"
            content = b"%PDF-" + b"x" * rag_core.MAX_PDF_UPLOAD_BYTES
            with self.assertRaisesRegex(ValueError, "20 MB"):
                rag_core.index_uploaded_pdf("large.pdf", content, docs_dir=docs_dir)
            self.assertFalse(docs_dir.exists())


class MultiFormatIngestionTests(unittest.TestCase):
    @patch("rag_core.store_chunks")
    def test_markdown_chunks_receive_role_and_tenant_metadata(
        self, store_chunks: Mock
    ) -> None:
        with TemporaryDirectory() as temporary_directory:
            source, count = rag_core.index_uploaded_document(
                "policies.md",
                b"# Company policy\n\nOnly HR may read this.",
                ["hr"],
                Path(temporary_directory) / "docs",
                tenant_id="acme",
            )

        self.assertEqual(count, 1)
        indexed = store_chunks.call_args.args[0]
        self.assertEqual(indexed[0].metadata["allowed_roles"], ["hr"])
        self.assertEqual(indexed[0].metadata["tenant_id"], "acme")
        self.assertIn("policies.md", source)

    @patch("rag_core.store_chunks")
    def test_excel_rows_are_loaded_as_sheet_documents(self, store_chunks: Mock) -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Employees"
        sheet.append(["Name", "Department"])
        sheet.append(["Alice", "Engineering"])
        file_bytes = io.BytesIO()
        workbook.save(file_bytes)

        with TemporaryDirectory() as temporary_directory:
            _, count = rag_core.index_uploaded_document(
                "employees.xlsx",
                file_bytes.getvalue(),
                ["engineering"],
                Path(temporary_directory) / "docs",
                tenant_id="acme",
            )

        self.assertEqual(count, 1)
        indexed = store_chunks.call_args.args[0]
        self.assertEqual(indexed[0].metadata["sheet"], "Employees")
        self.assertIn("Alice", indexed[0].page_content)

    @patch("rag_core.store_chunks")
    def test_sqlite_tables_are_read_and_indexed(self, store_chunks: Mock) -> None:
        with TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "source.sqlite"
            with closing(sqlite3.connect(database)) as connection:
                with connection:
                    connection.execute(
                        'CREATE TABLE "Finance" (department TEXT, budget INTEGER)'
                    )
                    connection.execute(
                        'INSERT INTO "Finance" VALUES (?, ?)', ("Research", 42000)
                    )
            source_bytes = database.read_bytes()
            _, count = rag_core.index_uploaded_document(
                "financials.sqlite",
                source_bytes,
                ["finance"],
                Path(temporary_directory) / "docs",
                tenant_id="acme",
            )

        self.assertEqual(count, 1)
        indexed = store_chunks.call_args.args[0]
        self.assertEqual(indexed[0].metadata["table"], "Finance")
        self.assertIn('"budget": 42000', indexed[0].page_content)

    def test_upload_rejects_unsupported_document_type(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, "Supported file types"):
                rag_core.index_uploaded_document(
                    "notes.csv",
                    b"a,b\n1,2",
                    ["employee"],
                    Path(temporary_directory),
                )


class AuthorizationTests(unittest.TestCase):
    @patch("rag_core.get_vectorstore")
    def test_storage_uses_scalar_acl_metadata_and_replaces_prior_permissions(
        self, get_vectorstore: Mock
    ) -> None:
        vectorstore = Mock()
        get_vectorstore.return_value = vectorstore
        chunk = Document(
            page_content="Private project plan.",
            metadata={
                "source": "docs/uploads/old-digest-plan.md",
                "logical_source": "docs/uploads/plan.md",
                "tenant_id": "acme",
                "allowed_roles": ["finance"],
            },
        )

        rag_core.store_chunks([chunk], replace_sources=True)

        vectorstore.delete.assert_called_once_with(
            where={
                "$and": [
                    {"logical_source": "docs/uploads/plan.md"},
                    {"tenant_id": "acme"},
                ]
            }
        )
        stored_chunks = vectorstore.add_documents.call_args.args[0]
        self.assertEqual(
            [stored.metadata["allowed_role"] for stored in stored_chunks],
            ["finance", "admin"],
        )
        self.assertTrue(
            all("allowed_roles" not in stored.metadata for stored in stored_chunks)
        )

    def test_retrieval_filter_and_post_filter_deny_other_roles_and_tenants(self) -> None:
        authorized = Document(
            page_content="Employee-safe text.",
            metadata={"tenant_id": "acme", "allowed_role": "employee"},
        )
        wrong_role = Document(
            page_content="HR-only text.",
            metadata={"tenant_id": "acme", "allowed_role": "hr"},
        )
        wrong_tenant = Document(
            page_content="Other company secret.",
            metadata={"tenant_id": "other", "allowed_role": "employee"},
        )
        malformed_acl = Document(
            page_content="Malformed metadata.",
            metadata={"tenant_id": "acme", "allowed_role": ["employee"]},
        )
        retriever = Mock()
        retriever.invoke.return_value = [
            authorized,
            wrong_role,
            wrong_tenant,
            malformed_acl,
        ]
        vectorstore = Mock()
        vectorstore.get.return_value = {"ids": ["one"]}
        vectorstore.as_retriever.return_value = retriever

        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}),
            patch("rag_core.get_vectorstore", return_value=vectorstore),
            patch("rag_core.ChatGroq") as chat_model,
        ):
            chat_model.return_value.invoke.return_value.content = "Authorized answer."
            result = rag_core.build_qa_chain(role="employee", tenant_id="acme").invoke(
                "What is available?"
            )

        self.assertEqual(result["source_documents"], [authorized])
        self.assertEqual(result["result"], "Authorized answer.")
        self.assertEqual(result["retrieved_chunks"], 1)
        prompt = str(chat_model.return_value.invoke.call_args.args[0])
        self.assertIn("Employee-safe text.", prompt)
        self.assertNotIn("HR-only text.", prompt)
        self.assertNotIn("Other company secret.", prompt)
        vectorstore.as_retriever.assert_called_once_with(
            search_type="mmr",
            search_kwargs={
                "k": 5,
                "fetch_k": 20,
                "filter": {
                    "$and": [
                        {"tenant_id": "acme"},
                        {"allowed_role": "employee"},
                    ]
                },
            },
        )

    def test_empty_authorized_retrieval_abstains_without_calling_model(self) -> None:
        retriever = Mock()
        retriever.invoke.return_value = [
            Document(
                page_content="Private HR data.",
                metadata={"tenant_id": "acme", "allowed_role": "hr"},
            )
        ]
        vectorstore = Mock()
        vectorstore.get.return_value = {"ids": ["one"]}
        vectorstore.as_retriever.return_value = retriever

        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}),
            patch("rag_core.get_vectorstore", return_value=vectorstore),
            patch("rag_core.ChatGroq") as chat_model,
        ):
            result = rag_core.build_qa_chain(role="employee", tenant_id="acme").invoke(
                "What is in the private file?"
            )

        self.assertEqual(result["result"], "I don't know.")
        self.assertEqual(result["source_documents"], [])
        self.assertTrue(result["abstained"])
        chat_model.return_value.invoke.assert_not_called()

    def test_admin_can_only_retrieve_documents_in_own_tenant(self) -> None:
        vectorstore = Mock()
        vectorstore.get.return_value = {"ids": ["one"]}

        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}),
            patch("rag_core.get_vectorstore", return_value=vectorstore),
        ):
            rag_core.build_qa_chain(role="admin", tenant_id="acme")

        vectorstore.as_retriever.assert_called_once_with(
            search_type="mmr",
            search_kwargs={
                "k": 5,
                "fetch_k": 20,
                "filter": {
                    "$and": [
                        {"tenant_id": "acme"},
                        {"allowed_role": "admin"},
                    ]
                },
            },
        )

    def test_questions_are_length_limited(self) -> None:
        retriever = Mock()
        vectorstore = Mock()
        vectorstore.get.return_value = {"ids": ["one"]}
        vectorstore.as_retriever.return_value = retriever

        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}),
            patch("rag_core.get_vectorstore", return_value=vectorstore),
        ):
            chain = rag_core.build_qa_chain(role="admin", tenant_id="acme")
            with self.assertRaisesRegex(ValueError, "4,000 characters"):
                chain.invoke("x" * (rag_core.MAX_QUESTION_CHARS + 1))
        retriever.invoke.assert_not_called()


class IdentityAndMetricsTests(unittest.TestCase):
    def test_local_auth_provisions_users_and_limits_metrics_access(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "enterprise.sqlite3"
            access_control.initialize_database(
                database,
                "acme",
                "admin@example.com",
                "a-long-initial-admin-password",
            )
            admin = access_control.authenticate_user(
                "ADMIN@example.com",
                "a-long-initial-admin-password",
                database,
                "acme",
            )
            self.assertIsNotNone(admin)
            self.assertEqual(admin["role"], "admin")
            self.assertIsNone(
                access_control.authenticate_user(
                    "admin@example.com", "wrong-password", database, "acme"
                )
            )

            with self.assertRaises(PermissionError):
                access_control.create_user(
                    "worker@example.com",
                    "a-long-password",
                    "employee",
                    "employee",
                    database,
                    "acme",
                )
            access_control.create_user(
                "worker@example.com",
                "a-long-password",
                "employee",
                "admin",
                database,
                "acme",
            )
            worker = access_control.authenticate_user(
                "worker@example.com", "a-long-password", database, "acme"
            )
            self.assertIsNotNone(worker)
            self.assertEqual(worker["role"], "employee")

            metric_id = access_control.log_query_metrics(
                worker,
                {
                    "retrieval_ms": 3.2,
                    "generation_ms": 5.1,
                    "total_ms": 8.3,
                    "retrieved_chunks": 2,
                    "source_count": 1,
                    "answer_chars": 42,
                    "abstained": False,
                },
                database,
            )
            access_control.record_feedback(metric_id, worker["id"], 1, database)
            access_control.log_query_metrics(
                worker,
                {"guardrail_blocked": True, "status": "blocked"},
                database,
            )
            with self.assertRaises(PermissionError):
                access_control.get_admin_metrics("employee", "acme", database)
            metrics = access_control.get_admin_metrics("admin", "acme", database)

            self.assertEqual(metrics["summary"]["query_count"], 2)
            self.assertEqual(metrics["feedback"]["avg_rating"], 1.0)
            self.assertEqual(metrics["summary"]["blocked_queries"], 1)
            with closing(sqlite3.connect(database)) as connection:
                metric_columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(query_metrics)")
                }
            self.assertNotIn("query_text", metric_columns)
            self.assertNotIn("answer_text", metric_columns)


class ConfigurationTests(unittest.TestCase):
    @patch("rag_core.Chroma")
    def test_vectorstore_uses_local_embeddings_without_groq_api_key(
        self, chroma: Mock
    ) -> None:
        with patch.dict(os.environ, {}, clear=True):
            rag_core.get_vectorstore(Path("test_db"))

        chroma.assert_called_once_with(
            persist_directory="test_db",
            embedding_function=ANY,
            collection_name=rag_core.COLLECTION_NAME,
        )
        self.assertIsInstance(
            chroma.call_args.kwargs["embedding_function"],
            rag_core.ChromaLocalEmbeddings,
        )

    def test_qa_chain_requires_groq_api_key(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "GROQ_API_KEY"):
                rag_core.build_qa_chain(role="admin")


if __name__ == "__main__":
    unittest.main()
