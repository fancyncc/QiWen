"""Keep every backend test run isolated from local development data."""

import os
import tempfile


os.environ["QIWEN_DATA_DIR"] = tempfile.mkdtemp(prefix="qiwen-test-")
# A locally enabled paid provider must never make ordinary tests call its API.
# Live integration evaluation runs in separate explicit CLI profiles.
os.environ["QIWEN_MODEL_MODE"] = "mock"
os.environ["QIWEN_TOOL_PROTOCOL"] = "auto"
# Do not inherit asynchronous indexing or external reranking from a developer
# dotenv file. Hybrid lifecycle tests opt in explicitly with a test collection.
os.environ.setdefault("QIWEN_RAG_MODE", "mock")
os.environ.setdefault("QIWEN_RAG_RERANK_MODE", "none")
